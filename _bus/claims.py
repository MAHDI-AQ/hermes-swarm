"""Swarm bus submodule: claims."""
from __future__ import annotations

import contextlib, fnmatch, math, os, re, sqlite3, threading, time, unicodedata
from collections import OrderedDict
from typing import Any

from ._ref import bus_ref as _b
from .pool import DEFAULT_CLAIM_TTL, MAX_CLAIM_TTL

# --------------------------------------------------------------------------- #
# SCALE-04: lease liveness is decided by the monotonic clock, never by a wall
# clock that may have been stepped.
#
# ``expires_ts`` stays a wall-clock column because a different process must be
# able to read a lease's deadline.  Wall stamps are therefore only trusted for
# cross-process comparison inside a bounded skew window (CLOCK_SKEW_MAX_S), and
# a lease this process granted or renewed is additionally vetoed against its
# real monotonic age -- so an NTP/CMOS step (or a VM resume) can neither expire
# a lease that is still alive in elapsed time, nor let another holder take it.
# --------------------------------------------------------------------------- #
CLOCK_SKEW_MAX_S = 300.0
LEASE_FUTURE_HORIZON_S = float(MAX_CLAIM_TTL) + CLOCK_SKEW_MAX_S

# Fairness (SCALE-02 residual): no holder may own more than half of the live claim
# leases in its claim group once another holder is competing.  It is a per-holder
# *share*, not a worker cap: a solo holder may still take every path it needs, and
# the ceiling grows with the group.
CLAIM_FAIR_SHARE = 0.5
CLAIM_FAIR_FLOOR = 32

_MONO_LEASE_LOCK = threading.Lock()
_MONO_LEASE_MAX = 8192
# (scope_id, item) -> (grant_monotonic, ttl_s, lease_gen)
_MONO_LEASE: "OrderedDict[tuple[str, str], tuple[float, float, int]]" = OrderedDict()

_PROJ_MONO_BASE = time.monotonic()
_PROJ_WALL_BASE = time.time()


def _mono_now() -> float:
    """Monotonic seconds; tests patch this to simulate elapsed time without sleeping."""
    return time.monotonic()


def _projected_wall() -> float:
    """Wall-clock estimate derived only from the monotonic clock (immune to steps).

    It stops tracking the system clock after a step and keeps advancing at the true
    rate, so it is the reference that says "a lease stamped before the step cannot have
    aged this fast".
    """
    return _PROJ_WALL_BASE + (time.monotonic() - _PROJ_MONO_BASE)


def _sync_projection(wall_ts: float) -> None:
    """Adopt a detected clock step as the projection's new epoch.

    Called by the lease sweep after it has honoured pre-step deadlines, so subsequent
    comparisons use the corrected clock instead of carrying a permanent step-sized offset.
    """
    global _PROJ_MONO_BASE, _PROJ_WALL_BASE
    with _MONO_LEASE_LOCK:
        _PROJ_MONO_BASE = time.monotonic()
        _PROJ_WALL_BASE = float(wall_ts)


def _lease_ref(now: float | None = None) -> float:
    """Wall reference for lease liveness comparisons, with a bounded skew policy.

    A wall clock that jumped *forward* by more than ``CLOCK_SKEW_MAX_S`` would otherwise
    mass-expire every lease stamped in the pre-step epoch, so the reference is clamped to
    the monotonic projection in that window.  Backward steps are left alone: they can only
    make a lease look younger, which delays expiry (the fail-safe direction).
    """
    wall = float(_b._now() if now is None else now)
    proj = _projected_wall()
    if wall - proj > CLOCK_SKEW_MAX_S:
        return proj
    return wall


def _mono_lease_mark(scope_id: str, item: str, ttl_s: float, lease_gen: int) -> None:
    key = (str(scope_id), str(item))
    with _MONO_LEASE_LOCK:
        _MONO_LEASE[key] = (_mono_now(), float(max(1.0, ttl_s)), int(lease_gen or 1))
        _MONO_LEASE.move_to_end(key)
        while len(_MONO_LEASE) > _MONO_LEASE_MAX:
            _MONO_LEASE.popitem(last=False)


def _mono_lease_state(scope_id: str, item: str, lease_gen: int) -> tuple[float, float] | None:
    """Return ``(age_s, ttl_s)`` for a lease this process granted, else ``None``."""
    key = (str(scope_id), str(item))
    with _MONO_LEASE_LOCK:
        rec = _MONO_LEASE.get(key)
        if rec is None or int(rec[2]) != int(lease_gen or 1):
            return None
        _MONO_LEASE.move_to_end(key)
        grant, ttl, _gen = rec
    return max(0.0, _mono_now() - grant), ttl


def _mono_lease_forget(scope_id: str, item: str) -> None:
    key = (str(scope_id), str(item))
    with _MONO_LEASE_LOCK:
        _MONO_LEASE.pop(key, None)


def reset_claim_clock_for_tests() -> None:
    """Drop per-process lease bookkeeping and re-anchor the clock projection (tests only)."""
    global _PROJ_MONO_BASE, _PROJ_WALL_BASE
    with _MONO_LEASE_LOCK:
        _MONO_LEASE.clear()
        _PROJ_MONO_BASE = time.monotonic()
        _PROJ_WALL_BASE = time.time()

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

def _path_utils_module() -> Any:
    """Return the plugin's ``path_utils`` module through the bus facade, or None."""
    return getattr(_b, "_path_utils", None)


def _claim_case_insensitive(project_root: str = "") -> bool:
    """True when claim keys must be NFC+casefolded (Windows or a case-insensitive POSIX volume).

    OS-02: ``os.path.normcase`` is the identity on POSIX, so an APFS/HFS+ volume used to
    carry two keys (``src/Auth.py`` and ``src/auth.py``) for one file.  The volume itself is
    probed (cached, no writes) instead of guessing from ``os.name``.
    """
    root = str(project_root or "").strip()
    if not root:
        try:
            root = os.getcwd()
        except OSError:
            root = ""
    pu = _path_utils_module()
    fn = getattr(pu, "is_case_insensitive_dir", None) if pu is not None else None
    if callable(fn) and root:
        try:
            return bool(fn(root))
        except Exception:
            pass
    return os.name == "nt"


def _claim_fold(value: str, project_root: str = "", *, fold: bool | None = None) -> str:
    """Fold a claim path for comparison: NFC always, casefold when the volume folds case.

    ``fold`` overrides the probe; ``project_root`` keeps the probe anchored to the project
    instead of the process cwd.
    """
    text = str(value or "")
    if not text:
        return ""
    effective = fold
    if effective is None:
        effective = _claim_case_insensitive(project_root or "")
    pu = _path_utils_module()
    fn = getattr(pu, "path_compare_key", None) if pu is not None else None
    if callable(fn):
        try:
            return str(fn(text, fold=bool(effective)))
        except Exception:
            pass
    if effective:
        return text.casefold()
    return unicodedata.normalize("NFC", text)


def _paths_overlap(a: str, b: str, *, case_insensitive: bool | None = None) -> bool:
    import posixpath
    na_raw = _b._schema._strip_claim_trailing_wildcards(str(a or ""))
    nb_raw = _b._schema._strip_claim_trailing_wildcards(str(b or ""))
    if not na_raw or not nb_raw:
        return False
    na = posixpath.normpath(unicodedata.normalize("NFC", na_raw).replace("\\", "/"))
    nb = posixpath.normpath(unicodedata.normalize("NFC", nb_raw).replace("\\", "/"))
    fold = _claim_case_insensitive("") if case_insensitive is None else bool(case_insensitive)
    na, nb = _claim_fold(na, fold=fold), _claim_fold(nb, fold=fold)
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

def _publish_claim_release(scope_id: str, item: str, holder_session: str = "", reason: str = "release") -> None:
    """Announce a released/expired lease on ``EVENT_HUB`` (in-memory; safe inside a write txn).

    Wave 1.3 wakes parked claim waiters from this event instead of from a poll. The publish
    only enqueues to in-memory subscribers, so calling it from inside ``_run_immediate``
    never blocks the releasing transaction on a waiter's connection.
    """
    hub = getattr(_b, "EVENT_HUB", None)
    publish = getattr(hub, "publish", None)
    if not callable(publish) or not scope_id or not item:
        return
    event_type = "claim.expired" if str(reason) == "expire" else "claim.released"
    try:
        publish(
            event_type,
            root_swarm_id=str(scope_id),
            scope_id=str(scope_id),
            payload={
                "item": str(item),
                "holder_session": str(holder_session or ""),
                "reason": str(reason or "release"),
            },
        )
    except Exception:  # a hub failure must never fail a release
        pass


def _canonical_history_item(conn: sqlite3.Connection, scope_id: str, item: str) -> str:
    """EL-18: canonicalize claim_history item identically across acquire/renew/release/transfer."""
    raw = str(item or "").strip()
    if not raw:
        return ""
    proj_root = ""
    if conn is not None and scope_id:
        try:
            row = conn.execute("SELECT loop_spec_json FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
            if row and row["loop_spec_json"]:
                spec = _b._parse_meta(row["loop_spec_json"])
                if isinstance(spec, dict):
                    proj_root = str(spec.get("project_root") or "").strip()
        except Exception:
            proj_root = ""
    norm = claim_normalize_path(raw, proj_root) if proj_root else claim_normalize_path(raw)
    if not norm:
        return raw
    return _claim_fold(norm, proj_root)


def _bump_claims_version(conn: sqlite3.Connection, scope_id: str, now: float) -> None:
    """Increment ``scope_counters.claims_version`` atomically on every claim mutation."""
    try:
        row = conn.execute(
            "SELECT root_swarm_id FROM scopes WHERE scope_id=? LIMIT 1", (scope_id,)
        ).fetchone()
        root_id = str(row[0] or scope_id) if row else str(scope_id)
        conn.execute(
            "INSERT INTO scope_counters(root_swarm_id, next_board_seq, claims_version, updated_ts)"
            " VALUES(?, 1, 1, ?)"
            " ON CONFLICT(root_swarm_id) DO UPDATE SET"
            " claims_version = COALESCE(scope_counters.claims_version, 0) + 1,"
            " updated_ts = excluded.updated_ts",
            (root_id, float(now)),
        )
    except Exception:
        pass


def _publish_claim_event(
    event_type: str, scope_id: str, item: str, holder_session: str = "", action: str = ""
) -> None:
    hub = getattr(_b, "EVENT_HUB", None)
    publish = getattr(hub, "publish", None)
    if not callable(publish) or not scope_id or not item:
        return
    try:
        publish(
            event_type,
            root_swarm_id=str(scope_id),
            scope_id=str(scope_id),
            session_id=str(holder_session or ""),
            payload={
                "item": str(item),
                "holder_session": str(holder_session or ""),
                "action": str(action or ""),
            },
        )
    except Exception:
        pass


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
    canon_item = _canonical_history_item(conn, scope_id, str(item))
    resolved_name = holder_name
    if not resolved_name and holder_session:
        m = _b.member_row(conn, scope_id, holder_session)
        if m is not None:
            resolved_name = str(m.get("role_name") or "")
    eff_ts = float(_b._now() if ts is None else ts)
    try:
        conn.execute(
            "INSERT INTO claim_history(scope_id, item, holder_session, holder_name, action, actor_session, lease_gen, ts, expires_ts, meta_json)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                scope_id,
                canon_item,
                str(holder_session or ""),
                str(resolved_name or ""),
                str(action),
                str(actor_session or holder_session or ""),
                int(lease_gen or 1),
                eff_ts,
                float(expires_ts or 0.0),
                _b._to_json(meta, "{}"),
            ),
        )
        _bump_claims_version(conn, scope_id, eff_ts)
    except sqlite3.OperationalError:
        pass
    # Wave 1.3: every release/expiry is the one moment a parked waiter can be served.
    # Publishing here (in-memory, non-blocking) covers every release path -- explicit
    # release, bulk release, roster park and the TTL sweep -- from a single choke point.
    act_s = str(action)
    if act_s in ("release", "expire"):
        _publish_claim_release(scope_id, canon_item, str(holder_session or ""), act_s)
    else:
        _publish_claim_event("claim.updated", scope_id, canon_item, str(holder_session or ""), act_s)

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
        norm_i = _b.normalize_claim_item(item) or item
        legacy_bs = norm_i.replace("/", "\\")
        clauses.append("(item=? OR item=? OR item=?)")
        params.extend([item, norm_i, legacy_bs])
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
    """Release leases that are expired by *elapsed* time, not merely by the wall clock.

    Candidacy uses the caller's wall clock (the stamp a reap must act on) plus stamps
    parked beyond ``MAX_CLAIM_TTL + CLOCK_SKEW_MAX_S`` in the future, which no live lease
    can legitimately hold.  The decision then depends on whether that wall clock is
    consistent with this process's monotonic projection:

    * consistent (the normal case, and any small drift) -> the wall clock decides, so a
      deliberately back-dated ``expires_ts`` still expires and an injected ``now`` still
      simulates the future;
    * stepped (a jump larger than ``CLOCK_SKEW_MAX_S``) -> the wall is untrusted and the
      monotonic projection decides, so a +1801s step can neither reap a live 1800s lease
      nor let another holder take the path.  A lease saved this way has its deadline
      republished in the current wall epoch so other processes agree on the remaining life.
    """
    ts = _b._now() if now is None else float(now)
    ref = _lease_ref(ts)
    proj = _projected_wall()
    wall_trusted = abs(ts - proj) <= CLOCK_SKEW_MAX_S
    horizon = ref + LEASE_FUTURE_HORIZON_S
    where = "holder_session!=''" if not scope_id else "scope_id=? AND holder_session!=''"
    params: tuple[Any, ...] = () if not scope_id else (scope_id,)
    try:
        rows = conn.execute(
            f"SELECT scope_id, item, holder_session, lease_gen, expires_ts FROM claims WHERE {where} AND (expires_ts<=? OR expires_ts>?)",
            (*params, ts, horizon),
        ).fetchall()
    except sqlite3.OperationalError:
        return 0
    expired: list[Any] = []
    reanchor: list[tuple[float, str, str]] = []
    for r in rows:
        sid, item = str(r["scope_id"]), str(r["item"])
        exp = float(r["expires_ts"] or 0.0)
        if exp > horizon or exp <= (ref if wall_trusted else proj):
            expired.append(r)
            continue
        # The wall clock says the lease died but the step-immune clock disagrees: keep it
        # and republish the remaining life in the current wall epoch.
        state = _mono_lease_state(sid, item, int(r["lease_gen"] or 1))
        remaining = (state[1] - state[0]) if (state is not None and state[0] < state[1]) else (exp - proj)
        reanchor.append((ts + max(1.0, remaining), sid, item))
    for new_exp, sid, item in reanchor:
        conn.execute("UPDATE claims SET expires_ts=? WHERE scope_id=? AND item=? AND holder_session!=''", (new_exp, sid, item))
    cnt = 0
    for r in expired:
        sid, item = str(r["scope_id"]), str(r["item"])
        cnt += int(
            conn.execute(
                "UPDATE claims SET holder_session='', lease_gen=lease_gen+1 WHERE scope_id=? AND item=? AND holder_session!=''",
                (sid, item),
            ).rowcount
            or 0
        )
        _mono_lease_forget(sid, item)
        _log_claim_history(
            conn,
            sid,
            item,
            holder_session=str(r["holder_session"] or ""),
            action="expire",
            actor_session="ttl_sweep",
            lease_gen=int(r["lease_gen"] or 1) + 1,
            ts=ts,
            expires_ts=float(r["expires_ts"] or 0.0),
        )
    if not wall_trusted:
        # Adopt the corrected clock only after every deadline decision above was made
        # against the step-immune projection.
        _sync_projection(ts)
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
    """Read-only prefix/containment conflict check across active claims (zero WAL write locks).

    The caller's own aliases are never conflicts: a claim may be held under the member's
    canonical child session, its tip session, or a ``step:<id>`` pre-holder that has not
    been transferred yet, and all of those are the same worker.
    """
    wanted = [_b.normalize_claim_item(p) for p in (paths or []) if _b.normalize_claim_item(p)]
    if not wanted or not session_id:
        return []
    now = _lease_ref()
    own_ids = set(_claim_fence_holder_ids(conn, scope_id, session_id))
    rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session!='' AND holder_session!=?", (scope_id, now, session_id)).fetchall()
    rows = [r for r in rows if str(r["holder_session"]) not in own_ids]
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

# --------------------------------------------------------------------------- #
# Shared-repo write fence (ABA / lost update)
#
# ``claim_conflicts_prefix`` only answers "is somebody else holding this path right
# now?".  A worker whose lease expired while it ran a long build, whose peer then
# edited *and released* the same path, sees zero live conflicts on its delayed
# write and used to clobber the peer's work -- the classic ABA lost update.  The
# fence answers the affirmative question instead: does the caller still hold this
# path (or a covering parent lease) under a live lease?  When it does not, the
# append-only ``claim_history`` decides: a newer ownership record inside the
# caller's attempt window means the caller's view is stale and must be refused;
# with no newer record the caller may simply re-acquire.
# --------------------------------------------------------------------------- #
CLAIM_FENCE_HISTORY_LIMIT = 400
CLAIM_HEARTBEAT_FRACTION = 0.5


def _claim_item_forms(item: str, project_root: str = "") -> tuple[str, ...]:
    """Return the comparison forms of one claim item: as written, project-relative, absolute.

    Lanes are pre-bound with a mix of absolute (``D:/repo/src``) and relative
    (``src``) prefixes, and a tool target may arrive in either form, so ownership
    has to be decided on the forms rather than on the literal string.
    """
    raw = str(item or "").strip()
    if not raw:
        return ()
    forms: list[str] = []
    norm = _b.normalize_claim_item(raw)
    if norm:
        forms.append(norm)
    root = str(project_root or "").strip()
    if root:
        try:
            root_abs = os.path.abspath(os.path.expanduser(root))
            path = raw
            if not (os.path.isabs(path) or re.match(r"^[A-Za-z]:[\\/]", path)):
                path = os.path.join(root_abs, path.replace("/", os.sep))
            path = os.path.normpath(path)
            abs_norm = _b.normalize_claim_item(path)
            if abs_norm:
                forms.append(abs_norm)
            rel = os.path.relpath(path, root_abs)
            if rel and rel != "." and not rel.startswith("..") and not os.path.isabs(rel):
                rel_norm = _b.normalize_claim_item(rel.replace("\\", "/"))
                if rel_norm:
                    forms.append(rel_norm)
        except (OSError, ValueError):
            pass
    return tuple(dict.fromkeys(f for f in forms if f))


def _claim_items_overlap(a: str, b: str, project_root: str = "") -> bool:
    """True when two claim items name the same path, a parent, or an overlapping glob."""
    if not (a and b):
        return False
    for form_a in _claim_item_forms(a, project_root):
        for form_b in _claim_item_forms(b, project_root):
            if _paths_overlap(form_a, form_b):
                return True
    return False


def _claim_step_holders(conn: sqlite3.Connection, scope_id: str, holder_session: str) -> tuple[str, ...]:
    """Return ``step:<id>`` pre-holders owned by this session's own steps.

    A lane's claims are pre-bound under ``step:<id>`` before the child session exists
    and transferred on launch; if a transfer is retried or skipped, the caller still
    legitimately owns them, so the fence must not mistake them for a rival.

    SILENT-08: a live turn runs under the roster's ``tip_session_id``, not the lane's original
    ``child_session``, so a step whose roster row tips into this session counts as its own too —
    otherwise a compacted/rotated tip is fenced out of the claims it is actively holding.
    """
    if not (scope_id and holder_session):
        return ()
    try:
        rows = conn.execute(
            "SELECT DISTINCT s.step_id FROM steps s"
            " LEFT JOIN roster r ON r.scope_id = s.scope_id AND r.child_session = s.child_session"
            " WHERE s.scope_id=? AND (s.child_session=? OR r.tip_session_id=?)",
            (scope_id, holder_session, holder_session),
        ).fetchall()
    except sqlite3.OperationalError:
        return ()
    return tuple(f"step:{int(r['step_id'])}" for r in rows if r["step_id"] is not None)


def _claim_fence_holder_ids(conn: sqlite3.Connection, scope_id: str, holder_session: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(
        (*_claim_holder_ids(conn, scope_id, holder_session), *_claim_step_holders(conn, scope_id, holder_session))
    ))


def claim_heartbeat(
    conn: sqlite3.Connection,
    scope_id: str,
    holder_session: str,
    *,
    ttl: int = DEFAULT_CLAIM_TTL,
    items: list[str] | tuple[str, ...] | None = None,
    project_root: str = "",
) -> dict[str, Any]:
    """Renew a holder's live leases while its turn is active (never resurrects a dead one).

    Called from ``pre_tool_call`` before every tool of a shared-repo writer, so a
    healthy long build keeps renewing its claim instead of silently losing it to
    TTL.  Renewal only happens when the remaining life has fallen below
    ``CLAIM_HEARTBEAT_FRACTION`` of ``ttl``, so a tool-heavy turn does not write to
    the store on every call.  An already-expired lease is swept, never revived: the
    caller must pass the fence below to write again.
    """
    out: dict[str, Any] = {"ok": True, "held": [], "renewed": [], "skipped": 0}
    if not (scope_id and holder_session):
        return out
    ttl_clamped = max(1, min(int(ttl or DEFAULT_CLAIM_TTL), int(_b.MAX_CLAIM_TTL)))
    h_ids = _claim_fence_holder_ids(conn, scope_id, holder_session)
    if not h_ids:
        return out
    ids_set = set(h_ids)
    wanted = [str(i or "").strip() for i in (items or []) if str(i or "").strip()]
    now = _b._now()
    ref = _lease_ref(now)
    ph = ",".join("?" * len(h_ids))
    try:
        rows = conn.execute(
            f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session IN ({ph})",
            (scope_id, ref, *h_ids),
        ).fetchall()
    except sqlite3.OperationalError:
        return out
    held: list[str] = []
    due: list[tuple[str, str, int]] = []
    threshold = max(1.0, ttl_clamped * CLAIM_HEARTBEAT_FRACTION)
    for r in rows:
        item = str(r["item"] or "")
        if not item:
            continue
        if wanted and not any(_claim_items_overlap(item, w, project_root) for w in wanted):
            continue
        held.append(item)
        if float(r["expires_ts"] or 0.0) - ref <= threshold:
            due.append((item, str(r["holder_session"] or ""), int(r["lease_gen"] or 1)))
    out["held"] = held
    if not due:
        out["skipped"] = len(held)
        return out

    def _op() -> list[str]:
        ts = _b._now()
        expires = ts + ttl_clamped
        renewed: list[str] = []
        for item, holder, gen in due:
            cur = conn.execute(
                "SELECT holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND item=?",
                (scope_id, item),
            ).fetchone()
            if cur is None or str(cur["holder_session"] or "") not in ids_set or int(cur["lease_gen"] or 1) != gen:
                continue
            if float(cur["expires_ts"] or 0.0) <= _lease_ref(ts):
                continue
            conn.execute(
                "UPDATE claims SET expires_ts=?, heartbeat_ts=?, ts=? WHERE scope_id=? AND item=? AND holder_session=? AND lease_gen=?",
                (expires, ts, ts, scope_id, item, holder, gen),
            )
            _mono_lease_mark(scope_id, item, ttl_clamped, gen)
            _log_claim_history(
                conn, scope_id, item, holder_session=holder, action="renew",
                actor_session=holder_session, lease_gen=gen, ts=ts, expires_ts=expires,
            )
            renewed.append(item)
        return renewed

    try:
        out["renewed"] = _b._run_immediate(conn, _op)
    except sqlite3.OperationalError:
        out["ok"] = False
    return out


def claim_fence_check(
    conn: sqlite3.Connection,
    scope_id: str,
    holder_session: str,
    items: list[str] | tuple[str, ...],
    *,
    attempt_ts: float = 0.0,
    project_root: str = "",
    ttl: int = DEFAULT_CLAIM_TTL,
    auto_acquire: bool = True,
) -> dict[str, Any]:
    """Affirmative ownership check for a shared-repo writer (ABA / lost-update fence).

    ``ok`` is True when the caller holds every item (directly or through a covering
    parent lease) or legitimately acquired the missing ones.  A refusal carries a
    typed ``error_code``:

    * ``stale_lease_gen`` -- the caller did hold the path, but a newer ownership
      record (another holder, a transfer, or a sweep that reaped it) exists inside
      the attempt window: its write would overwrite work it never saw.
    * ``claim_not_held`` -- the caller never held the path in this attempt while a
      newer ownership record for it exists; it must claim before writing.
    * ``claim_conflict`` -- somebody holds the path live (auto-acquire raced).

    A fair-share quota refusal is *not* a stale claim: the path is unowned, so the
    write is allowed and only the booking is skipped (``degraded``).
    """
    out: dict[str, Any] = {
        "ok": True, "held": [], "acquired": [], "failures": [],
        "error_code": "", "item": "", "degraded": [],
    }
    wanted = list(dict.fromkeys(str(i or "").strip() for i in (items or []) if str(i or "").strip()))
    if not (scope_id and holder_session and wanted):
        return out
    h_ids = _claim_fence_holder_ids(conn, scope_id, holder_session)
    if not h_ids:
        return out
    ids_set = set(h_ids)
    now = _b._now()
    ref = _lease_ref(now)
    ph = ",".join("?" * len(h_ids))
    live_rows = conn.execute(
        f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session IN ({ph})",
        (scope_id, ref, *h_ids),
    ).fetchall()
    live_all_rows = conn.execute(
        "SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session!=''",
        (scope_id, ref),
    ).fetchall()
    since = float(attempt_ts or 0.0)
    if since <= 0.0:
        since = now - float(DEFAULT_CLAIM_TTL)
    try:
        hist_rows = conn.execute(
            "SELECT id, item, holder_session, holder_name, action, actor_session, lease_gen, ts"
            " FROM claim_history WHERE scope_id=? AND ts>=? ORDER BY id DESC LIMIT ?",
            (scope_id, since, CLAIM_FENCE_HISTORY_LIMIT),
        ).fetchall()
    except sqlite3.OperationalError:
        hist_rows = []
    labels = {
        str(m["child_session"]): (m.get("role_name") or str(m["child_session"])[-8:])
        for m in _b.roster_list(conn, scope_id)
        if m.get("child_session")
    }

    def _label(sess: str) -> str:
        key = str(sess or "")
        if not key:
            return ""
        if key in labels:
            return labels[key]
        if key.startswith("step:"):
            return key
        return key[-8:]

    for item in wanted:
        if any(_claim_items_overlap(str(r["item"] or ""), item, project_root) for r in live_rows):
            out["held"].append(item)
            continue
        rows = [h for h in hist_rows if _claim_items_overlap(str(h["item"] or ""), item, project_root)]
        own = [h for h in rows if str(h["holder_session"] or "") in ids_set or str(h["actor_session"] or "") in ids_set]
        own_top = max((int(h["id"]) for h in own), default=0)
        rival = [h for h in rows if int(h["id"]) > own_top
                 and str(h["holder_session"] or "") not in ids_set
                 and str(h["actor_session"] or "") not in ids_set]
        if rival:
            caller_gen = max((int(h["lease_gen"] or 1) for h in own
                              if str(h["action"] or "") in ("acquire", "renew", "transfer")), default=0)
            newer = rival[0]
            live_rival = next(
                (r for r in live_all_rows
                 if str(r["holder_session"] or "") not in ids_set
                 and _claim_items_overlap(str(r["item"] or ""), item, project_root)),
                None,
            )
            out["failures"].append({
                "ok": False,
                "item": item,
                "error_code": "claim_conflict" if live_rival is not None else (
                    "stale_lease_gen" if caller_gen else "claim_not_held"
                ),
                "caller_lease_gen": caller_gen,
                "observed_lease_gen": max(
                    int(h["lease_gen"] or 1) for h in (([live_rival] if live_rival is not None else rival))
                ),
                "holder": str((live_rival if live_rival is not None else newer)["holder_session"] or ""),
                "holder_label": _label(str((live_rival if live_rival is not None else newer)["holder_session"] or "")),
                "action": "acquire" if live_rival is not None else str(newer["action"] or ""),
                "newer_records": len(rival),
                "since_ts": since,
                "expires_in": max(0, int(float((live_rival if live_rival is not None else newer)["expires_ts"] or 0.0) - ref))
                if live_rival is not None else 0,
            })
            continue
        if not auto_acquire:
            out["failures"].append({
                "ok": False, "item": item, "error_code": "claim_not_held",
                "caller_lease_gen": 0, "observed_lease_gen": 0,
                "holder": "", "holder_label": "", "action": "", "newer_records": 0, "since_ts": since,
            })
            continue
        res = claim_upsert(conn, scope_id, item, holder_session, ttl=ttl)
        if res.get("ok", True):
            out["acquired"].append(str(res.get("item") or item))
            continue
        if str(res.get("error_code") or "") == "claim_quota":
            # Unrelated to staleness: the path is unowned, so the write may proceed
            # and only the lease booking is skipped.
            out["degraded"].append(item)
            continue
        out["failures"].append({
            "ok": False,
            "item": item,
            "error_code": "claim_conflict",
            "caller_lease_gen": 0,
            "observed_lease_gen": int(res.get("lease_gen") or 0),
            "holder": str(res.get("held_by") or res.get("holder_session") or ""),
            "holder_label": _label(str(res.get("held_by") or "")),
            "action": "acquire",
            "newer_records": 1,
            "since_ts": since,
        })
    if out["failures"]:
        first = out["failures"][0]
        out["ok"] = False
        out["error_code"] = str(first.get("error_code") or "")
        out["item"] = str(first.get("item") or "")
    return out


def claim_normalize_path(path: str, project_root: str = "") -> str:
    """Normalize Windows/POSIX claim paths, strip trailing /* or /**, and relativize inside project_root."""
    import posixpath

    raw = str(path or "").strip()
    if not raw:
        return ""
    pu = _path_utils_module()
    _strip_verb = getattr(pu, "strip_win32_verbatim_prefix", None) if pu is not None else None
    _from_msys = getattr(pu, "from_msys_drive_path", None) if pu is not None else None
    if callable(_strip_verb):
        raw = str(_strip_verb(raw))
    if callable(_from_msys):
        raw = str(_from_msys(raw))
    root_raw = str(project_root or "").strip()
    if root_raw:
        if callable(_strip_verb):
            root_raw = str(_strip_verb(root_raw))
        if callable(_from_msys):
            root_raw = str(_from_msys(root_raw))
        is_abs_raw = os.path.isabs(raw) or bool(re.match(r"^[A-Za-z]:[\\/]", raw))
        if is_abs_raw:
            try:
                root_norm = os.path.realpath(root_raw) if os.path.exists(root_raw) else os.path.abspath(root_raw)
                path_norm = os.path.realpath(raw) if os.path.exists(raw) else os.path.abspath(raw)
                cmp_root = _claim_fold(root_norm)
                cmp_path = _claim_fold(path_norm)
                sep_root = cmp_root if cmp_root.endswith(os.sep) else (cmp_root + os.sep)
                if cmp_path == cmp_root:
                    return "."
                if cmp_path.startswith(sep_root):
                    rel = os.path.relpath(path_norm, root_norm).replace("\\", "/")
                    return (_b.normalize_claim_item(rel) or ".").replace("\\", "/")
            except (OSError, ValueError):
                pass
    fwd = raw.replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", fwd):
        drive, rest = fwd[:2], fwd[2:]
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
    return _claim_fold(norm, project_root)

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
    ts = _lease_ref() if now is None else float(now)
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
    pu = _path_utils_module()
    _nck = getattr(pu, "norm_case_key", None) if pu is not None else None
    if callable(_nck):
        try:
            return str(_nck(raw)).rstrip("/")
        except Exception:
            pass
    norm = _claim_fold(os.path.abspath(os.path.expanduser(raw)).replace("\\", "/")).rstrip("/")
    return norm


def _claim_group_scopes(conn: sqlite3.Connection, scope_id: str, project_root: str = "") -> list[str]:
    """Return the scopes whose live leases compete with scope_id (NC-27).

    Open sibling scopes that share ``root_swarm_id`` (and, when known, the same project
    root) are one claim group; anything else is a different swarm.
    """
    scopes: list[str] = [scope_id]
    cur_sc = _b.scope_get(conn, scope_id)
    if cur_sc is None:
        return scopes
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
            other_proj = _scope_project_root_norm(conn, "", raw_o) if raw_o else ""
            if other_proj and other_proj != cur_proj:
                continue
        scopes.append(sid_other)
    return scopes


def _holder_claim_quota_verdict(
    conn: sqlite3.Connection,
    check_scopes: list[str],
    h_ids: set[str],
    ref: float,
) -> dict[str, Any] | None:
    """Return a refusal payload when `holder` is already over its fair share of live leases.

    A holder may own at most ``max(CLAIM_FAIR_FLOOR, ceil(group_live * CLAIM_FAIR_SHARE))``
    live leases once *another* holder competes in the group.  Solo holders are never
    capped (there is nobody to starve), and total worker count is untouched -- this is a
    per-holder share, so the ceiling grows as the group grows.
    """
    ph = ",".join("?" * len(check_scopes))
    rows = conn.execute(
        f"SELECT holder_session AS h, COUNT(*) AS n FROM claims WHERE scope_id IN ({ph}) AND expires_ts>? AND holder_session!='' GROUP BY holder_session",
        (*check_scopes, ref),
    ).fetchall()
    counts = {str(r["h"]): int(r["n"]) for r in rows}
    group_live = sum(counts.values())
    held = sum(n for h, n in counts.items() if h in h_ids)
    other_live = group_live - held
    if other_live <= 0:
        return None
    quota = max(CLAIM_FAIR_FLOOR, int(math.ceil((group_live + 1) * CLAIM_FAIR_SHARE)))
    if held < quota:
        return None
    return {
        "held": held,
        "quota": quota,
        "group_live": group_live,
        "other_holders_live": other_live,
        "error_hint": "release paths you have finished with, or ask @coordinator to reassign them",
    }


def claim_upsert(conn: sqlite3.Connection, scope_id: str, item: str, holder_session: str, ttl: int = DEFAULT_CLAIM_TTL, *, project_root: str = "") -> dict[str, Any]:
    norm_item = claim_normalize_path(item, project_root) if project_root else _b.normalize_claim_item(item)
    cmp_key = _claim_match_key(item, project_root)
    if not norm_item or not holder_session:
        raise ValueError("item and holder_session are required")
    ttl_clamped = max(1, min(int(ttl), _b.MAX_CLAIM_TTL))
    def _op() -> dict[str, Any]:
        scope_chk = _b.scope_get(conn, scope_id)
        if scope_chk is None or str(scope_chk.get("state") or "").strip().lower() != "open" or scope_chk.get("closed_ts"):
            return {
                "ok": False,
                "item": item,
                "error_code": "scope_not_open",
                "error": f"scope {scope_id!r} is closed or cancelled; cannot acquire claim",
            }
        now = _b._now()
        ref = _lease_ref(now)
        expires = now + ttl_clamped
        _sweep_expired_claims(conn, scope_id, now)
        h_ids = set(_claim_holder_ids(conn, scope_id, holder_session))
        check_scopes = _claim_group_scopes(conn, scope_id, project_root)
        fold_overlap = _claim_case_insensitive(project_root)
        ph_sc = ",".join("?" * len(check_scopes))
        for r in conn.execute(
            f"SELECT scope_id, item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id IN ({ph_sc}) AND expires_ts>? AND holder_session!=''",
            (*check_scopes, ref),
        ).fetchall():
            if str(r["holder_session"]) in h_ids:
                continue
            held_cmp = _claim_match_key(str(r["item"]), project_root)
            if _paths_overlap(norm_item, str(r["item"]), case_insensitive=fold_overlap) or (
                cmp_key and held_cmp and _paths_overlap(cmp_key, held_cmp, case_insensitive=fold_overlap)
            ):
                out_c: dict[str, Any] = {
                    "ok": False, "item": norm_item, "held_by": r["holder_session"], "conflict_item": r["item"],
                    "lease_gen": int(r["lease_gen"] or 1), "expires_in": max(0, int(float(r["expires_ts"]) - ref)),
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
            quota = _holder_claim_quota_verdict(conn, check_scopes, h_ids, ref)
            if quota is not None:
                return {
                    "ok": False,
                    "item": norm_item,
                    "error": f"claim fairness quota reached for {holder_session!r}: {quota['held']} of {quota['quota']} fair-share leases while other holders are live",
                    "error_code": "claim_quota",
                    **quota,
                }
            conn.execute("INSERT INTO claims(scope_id, item, holder_session, lease_gen, expires_ts, heartbeat_ts, ts) VALUES(?, ?, ?, 1, ?, ?, ?)", (scope_id, norm_item, holder_session, expires, now, now))
            _mono_lease_mark(scope_id, norm_item, ttl_clamped, 1)
            _log_claim_history(conn, scope_id, norm_item, holder_session=holder_session, action="acquire", actor_session=holder_session, lease_gen=1, ts=now, expires_ts=expires)
            return {"ok": True, "item": norm_item, "holder": holder_session, "lease_gen": 1, "expires_in": ttl_clamped}
        old_item = str(existing["item"])
        cur_gen = int(existing["lease_gen"] or 1)
        same_holder = str(existing["holder_session"]) in h_ids and float(existing["expires_ts"]) > ref
        new_gen = (cur_gen + 1 if float(existing["expires_ts"]) <= ref else cur_gen) if str(existing["holder_session"]) in h_ids else (cur_gen if existing["holder_session"] == "" else cur_gen + 1)
        conn.execute("UPDATE claims SET item=?, holder_session=?, lease_gen=?, expires_ts=?, heartbeat_ts=?, ts=? WHERE scope_id=? AND item=?", (norm_item, holder_session, new_gen, expires, now, now, scope_id, old_item))
        if old_item != norm_item:
            _mono_lease_forget(scope_id, old_item)
        _mono_lease_mark(scope_id, norm_item, ttl_clamped, new_gen)
        _log_claim_history(conn, scope_id, norm_item, holder_session=holder_session, action="renew" if same_holder else "acquire", actor_session=holder_session, lease_gen=new_gen, ts=now, expires_ts=expires)
        return {"ok": True, "item": norm_item, "holder": holder_session, "lease_gen": new_gen, "expires_in": ttl_clamped}
    return _b._run_immediate(conn, _op)

def claim_acquire(conn: sqlite3.Connection, scope_id: str, item: str, holder_session: str, ttl: int = DEFAULT_CLAIM_TTL, *, project_root: str = "") -> dict[str, Any]:
    """Acquire or refresh a path lease with optional project_root-relative normalization.

    Public ``bus`` facade API (``_bus.PUBLIC_COMPAT_API``): no in-tree caller, kept for
    external consumers and behaviour-pinned by ``tests/test_v25_arch08_dead_code.py``.
    """
    return claim_upsert(conn, scope_id, item, holder_session, ttl=ttl, project_root=project_root)

def claim_renew(conn: sqlite3.Connection, scope_id: str, item: str, holder_session: str, ttl: int = DEFAULT_CLAIM_TTL, *, project_root: str = "") -> dict[str, Any]:
    """Renew an active lease already held by holder_session; fails with held_claims when not held.

    Public ``bus`` facade API (``_bus.PUBLIC_COMPAT_API``): kept for external consumers and
    behaviour-pinned by ``tests/test_v25_arch08_dead_code.py``.
    """
    disp_item = claim_normalize_path(item, project_root) if (project_root or item) else ""
    cmp_key = _claim_match_key(item, project_root)
    if not cmp_key or not holder_session:
        raise ValueError("item and holder_session are required")
    ttl_clamped = max(1, min(int(ttl), _b.MAX_CLAIM_TTL))
    def _op() -> dict[str, Any]:
        scope_chk = _b.scope_get(conn, scope_id)
        if scope_chk is None or str(scope_chk.get("state") or "").strip().lower() != "open" or scope_chk.get("closed_ts"):
            return {
                "ok": False,
                "item": item,
                "error_code": "scope_not_open",
                "error": f"scope {scope_id!r} is closed or cancelled; cannot acquire claim",
            }
        now = _b._now()
        ref = _lease_ref(now)
        expires = now + ttl_clamped
        _sweep_expired_claims(conn, scope_id, now)
        h_ids = _claim_holder_ids(conn, scope_id, holder_session)
        matched = None
        if h_ids:
            ph = ",".join("?" * len(h_ids))
            rows = conn.execute(
                f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session IN ({ph})",
                (scope_id, ref, *h_ids),
            ).fetchall()
            for r in rows:
                if str(r["item"]) == disp_item or _claim_match_key(str(r["item"]), project_root) == cmp_key:
                    matched = r
                    break
        if matched is None:
            held = _claim_held_items_for_holder(conn, scope_id, holder_session, project_root=project_root, now=ref)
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
        _mono_lease_mark(scope_id, old_item, ttl_clamped, cur_gen)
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
            for _mi in matched_items:
                _mono_lease_forget(scope_id, _mi)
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
            _mono_lease_forget(scope_id, str(rr["item"]))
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
            _mono_lease_forget(scope_id, str(rr["item"]))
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
    project_root: str = "",
    exclude_children: bool = False,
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
            from_ids = _claim_holder_ids(conn, scope_id, eff_from) or (eff_from,)
            ph_f = ",".join("?" * len(from_ids))
            rows = conn.execute(
                f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session IN ({ph_f})",
                (scope_id, *from_ids),
            ).fetchall()
            cnt = int(conn.execute(
                f"UPDATE claims SET holder_session=?, lease_gen=lease_gen+1, heartbeat_ts=? WHERE scope_id=? AND holder_session IN ({ph_f})",
                (eff_to, now, scope_id, *from_ids),
            ).rowcount or 0)
            for rr in rows:
                _mono_lease_forget(scope_id, str(rr["item"]))
                _log_claim_history(conn, scope_id, str(rr["item"]), holder_session=eff_to, action="transfer", actor_session=actor_session or eff_from, lease_gen=int(rr["lease_gen"] or 1) + 1, ts=now, expires_ts=float(rr["expires_ts"] or 0.0), meta={"from": str(rr["holder_session"]), "to": eff_to})
            return cnt
        return int(_b._run_immediate(conn, _whole_op))

    ttl_clamped = max(1, min(int(ttl_s or _b.DEFAULT_CLAIM_TTL), _b.MAX_CLAIM_TTL))
    clean_from_list = [str(s or "").strip() for s in raw_from_list if str(s or "").strip()]
    if not (scope_id and clean_from_list and eff_to):
        return {"ok": False, "error": "scope_id, from_session(s), and to_session are required.", "transferred": [], "conflicts": [], "from": eff_from, "to": eff_to, "ttl": ttl_clamped}
    fold_tr = _claim_case_insensitive(project_root)
    wanted_pairs: list[tuple[str, str]] = []
    seen_cmp_w: set[str] = set()
    for p in eff_paths_raw:
        disp_p = claim_normalize_path(p, project_root) if project_root else _b.normalize_claim_item(p)
        if not disp_p:
            continue
        ck = _claim_match_key(p, project_root) or _claim_fold(disp_p, fold=fold_tr)
        if ck in seen_cmp_w:
            continue
        seen_cmp_w.add(ck)
        wanted_pairs.append((disp_p, ck))
    if not wanted_pairs:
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
        ref = _lease_ref(now)
        expires = now + ttl_clamped
        _sweep_expired_claims(conn, scope_id, now)
        transferred: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        all_scope_rows = conn.execute(
            "SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=?",
            (scope_id,),
        ).fetchall()
        active_rows = [r for r in all_scope_rows if float(r["expires_ts"] or 0.0) > ref and str(r["holder_session"] or "")]
        for norm_item, cmp_key in wanted_pairs:
            # Match by canonical comparison key, preferring active rows over stale expired ones (CI5-08).
            existing = next(
                (r for r in active_rows if str(r["item"]) == norm_item),
                None,
            ) or next(
                (r for r in active_rows if _claim_match_key(str(r["item"]), project_root) == cmp_key),
                None,
            ) or next(
                (r for r in all_scope_rows if str(r["item"]) == norm_item),
                None,
            ) or next(
                (r for r in all_scope_rows if _claim_match_key(str(r["item"]), project_root) == cmp_key),
                None,
            )
            existing_key = str(existing["item"]) if existing is not None else norm_item
            holder_now = str(existing["holder_session"] or "") if existing is not None else ""
            is_active = bool(existing is not None and holder_now and float(existing["expires_ts"] or 0.0) > ref)
            if not is_active or holder_now not in from_ids:
                if is_active and holder_now not in from_ids:
                    conflicts.append({
                        "item": norm_item, "held_by": holder_now, "conflict_item": existing_key,
                        "lease_gen": int(existing["lease_gen"] or 1), "expires_in": max(0, int(float(existing["expires_ts"]) - now)),
                        "reason": "held_by_other",
                    })
                    continue
                covering_sender = next(
                    (
                        r for r in active_rows
                        if str(r["holder_session"]) in from_ids
                        and _paths_overlap(str(r["item"]), norm_item, case_insensitive=fold_tr)
                    ),
                    None,
                )
                overlap_other = next(
                    (
                        r for r in active_rows
                        if _paths_overlap(norm_item, str(r["item"]), case_insensitive=fold_tr)
                        and str(r["holder_session"]) not in from_ids
                        and str(r["holder_session"]) not in to_ids
                    ),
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
                    cov_item = str(covering_sender["item"])
                    cov_cmp = _claim_match_key(cov_item, project_root)
                    if cov_cmp == cmp_key:
                        # Same logical file spelled differently — transfer in place, never insert duplicate row.
                        nxt_gen = int(covering_sender["lease_gen"] or 1) + 1
                        conn.execute(
                            "UPDATE claims SET holder_session=?, lease_gen=?, expires_ts=?, heartbeat_ts=?, ts=? WHERE scope_id=? AND item=?",
                            (to_canon, nxt_gen, expires, now, now, scope_id, cov_item),
                        )
                        _log_claim_history(conn, scope_id, cov_item, holder_session=to_canon, action="transfer", actor_session=actor_session or str(covering_sender["holder_session"]), lease_gen=nxt_gen, ts=now, expires_ts=expires, meta={"from": str(covering_sender["holder_session"]), "to": to_canon})
                        _mono_lease_forget(scope_id, cov_item)
                        transferred.append({"item": cov_item, "holder": to_canon, "lease_gen": nxt_gen, "expires_in": ttl_clamped})
                        continue
                    nxt_gen = 1 if existing is None else int(existing["lease_gen"] or 1) + 1
                    conn.execute(
                        "INSERT INTO claims(scope_id, item, holder_session, lease_gen, expires_ts, heartbeat_ts, ts)"
                        " VALUES(?, ?, ?, ?, ?, ?, ?) ON CONFLICT(scope_id, item) DO UPDATE SET"
                        " holder_session=excluded.holder_session, lease_gen=excluded.lease_gen, expires_ts=excluded.expires_ts, heartbeat_ts=excluded.heartbeat_ts, ts=excluded.ts",
                        (scope_id, existing_key, to_canon, nxt_gen, expires, now, now),
                    )
                    _log_claim_history(conn, scope_id, existing_key, holder_session=to_canon, action="transfer", actor_session=actor_session or str(covering_sender["holder_session"]), lease_gen=nxt_gen, ts=now, expires_ts=expires, meta={"from": str(covering_sender["holder_session"]), "to": to_canon, "carved_from": cov_item})
                    _mono_lease_forget(scope_id, existing_key)
                    transferred.append({"item": existing_key, "holder": to_canon, "lease_gen": nxt_gen, "expires_in": ttl_clamped})
                    continue
                conflicts.append({
                    "item": norm_item, "held_by": "", "conflict_item": "",
                    "lease_gen": 0, "expires_in": 0, "reason": "not_held_by_sender",
                })
                continue
            blockers = [
                r for r in active_rows
                if _paths_overlap(norm_item, str(r["item"]), case_insensitive=fold_tr)
                and str(r["holder_session"]) not in from_ids
                and str(r["holder_session"]) not in to_ids
            ]
            carved_children: list[dict[str, Any]] = []
            if blockers and exclude_children:
                norm_pref = _claim_fold(norm_item, fold=fold_tr).rstrip("/") + "/"
                non_child_blockers = []
                for b in blockers:
                    b_cmp = _claim_fold(str(b["item"]), fold=fold_tr).rstrip("/")
                    if b_cmp.startswith(norm_pref):
                        carved_children.append({"item": str(b["item"]), "holder_session": str(b["holder_session"])})
                    else:
                        non_child_blockers.append(b)
                blockers = non_child_blockers
            if blockers:
                b0 = blockers[0]
                norm_pref = _claim_fold(norm_item, fold=fold_tr).rstrip("/") + "/"
                child_list = [
                    {"item": str(b["item"]), "holder_session": str(b["holder_session"])}
                    for b in blockers
                    if _claim_fold(str(b["item"]), fold=fold_tr).rstrip("/").startswith(norm_pref)
                ]
                c_entry: dict[str, Any] = {
                    "item": norm_item, "held_by": b0["holder_session"], "conflict_item": b0["item"],
                    "lease_gen": int(b0["lease_gen"] or 1), "expires_in": max(0, int(float(b0["expires_ts"]) - now)),
                    "reason": "overlap_conflict",
                }
                if child_list:
                    c_entry["carved_children"] = child_list
                conflicts.append(c_entry)
                continue
            nxt_gen = int(existing["lease_gen"] or 1) + 1
            conn.execute(
                "UPDATE claims SET holder_session=?, lease_gen=?, expires_ts=?, heartbeat_ts=?, ts=? WHERE scope_id=? AND item=?",
                (to_canon, nxt_gen, expires, now, now, scope_id, existing_key),
            )
            _log_claim_history(conn, scope_id, existing_key, holder_session=to_canon, action="transfer", actor_session=actor_session or holder_now, lease_gen=nxt_gen, ts=now, expires_ts=expires, meta={"from": holder_now, "to": to_canon, **({"excluded_children": carved_children} if carved_children else {})})
            _mono_lease_forget(scope_id, existing_key)
            t_entry: dict[str, Any] = {"item": existing_key, "holder": to_canon, "lease_gen": nxt_gen, "expires_in": ttl_clamped}
            if carved_children:
                t_entry["excluded_children"] = carved_children
            transferred.append(t_entry)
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
    ref = _lease_ref(now)
    if sweep:
        try:
            _b._run_immediate(conn, lambda: _sweep_expired_claims(conn, scope_id, now))
        except sqlite3.OperationalError:
            pass
    rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session!='' ORDER BY ts ASC", (scope_id, ref)).fetchall()
    labels = {m["child_session"]: (m.get("role_name") or m["child_session"][-8:]) for m in _b.roster_list(conn, scope_id)}
    return [{"item": r["item"], "holder": r["holder_session"], "holder_session": r["holder_session"], "holder_label": labels.get(r["holder_session"], ""), "lease_gen": int(r["lease_gen"] or 1), "expires_in": max(0, int(float(r["expires_ts"]) - ref))} for r in rows]


# --------------------------------------------------------------------------- #
# v25.1 Wave 1.3 -- event-driven claim wait queue
#
# A shared-repo worker that needs a path another lane holds live does not have to
# burn a turn retrying or write into a lost update.  It records a ``claim_waiters``
# row, ends its turn parked, and waits for ``claim.released`` on EVENT_HUB.  The
# dispatcher in ``_runner/wake_steer.py`` acquires the lease for the waiter the
# instant the holder releases and wakes it -- no idle SQLite polling anywhere.
#
# Every terminal transition is typed so a waiter can never hang:
#   fulfilled / claim_released      -- acquired, worker woken
#   expired   / wait_timeout        -- outlived its deadline while still held
#   cancelled / wait_cancelled      -- caller or coordinator withdrew the wait
#   cancelled / waiter_gone         -- the waiting member retired/was replaced
#   cancelled / scope_closed        -- the swarm closed underneath it
# --------------------------------------------------------------------------- #
CLAIM_WAIT_DEFAULT_TIMEOUT_S = 300
CLAIM_WAIT_MAX_TIMEOUT_S = 1800
CLAIM_WAIT_MIN_TIMEOUT_S = 5
CLAIM_WAIT_RETENTION_S = 600.0
CLAIM_WAIT_EVENTS = ("claim.released", "claim.expired")

_CLAIM_WAIT_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS claim_waiters ("
    " wait_id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " scope_id TEXT NOT NULL,"
    " waiter_session TEXT NOT NULL,"
    " item TEXT NOT NULL,"
    " holder_session TEXT NOT NULL DEFAULT '',"
    " conflict_item TEXT NOT NULL DEFAULT '',"
    " state TEXT NOT NULL DEFAULT 'waiting',"
    " reason TEXT NOT NULL DEFAULT '',"
    " step_id INTEGER NOT NULL DEFAULT 0,"
    " lease_gen INTEGER NOT NULL DEFAULT 0,"
    " created_ts REAL NOT NULL,"
    " refreshed_ts REAL NOT NULL,"
    " deadline_ts REAL NOT NULL,"
    " meta_json TEXT NOT NULL DEFAULT '{}',"
    " UNIQUE(scope_id, waiter_session, item))",
    "CREATE INDEX IF NOT EXISTS idx_claim_waiters_scope ON claim_waiters(scope_id, state, deadline_ts)",
    "CREATE INDEX IF NOT EXISTS idx_claim_waiters_session ON claim_waiters(scope_id, waiter_session, state)",
)


def _claim_wait_ensure(conn: sqlite3.Connection) -> bool:
    """Create the additive ``claim_waiters`` table/indexes in place (idempotent).

    The table is additive to ``SCHEMA_VERSION`` 8, so it is created lazily from the
    owning module instead of rewriting the shared schema bootstrap. A read-only or
    legacy connection simply reports the queue as unavailable rather than raising.
    """
    try:
        for stmt in _CLAIM_WAIT_DDL:
            conn.execute(stmt)
        return True
    except sqlite3.OperationalError:
        return False


def _claim_wait_norm(item: str, project_root: str = "") -> str:
    """Normalize a waited item to the POSIX form waiters are stored and reported in."""
    raw = str(item or "").strip()
    if not raw:
        return ""
    norm = ""
    if project_root:
        try:
            norm = claim_normalize_path(raw, project_root)
        except (OSError, ValueError):
            norm = ""
    if not norm:
        norm = _b.normalize_claim_item(raw)
    return str(norm or "").replace("\\", "/")


def _claim_wait_timeout(timeout_s: Any) -> int:
    try:
        val = int(timeout_s)
    except (TypeError, ValueError):
        val = CLAIM_WAIT_DEFAULT_TIMEOUT_S
    return max(CLAIM_WAIT_MIN_TIMEOUT_S, min(val, CLAIM_WAIT_MAX_TIMEOUT_S))


def _claim_wait_row(row: Any) -> dict[str, Any]:
    rec = dict(row)
    rec["meta"] = _b._parse_meta(rec.get("meta_json"))
    rec["wait_id"] = int(rec.get("wait_id") or 0)
    rec["step_id"] = int(rec.get("step_id") or 0)
    rec["lease_gen"] = int(rec.get("lease_gen") or 0)
    rec["deadline_ts"] = float(rec.get("deadline_ts") or 0.0)
    return rec


def _claim_wait_terminal(
    conn: sqlite3.Connection,
    wait_id: int,
    state: str,
    reason: str,
    *,
    now: float,
    holder_session: str = "",
) -> None:
    sets = ["state=?", "reason=?", "refreshed_ts=?"]
    args: list[Any] = [str(state), str(reason), float(now)]
    if holder_session:
        sets.append("holder_session=?")
        args.append(str(holder_session))
    args.append(int(wait_id))
    with contextlib.suppress(sqlite3.OperationalError):
        conn.execute(f"UPDATE claim_waiters SET {', '.join(sets)} WHERE wait_id=?", tuple(args))


def _claim_wait_step_settled(conn: sqlite3.Connection, scope_id: str, step_id: int) -> bool:
    """True when the waiter's own step already reached a terminal state (nothing to wake)."""
    if not (scope_id and int(step_id or 0) > 0):
        return False
    with contextlib.suppress(Exception):
        step = _b.step_get(conn, scope_id, int(step_id))
        if step is not None:
            return str(step.get("status") or "").strip().lower() in ("done", "skipped", "failed", "cancelled")
    return False


def claim_wait_register(
    conn: sqlite3.Connection,
    scope_id: str,
    waiter_session: str,
    items: list[str] | tuple[str, ...],
    *,
    holder_session: str = "",
    conflicts: list[dict[str, Any]] | None = None,
    step_id: int = 0,
    timeout_s: Any = CLAIM_WAIT_DEFAULT_TIMEOUT_S,
    project_root: str = "",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record (or refresh) a parked waiter for each conflicting item.

    Duplicate waiters are idempotent: the UNIQUE key collapses a re-registration onto
    the existing row, extending -- never shortening -- its deadline, so a retried claim
    cannot spawn a second waiter for the same path.
    """
    out: dict[str, Any] = {
        "ok": True,
        "waiting": False,
        "wait_ids": [],
        "items": [],
        "holder_session": str(holder_session or ""),
        "timeout_s": _claim_wait_timeout(timeout_s),
        "deadline_ts": 0.0,
        "duplicates": 0,
        "reason": "",
    }
    waiter = str(waiter_session or "").strip()
    norm_items = list(dict.fromkeys(p for p in (_claim_wait_norm(i, project_root) for i in (items or [])) if p))
    if not (scope_id and waiter and norm_items):
        out["ok"] = False
        out["reason"] = "invalid_wait"
        return out
    ttl_s = int(out["timeout_s"])
    by_item: dict[str, dict[str, Any]] = {}
    for c in conflicts or []:
        if not isinstance(c, dict):
            continue
        key = _claim_wait_norm(str(c.get("requested") or c.get("item") or ""), project_root)
        if key:
            by_item[key] = c
    meta_payload = dict(meta or {})
    if project_root:
        meta_payload.setdefault("project_root", str(project_root))

    def _op() -> dict[str, Any]:
        scope_chk = _b.scope_get(conn, scope_id)
        if scope_chk is None or str(scope_chk.get("state") or "").strip().lower() != "open" or scope_chk.get("closed_ts"):
            return {"ok": False, "reason": "scope_not_open"}
        if not _claim_wait_ensure(conn):
            return {"ok": False, "reason": "wait_table_unavailable"}
        # Wait-for cycle detection (FSM-22): fail fast instead of parking until TTL expiry.
        now_cyc = float(_b._now())
        edges: dict[str, set[str]] = {}
        try:
            for wr in conn.execute("SELECT waiter_session, holder_session FROM claim_waiters WHERE scope_id=? AND state='waiting'", (scope_id,)).fetchall():
                w_s, h_s = str(wr["waiter_session"] or "").strip(), str(wr["holder_session"] or "").strip()
                if w_s and h_s:
                    edges.setdefault(w_s, set()).add(h_s)
        except sqlite3.OperationalError:
            pass
        new_holders = {str((by_item.get(n) or {}).get("holder_session") or (by_item.get(n) or {}).get("holder") or holder_session or "").strip() for n in norm_items}
        new_holders.discard("")
        # BFS from new_holders to see if waiter is already reachable (cycle!)
        stack = list(new_holders)
        seen_w: set[str] = set()
        while stack:
            cur_w = stack.pop()
            if cur_w == waiter:
                return {"ok": False, "reason": "claim_wait_cycle", "error_code": "claim_wait_cycle"}
            if cur_w in seen_w:
                continue
            seen_w.add(cur_w)
            stack.extend(edges.get(cur_w, ()))
        now = now_cyc
        deadline = now + ttl_s
        wait_ids: list[int] = []
        duplicates = 0
        for norm in norm_items:
            c = by_item.get(norm) or {}
            holder = str(c.get("holder_session") or c.get("holder") or holder_session or "")
            conflict_item = str(c.get("item") or norm)
            gen = int(c.get("lease_gen") or 0)
            prev = None
            with contextlib.suppress(sqlite3.OperationalError):
                prev = conn.execute(
                    "SELECT wait_id, state FROM claim_waiters WHERE scope_id=? AND waiter_session=? AND item=?",
                    (scope_id, waiter, norm),
                ).fetchone()
            conn.execute(
                "INSERT INTO claim_waiters(scope_id, waiter_session, item, holder_session, conflict_item,"
                " state, reason, step_id, lease_gen, created_ts, refreshed_ts, deadline_ts, meta_json)"
                " VALUES(?, ?, ?, ?, ?, 'waiting', '', ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(scope_id, waiter_session, item) DO UPDATE SET"
                " holder_session=excluded.holder_session, conflict_item=excluded.conflict_item,"
                " state='waiting', reason='', step_id=excluded.step_id, lease_gen=excluded.lease_gen,"
                " refreshed_ts=excluded.refreshed_ts,"
                " deadline_ts=MAX(claim_waiters.deadline_ts, excluded.deadline_ts),"
                " meta_json=excluded.meta_json",
                (
                    scope_id, waiter, norm, holder, conflict_item,
                    int(step_id or 0), gen, now, now, deadline,
                    _b._to_json(meta_payload, "{}"),
                ),
            )
            if prev is not None and str(prev["state"]) == "waiting":
                duplicates += 1
            row = conn.execute(
                "SELECT wait_id, deadline_ts FROM claim_waiters WHERE scope_id=? AND waiter_session=? AND item=?",
                (scope_id, waiter, norm),
            ).fetchone()
            if row is not None:
                wait_ids.append(int(row["wait_id"]))
                deadline = max(deadline, float(row["deadline_ts"] or deadline))
        return {"ok": True, "wait_ids": wait_ids, "duplicates": duplicates, "deadline_ts": deadline}

    try:
        res = _b._run_immediate(conn, _op)
    except sqlite3.OperationalError:
        res = {"ok": False, "reason": "bus_busy"}
    if not res.get("ok"):
        out["ok"] = False
        out["reason"] = str(res.get("reason") or "wait_register_failed")
        if res.get("error_code"):
            out["error_code"] = str(res["error_code"])
        return out
    out["waiting"] = True
    out["wait_ids"] = list(res.get("wait_ids") or [])
    out["items"] = norm_items
    out["duplicates"] = int(res.get("duplicates") or 0)
    out["deadline_ts"] = float(res.get("deadline_ts") or 0.0)
    return out


def claim_wait_cancel(
    conn: sqlite3.Connection,
    scope_id: str,
    waiter_session: str = "",
    *,
    items: list[str] | tuple[str, ...] | None = None,
    step_id: int = 0,
    reason: str = "wait_cancelled",
    project_root: str = "",
) -> int:
    """Withdraw a waiter (optionally only for some items/one step); returns the count."""
    if not scope_id or not (waiter_session or items or step_id):
        return 0
    norm_items = list(dict.fromkeys(p for p in (_claim_wait_norm(i, project_root) for i in (items or [])) if p))

    def _op() -> int:
        if not _claim_wait_ensure(conn):
            return 0
        now = float(_b._now())
        clauses = ["scope_id=?", "state='waiting'"]
        params: list[Any] = [scope_id]
        if waiter_session:
            clauses.append("waiter_session=?")
            params.append(str(waiter_session))
        if step_id:
            clauses.append("step_id=?")
            params.append(int(step_id))
        if norm_items:
            clauses.append(f"item IN ({','.join('?' * len(norm_items))})")
            params.extend(norm_items)
        rows = conn.execute(
            f"SELECT wait_id FROM claim_waiters WHERE {' AND '.join(clauses)}", tuple(params)
        ).fetchall()
        for r in rows:
            _claim_wait_terminal(conn, int(r["wait_id"]), "cancelled", reason, now=now)
        return len(rows)

    try:
        return int(_b._run_immediate(conn, _op))
    except sqlite3.OperationalError:
        return 0


def claim_wait_sweep(
    conn: sqlite3.Connection,
    scope_id: str | None = None,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Expire/withdraw waiters that can no longer be served; return the terminal rows.

    A waiter that outlives its deadline while the path is still held is expired with
    ``wait_timeout`` -- a typed outcome the parked worker is woken with, never a hang.
    Waiters whose swarm closed or whose member retired are withdrawn for the same reason.
    """
    ts = float(_b._now() if now is None else now)

    def _op() -> list[dict[str, Any]]:
        if not _claim_wait_ensure(conn):
            return []
        where = "state='waiting'" if not scope_id else "scope_id=? AND state='waiting'"
        params: tuple[Any, ...] = () if not scope_id else (scope_id,)
        rows = conn.execute(f"SELECT * FROM claim_waiters WHERE {where} ORDER BY wait_id ASC", params).fetchall()
        if not rows:
            return []
        scopes_seen: dict[str, str] = {}
        members_seen: dict[tuple[str, str], Any] = {}
        out: list[dict[str, Any]] = []
        for r in rows:
            rec = _claim_wait_row(r)
            sid = str(rec["scope_id"])
            waiter = str(rec["waiter_session"])
            if sid not in scopes_seen:
                sc = _b.scope_get(conn, sid) or {}
                scopes_seen[sid] = "closed" if (sc.get("state") != "open" or sc.get("closed_ts")) else "open"
            state = "expired"
            reason = "wait_timeout"
            if scopes_seen[sid] == "closed":
                state, reason = "cancelled", "scope_closed"
            elif _claim_wait_step_settled(conn, sid, int(rec["step_id"] or 0)):
                state, reason = "cancelled", "step_settled"
            elif not waiter.startswith("step:"):
                key = (sid, waiter)
                if key not in members_seen:
                    members_seen[key] = _b.member_row(conn, sid, waiter)
                mrow = members_seen[key]
                if mrow is not None and str(mrow.get("state") or "") == "retired":
                    state, reason = "cancelled", "waiter_gone"
            if state == "expired" and float(rec["deadline_ts"]) > ts:
                continue
            _claim_wait_terminal(conn, int(rec["wait_id"]), state, reason, now=ts)
            rec["state"] = state
            rec["reason"] = reason
            out.append(rec)
        _claim_wait_prune_locked(conn, ts)
        return out

    try:
        return list(_b._run_immediate(conn, _op))
    except sqlite3.OperationalError:
        return []


def _claim_wait_prune_locked(conn: sqlite3.Connection, now: float) -> int:
    """Drop terminal waiter rows past their retention window (caller holds the write txn)."""
    cutoff = float(now) - CLAIM_WAIT_RETENTION_S
    try:
        return int(
            conn.execute(
                "DELETE FROM claim_waiters WHERE state!='waiting' AND refreshed_ts<?", (cutoff,)
            ).rowcount
            or 0
        )
    except sqlite3.OperationalError:
        return 0


def claim_wait_prune(conn: sqlite3.Connection, now: float | None = None) -> int:
    """Public prune of settled waiter rows (terminal rows kept briefly for audit)."""
    ts = float(_b._now() if now is None else now)
    try:
        return int(_b._run_immediate(conn, lambda: _claim_wait_prune_locked(conn, ts)))
    except sqlite3.OperationalError:
        return 0


def claim_wait_list(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    waiter_session: str = "",
    state: str = "",
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Return waiter rows for scope_id (newest first), optionally filtered."""
    if not scope_id:
        return []
    lim = max(1, min(int(limit or 100), 1000))
    clauses = ["scope_id=?"]
    params: list[Any] = [scope_id]
    if waiter_session:
        clauses.append("waiter_session=?")
        params.append(str(waiter_session))
    if state:
        clauses.append("state=?")
        params.append(str(state))
    try:
        rows = conn.execute(
            f"SELECT * FROM claim_waiters WHERE {' AND '.join(clauses)} ORDER BY wait_id DESC LIMIT ?",
            (*params, lim),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [_claim_wait_row(r) for r in rows]


def claim_wait_fulfil(
    conn: sqlite3.Connection,
    scope_id: str,
    waiter_session: str = "",
    *,
    ttl: int = DEFAULT_CLAIM_TTL,
    now: float | None = None,
) -> dict[str, Any]:
    """Try to acquire every waited item for its waiter; mark rows fulfilled when served.

    Idempotent and race-safe: ``claim_upsert`` re-checks live conflicts inside the same
    write transaction, so two dispatchers (or a dispatcher racing a manual claim) can
    never hand one lease to two holders.
    """
    out: dict[str, Any] = {"ok": True, "attempted": 0, "acquired": [], "blocked": [], "fulfilled": []}
    if not scope_id:
        return out

    def _op() -> dict[str, Any]:
        if not _claim_wait_ensure(conn):
            return out
        ts = float(_b._now() if now is None else now)
        clauses = ["scope_id=?", "state='waiting'"]
        params: list[Any] = [scope_id]
        if waiter_session:
            clauses.append("waiter_session=?")
            params.append(str(waiter_session))
        rows = conn.execute(
            f"SELECT * FROM claim_waiters WHERE {' AND '.join(clauses)} ORDER BY wait_id ASC", tuple(params)
        ).fetchall()
        if not rows:
            return out
        by_waiter: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            rec = _claim_wait_row(r)
            by_waiter.setdefault(str(rec["waiter_session"]), []).append(rec)
        for waiter, wrecks in by_waiter.items():
            acquired: list[str] = []
            blocked: list[dict[str, Any]] = []
            step_id = max((int(w["step_id"] or 0) for w in wrecks), default=0)
            for rec in wrecks:
                item = str(rec["item"])
                out["attempted"] = int(out["attempted"]) + 1
                if _claim_wait_step_settled(conn, scope_id, int(rec["step_id"] or 0)):
                    _claim_wait_terminal(
                        conn, int(rec["wait_id"]), "cancelled", "step_settled", now=ts
                    )
                    out["cancelled"] = int(out.get("cancelled") or 0) + 1
                    continue
                project_root = str((rec.get("meta") or {}).get("project_root") or "")
                conflicts = claim_conflicts_prefix(conn, scope_id, waiter, [item])
                if conflicts:
                    c0 = conflicts[0]
                    conn.execute(
                        "UPDATE claim_waiters SET holder_session=?, conflict_item=?, lease_gen=?, refreshed_ts=?"
                        " WHERE wait_id=?",
                        (
                            str(c0.get("holder_session") or ""),
                            str(c0.get("item") or item),
                            int(c0.get("lease_gen") or 0),
                            ts,
                            int(rec["wait_id"]),
                        ),
                    )
                    blocked.append(
                        {
                            "item": item,
                            "holder_session": str(c0.get("holder_session") or ""),
                            "holder_label": str(c0.get("holder_label") or ""),
                            "lease_gen": int(c0.get("lease_gen") or 0),
                        }
                    )
                    continue
                try:
                    res = claim_upsert(conn, scope_id, item, waiter, ttl=ttl, project_root=project_root)
                except (ValueError, sqlite3.OperationalError) as exc:
                    blocked.append({"item": item, "error": str(exc)})
                    continue
                if res.get("ok", True):
                    acquired.append(str(res.get("item") or item).replace("\\", "/"))
                    _claim_wait_terminal(
                        conn, int(rec["wait_id"]), "fulfilled", "claim_released", now=ts,
                        holder_session=str(res.get("holder") or waiter),
                    )
                else:
                    blocked.append(
                        {
                            "item": item,
                            "holder_session": str(res.get("held_by") or res.get("holder_session") or ""),
                            "lease_gen": int(res.get("lease_gen") or 0),
                        }
                    )
            out["acquired"].extend(acquired)
            out["blocked"].extend(blocked)
            if acquired and not blocked:
                out["fulfilled"].append(
                    {
                        "scope_id": scope_id,
                        "waiter_session": waiter,
                        "step_id": step_id,
                        "items": acquired,
                        "wait_ids": [int(w["wait_id"]) for w in wrecks],
                    }
                )
        _claim_wait_prune_locked(conn, ts)
        return out

    try:
        return _b._run_immediate(conn, _op)
    except sqlite3.OperationalError:
        out["ok"] = False
        return out

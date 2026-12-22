"""Post-tool evidence capture, git-tree SHA hashing, terminal output capture, and pre_verify hook."""

from __future__ import annotations

import contextlib
import hashlib
import inspect
import json
import os
import re
import subprocess
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .facade import import_plugin_module as _import_plugin_module

_ig = _import_plugin_module(__package__, "intent_guard")
_policies = _import_plugin_module(__package__, "policies")
_rs = _import_plugin_module(__package__, "runtime_state")
_root_latch = _import_plugin_module(__package__, "_guard.root_latch")
from .opt_in import _find_role_as_tool_name, _iter_wrapped_tool_calls, _parse_json_mapping, logger
from .telemetry_budget import (
    _args_hash, _check_budget_and_record_span, _consec_err_clear_session, _consec_err_update,
    _extract_error_text, _extract_lockout_path, _failure_streak_update, _is_stale_write_lockout_result,
    _note_workspace_write_success, record_scope_metric, record_wasted_turn_ratio,
    submit_evidence_nudge_armed, submit_success_this_turn, note_tool_after_submit,
)


#: VER-03: the canonical anti-gaming classifier lives on the bus (``is_non_evidence_cmd``);
#: this fallback only keeps the hook fail-safe if the bus module cannot be imported.
_NON_EVIDENCE_SHELL_FALLBACK_VERBS = frozenset(
    {
        "ls", "dir", "find", "wc", "head", "tail", "cat", "sed", "grep", "rg", "pwd", "echo", "date",
        "mkdir", "rm", "cp", "mv", "chmod", "chown", "netstat", "ps", "which", "where", "env", "cd",
        "pushd", "popd", "stat", "file", "du", "df", "tree", "type", "more", "less", "sort", "uniq",
        "basename", "dirname", "realpath", "readlink", "true", "false", "printf",
    }
)


_POST_TOOL_TLS = threading.local()
_POST_TOOL_LIVE_LOCK = threading.Lock()
_POST_TOOL_DELTA_LAST_MONO: dict[tuple[str, str, str], float] = {}
_POST_TOOL_DELTA_TIMERS: dict[tuple[str, str, str], threading.Timer] = {}
_POST_TOOL_DELTA_MIN_INTERVAL_S = 0.4
_POST_TOOL_DELTA_MAP_CAP = 1024


def _emit_telemetry_delta_now(root_id: str, scope_id: str, canon_sid: str) -> None:
    bump_rev_fn = getattr(_rs, "_bump_live_rev", None)
    pub_fn = getattr(_rs, "_publish_telemetry_delta", None)
    rev = int(bump_rev_fn()) if callable(bump_rev_fn) else 0
    if callable(pub_fn):
        pub_fn(root_id, scope_id, 0, canon_sid, rev)


def _flush_trailing_delta(tkey: tuple[str, str, str]) -> None:
    with _POST_TOOL_LIVE_LOCK:
        _POST_TOOL_DELTA_TIMERS.pop(tkey, None)
        _POST_TOOL_DELTA_LAST_MONO[tkey] = time.monotonic()
    root_id, scope_id, canon_sid = tkey
    with contextlib.suppress(Exception):
        _emit_telemetry_delta_now(root_id, scope_id, canon_sid)


def _cancel_trailing_delta_timers() -> None:
    """Cancel all pending trailing-edge delta timers (cleanup/tests)."""
    with _POST_TOOL_LIVE_LOCK:
        timers = list(_POST_TOOL_DELTA_TIMERS.values())
        _POST_TOOL_DELTA_TIMERS.clear()
    for t in timers:
        with contextlib.suppress(Exception):
            t.cancel()


def _record_live_tool_call_after_tool(
    session_id: str,
    coords: tuple[str, str] | None,
    resolved_tool: str,
    tcid: str,
    *,
    saw_pre_tool: bool,
    tool_count: int = 1,
) -> None:
    """Keep live ``tool_calls`` & ``steps`` ticking on every read/write/patch/terminal call
    and push throttled (~0.4s) ``telemetry.delta`` events.

    Deduplicates against ``_hooks/pre_tool.py`` via ``_rs._mark_tool_call_counted`` so a single
    call that already traversed ``pre_tool`` is never double-counted, while multi-call wrapped
    batches add their remaining inner tool steps (``tool_count - 1``) immediately.
    """
    if not session_id or not coords or not resolved_tool:
        return
    root_id, scope_id = str(coords[0] or ""), str(coords[1] or "")
    if not (root_id or scope_id):
        return
    canon_sid = _rs._tip_alias_get(session_id) or session_id
    eff_count = max(1, int(tool_count or 1))
    should_bump = False
    if tcid:
        mark_fn = getattr(_rs, "_mark_tool_call_counted", None)
        if callable(mark_fn):
            try:
                should_bump = bool(mark_fn(session_id, tcid))
            except Exception:
                should_bump = not saw_pre_tool
        else:
            should_bump = not saw_pre_tool
    elif not saw_pre_tool:
        should_bump = True

    bump_delta = eff_count if should_bump else max(0, eff_count - 1)
    if bump_delta > 0:
        with _rs.LIVE_TELEMETRY_LOCK:
            hit_entry = None
            lookup_fn = getattr(_rs, "_lookup_latest_entry_locked", None)
            if callable(lookup_fn):
                hit = lookup_fn(session_id, canon_sid)
                if hit is not None:
                    hit_entry = hit[1]
            else:
                for (_, _, sid_k), ent in _rs.LIVE_TELEMETRY.items():
                    if sid_k in (session_id, canon_sid):
                        hit_entry = ent
                        break
            if hit_entry is None:
                entry_fn = getattr(_rs, "_telemetry_entry", None)
                if callable(entry_fn):
                    hit_entry = entry_fn(root_id, scope_id, 0, canon_sid)
            if isinstance(hit_entry, dict):
                hit_entry["tool_calls"] = int(hit_entry.get("tool_calls") or 0) + bump_delta
                hit_entry["steps"] = max(
                    int(hit_entry.get("steps") or 0),
                    int(hit_entry["tool_calls"]),
                    int(hit_entry.get("calls") or 0),
                )
                hit_entry["last_updated_ts"] = time.time()

    now_mono = time.monotonic()
    tkey = (root_id, scope_id, canon_sid)
    emit_delta = False
    stale_timer: threading.Timer | None = None
    with _POST_TOOL_LIVE_LOCK:
        prev_mono = _POST_TOOL_DELTA_LAST_MONO.get(tkey)
        if prev_mono is None or (now_mono - prev_mono) >= _POST_TOOL_DELTA_MIN_INTERVAL_S:
            _POST_TOOL_DELTA_LAST_MONO[tkey] = now_mono
            stale_timer = _POST_TOOL_DELTA_TIMERS.pop(tkey, None)
            emit_delta = True
            if len(_POST_TOOL_DELTA_LAST_MONO) > _POST_TOOL_DELTA_MAP_CAP:
                cutoff = now_mono - 300.0
                for stale_k in [k for k, v in _POST_TOOL_DELTA_LAST_MONO.items() if v < cutoff]:
                    _POST_TOOL_DELTA_LAST_MONO.pop(stale_k, None)
                if len(_POST_TOOL_DELTA_LAST_MONO) > _POST_TOOL_DELTA_MAP_CAP:
                    oldest_k = min(_POST_TOOL_DELTA_LAST_MONO.items(), key=lambda kv: kv[1])[0]
                    _POST_TOOL_DELTA_LAST_MONO.pop(oldest_k, None)
        elif tkey not in _POST_TOOL_DELTA_TIMERS and len(_POST_TOOL_DELTA_TIMERS) < _POST_TOOL_DELTA_MAP_CAP:
            delay = max(0.05, _POST_TOOL_DELTA_MIN_INTERVAL_S - (now_mono - prev_mono))
            timer = threading.Timer(delay, _flush_trailing_delta, args=(tkey,))
            timer.daemon = True
            _POST_TOOL_DELTA_TIMERS[tkey] = timer
            timer.start()
    if stale_timer is not None:
        with contextlib.suppress(Exception):
            stale_timer.cancel()
    if emit_delta:
        _emit_telemetry_delta_now(root_id, scope_id, canon_sid)


@contextlib.contextmanager
def _post_tool_conn_scope(session_id: str):
    """Pool at most one SQLite connection across an entire ``post_tool_call`` invocation."""
    prev_slot = getattr(_POST_TOOL_TLS, "pool_slot", None)
    slot: dict[str, Any] = {"session_id": str(session_id or ""), "conn": None, "must_close": False}
    _POST_TOOL_TLS.pool_slot = slot
    try:
        yield slot
    finally:
        _POST_TOOL_TLS.pool_slot = prev_slot
        pooled = slot.get("conn")
        if pooled is not None:
            with contextlib.suppress(Exception):
                _rs._close_conn(pooled, force_close=bool(slot.get("must_close")))


def _borrow_post_tool_conn(session_id: str) -> tuple[Any, bool]:
    """Open (or borrow from the active ``post_tool_call`` pool) a hook DB connection."""
    sid = str(session_id or "")
    slot = getattr(_POST_TOOL_TLS, "pool_slot", None)
    if isinstance(slot, dict) and slot.get("session_id") == sid:
        if slot.get("conn") is not None:
            return slot["conn"], False
        conn, must_close = _rs._open_hook_conn(session_id)
        if conn is not None:
            slot["conn"] = conn
            slot["must_close"] = must_close
        return conn, False
    return _rs._open_hook_conn(session_id)


def _release_post_tool_conn(conn: Any, must_close: bool) -> None:
    """Release a connection from ``_borrow_post_tool_conn`` unless owned by the active pool."""
    if conn is None:
        return
    slot = getattr(_POST_TOOL_TLS, "pool_slot", None)
    if isinstance(slot, dict) and slot.get("conn") is conn:
        return
    _rs._close_conn(conn, force_close=must_close)


# ── GIT-02 post-tool project_root integrity assertion ────────────────────────


def _claim_covers(root: str, rel: str, claims: list[str]) -> bool:
    """True when *rel* (relative to *root*) is inside one of the caller's claimed paths."""
    rel = str(rel or "").strip()
    if not rel:
        return False
    target = Path(root) / rel
    for hv in _ig._realpath_variants(target):
        for claim in claims:
            c = str(claim or "").strip()
            if not c:
                continue
            for cv in _ig._realpath_variants(Path(_ig._from_msys_drive_path(c))):
                if hv == cv or hv.is_relative_to(cv) or cv.is_relative_to(hv):
                    return True
    return False


def _post_escape_board_note(session_id: str, detail: Mapping[str, Any]) -> None:
    """Surface a detected escape as a pinned need_decision so the board shows it."""
    conn = None
    must_close = False
    try:
        conn, must_close = _borrow_post_tool_conn(session_id)
    except Exception:
        return
    if conn is None:
        return
    try:
        scope_id = _rs._resolve_scope_for_session(conn, session_id)
        if not scope_id:
            return
        post_fn = getattr(_rs._bus_mod(), "post_msg", None)
        if not callable(post_fn):
            return
        body = (
            "[swarm] project_root_escape blocked: the project root "
            f"{detail.get('project_root')!r} changed outside the lane's claimed paths after a tool call "
            f"(head_changed={bool(detail.get('head_changed'))}, paths={detail.get('paths') or []}). "
            "Further mutating calls from this lane are blocked until it escalates."
        )
        with contextlib.suppress(Exception):
            _sec_mod = _import_plugin_module(__package__, "_guard.secrets")
            _red_fn = getattr(_sec_mod, "redact_secrets", None) if _sec_mod is not None else None
            if callable(_red_fn):
                body = str(_red_fn(body))
        post_fn(conn, scope_id, str(session_id), "swarm-guard", "need_decision", body, urgency="high", pin=True)
    except Exception as exc:
        logger.debug("project_root_escape board note skipped: %s", exc)
    finally:
        with contextlib.suppress(Exception):
            _release_post_tool_conn(conn, must_close)


def _head_change_paths(root: str, head_before: str, head_after: str) -> list[str] | None:
    """Paths a HEAD move landed (relative to *root*), or None when it cannot be read."""
    return _root_latch.head_change_paths(root, head_before, head_after)


def _swarm_claimed_rel_paths(session_id: str, root: str) -> set[str]:
    """Relative project-root paths leased by *other* swarm holders in this session's scope."""
    conn = None
    must_close = False
    try:
        conn, must_close = _borrow_post_tool_conn(session_id)
    except Exception:
        return set()
    if conn is None:
        return set()
    try:
        scope_id = _rs._resolve_scope_for_session(conn, session_id)
        if not scope_id:
            return set()
        return _root_latch.swarm_claim_items(conn, scope_id)
    except Exception as exc:
        logger.debug("swarm claim lookup skipped: %s", exc)
        return set()
    finally:
        with contextlib.suppress(Exception):
            _release_post_tool_conn(conn, must_close)


def _record_human_edits(session_id: str, root: str, rel_paths: list[str]) -> list[str]:
    """Record externally edited project-root paths as implicit ``human:external`` claims.

    This is the whole point of Wave 1.2: a file the human saved mid-run shows up in the cockpit
    ``Claims`` slice as an edit of theirs, and never as a ``project_root_escape`` latch.
    """
    if not session_id or not root or not rel_paths:
        return []
    conn = None
    must_close = False
    try:
        conn, must_close = _borrow_post_tool_conn(session_id)
        if conn is None:
            return []
        scope_id = _rs._resolve_scope_for_session(conn, session_id)
        if not scope_id:
            return []
        claimed = _root_latch.record_human_claims(conn, scope_id, root, rel_paths)
        if claimed:
            logger.debug("hermes-swarm human co-edit claims: %s", claimed[:6])
        return claimed
    except Exception as exc:
        logger.debug("human co-edit claim recording skipped: %s", exc)
        return []
    finally:
        with contextlib.suppress(Exception):
            _release_post_tool_conn(conn, must_close)


# Test/build caches a runner legitimately leaves behind in the project root. They are ignored
# when attributing an unclaimed path, never when attributing an escaped commit.
_PROJECT_ROOT_EPHEMERAL_RE = re.compile(
    r"(?:^|/)(?:__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache|\.hypothesis|\.tox|\.nox"
    r"|node_modules|\.venv|\.eggs|\.coverage(?:\..*)?|\.DS_Store)(?:/|$)|\.pyc$",
    re.IGNORECASE,
)


def _project_root_integrity_check(session_id: str, tool_call_id: str) -> None:
    """Attribute what changed in project_root around a mutating tool call, causally.

    Called for a lane and for a worktree-less path-clamped caller (a docs-only coordinator).

    The static pre-tool guard cannot see every route into the project root (a repo alias, a
    script the lane wrote, `python -c`). This assertion is the detection net -- but a diff of two
    whole-directory snapshots is not evidence that *this lane* made the change: on a live repo it is
    usually the human saving an editor. ``root_latch`` therefore separates the paths the lane is
    causally responsible for (a HEAD move inside the call, or an overwrite of a git-tracked /
    swarm-leased path outside its clamp) from external human edits, which are recorded as implicit
    ``human:external`` claims instead of latching ``project_root_escape``.
    """
    from .pre_tool import (
        _note_project_root_escape,
        _project_root_escape_message,
        _project_root_probe,
        _take_project_root_watch,
    )

    snap = _take_project_root_watch(session_id, tool_call_id)
    if not snap:
        return
    root = str(snap.get("project_root") or "")
    before = snap.get("before") or {}
    if not root or not before.get("ok"):
        return
    after = _project_root_probe(root)
    if not after.get("ok"):
        logger.debug("project_root integrity probe unavailable for %s: %s", root, after.get("error"))
        return
    claims = [str(c) for c in (snap.get("claims") or [])]
    decision = _root_latch.classify_root_delta(
        root=root,
        before=before,
        after=after,
        covered=lambda rel: _claim_covers(root, rel, claims),
        worktree_root=str(snap.get("worktree_root") or ""),
        swarm_claimed=_swarm_claimed_rel_paths(session_id, root),
        ephemeral=_PROJECT_ROOT_EPHEMERAL_RE,
        head_paths_fn=lambda b, a: _head_change_paths(root, b, a),
    )
    human_paths = list(decision.get("human") or [])
    if human_paths:
        # Co-editing, not an escape: the human owns these paths. Recorded as an implicit claim so
        # the board shows "edited by you" and integration can merge around them.
        _record_human_edits(session_id, root, human_paths)
        logger.debug("hermes-swarm human co-edit attributed: %s", human_paths[:6])

    offenders = list(decision.get("offenders") or [])
    head_changed = bool(decision.get("head_changed"))
    if not decision.get("head_offense") and not offenders:
        return
    detail: dict[str, Any] = {
        "project_root": root,
        "worktree_root": str(snap.get("worktree_root") or ""),
        "head_before": str(before.get("head") or ""),
        "head_after": str(after.get("head") or ""),
        "head_changed": head_changed,
        "paths": offenders[:8],
        "attribution": {
            p: (decision.get("attribution") or {}).get(p) for p in offenders[:8]
        },
        "tool_call_id": str(tool_call_id or ""),
    }
    _note_project_root_escape(session_id, detail)
    logger.warning(
        "hermes-swarm project_root_escape: %s changed outside lane claims (head_changed=%s, paths=%s)",
        root, head_changed, offenders[:4],
    )
    with contextlib.suppress(Exception):
        _rs._role_hint_put(session_id, _project_root_escape_message(detail))
    _post_escape_board_note(session_id, detail)


def _invalidate_git_sha_cache(cwd: str = "") -> None:
    with _rs._GIT_CACHE_LOCK:
        if cwd:
            _rs._GIT_SHA_CACHE.pop(cwd, None)
        else:
            _rs._GIT_SHA_CACHE.clear()
    inv_fn = getattr(_rs._bus_mod(), "invalidate_git_sha_cache", None)
    if callable(inv_fn):
        try:
            inv_fn(cwd)
        except Exception:
            pass


def _compute_git_tree_sha(cwd: str = "") -> str:
    fn = getattr(_rs._bus_mod(), "compute_git_tree_sha", None)
    if callable(fn):
        try:
            return str(fn(cwd) or "")
        except Exception:
            pass
    work = cwd or os.getcwd()
    now = time.monotonic()
    index_mtime = 0.0
    try:
        git_idx = Path(work) / ".git" / "index"
        if git_idx.exists():
            index_mtime = git_idx.stat().st_mtime
    except Exception:
        pass
    with _rs._GIT_CACHE_LOCK:
        cached = _rs._GIT_SHA_CACHE.get(work)
        if cached and (now - cached[0]) < _rs._GIT_SHA_TTL_SECONDS and cached[1] == index_mtime:
            return cached[2]

    kw: dict[str, Any] = {
        "cwd": work,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        # Check if work or any ancestor holds .git before spawning 3 git subprocesses.
        cur = Path(work).resolve()
        if not any((p / ".git").exists() for p in (cur, *cur.parents)):
            digest = f"nogit:{hashlib.sha256(work.encode('utf-8', errors='replace')).hexdigest()[:12]}"
            with _rs._GIT_CACHE_LOCK:
                _rs._GIT_SHA_CACHE[work] = (now, index_mtime, digest)
            return digest
        head_res = subprocess.run(["git", "rev-parse", "HEAD"], timeout=2.0, **kw)
        if head_res.returncode != 0:
            digest = f"nogit:{hashlib.sha256(work.encode('utf-8', errors='replace')).hexdigest()[:12]}"
        else:
            status_res = subprocess.run(["git", "status", "--porcelain"], timeout=2.0, **kw)
            diff_res = subprocess.run(["git", "diff", "HEAD"], timeout=2.0, **kw)
            stat_lines: list[str] = []
            for raw_line in (status_res.stdout or "").splitlines():
                rel = raw_line[3:].strip() if len(raw_line) > 3 else ""
                if " -> " in rel:
                    rel = rel.split(" -> ", 1)[1].strip()
                if rel:
                    try:
                        st = (Path(work) / rel).stat()
                        stat_lines.append(f"{rel}:{st.st_mtime_ns}:{st.st_size}")
                    except OSError:
                        stat_lines.append(f"{rel}:missing")
            payload = f"{head_res.stdout.strip()}\n{status_res.stdout}\n{diff_res.stdout}\n" + "\n".join(stat_lines)
            digest = hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:16]
    except Exception:
        digest = f"nogit:{hashlib.sha256(work.encode('utf-8', errors='replace')).hexdigest()[:12]}"

    with _rs._GIT_CACHE_LOCK:
        if len(_rs._GIT_SHA_CACHE) >= 64:
            _rs._GIT_SHA_CACHE.clear()
        _rs._GIT_SHA_CACHE[work] = (now, index_mtime, digest)
    return digest


def _terminal_capture(task_id: str, tool_call_id: str, command: str, returncode: int) -> None:
    now = time.monotonic()
    tid = str(task_id or "")
    tcid = str(tool_call_id or "")
    cmd = str(command or "")
    entry = (now, cmd, int(returncode))
    with _rs._TERMINAL_LOCK:
        key = ("tcid", tcid) if tcid else ("cmd", tid, cmd)
        _rs._TERMINAL_OUTPUTS[key] = entry
        _rs._TERMINAL_OUTPUTS.move_to_end(key)
        while len(_rs._TERMINAL_OUTPUTS) > _rs._TERMINAL_CAP:
            _rs._TERMINAL_OUTPUTS.popitem(last=False)


def _terminal_take(task_id: str, tool_call_id: str, fallback_cmd: str = "") -> tuple[str, int] | None:
    now = time.monotonic()
    tid = str(task_id or "")
    tcid = str(tool_call_id or "")
    cmd = str(fallback_cmd or "")
    with _rs._TERMINAL_LOCK:
        entry = _rs._TERMINAL_OUTPUTS.pop(("tcid", tcid), None) if tcid else None
        if entry is None and cmd:
            entry = _rs._TERMINAL_OUTPUTS.pop(("cmd", tid, cmd), None)
    if not entry:
        return None
    ts, captured_cmd, rc = entry
    if (now - ts) > _rs._TERMINAL_TTL_SECONDS:
        return None
    return captured_cmd, rc


def _buffer_pending_evidence(session_id: str, entry: dict[str, Any]) -> None:
    if not session_id:
        return
    with _rs._PENDING_EV_LOCK:
        bucket = _rs._PENDING_EVIDENCE.setdefault(session_id, [])
        bucket.append(entry)
        if len(bucket) > 16:
            del bucket[:-16]


def _flush_pending_evidence(conn: Any, session_id: str) -> int:
    if not session_id:
        return 0
    with _rs._PENDING_EV_LOCK:
        entries = _rs._PENDING_EVIDENCE.pop(session_id, [])
    if not entries:
        return 0
    ev_fn = getattr(_rs._bus_mod(), "evidence_record", None)
    if not callable(ev_fn):
        return 0
    flushed = 0
    for idx, item in enumerate(entries):
        try:
            ev_fn(
                conn,
                item["scope_id"],
                int(item["step_id"]),
                int(item["attempt"]),
                item["session_id"],
                item["command"],
                int(item["returncode"]),
                item["git_tree_sha"],
            )
            flushed += 1
        except Exception as exc:
            logger.debug("pending evidence flush skipped: %s", exc)
            remaining = entries[idx:]
            with _rs._PENDING_EV_LOCK:
                existing = _rs._PENDING_EVIDENCE.setdefault(session_id, [])
                _rs._PENDING_EVIDENCE[session_id] = (remaining + existing)[-16:]
            break
    return flushed


def _step_has_open_escalation(step: Mapping[str, Any] | None) -> bool:
    if not step:
        return False
    raw = step.get("escalation_json")
    try:
        esc = json.loads(raw) if isinstance(raw, str) and raw.strip() else (raw if isinstance(raw, Mapping) else {})
    except Exception:
        esc = {}
    return isinstance(esc, Mapping) and str(esc.get("state") or "") == "open"


def _on_transform_terminal_output(
    *,
    command: str = "",
    output: str = "",
    returncode: int | None = 0,
    task_id: str = "",
    env_type: str = "",
    tool_call_id: Any = "",
    **_: Any,
) -> str | None:
    if returncode is None:
        return None
    try:
        _terminal_capture(task_id, str(tool_call_id or ""), command, int(returncode))
    except Exception as exc:
        logger.warning("hermes-swarm transform_terminal_output capture failed: %s", exc)
    try:
        rec_mod = _brain_focus_module("recitation")
        if rec_mod is not None:
            spill_thr = int(rec_mod.get_spill_threshold_chars())
            if spill_thr > 0 and len(str(output or "")) > spill_thr:
                tcid_s = str(tool_call_id or "").strip()
                task_s = str(task_id or "").strip()
                if tcid_s:
                    rec_mod.note_spill_marker(f"tcid:{tcid_s}")
                if task_s:
                    rec_mod.note_spill_marker(f"task:{task_s}")
                    with contextlib.suppress(Exception):
                        rec_mod.note_spill(task_s)
    except Exception as exc:
        logger.debug("spill recitation mark skipped: %s", exc)
    # Wave 28.18B log distillation: spill > log_spill_threshold_chars (default 12000, 0=off)
    # to $SWARM_LEASE_DIR/raw_logs/cmd_<seq>.log and return the ~3 KB failure digest.
    mw_mod = _middleware_module()
    if mw_mod is not None:
        try:
            digest = mw_mod.transform_terminal_output(
                command=command,
                output=output,
                returncode=returncode,
                task_id=task_id,
                tool_call_id=tool_call_id,
            )
            if isinstance(digest, str) and digest.strip():
                return digest
        except Exception as exc:
            logger.debug("terminal output spill skipped: %s", exc)
    return None


def _extract_terminal_exit_code(result: Any, status: str = "") -> int | None:
    if isinstance(result, Mapping):
        for k in ("exit_code", "returncode", "return_code", "code"):
            val = result.get(k)
            if isinstance(val, int) and not isinstance(val, bool):
                return val
    elif isinstance(result, str) and result.lstrip().startswith("{"):
        try:
            parsed = json.loads(result)
            if isinstance(parsed, Mapping):
                for k in ("exit_code", "returncode", "return_code", "code"):
                    val = parsed.get(k)
                    if isinstance(val, int) and not isinstance(val, bool):
                        return val
        except Exception:
            pass
    if str(status or "").lower() in ("error", "failed", "failure"):
        return 1
    return None


#: TOOL-04: token segments that name a *verification* action on a non-shell tool.
#: A structured verifier (a browser assertion run, an MCP test-runner, an inline test script)
#: produces real evidence without ever shelling out; the old evidence path only recorded
#: ``terminal`` calls, so such a lane's proof was invisible and its step could never gate.
_STRUCTURED_VERIFY_SEGMENTS = frozenset(
    {
        "verify", "validate", "check", "test", "tests", "lint", "typecheck", "audit",
        "probe", "scan", "eval", "evaluate", "assert", "smoke", "spec", "suite",
    }
)
_STRUCTURED_VERIFY_EXCLUDE = frozenset(
    {"process_manage", "run_job", "browser_vault", "tool_search", "tool_describe", "tool_call"}
)


#: Markers that make an inline script a *verification* run rather than a print/experiment.
_VERIFICATION_CODE_MARKERS = (
    "assert", "pytest", "unittest", "expect(", "expect ", "toequal", "to_be", "assert_eq",
    "check(", "verify", "validate", "fail(", "exit(1", "test_",
)


def _looks_like_verification_code(code: Any) -> bool:
    """True when inline code asserts/executes a suite instead of just printing something."""
    text = str(code or "").lower()
    if not text.strip():
        return False
    return any(marker in text for marker in _VERIFICATION_CODE_MARKERS)


def _is_structured_verification_entry(em: Mapping[str, Any]) -> bool:
    """True when one non-shell tool call is itself a verification run (TOOL-04).

    Mutating calls never count (an edit proves nothing about the tree it just changed), a bare
    ``browser_click`` or ``print(...)`` script is not proof, and a tool that merely *sounds* like
    a check must still be proven read-only by its own posture.
    """
    name = str(em.get("name") or "").strip().lower()
    if not name or name in _STRUCTURED_VERIFY_EXCLUDE:
        return False
    if em.get("is_write") or em.get("is_mut_term"):
        return False
    if name == "execute_code":
        # Non-mutating is necessary, not sufficient: the script must assert something.
        return _looks_like_verification_code(_rs._args_dict(em.get("args")).get("code"))
    if name == "browser_exec":
        return True  # browser_exec runs a scripted scenario (assertions/console checks)
    segs = set(_policies.tool_name_segments(name))
    if not (segs & _STRUCTURED_VERIFY_SEGMENTS):
        return False
    posture = em.get("posture")
    if posture is None:
        posture = _policies.classify_tool_posture(name)
    return bool(getattr(posture, "read_only", False))


def _structured_evidence_label(name: str, args: Any) -> str:
    """A stable, greppable evidence signature for a non-shell verification call.

    Shaped like a command so the existing ``evidence_cmd`` matching and the board's ``command``
    column keep working: ``[tool] browser_exec <args-sha>``. The digest makes two different
    assertion runs distinguishable while an identical retry stays recognisable.
    """
    payload = _rs._args_dict(args)
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8", "replace")).hexdigest()[:12]
    hint = ""
    for key in ("command", "cmd", "url", "script", "step", "path"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            hint = " " + _rs._flat(val, 80)
            break
    return f"[tool] {name}{hint} {digest}".strip()[:400]


def _is_non_evidence_shell_cmd(cmd: str) -> bool:
    """True when a terminal command can never count as verification evidence (VER-03).

    Delegates to the bus classifier (single source of truth: version/help/collect-only/
    dry-run probes, read-only shell verbs and trivial inline prints). The local fallback
    keeps the hook fail-open if the bus module is unavailable.
    """
    bus_fn = getattr(_rs._bus_mod(), "is_non_evidence_cmd", None)
    if callable(bus_fn):
        try:
            return bool(bus_fn(cmd))
        except Exception as exc:
            logger.debug("is_non_evidence_cmd fell back to the local verb list: %s", exc)
    text = str(cmd or "").strip()
    if not text:
        return True
    first_seg = re.split(r"(?:&&|\|\||[;|\n])", text, maxsplit=1)[0].strip()
    toks = first_seg.split()
    if not toks:
        return True
    verb = toks[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    verb = re.sub(r"\.(?:exe|cmd|bat)$", "", verb)
    if verb in _NON_EVIDENCE_SHELL_FALLBACK_VERBS:
        return True
    if verb == "git" and len(toks) > 1 and toks[1].lower() in ("status", "diff", "log", "show", "branch", "rev-parse"):
        return True
    if re.search(r"(?:^|\s)(?:--version|-V|--help|-h|--collect-only|--co|--dry-run)(?:\s|$)", text):
        return True
    return False


def _brain_focus_module(name: str) -> Any:
    """Lazy, fail-safe loader for the Wave 28.5 ``_brain`` focus engines."""
    with contextlib.suppress(Exception):
        return _import_plugin_module(__package__, f"_brain.{name}")
    return None


def _middleware_module() -> Any:
    """Lazy, fail-safe loader for the Wave 28.18B ``_hooks.middleware`` surface."""
    with contextlib.suppress(Exception):
        return _import_plugin_module(__package__, "_hooks.middleware")
    return None


def _finops_module() -> Any:
    """Lazy, fail-safe loader for the Wave 29.0 per-seat FinOps profiler."""
    with contextlib.suppress(Exception):
        return _import_plugin_module(__package__, "_bus.finops_forensics")
    return None


def _record_finops_after_tool(
    session_id: str,
    coords: tuple[str, str] | None,
    entry_meta: list[dict[str, Any]],
    result: Any,
    status: str,
) -> None:
    """Wave 29.0: attribute every tool call (domain vs. hive_* protocol) to its seat/role."""
    finops = _finops_module()
    if finops is None or not coords or not session_id or not entry_meta:
        return
    conn, must_close = _borrow_post_tool_conn(session_id)
    if conn is None:
        return
    try:
        scope_id = str(coords[1] or coords[0] or "").strip()
        if not scope_id:
            return
        member = None
        with contextlib.suppress(Exception):
            member = _rs._roster_row(conn, scope_id, session_id)
        canon = str((member or {}).get("child_session") or session_id)
        role = str((member or {}).get("role_name") or "")
        profile = str((member or {}).get("role_profile") or "")
        if not profile:
            with contextlib.suppress(Exception):
                profile = str(_rs._get_session_role_profile(session_id) or "")
        scope: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            scope = dict(_rs._scope_get(conn, scope_id) or {})
        owner = str(scope.get("owner_session") or "")
        is_orch = bool(
            finops.finops_is_orchestrator(role, profile)
            or (owner and owner in (session_id, canon))
        )
        for em in entry_meta:
            name = str(em.get("name") or "").strip()
            if not name:
                continue
            failed = _result_is_error(name, result, status, em.get("term_rc"))
            rejected = bool(failed and finops.finops_is_protocol_tool(name))
            finops.finops_queue_tool_call(
                scope_id,
                canon,
                name,
                role=role,
                role_profile=profile,
                rejected=rejected,
                is_orchestrator=is_orch,
            )
    except Exception as exc:
        logger.debug("hermes-swarm finops tool attribution skipped: %s", exc)
    finally:
        with contextlib.suppress(Exception):
            _release_post_tool_conn(conn, must_close)


def _result_text_size(result: Any) -> int:
    if result is None:
        return 0
    if isinstance(result, Mapping):
        total = 0
        for key in ("output", "stdout", "stderr", "error", "message", "content", "text", "result", "body"):
            val = result.get(key)
            if isinstance(val, str):
                total = max(total, len(val))
        with contextlib.suppress(Exception):
            total = max(total, len(json.dumps(result, default=str)))
        return total
    if isinstance(result, str):
        return len(result)
    return len(str(result))


def _result_mapping(result: Any) -> dict[str, Any]:
    if isinstance(result, Mapping):
        return dict(result)
    parsed = _parse_json_mapping(result)
    return dict(parsed) if isinstance(parsed, Mapping) else {}


def _observe_focus_after_tool(
    session_id: str,
    coords: tuple[str, str] | None,
    entry_meta: list[dict[str, Any]],
    result: Any,
    status: str,
    tcid: str,
    task_id: str = "",
) -> None:
    """Wave 28.5: count calls, run spin/anti-hero detection, mark spills, write shift handovers."""
    rec_mod = _brain_focus_module("recitation")
    spin_mod = _brain_focus_module("spin_detector")
    shift_mod = _brain_focus_module("shift_ritual")
    if rec_mod is None and spin_mod is None and shift_mod is None:
        return
    if rec_mod is not None:
        with contextlib.suppress(Exception):
            if coords:
                rec_mod.bind_scope(session_id, coords[1])
            rec_mod.record_tool_call(session_id, tcid)
            spill_thr = int(rec_mod.get_spill_threshold_chars())
            spilled = bool(spill_thr > 0 and _result_text_size(result) > spill_thr)
            for marker in (f"tcid:{tcid}" if tcid else "", f"task:{task_id}" if task_id else ""):
                if marker and rec_mod.consume_spill_marker(marker):
                    spilled = True
            if spilled:
                rec_mod.note_spill(session_id)
    if spin_mod is None and shift_mod is None:
        return
    conn, must_close = _borrow_post_tool_conn(session_id)
    if conn is None:
        return
    try:
        scope_id = str(coords[1] if coords else "") or (_rs._resolve_scope_for_session(conn, session_id) or "")
        scope = _rs._scope_get(conn, scope_id) if scope_id else None
        member = _rs._roster_row(conn, scope_id, session_id) if scope_id else None
        canon_sid = str((member or {}).get("child_session") or session_id)
        step = _rs._step_for_session(conn, scope_id, canon_sid) if scope_id else None
        role_profile = str(
            (member or {}).get("role_profile") or (step or {}).get("role_profile") or ""
        ).strip()
        role_name = str((member or {}).get("role_name") or "").strip()
        is_owner = bool(scope and str((scope or {}).get("owner_session") or "") == session_id)
        if rec_mod is not None:
            role_kind = str(
                rec_mod.classify_role_kind(
                    role_profile, role_name, is_owner=is_owner, has_member=member is not None
                )
            )
        else:
            role_kind = "worker"
        if role_profile:
            with contextlib.suppress(Exception):
                _rs._record_session_role_profile(session_id, role_profile)
        if spin_mod is not None:
            with contextlib.suppress(Exception):
                spin_mod.bind_scope(session_id, scope_id)
        tier1_lean = False
        with contextlib.suppress(Exception):
            from .pre_llm import _scope_is_tier1_lean

            tier1_lean = bool(_scope_is_tier1_lean(scope))
        for em in entry_meta:
            em_name = str(em.get("name") or "")
            em_args = em.get("args")
            em_failed = _result_is_error(em_name, result, status, em.get("term_rc"))
            if spin_mod is not None:
                if role_kind == "worker":
                    with contextlib.suppress(Exception):
                        obs = spin_mod.observe_result(
                            session_id,
                            tool_name=em_name,
                            args=em_args,
                            result=result,
                            failed=em_failed,
                            status=status,
                            term_rc=em.get("term_rc"),
                            role_kind=role_kind,
                            is_write=bool(em.get("is_write")),
                            is_shell=bool(em.get("is_shell")),
                        )
                        if isinstance(obs, Mapping) and obs.get("intervene") and obs.get("prompt"):
                            _rs._role_hint_put(session_id, str(obs["prompt"]))
                elif role_kind == "coordinator" and not tier1_lean:
                    with contextlib.suppress(Exception):
                        reminder = spin_mod.observe_orchestrator(
                            session_id,
                            role_kind=role_kind,
                            tool_name=em_name,
                            args=em_args,
                            failed=em_failed,
                        )
                        if reminder:
                            _rs._role_hint_put(session_id, str(reminder))
            if shift_mod is not None and em_name == "hive_scope" and not em_failed:
                with contextlib.suppress(Exception):
                    d = _rs._args_dict(em_args)
                    action = str(d.get("action") or "").strip().lower()
                    if action in ("close", "suspend", "pause", "wrap"):
                        rmap = _result_mapping(result)
                        if rmap.get("ok") is False:
                            continue
                        event = "scope_close" if action == "close" else (
                            "pause" if action in ("suspend", "pause") else "wrap"
                        )
                        project_root = shift_mod.resolve_project_root(conn, scope_id, scope)
                        if not project_root:
                            continue
                        summary = str(
                            d.get("summary") or d.get("reason") or rmap.get("summary") or f"Scope {action}"
                        )
                        dead = d.get("dead_ends") if d.get("dead_ends") is not None else rmap.get("dead_ends")
                        shift_mod.write_handover_entry(
                            project_root=project_root,
                            event=event,
                            scope_id=scope_id,
                            summary=summary,
                            state=f"scope {scope_id} action={action}",
                            dead_ends=dead,
                            next_priority=str(d.get("next_priority") or rmap.get("next_priority") or ""),
                        )
    finally:
        with contextlib.suppress(Exception):
            _release_post_tool_conn(conn, must_close)


_POLICY_BLOCK_CODES = frozenset(
    {
        "policy_blocked",
        "policy_denied",
        "permission_denied",
        "readonly_role",
        "read_only",
        "claim_conflict",
        "claim_required",
        "path_outside_workspace",
        "guard_blocked",
        "scope_frozen",
        "budget_frozen",
        "access_denied",
        "forbidden",
    }
)


def _norm_abs_path(raw: str, base_dir: str = "") -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    try:
        p = Path(s)
        if not p.is_absolute() and base_dir:
            p = Path(base_dir) / p
        return os.path.normcase(os.path.normpath(str(p.resolve(strict=False)))).replace("\\", "/")
    except Exception:
        return os.path.normcase(os.path.normpath(s)).replace("\\", "/")


def _collect_workspace_write_paths(
    entry_meta: list[dict[str, Any]],
    *,
    project_root: str = "",
) -> list[str]:
    """Return unique normalized file paths written by ``entry_meta`` inside ``project_root``."""
    root_norm = _norm_abs_path(project_root) if project_root else ""
    out: list[str] = []
    seen: set[str] = set()
    targets_fn = getattr(_policies, "workspace_write_targets", None)
    for em in entry_meta or ():
        if not em.get("is_write"):
            continue
        em_args = em.get("args")
        raw_targets: list[str] = []
        if callable(targets_fn):
            with contextlib.suppress(Exception):
                raw_targets = [str(t) for t in (targets_fn(str(em.get("name") or ""), em_args) or ()) if t]
        if not raw_targets:
            em_d = _rs._args_dict(em_args)
            for key in ("path", "file_path", "target_path", "filename"):
                val = em_d.get(key)
                if isinstance(val, str) and val.strip():
                    raw_targets.append(val.strip())
                    break
        for tgt in raw_targets:
            np = _norm_abs_path(tgt, project_root)
            if not np:
                continue
            if root_norm:
                prefix = root_norm if root_norm.endswith("/") else (root_norm + "/")
                if np != root_norm and not np.startswith(prefix):
                    continue
            if np not in seen:
                seen.add(np)
                out.append(np)
    return out


def _classify_tool_error(
    entry_meta: list[dict[str, Any]],
    result: Any,
    status: str,
) -> tuple[int, int, int]:
    """Classify one failed tool call as ``(command_nonzero, policy_blocks, tool_failures)``."""
    if any(em.get("term_rc") is not None and em.get("term_rc") != 0 for em in (entry_meta or ())):
        return (1, 0, 0)
    res_map = result if isinstance(result, Mapping) else _parse_json_mapping(result)
    if isinstance(res_map, Mapping):
        if res_map.get("blocked_by_policy") is True or res_map.get("policy_blocked") is True:
            return (0, 1, 0)
        err_code = str(res_map.get("error_code") or res_map.get("code") or "").strip().lower()
        if err_code in _POLICY_BLOCK_CODES:
            return (0, 1, 0)
    err_txt = _extract_error_text(result).lower()
    if any(
        tok in err_txt
        for tok in (
            "blocked by policy",
            "policy block",
            "guard blocked",
            "read-only role",
            "outside workspace",
            "claim conflict",
            "permission denied by",
            "[swarm] blocked",
            "[swarm] denied",
        )
    ):
        return (0, 1, 0)
    return (0, 0, 1)


def _result_is_error(tool_name: str, result: Any, status: str, term_rc: int | None) -> bool:
    if term_rc is not None and term_rc != 0:
        return True
    if str(status or "").lower() in ("error", "failed", "failure"):
        return True
    if isinstance(result, Mapping):
        if result.get("ok") is False or result.get("error"):
            return True
    elif isinstance(result, str):
        s = result.lstrip()
        if s.startswith("{"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, Mapping) and (parsed.get("ok") is False or parsed.get("error")):
                    return True
            except Exception:
                pass
        low = s[:120].lower()
        if low.startswith(("error:", "failed:", "exception:")) and tool_name in _rs.WRITE_TOOLS:
            return True
    return False


def _on_post_tool_call(
    *,
    tool_name: str = "",
    args: Any = None,
    result: Any = None,
    task_id: str = "",
    session_id: str = "",
    tool_call_id: Any = "",
    status: str = "",
    **kwargs: Any,
) -> None:
    with _post_tool_conn_scope(session_id):
        _on_post_tool_call_inner(
            tool_name=tool_name,
            args=args,
            result=result,
            task_id=task_id,
            session_id=session_id,
            tool_call_id=tool_call_id,
            status=status,
            **kwargs,
        )


def _on_post_tool_call_inner(
    *,
    tool_name: str = "",
    args: Any = None,
    result: Any = None,
    task_id: str = "",
    session_id: str = "",
    tool_call_id: Any = "",
    status: str = "",
    **kwargs: Any,
) -> None:
    try:
        tcid = str(tool_call_id or "").strip()
        # Fast cold-path guard: avoid shell/AST parsing, tool_after_submit, and integrity checks
        # on sessions with no active swarm (still allow hive_scope/hive_spawn, tool_call wrappers,
        # and discovery tools to run their lightweight opt-in/discovery paths).
        coords = _rs._resolve_swarm_coords(session_id) if session_id else None
        is_swarm = coords is not None
        if not is_swarm:
            if tool_name == "tool_call" and session_id:
                pass  # let wrapper unwrapping inspect inner hive_scope/hive_spawn/role-as-tool
            elif tool_name not in ("hive_scope", "hive_spawn") and tool_name not in _rs._DISCOVERY_TOOL_NAMES:
                return
            elif (
                tool_name in _rs._DISCOVERY_TOOL_NAMES
                and (
                    str(kwargs.get("platform") or "").strip().lower() == "subagent"
                    or _rs._is_opted_out_ram(session_id)
                    or _rs._is_turn_status_only(session_id)
                    or (
                        _rs._get_activation_mode() == "slash_only"
                        and not _rs._is_slash_or_skill_opted_in(session_id)
                    )
                )
            ):
                return

        mw_mod = _middleware_module()
        if mw_mod is not None and is_swarm:
            with contextlib.suppress(Exception):
                mw_mod.audit_host_trace(session_id, tool_name, kwargs.get("middleware_trace"))
        if tool_name == "tool_call":
            raw_entries = _iter_wrapped_tool_calls(tool_name, args)
            if len(raw_entries) == 1 and raw_entries[0][0] == "tool_call":
                inner = _rs._take_tool_call_inner(session_id, tcid) if (session_id and tcid) else ""
                if inner:
                    raw_entries = [(inner, raw_entries[0][1])]
            elif session_id and tcid:
                _rs._take_tool_call_inner(session_id, tcid)
        else:
            if session_id and tcid and is_swarm:
                _rs._take_tool_call_inner(session_id, tcid)
            raw_entries = [(tool_name, args)]

        entry_meta: list[dict[str, Any]] = []
        for en, ea in raw_entries:
            e_name = en or tool_name
            if is_swarm:
                note_tool_after_submit(session_id, e_name)
            e_args = ea if (tool_name == "tool_call" and e_name != "tool_call") else (ea if ea is not None else args)
            e_term = e_name == "terminal"
            if is_swarm:
                # TOOL-03: one policy predicate decides "write" for host, MCP and plugin tools alike,
                # so a file-mutating MCP call invalidates evidence and counts as churn like an edit.
                e_write = _policies.is_workspace_write_entry({"name": e_name, "args": e_args})
                e_shell = e_name in _rs._SHELL_TOOLS
                e_exec = e_name == "execute_code"
                e_mut_term = _ig._is_mutating_execute_code(e_args) if e_exec else (e_shell and _ig._is_mutating_terminal(e_args))
            else:
                e_write = False
                e_shell = False
                e_exec = False
                e_mut_term = False
            e_cmd = ""
            e_rc: int | None = None
            if e_term and is_swarm:
                raw_cmd = _ig._terminal_command(e_args)
                taken = _terminal_take(task_id, tcid, raw_cmd)
                if taken is not None:
                    e_cmd, e_rc = taken
                else:
                    e_cmd = raw_cmd
                    e_rc = _extract_terminal_exit_code(result, status)
            entry_meta.append(
                {
                    "name": e_name, "args": e_args, "is_term": e_term, "is_write": e_write,
                    "is_shell": e_shell, "is_exec": e_exec, "is_mut_term": e_mut_term,
                    "cmd": e_cmd, "term_rc": e_rc,
                }
            )

        primary = entry_meta[-1] if entry_meta else {
            "name": tool_name, "args": args, "is_term": tool_name == "terminal",
            "is_write": _policies.is_workspace_write_entry({"name": tool_name, "args": args}) if is_swarm else False,
            "is_shell": tool_name in _rs._SHELL_TOOLS if is_swarm else False,
            "is_exec": tool_name == "execute_code" if is_swarm else False, "is_mut_term": False, "cmd": "", "term_rc": None,
        }
        resolved_tool = primary["name"]
        eff_args = primary["args"]

        # GIT-02: assert project_root did not move outside the lane's claims during this call.
        if is_swarm and session_id:
            _project_root_integrity_check(session_id, tcid)

        if is_swarm and session_id and resolved_tool:
            _rs._mark_recent_swarm_session(session_id)
            for em in entry_meta:
                if em["name"] == "browser_exec" or em["name"].startswith("browser_"):
                    _rs._record_scope_browser_urls(coords[1], em["args"], result)
            canon_hint = _rs._tip_alias_get(session_id) or session_id
            failed = any(_result_is_error(em["name"], result, status, em["term_rc"]) for em in entry_meta)
            try:
                _record_finops_after_tool(session_id, coords, entry_meta, result, status)
            except Exception as exc:
                logger.debug("hermes-swarm finops tool attribution skipped: %s", exc)
            try:
                _observe_focus_after_tool(
                    session_id, coords, entry_meta, result, status, tcid, str(task_id or "")
                )
            except Exception as exc:
                logger.debug("hermes-swarm focus observation skipped: %s", exc)
            with _rs._SPAN_TIMING_LOCK:
                t0 = _rs._TOOL_START_TS.pop((session_id, tcid), None)
            try:
                _record_live_tool_call_after_tool(
                    session_id,
                    coords,
                    resolved_tool,
                    tcid,
                    saw_pre_tool=(t0 is not None),
                    tool_count=max(1, len(entry_meta)),
                )
            except Exception as exc:
                logger.debug("hermes-swarm live tool_calls bump skipped: %s", exc)
            counted_err = False
            cmd_nz = policy_blk = tool_fail = 0
            if failed:
                counted_err = bool(_rs._mark_tool_error_counted(session_id, tcid))
                if counted_err:
                    cmd_nz, policy_blk, tool_fail = _classify_tool_error(entry_meta, result, status)
            if t0 is not None or counted_err:
                write_paths: list[str] = []
                write_calls_delta = 0
                loc_delta = 0
                if not failed:
                    proj_root_for_files = ""
                    with contextlib.suppress(Exception):
                        _shift_f = _import_plugin_module(__package__, "_guard.shift_log")
                        _c_f, _mc_f = _borrow_post_tool_conn(session_id)
                        if _c_f is not None and _shift_f is not None:
                            try:
                                _sc_f = _rs._scope_get(_c_f, coords[1])
                                proj_root_for_files = str(_shift_f.resolve_project_root(_c_f, coords[1], _sc_f) or "")
                            finally:
                                _release_post_tool_conn(_c_f, _mc_f)
                    write_paths = _collect_workspace_write_paths(entry_meta, project_root=proj_root_for_files)
                    for em in entry_meta:
                        if em["is_write"]:
                            write_calls_delta += 1
                            em_d = _rs._args_dict(em["args"])
                            txt_blob = str(em_d.get("content") or em_d.get("new_string") or "")
                            if txt_blob:
                                loc_delta += txt_blob.count("\n") + 1
                _check_budget_and_record_span(
                    session_id,
                    coords,
                    hook_point="tool_execution",
                    elapsed_s=(time.monotonic() - t0) if t0 is not None else 0.0,
                    had_err=counted_err,
                    files_changed=0,
                    files_changed_paths=write_paths or None,
                    write_calls=write_calls_delta,
                    loc_churn=loc_delta,
                    command_nonzero=cmd_nz,
                    policy_blocks=policy_blk,
                    tool_failures=tool_fail,
                    emit_span=(t0 is not None),
                )
            if failed:
                err_snip = _rs._flat(_extract_error_text(result), 80)
                _rs.touch_live_activity(
                    session_id, activity_kind="blocked", kind="thinking", label=f"{resolved_tool} failed",
                    detail=err_snip or f"{resolved_tool} failed", tool=resolved_tool,
                    root_swarm_id=coords[0], scope_id=coords[1], keep_since_ts=False, min_interval_s=0.0, ok=False,
                )
                if counted_err:
                    _rs._telemetry_bump_tool_error(session_id)
            else:
                _rs.touch_live_activity(
                    session_id, activity_kind="thinking", kind="thinking", label="Thinking…",
                    detail="Processing tool result", tool=resolved_tool,
                    root_swarm_id=coords[0], scope_id=coords[1], keep_since_ts=False, min_interval_s=0.0, ok=True,
                )
            _failure_streak_update(canon_hint, resolved_tool, _args_hash(eff_args), failed)
            wrote_ok = any(em["is_write"] and not failed for em in entry_meta)
            if wrote_ok:
                # FRIC-03: an edit that landed changes the tree behind a "same args" retry, so the
                # loop-entropy breaker must start from zero again (edit → pytest → edit → pytest is
                # a legitimate TDD loop, not a stuck one).
                _note_workspace_write_success(canon_hint, session_id)
            if any(em["name"] in ("hive_post", "hive_escalate") or (em["is_write"] and not failed) for em in entry_meta):
                _consec_err_clear_session(canon_hint, session_id)
            else:
                _consec_err_update(canon_hint, resolved_tool, result, failed, args=eff_args)

        if session_id:
            for em in entry_meta:
                em_name = em["name"]
                em_args = em["args"]
                em_rc = em["term_rc"]
                act_arg = str(_rs._args_dict(em_args).get("action") or "").strip().lower()
                if em_name in ("hive_scope", "hive_spawn"):
                    _rs._clear_non_swarm_seen(session_id)
                    res_map = _parse_json_mapping(result)
                    if isinstance(res_map, Mapping) and res_map.get("ok") is True:
                        if (em_name == "hive_scope" and act_arg == "open") or em_name == "hive_spawn":
                            sc_id = str(res_map.get("scope_id") or "").strip()
                            r_id = str(res_map.get("root_swarm_id") or "").strip() or sc_id
                            if sc_id:
                                _rs.mark_swarm_opt_in(session_id, user_armed=True)
                                _rs._clear_swarm_discovery(session_id)
                                _rs._session_coords_set(session_id, r_id, sc_id)
                                _rs._record_session_key_binding(session_id)
                                _rs._mark_recent_swarm_session(session_id)
                                _rs._ensure_watchdog_started(_rs.get_plugin_ctx())
                                coords = (r_id, sc_id)
                                is_swarm = True
                        elif em_name == "hive_scope" and act_arg == "cancel":
                            sc_id = str(res_map.get("scope_id") or (coords[1] if coords else "")).strip()
                            if sc_id:
                                _rs.flush_scope_usage_buffer(sc_id, session_id=session_id, force=True)
                            target_arg = str(_rs._args_dict(em_args).get("target") or "").strip().lstrip("@*")
                            if target_arg.lower() in ("", "scope", "all"):
                                _rs.mark_swarm_opt_out(session_id)
                                with contextlib.suppress(Exception):
                                    _rs._session_coords_pop(session_id)
                            _rs._mark_recent_swarm_session(session_id)
                        elif em_name == "hive_scope" and act_arg == "close":
                            sc_id = str(res_map.get("scope_id") or (coords[1] if coords else "")).strip()
                            if sc_id:
                                _rs.flush_scope_usage_buffer(sc_id, session_id=session_id, force=True)
                            _rs._clear_swarm_discovery(session_id)
                            with contextlib.suppress(Exception):
                                _rs._session_coords_pop(session_id)
                            _rs._mark_recent_swarm_session(session_id)
                        elif em_name == "hive_scope" and act_arg in ("suspend", "resume"):
                            sc_id = str(res_map.get("scope_id") or (coords[1] if coords else "")).strip()
                            if sc_id:
                                _rs.set_scope_suspended(sc_id, act_arg == "suspend")
                            if act_arg == "suspend":
                                with contextlib.suppress(Exception):
                                    _rs._session_coords_pop(session_id)
                elif (
                    em_name in _rs._DISCOVERY_TOOL_NAMES
                    and str(kwargs.get("platform") or "").strip().lower() != "subagent"
                    and not is_swarm
                    and not _rs._is_opted_out_ram(session_id)
                    and not _rs._is_turn_status_only(session_id)
                    and (_rs._get_activation_mode() != "slash_only" or _rs._is_slash_or_skill_opted_in(session_id))
                    and not _result_is_error(em_name, result, status, em_rc)
                    and _ig._detect_swarm_discovery_target(em_name, em_args)
                ):
                    _rs.mark_swarm_discovery(session_id)
                    if not _rs._is_user_armed(session_id):
                        _rs._role_hint_put(session_id, _rs._SWARM_DISCOVERY_HINT)
                elif (tool_name == "tool_call" or em_name == "tool_call") and not _rs._is_opted_out_ram(session_id):
                    if _result_is_error(em_name, result, status, em_rc):
                        bad_role_raw, canon_role = _find_role_as_tool_name(tool_name, args, active_swarm=(is_swarm or _rs._is_opted_in_ram(session_id)))
                        if bad_role_raw:
                            _rs._role_hint_put(
                                session_id,
                                f"[swarm] '{bad_role_raw}' is a teammate role, not a Hermes tool name. "
                                f"Spawn teammates with hive_spawn(name='{bad_role_raw}', role='{canon_role}', brief='...').",
                            )
                if is_swarm and em_name in ("write_file", "create_file") and _result_is_error(em_name, result, status, em_rc):
                    err_txt = _extract_error_text(result)
                    if _is_stale_write_lockout_result(result, err_txt):
                        target_p = str(_rs._args_dict(em_args).get("path") or _rs._args_dict(em_args).get("file_path") or "").strip() or _extract_lockout_path(err_txt) or "that file"
                        _rs._role_hint_put(
                            session_id,
                            f"[swarm] write_file hit a Windows read-tracking lockout on '{target_p}'. "
                            "Do NOT re-read or rm the file — use patch(path=..., old_string=..., new_string=...) to update existing files cleanly.",
                        )

        mut_or_term_entries = [
            em
            for em in entry_meta
            if (em["is_term"] or em["is_write"] or em["is_mut_term"] or _is_structured_verification_entry(em))
        ]
        if not session_id or not is_swarm or not mut_or_term_entries:
            return

        for em in mut_or_term_entries:
            if em["is_write"] or em["is_mut_term"]:
                _invalidate_git_sha_cache(_ig._cwd_for_args(em["args"]))

        conn, must_close = _borrow_post_tool_conn(session_id)
        if conn is None:
            return
        try:
            scope_id = _rs._resolve_scope_for_session(conn, session_id)
            if not scope_id:
                return
            sc_obj = _rs._scope_get(conn, scope_id)
            root_id = str((sc_obj or {}).get("root_swarm_id") or scope_id)
            member = _rs._roster_row(conn, scope_id, session_id)
            canon_sid = str((member or {}).get("child_session") or session_id)
            _rs._session_coords_set(canon_sid, root_id, scope_id)
            if session_id != canon_sid:
                _rs._session_coords_set(session_id, root_id, scope_id)
            if member is not None:
                _rs._touch_roster_debounced(conn, scope_id, canon_sid)
            step = _rs._step_for_session(conn, scope_id, canon_sid)
            if step is None and member is None:
                return

            step_id = int(step["step_id"]) if step is not None else 0
            attempt = _rs._effective_turn_epoch(member, step)
            post_project_root = _ig._project_root_for_step(sc_obj, step)
            post_allowed = _rs._step_allowed_paths(step) or _rs._roster_allowed_paths(member)
            post_scratch = _rs._step_scratch_dir(step, post_allowed)
            post_scratch_dirs = _ig._caller_own_scratch_dirs(canon_sid, coords, step, member, write_paths=post_allowed)
            for em in mut_or_term_entries:
                em_cwd = _ig._cwd_for_args(em["args"])
                if em["is_mut_term"]:
                    _rs._turn_mut_mark(canon_sid, em_cwd)
                if em["is_write"] or em["is_mut_term"]:
                    mut_targets = _ig._mut_target_paths(em["name"], em["args"], is_write_tool=em["is_write"], is_exec_code=em["is_exec"], scratch_dir=post_scratch)
                    is_pure_doc_edit = (
                        (em["is_write"] or (em["is_shell"] and not em["is_exec"] and not _ig._shell_has_compound_mutation(em["args"])))
                        and bool(mut_targets) and all(_ig._is_pure_doc_path(p) for p in mut_targets)
                    )
                    em_cmd = _ig._terminal_command(em["args"]) if em["is_shell"] else ""
                    em_eff_cwd = _ig._extract_shell_cd(em_cmd, base_cwd=em_cwd, project_root=post_project_root, scratch_dir=post_scratch) or em_cwd
                    em_cd_t = em_eff_cwd if em_eff_cwd != em_cwd else ""
                    is_own_scratch_edit = _ig._entry_is_scratch_confined(
                        em["name"], em["args"], post_scratch_dirs, is_write=em["is_write"], is_shell=em["is_shell"],
                        is_exec=em["is_exec"], scratch_dir=post_scratch, base_cwd=em_cwd, target_cwd=em_cd_t,
                        project_root=post_project_root, target_list=mut_targets,
                    )
                    if not (is_pure_doc_edit or is_own_scratch_edit):
                        inv_fn = getattr(_rs._bus_mod(), "evidence_invalidate", None)
                        if callable(inv_fn):
                            inv_name = os.path.basename(str(mut_targets[0]).replace("\\", "/").rstrip("/"))[:120] if mut_targets else ""
                            inv_tag = f"file:{inv_name}" if inv_name else ""
                            inv_kwargs: dict[str, Any] = {"force": True}
                            try:
                                inv_params = inspect.signature(inv_fn).parameters
                                if "invalidating_file" in inv_params and inv_name:
                                    inv_kwargs["invalidating_file"] = inv_name
                                elif "invalidated_by" in inv_params and inv_name:
                                    inv_kwargs["invalidated_by"] = inv_name
                                elif "reason" in inv_params and inv_name:
                                    inv_kwargs["reason"] = f"edited {inv_name}"
                            except Exception:
                                pass
                            inv_fn(conn, scope_id, step_id, attempt, inv_tag, **inv_kwargs)
                    continue

                tree_sha = _compute_git_tree_sha(em_cwd)
                if em["is_term"] and not _ig._is_spoof_command(em["cmd"]) and not _is_non_evidence_shell_cmd(em["cmd"]):
                    ev_fn = getattr(_rs._bus_mod(), "evidence_record", None)
                    if callable(ev_fn):
                        rc = int(em["term_rc"] if em["term_rc"] is not None else 0)
                        try:
                            ev_fn(conn, scope_id, step_id, attempt, canon_sid, em["cmd"], rc, tree_sha)
                        except Exception as exc:
                            logger.warning("evidence_record buffered after error: %s", exc)
                            _buffer_pending_evidence(
                                canon_sid,
                                {
                                    "scope_id": scope_id, "step_id": step_id, "attempt": attempt,
                                    "session_id": canon_sid, "command": em["cmd"], "returncode": rc, "git_tree_sha": tree_sha,
                                },
                            )
                    continue
                # TOOL-04: a structured verifier (browser assertion, non-mutating execute_code test
                # run, read-only MCP test-runner) is evidence too. It is recorded against the same
                # git_tree_sha as a shell run, so VER-04 invalidation still binds the proof to the
                # exact tree that was checked — a lane without a shell is no longer unverifiable.
                if _is_structured_verification_entry(em) and not _result_is_error(em["name"], result, status, em["term_rc"]):
                    ev_fn = getattr(_rs._bus_mod(), "evidence_record", None)
                    if callable(ev_fn):
                        label = _structured_evidence_label(str(em["name"]), em["args"])
                        try:
                            ev_fn(conn, scope_id, step_id, attempt, canon_sid, label, 0, tree_sha)
                        except Exception as exc:
                            logger.warning("structured evidence buffered after error: %s", exc)
                            _buffer_pending_evidence(
                                canon_sid,
                                {
                                    "scope_id": scope_id, "step_id": step_id, "attempt": attempt,
                                    "session_id": canon_sid, "command": label, "returncode": 0, "git_tree_sha": tree_sha,
                                },
                            )
        finally:
            _release_post_tool_conn(conn, must_close)
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm post_tool_call error (fail-open): %s", exc)


def _norm_cmd_str(text: Any) -> str:
    return " ".join(re.sub(r"""["'`]""", "", str(text or "")).split())


def _cwd_for_changed_paths(changed_paths: list[str] | None, *session_ids: str) -> str:
    if not changed_paths:
        mut_cwd = _rs._turn_mut_cwd(*session_ids)
        if mut_cwd:
            return mut_cwd
    cwd = _ig._cwd_for_args({})
    if cwd:
        return cwd
    for raw in changed_paths or []:
        p = Path(str(raw))
        if p.is_absolute() and p.parent.exists():
            return str(p.parent)
    return _rs._turn_mut_cwd(*session_ids)


def _has_valid_current_evidence(
    conn: Any,
    scope_id: str,
    step_id: int,
    attempt: int,
    cur_sha: str,
    required_cmd: str = "",
) -> bool:
    need_norm = _norm_cmd_str(required_cmd)
    rows = conn.execute(
        "SELECT git_tree_sha, meta_json FROM artifacts "
        "WHERE scope_id=? AND step_id=? AND attempt=? AND type='evidence' ORDER BY id DESC",
        (scope_id, int(step_id), max(1, int(attempt or 1))),
    ).fetchall()
    for r in rows:
        raw_meta = r["meta_json"] if isinstance(r, Mapping) or hasattr(r, "keys") else r[1]
        raw_sha = r["git_tree_sha"] if isinstance(r, Mapping) or hasattr(r, "keys") else r[0]
        try:
            meta = json.loads(raw_meta or "{}") if isinstance(raw_meta, str) else (raw_meta or {})
        except Exception:
            meta = {}
        if meta.get("valid") is False or int(meta.get("returncode", -1)) != 0:
            continue
        if need_norm and need_norm not in _norm_cmd_str(meta.get("command") or ""):
            continue
        if cur_sha and str(raw_sha or "").strip() != cur_sha:
            continue
        return True
    return False


def _has_current_turn_delta(
    conn: Any,
    scope_id: str,
    step_id: int,
    attempt: int,
    cur_sha: str,
    turn_floor_ts: float = 0.0,
) -> bool:
    row = conn.execute(
        "SELECT git_tree_sha, created_ts FROM artifacts "
        "WHERE scope_id=? AND step_id=? AND attempt=? AND type='evidence' ORDER BY id DESC LIMIT 1",
        (scope_id, int(step_id), max(1, int(attempt or 1))),
    ).fetchone()
    if row is None:
        return False
    raw_sha = row["git_tree_sha"] if isinstance(row, Mapping) or hasattr(row, "keys") else row[0]
    created_ts = float((row["created_ts"] if isinstance(row, Mapping) or hasattr(row, "keys") else row[1]) or 0.0)
    if cur_sha and str(raw_sha or "").strip() and str(raw_sha or "").strip() != cur_sha:
        return False
    if turn_floor_ts > 0.0 and created_ts <= turn_floor_ts:
        return False
    return True


def _has_open_need_decision(conn: Any, scope_id: str, canon_sid: str, session_id: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM messages WHERE scope_id=? AND kind='need_decision' "
            "AND sender_session IN (?, ?) AND (resolved_ts IS NULL OR resolved_ts=0) LIMIT 1",
            (scope_id, canon_sid, session_id),
        ).fetchone()
        return row is not None
    except Exception:
        return False


# ── FRIC-04 + OBS-09: shared turn key and first-edit metric ─────────────────────
#: OBS-09 ``time_to_first_edit_ms`` is written once per (scope, step): the stat answers "how long
#: until this lane touched the workspace at all", so re-writing it on every later turn would turn
#: it into "time to latest edit". A small LRU keeps the hook from re-reading the metric row.
_FIRST_EDIT_LOCK = threading.Lock()
_FIRST_EDIT_DONE: dict[tuple[str, int], float] = {}


def _pre_verify_turn_keys(
    turn_epoch: Any,
    attempt: Any = 0,
    turn_id: Any = "",
    *,
    marker: tuple[Any, Any] | None = None,
) -> list[str]:
    """Per-turn LRU keys: the host attempt keeps a retry turn separately deduped (v23 C4-REG).

    FRIC-04's "a submit already told this worker" signal is NOT part of this key: it is a
    one-shot flag (``_hooks/telemetry_budget.submit_evidence_nudge_armed``) that this hook
    consumes once, so a genuine retry turn is still nudged.

    ``marker`` is the live turn identity (``_rs._turn_epoch_pinned``). Without it the key would
    conflate two different turns that share a step attempt, and the second one would be silenced
    for the LRU's whole TTL — the "first turn of a retry answers None" regression.
    """
    try:
        epoch = max(1, int(turn_epoch or 1))
    except (TypeError, ValueError):
        epoch = 1
    try:
        att = max(0, int(attempt or 0))
    except (TypeError, ValueError):
        att = 0
    keys = [f"ep:{epoch}:att:{att}"]
    tid = str(turn_id or "").strip()
    if tid and tid not in keys:
        keys.append(tid)
    if marker is not None and (marker[0] is not None or marker[1] is not None):
        keys = [f"turn:{marker[0]}@{marker[1]}|{k}" for k in keys]
    return keys


def _record_first_edit_ms(conn: Any, scope_id: str, step: Mapping[str, Any] | None) -> int:
    """OBS-09: write ``time_to_first_edit_ms`` (this turn's wall clock minus the step's start)."""
    try:
        step_id = int((step or {}).get("step_id") or 0)
    except (TypeError, ValueError):
        step_id = 0
    sid = str(scope_id or "").strip()
    if conn is None or not sid or step_id <= 0 or not step:
        return 0
    try:
        started = float((step or {}).get("started_ts") or 0.0)
    except (TypeError, ValueError):
        started = 0.0
    if started <= 0.0:
        return 0
    key = (sid, step_id)
    with _FIRST_EDIT_LOCK:
        if key in _FIRST_EDIT_DONE:
            return 0
        if len(_FIRST_EDIT_DONE) > 512:
            _FIRST_EDIT_DONE.clear()
        _FIRST_EDIT_DONE[key] = -1.0  # claim before writing, so two threads cannot double-write
    ms = max(0, int(round((time.time() - started) * 1000.0)))
    res = record_scope_metric(conn, sid, "time_to_first_edit_ms", value=ms)
    with _FIRST_EDIT_LOCK:
        if res.get("ok"):
            _FIRST_EDIT_DONE[key] = float(ms)
        else:  # transient write failure: leave it writable for the next mutating turn
            _FIRST_EDIT_DONE.pop(key, None)
    return ms


def _record_gate_block(conn: Any, scope_id: str) -> None:
    """OBS-09: count a terminal turn the gate refused and refresh ``wasted_turn_ratio``."""
    sid = str(scope_id or "").strip()
    if conn is None or not sid:
        return
    record_scope_metric(conn, sid, "gate_blocks", inc=1)
    record_wasted_turn_ratio(conn, sid)


def _on_pre_verify(
    *,
    session_id: str = "",
    platform: str = "",
    model: str = "",
    coding: bool = False,
    attempt: int = 0,
    final_response: str = "",
    changed_paths: list[str] | None = None,
    **kwargs: Any,
) -> dict[str, str] | None:
    """Require valid current-tree verification evidence and hive_submit on mutating turns (SQLite-backed, per-turn LRU)."""
    if not session_id:
        return None
    canon_hint = _rs._tip_alias_get(session_id)
    if not changed_paths and not _rs._turn_mut_has(session_id, canon_hint):
        return None
    if _rs._is_default_open() and _rs._resolve_swarm_coords(session_id) is None and (not canon_hint or _rs._resolve_swarm_coords(canon_hint) is None):
        db_file = _rs._resolve_hook_db_path(session_id) or ""
        if not db_file or _rs._db_missing_for_default_open(db_file) or not _rs._has_open_scopes_ro(db_file):
            return None
    conn, must_close = _rs._open_hook_conn(session_id)
    if conn is None:
        return None
    try:
        scope_id = _rs._resolve_scope_for_session(conn, session_id)
        if not scope_id:
            return None
        member = _rs._roster_row(conn, scope_id, session_id)
        canon_sid = str((member or {}).get("child_session") or session_id)
        if not changed_paths and not _rs._turn_mut_has(canon_sid, session_id):
            return None
        step = _rs._step_for_session(conn, scope_id, canon_sid)
        if step is None and member is None:
            return None
        # Wave 30.1C: a successful submit earlier in this turn satisfies the turn-end gate.
        if submit_success_this_turn(canon_sid) or (canon_sid != session_id and submit_success_this_turn(session_id)):
            return None

        # C4-REG: check SQLite bus state (waiting/blocked/open escalation/need_decision) instead of prose substrings
        if step is not None:
            st_status = str(step.get("status") or "").strip().lower()
            if st_status in ("waiting", "blocked") or _step_has_open_escalation(step):
                return None
        if _has_open_need_decision(conn, scope_id, canon_sid, session_id):
            return None

        role_profile = str((step or {}).get("role_profile") or (member or {}).get("role_profile") or "").strip().lower()
        if not role_profile:
            return None
        profile = _policies.resolve_role_profile(role_profile)
        if profile.can_manage:
            return None
        allowed_paths = _rs._step_allowed_paths(step) or _rs._roster_allowed_paths(member)
        read_only_flag = _rs._step_or_roster_read_only(step, member)
        eff = _policies.resolve_effective_write_policy(profile, allowed_paths=allowed_paths or None, read_only=read_only_flag)
        if not eff.can_write and not profile.requires_evidence_by_default:
            return None

        cwd = _cwd_for_changed_paths(changed_paths, canon_sid, session_id)
        cur_sha = _compute_git_tree_sha(cwd)
        step_active = step is not None and str(step.get("status") or "") == "active"
        turn_epoch = _rs._effective_turn_epoch(member, step)
        step_req_cmd = _rs._step_acceptance_cmd(step)
        req_cmd = step_req_cmd if step_active else ""
        needs_ev = bool(profile.requires_evidence_by_default or step_req_cmd)

        if step_active:
            # OBS-09: this hook only reaches here on a mutating turn of an active step, so the
            # first time it does IS the first workspace edit — write the stat once per step.
            _record_first_edit_ms(conn, scope_id, step)

        if not needs_ev:
            ev_ok = True
        elif step_active:
            ev_ok = _has_valid_current_evidence(conn, scope_id, int(step["step_id"]), turn_epoch, cur_sha, required_cmd=req_cmd)
            gate_fn = getattr(_rs._bus_mod(), "gate_eval", None)
            if ev_ok and callable(gate_fn):
                gate = gate_fn(conn, scope_id, int(step["step_id"]))
                if isinstance(gate, Mapping) and not gate.get("evidence_ok", gate.get("ok", True)):
                    ev_ok = False
        else:
            ev_ok = _has_valid_current_evidence(conn, scope_id, int(step["step_id"]), turn_epoch, cur_sha) if step is not None else False
            if not ev_ok:
                ev_ok = _has_valid_current_evidence(conn, scope_id, 0, turn_epoch, cur_sha)
            if not ev_ok and step is not None:
                st_id = int(step["step_id"])
                st_att = max(1, int(step.get("attempt") or 1))
                pinned_ep, pinned_start = _rs._turn_epoch_pinned(canon_sid)
                if pinned_ep is not None and pinned_start is not None:
                    floor_ts = pinned_start
                else:
                    wake_n = int((member or {}).get("wake_count") or 0)
                    floor_ts = max(float((member or {}).get("last_turn_end_ts") or 0.0), float((member or {}).get("last_seen_ts") or 0.0) if wake_n > 0 else 0.0)
                if _has_current_turn_delta(conn, scope_id, st_id, st_att, cur_sha, floor_ts):
                    ev_ok = _has_valid_current_evidence(conn, scope_id, st_id, st_att, cur_sha, required_cmd=step_req_cmd)

        missing: list[str] = []
        if not ev_ok:
            missing.append("run verification checks after your latest edits")
        if step_active:
            if profile.can_judge:
                missing.append("call hive_submit(outcome='pass'|'fail'|'needs_info', summary=..., files=...)")
            else:
                missing.append("call hive_submit(outcome='done', summary=..., files=..., evidence=...)")
        if not missing:
            return None

        # Wave 29.2 (Silent Craftsman): implicit turn-end harvest. Instead of spending an extra
        # nag turn, harvest a leaf maker's verified deliverables in Python right now when the
        # current tree has exit-0 evidence or its evidence_cmd/built-in oracle passes.
        if step_active and step is not None and not profile.can_judge and not profile.can_manage:
            try:
                submit_mod = _import_plugin_module(__package__, "_tools.submit")
                ah_fn = getattr(submit_mod, "auto_harvest_turn_end", None)
                if callable(ah_fn):
                    ah = ah_fn(
                        conn,
                        scope_id,
                        session_id=session_id,
                        canon_sid=canon_sid,
                        summary=final_response,
                        ctx=_rs.get_plugin_ctx(),
                        cwd=cwd,
                    )
                    if isinstance(ah, dict) and ah.get("harvested"):
                        with contextlib.suppress(Exception):
                            ld = _rs._loop_driver()
                            on_done = getattr(ld, "on_step_completed", None) if ld is not None else None
                            if callable(on_done):
                                on_done(_rs.get_plugin_ctx(), conn, scope_id, int(step["step_id"]))
                        return None
            except Exception as exc:
                _rs._log_hook_warning("hermes-swarm auto-harvest in pre_verify skipped: %s", exc)

        # Per-turn LRU: max 1 nudge per turn without killing verification on retries.
        # FRIC-04: if `hive_submit` already rejected this turn for missing evidence, the worker
        # has been told — consume the one-shot flag and stay quiet rather than appending a second
        # continue. A genuine retry turn arms nothing, so it is still nudged (v23 C4-REG).
        if submit_evidence_nudge_armed(canon_sid, turn_epoch):
            return None
        turn_keys = _pre_verify_turn_keys(
            turn_epoch, attempt, kwargs.get("turn_id"), marker=_rs._turn_epoch_pinned(canon_sid)
        )
        if any(_rs._nudged_turn_check_and_mark(canon_sid, k) for k in turn_keys):
            return None
        # OBS-09: a terminal turn this gate refused is wasted work — count it and refresh the ratio.
        _record_gate_block(conn, scope_id)

        label = str((step or {}).get("name") or "").strip() or profile.name
        count = len(changed_paths) if changed_paths else 1
        return {
            "action": "continue",
            "message": f"[swarm] {label} modified {count} file(s) and cannot finish yet. Missing: {'; '.join(missing)}.",
        }
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm pre_verify error (fail-open): %s", exc)
        return None
    finally:
        _rs._close_conn(conn, force_close=must_close)

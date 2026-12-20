"""v25.1 Wave 1.2 -- causal attribution of ``project_root`` changes, and implicit human claims.

The GIT-02 post-tool net used to latch ``project_root_escape`` on any difference between two whole
``project_root`` snapshots taken around a lane's mutating call. On a live repository that difference
is usually the human: they drop a screenshot, edit a README or run a formatter while the swarm works.
Latching the lane for that blocks its next mutation, burns an escalation turn and makes the swarm
look broken -- exactly the "false-positive human interrupt" the v26 plan pins at ``0%``.

Causal attribution replaces the blind diff:

* a lane **is** responsible for ``project_root`` ``HEAD`` moving inside one of its mutating calls
  (the call is the causal window), and for overwriting a **git-tracked** or **swarm-claimed** path
  outside its clamp -- those remain ``project_root_escape``;
* everything else that changed -- a file that was already dirty before the call, a brand-new
  untracked file nobody claimed -- is attributed to the human and recorded as an implicit
  ``human:external`` claim, visible in the cockpit ``Claims`` slice instead of an escape alarm;
* each changed path is tracked as ``(path, inode, mtime_ns, size, sha256)`` so a second edit to the
  same file stays attributable across calls without re-hashing the whole repository.

The module owns no hook wiring: ``_hooks/post_tool.py`` feeds it the before/after probes and the
lane's own claims; ``_runner/worktrees_handback.py`` asks it which project-root dirty paths are human
so a clean lane delta can land around them.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import subprocess
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from ._compat import import_plugin_module as _import_plugin_module

_path_utils = _import_plugin_module(__package__, "path_utils")

# Holder id used for an externally (human) edited file. It never resolves to a swarm member, so the
# board renders it as "edited by you" rather than as a lane lease.
HUMAN_HOLDER = "human:external"
# Short enough that a lane parked on a human lease is released quickly (the claim-wait default
# timeout is 300 s), long enough to show up in the cockpit while the human is still typing. Every
# further external edit refreshes it.
HUMAN_CLAIM_TTL = 300

_SIG_FULL_HASH_LIMIT = 2 * 1024 * 1024
_SIG_EDGE_BYTES = 64 * 1024
_PRE_EXISTING_CAP = 8192
_TRACKED_CACHE_CAP = 8192
_MAX_CHANGE_PATHS = 24

_GIT_ENV_SCRUB_RE = re.compile(r"^GIT_(?:DIR|WORK_TREE|INDEX_FILE|OBJECT_DIRECTORY|COMMON_DIR|NAMESPACE|PREFIX)$")

_LOCK = threading.Lock()
# root key -> {rel: signature string when first seen dirty}. A path dirty before the lane's call is
# the human's, not the lane's.
_PRE_EXISTING: OrderedDict[str, dict[str, Any]] = OrderedDict()
_TRACKED_CACHE: OrderedDict[tuple[str, str], bool] = OrderedDict()
# root key -> {rel: (inode, mtime_ns, size, sha256)} of the last externally attributed change.
_SIGNATURES: OrderedDict[str, dict[str, dict[str, Any]]] = OrderedDict()


# ── git plumbing ─────────────────────────────────────────────────────────────


def _git_env() -> dict[str, str]:
    env = {str(k): str(v) for k, v in os.environ.items() if not _GIT_ENV_SCRUB_RE.match(str(k))}
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GIT_OPTIONAL_LOCKS", "0")
    return env


def _git_prefix() -> list[str]:
    cmd = ["git"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    return cmd


def _run_git(root: str, args: list[str], *, timeout: float = 8.0) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            [*_git_prefix(), "-C", str(root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env=_git_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except Exception:
        return None


def head_change_paths(root: str, before_head: str, after_head: str) -> list[str] | None:
    """Paths a HEAD move landed (relative to *root*), or ``None`` when git cannot answer."""
    if not root or not before_head or not after_head or before_head == after_head:
        return []
    proc = _run_git(root, ["diff", "--name-only", "-z", before_head, after_head])
    if proc is None or proc.returncode != 0:
        return None
    return [p for p in str(proc.stdout or "").split("\x00") if p.strip()]


def is_git_tracked(root: str, rel: str) -> bool:
    """True when *rel* is a git-tracked path in *root* (cached; deletions still count)."""
    base = str(root or "").strip()
    norm = _norm_rel(rel)
    if not base or not norm:
        return False
    key = (_norm_root(base), norm)
    with _LOCK:
        hit = _TRACKED_CACHE.get(key)
        if hit is not None:
            _TRACKED_CACHE.move_to_end(key)
            return hit
    proc = _run_git(base, ["ls-files", "-z", "--", f":(literal){norm}"])
    tracked = bool(proc is not None and proc.returncode == 0 and str(proc.stdout or "").strip("\x00").strip())
    with _LOCK:
        _TRACKED_CACHE[key] = tracked
        while len(_TRACKED_CACHE) > _TRACKED_CACHE_CAP:
            _TRACKED_CACHE.popitem(last=False)
    return tracked


# ── signatures ───────────────────────────────────────────────────────────────


def file_signature(path: str) -> dict[str, Any]:
    """``(inode, mtime_ns, size, sha256)`` for one file; large files hash head+tail only."""
    st = os.stat(path)
    size = int(st.st_size)
    digest = hashlib.sha256()
    mode = "full"
    try:
        with open(path, "rb") as fh:
            if size <= _SIG_FULL_HASH_LIMIT:
                for chunk in iter(lambda: fh.read(262_144), b""):
                    digest.update(chunk)
            else:
                mode = "head_tail"
                digest.update(fh.read(_SIG_EDGE_BYTES))
                fh.seek(max(0, size - _SIG_EDGE_BYTES))
                digest.update(fh.read(_SIG_EDGE_BYTES))
                digest.update(str(size).encode("ascii"))
    except OSError:
        mode = "unreadable"
    return {
        "inode": int(getattr(st, "st_ino", 0) or 0),
        "mtime_ns": int(getattr(st, "st_mtime_ns", 0) or 0),
        "size": size,
        "sha256": digest.hexdigest(),
        "mode": mode,
    }


def _remember_signature(root_key: str, rel: str, sig: Mapping[str, Any]) -> None:
    with _LOCK:
        bucket = _SIGNATURES.setdefault(root_key, {})
        bucket[rel] = dict(sig)
        while len(_SIGNATURES) > 256:
            _SIGNATURES.popitem(last=False)


def signatures_for(root: str) -> dict[str, dict[str, Any]]:
    """Last recorded ``(inode, mtime_ns, size, sha256)`` per externally attributed path."""
    with _LOCK:
        return {k: dict(v) for k, v in (_SIGNATURES.get(_norm_root(root)) or {}).items()}


# ── baseline of files already dirty before the swarm touched them ────────────


def _norm_rel(rel: Any) -> str:
    raw = str(rel or "").replace("\\", "/").strip()
    while raw.startswith("./"):
        raw = raw[2:]
    return raw.strip("/")


def _norm_root(root: str) -> str:
    base = str(root or "").strip()
    if not base:
        return ""
    try:
        return _path_utils.norm_case_key(base)
    except Exception:
        return base.replace("\\", "/").rstrip("/").lower()


def note_pre_existing(root: str, paths: Mapping[str, Any] | Iterable[str]) -> None:
    """Remember which project-root paths were already dirty when a lane call started."""
    root_key = _norm_root(root)
    if not root_key:
        return
    rels = list(paths.keys()) if isinstance(paths, Mapping) else list(paths or ())
    if not rels:
        return
    with _LOCK:
        bucket = _PRE_EXISTING.setdefault(root_key, {})
        for rel in rels:
            norm = _norm_rel(rel)
            if norm and norm not in bucket:
                bucket[norm] = True
        while len(_PRE_EXISTING) > 128:
            _PRE_EXISTING.popitem(last=False)
        if len(bucket) > _PRE_EXISTING_CAP:
            for stale in list(bucket)[: len(bucket) - _PRE_EXISTING_CAP]:
                bucket.pop(stale, None)


def is_pre_existing(root: str, rel: str) -> bool:
    with _LOCK:
        return _norm_rel(rel) in (_PRE_EXISTING.get(_norm_root(root)) or {})


def reset(root: str = "") -> None:
    """Drop the in-process attribution state (tests, or a repaired project root)."""
    with _LOCK:
        if not str(root or "").strip():
            _PRE_EXISTING.clear()
            _TRACKED_CACHE.clear()
            _SIGNATURES.clear()
            return
        key = _norm_root(root)
        _PRE_EXISTING.pop(key, None)
        _SIGNATURES.pop(key, None)
        for ck in [k for k in _TRACKED_CACHE if k[0] == key]:
            _TRACKED_CACHE.pop(ck, None)


# ── claim path matching ──────────────────────────────────────────────────────


def path_is_covered(rel: str, items: Iterable[str]) -> bool:
    """True when *rel* is exactly, inside, or globbed by one of *items* (normalized rels)."""
    target = _norm_rel(rel)
    if not target:
        return False
    for raw in items or ():
        item = _norm_rel(raw)
        if not item:
            continue
        if item == target:
            return True
        if any(ch in item for ch in "*?["):
            if fnmatch.fnmatch(target, item) or fnmatch.fnmatch(target, item.rstrip("/") + "/**"):
                return True
            continue
        if target.startswith(item.rstrip("/") + "/") or item.startswith(target.rstrip("/") + "/"):
            return True
    return False


# ── classification ───────────────────────────────────────────────────────────


def _changed_paths(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    before_paths = before.get("paths") or {}
    after_paths = after.get("paths") or {}
    changed = [rel for rel, sig in after_paths.items() if before_paths.get(rel) != sig]
    changed.extend(rel for rel in before_paths if rel not in after_paths)
    return list(dict.fromkeys(_norm_rel(r) for r in changed if _norm_rel(r)))


def _expand_dir_entries(root: str, rels: list[str], *, max_files: int = 48) -> list[str]:
    """git status collapses an untracked directory to one entry; attribute the files inside it."""
    out: list[str] = []
    for rel in rels:
        abs_p = os.path.join(root, rel)
        if not os.path.isdir(abs_p) or _path_utils.is_symlink_or_reparse(abs_p):
            out.append(rel)
            continue
        found: list[str] = []
        for r_root, r_dirs, r_files in os.walk(abs_p):
            r_dirs[:] = [d for d in sorted(r_dirs) if not _path_utils.is_symlink_or_reparse(os.path.join(r_root, d))]
            for fname in sorted(r_files):
                found.append(os.path.relpath(os.path.join(r_root, fname), root).replace("\\", "/"))
                if len(found) >= max_files:
                    break
            if len(found) >= max_files:
                break
        out.extend(found or [rel])
    return list(dict.fromkeys(out))


def classify_root_delta(
    *,
    root: str,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    covered: Callable[[str], bool] | None = None,
    worktree_root: str = "",
    swarm_claimed: Iterable[str] = (),
    ephemeral: re.Pattern[str] | None = None,
    head_paths_fn: Callable[[str, str], list[str] | None] | None = None,
) -> dict[str, Any]:
    """Attribute everything that changed in ``project_root`` during one lane tool call.

    ``covered(rel)`` answers "is this path inside the caller's own clamp/claims". ``swarm_claimed``
    holds relative paths leased by other swarm holders. The result separates paths the lane is
    causally responsible for (``offenders``, plus ``head_offense``) from external human edits
    (``human``), so the caller latches only on the former.
    """
    base = str(root or "").strip()
    empty: dict[str, Any] = {
        "root": base,
        "changed": [],
        "offenders": [],
        "human": [],
        "attribution": {},
        "signatures": {},
        "head_changed": False,
        "head_offense": False,
        "head_paths": [],
    }
    if not base or not (before.get("ok") and after.get("ok")):
        return empty

    # Anything dirty before this call belongs to whoever made it dirty -- not to this lane.
    note_pre_existing(base, before.get("paths") or {})

    root_key = _norm_root(base)
    changed = _expand_dir_entries(base, _changed_paths(before, after))
    changed = [r for r in changed if not (ephemeral is not None and ephemeral.search(r))]
    before_head = str(before.get("head") or "")
    after_head = str(after.get("head") or "")
    head_changed = bool(before_head) and bool(after_head) and before_head != after_head

    head_paths: list[str] = []
    if head_changed:
        if head_paths_fn is not None:
            committed = head_paths_fn(before_head, after_head)
        else:
            committed = head_change_paths(base, before_head, after_head)
        if committed is not None:
            head_paths = [_norm_rel(p) for p in committed if _norm_rel(p)]
    # Only paths outside the caller's claims are attributable; a docs-only coordinator landing its
    # own claimed path is sanctioned. A worktree lane has no sanctioned reason to move root HEAD.
    head_unclaimed = [p for p in head_paths if not (covered and covered(p))]
    head_offense = head_changed if str(worktree_root or "").strip() else bool(head_unclaimed)

    human_owned: set[str] = set()
    offenders: list[str] = []
    attribution: dict[str, dict[str, Any]] = {}
    signatures: dict[str, dict[str, Any]] = {}
    for rel in changed[:_MAX_CHANGE_PATHS]:
        if covered is not None and covered(rel):
            attribution[rel] = {"kind": "own_claim", "reason": "covered by the lane's own clamp"}
            continue
        if swarm_claimed and path_is_covered(rel, swarm_claimed):
            offenders.append(rel)
            attribution[rel] = {"kind": "offense", "reason": "overwrote a path leased by another swarm holder"}
        elif is_pre_existing(base, rel):
            human_owned.add(rel)
            attribution[rel] = {"kind": "human", "reason": "already dirty before this call"}
        elif is_git_tracked(base, rel):
            offenders.append(rel)
            attribution[rel] = {"kind": "offense", "reason": "overwrote a git-tracked file outside the clamp"}
        else:
            human_owned.add(rel)
            attribution[rel] = {"kind": "human", "reason": "external untracked file"}
        try:
            sig = file_signature(os.path.join(base, rel))
        except OSError:
            sig = {"inode": 0, "mtime_ns": 0, "size": 0, "sha256": "", "mode": "missing"}
        signatures[rel] = sig
        if rel in human_owned:
            _remember_signature(root_key, rel, sig)

    merged_offenders = list(dict.fromkeys([*offenders, *head_unclaimed]))
    return {
        "root": base,
        "changed": changed,
        "truncated": len(changed) > _MAX_CHANGE_PATHS,
        "offenders": merged_offenders,
        "human": sorted(human_owned),
        "attribution": attribution,
        "signatures": signatures,
        "head_changed": head_changed,
        "head_offense": bool(head_offense),
        "head_paths": head_paths,
    }


# ── implicit human claims (DB) ───────────────────────────────────────────────


def record_human_claims(
    conn: Any,
    scope_id: str,
    project_root: str,
    rel_paths: Iterable[str],
    *,
    ttl: int = HUMAN_CLAIM_TTL,
) -> list[str]:
    """Upsert ``human:external`` leases for externally edited project-root paths.

    A path a lane already leases is left alone: the human edit will surface at integration as a real
    overlap instead of silently shadowing a worker's lease.
    """
    if conn is None or not scope_id:
        return []
    upsert = None
    try:
        from ._compat import import_plugin_module as _imp

        upsert = getattr(_imp(__package__, "bus"), "claim_upsert", None)
    except Exception:
        upsert = None
    if not callable(upsert):
        return []
    claimed: list[str] = []
    for rel in list(dict.fromkeys(_norm_rel(r) for r in rel_paths if _norm_rel(r))):
        try:
            res = upsert(conn, scope_id, rel, HUMAN_HOLDER, ttl=int(ttl), project_root=project_root)
        except Exception:
            continue
        if isinstance(res, Mapping) and res.get("ok"):
            claimed.append(str(res.get("item") or rel))
    return claimed


def _claim_rows(conn: Any, scope_id: str) -> list[Mapping[str, Any]]:
    if conn is None or not scope_id:
        return []
    try:
        from ._compat import import_plugin_module as _imp

        bus_mod = _imp(__package__, "bus")
        fn = getattr(bus_mod, "open_claims", None)
        if callable(fn):
            return [r for r in (fn(conn, scope_id) or []) if isinstance(r, Mapping)]
    except Exception:
        return []
    return []


def human_claim_items(conn: Any, scope_id: str) -> set[str]:
    """Relative paths currently leased by ``human:external`` in *scope_id*."""
    return {
        _norm_rel(r.get("item"))
        for r in _claim_rows(conn, scope_id)
        if str(r.get("holder_session") or r.get("holder") or "") == HUMAN_HOLDER
    }


def swarm_claim_items(conn: Any, scope_id: str) -> set[str]:
    """Relative paths leased by live non-human holders in *scope_id*."""
    return {
        _norm_rel(r.get("item"))
        for r in _claim_rows(conn, scope_id)
        if _norm_rel(r.get("item"))
        and str(r.get("holder_session") or r.get("holder") or "") not in ("", HUMAN_HOLDER)
    }


def classify_dirty_paths(
    conn: Any,
    scope_id: str,
    dirty_paths: Iterable[str],
    *,
    project_root: str = "",
) -> dict[str, list[str]]:
    """Split project-root dirty paths into human-edited and swarm-leased ones for integration."""
    dirty = sorted({_norm_rel(p) for p in dirty_paths or () if _norm_rel(p)})
    human_raw = human_claim_items(conn, scope_id)
    swarm = swarm_claim_items(conn, scope_id)
    out: dict[str, list[str]] = {"human": [], "swarm": [], "unknown": []}
    for rel in dirty:
        if path_is_covered(rel, human_raw):
            out["human"].append(rel)
        elif path_is_covered(rel, swarm):
            out["swarm"].append(rel)
        else:
            # An unclaimed dirty path in project_root is not a lane's (lanes never write there), so
            # it is the human's even if no implicit claim was recorded before it was staged.
            out["unknown"].append(rel)
    return out

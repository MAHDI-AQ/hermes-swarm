"""Invisible shadow git for project roots that are not git repositories.

A non-git folder has no HEAD, no diff, and no undo point, so the swarm's evidence
chain (``git_tree_sha``) and one-click ``/swarm undo`` simply do not exist there. The
fix is *not* to ``git init`` in the user's folder: dropping a ``.git`` directory into
an unrelated folder is a visible, surprising mutation of their workspace, and it can
shadow a parent repository's ignore rules.

Instead every such scope gets a **separated** repository outside the project:

    git --git-dir=<bus>/shadow-git/<scope_id>/ --work-tree=<project_root> ...

Nothing is written inside the project root; the shadow repository only ever reads it.
The scope then gets the same primitives a git project has: a committed baseline, a
changed-path list, a diff, a tree sha for evidence binding, and ``reset --hard`` for
undo.

All helpers are fail-safe: a missing ``git`` binary, a vanished project root, or a
timeout returns ``{"ok": False, "error": ...}`` rather than raising, because these run
inside tool hooks.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Iterable

SHADOW_DIRNAME = "shadow-git"
SHADOW_REGISTRY = "registry.json"
_GIT_TIMEOUT_S = 20.0
_MAX_SCAN_DIRS = 128


def _norm(path: Any) -> str:
    raw = str(path or "").strip()
    if not raw:
        return ""
    return os.path.normcase(os.path.abspath(os.path.expanduser(raw)))


def _git_bin() -> str:
    return shutil.which("git") or "git"


def git_available() -> bool:
    """True when a usable ``git`` binary is on PATH."""
    return shutil.which("git") is not None


def shadow_env() -> dict[str, str]:
    """Environment that keeps shadow-git calls from inheriting the caller's repository.

    ``GIT_DIR``/``GIT_WORK_TREE``/``GIT_INDEX_FILE`` in the ambient environment would
    silently redirect every command at the *user's* repository; they are stripped, as
    is ``GIT_CONFIG_*`` injection that could point at their config.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.setdefault("GIT_CONFIG_NOSYSTEM", "1")
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def is_git_work_tree(root: Any) -> bool:
    """True when *root* is inside a real git work tree (has a ``.git`` entry or resolves one)."""
    base = str(root or "").strip()
    if not base or not os.path.isdir(base):
        return False
    if os.path.exists(os.path.join(base, ".git")):
        return True
    try:
        res = subprocess.run(
            [_git_bin(), "-C", base, "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_S,
            check=False,
            env=shadow_env(),
        )
    except Exception:
        return False
    return res.returncode == 0 and str(res.stdout or "").strip().lower() == "true"


def shadow_dir(bus_root: Any, scope_id: str) -> str:
    """Absolute shadow repository path for one scope under *bus_root*."""
    base = str(bus_root or "").strip()
    sid = str(scope_id or "").strip()
    if not base or not sid:
        return ""
    safe = "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in sid)[:120]
    return os.path.join(os.path.abspath(base), SHADOW_DIRNAME, safe)


def _git(git_dir: str, work_tree: str, args: Iterable[str], *, timeout_s: float = _GIT_TIMEOUT_S) -> subprocess.CompletedProcess[str]:
    cmd = [_git_bin(), f"--git-dir={git_dir}", f"--work-tree={work_tree}", *args]
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=float(timeout_s),
            check=False,
            env=shadow_env(),
        )
    except Exception as exc:  # git missing, timeout, permission — never raise into a hook
        return subprocess.CompletedProcess(cmd, 127, "", str(exc))


def _write_registry(bus_root: str, project_root: str, scope_id: str, git_dir: str) -> str:
    """Record ``project_root -> shadow dir`` so later probes can find it without the scope row."""
    reg_path = os.path.join(os.path.abspath(str(bus_root)), SHADOW_DIRNAME, SHADOW_REGISTRY)
    data: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        raw = Path(reg_path).read_text(encoding="utf-8")
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            data = parsed
    data[_norm(project_root)] = {"scope_id": str(scope_id), "git_dir": str(git_dir), "ts": time.time()}
    if len(data) > 512:
        for key in list(data.keys())[:-512]:
            data.pop(key, None)
    with contextlib.suppress(Exception):
        Path(reg_path).parent.mkdir(parents=True, exist_ok=True)
        Path(reg_path).write_text(json.dumps(data, indent=0, sort_keys=True), encoding="utf-8")
    return reg_path


def _write_excludes(git_dir: str) -> None:
    """Seed ``info/exclude`` so a shadow snapshot never walks build/vendor trees."""
    body = (
        "node_modules/\n.venv/\nvenv/\ndist/\nbuild/\n__pycache__/\n"
        "*.pyc\n.pytest_cache/\n.next/\ncoverage/\n.swarm/\n.DS_Store\n"
    )
    with contextlib.suppress(Exception):
        path = Path(git_dir) / "info" / "exclude"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


def ensure_shadow_repo(
    project_root: Any,
    bus_root: Any,
    scope_id: str,
    *,
    commit_baseline: bool = True,
) -> dict[str, Any]:
    """Create (or revalidate) a separated shadow repository for a non-git project root.

    Returns ``{ok, git_dir, work_tree, head, created, error}``. The project root is
    only read: ``--git-dir`` points at the bus, ``--work-tree`` at the folder.
    """
    work_tree = str(project_root or "").strip()
    git_dir = shadow_dir(bus_root, scope_id)
    out: dict[str, Any] = {
        "ok": False,
        "git_dir": git_dir,
        "work_tree": work_tree,
        "head": "",
        "created": False,
        "error": "",
    }
    if not work_tree or not os.path.isdir(work_tree):
        out["error"] = "project root missing"
        return out
    if not git_dir:
        out["error"] = "bus root or scope id missing"
        return out
    if is_git_work_tree(work_tree):
        out["error"] = "project root is already a git work tree"
        return out
    if not git_available():
        out["error"] = "git binary not found"
        return out
    created = not os.path.isfile(os.path.join(git_dir, "HEAD"))
    try:
        Path(git_dir).mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        out["error"] = f"cannot create shadow dir: {exc}"
        return out
    if created:
        init = _git(git_dir, work_tree, ["init", "--quiet"])
        if init.returncode != 0:
            out["error"] = (init.stderr or "git init failed").strip()[:200]
            return out
        _git(git_dir, work_tree, ["config", "core.worktree", work_tree])
        _git(git_dir, work_tree, ["config", "core.bare", "false"])
        _git(git_dir, work_tree, ["config", "user.email", "swarm-shadow@localhost"])
        _git(git_dir, work_tree, ["config", "user.name", "hermes-swarm shadow"])
        _write_excludes(git_dir)
        out["created"] = True
    _write_registry(str(bus_root), work_tree, scope_id, git_dir)
    if commit_baseline and not _has_head(git_dir, work_tree):
        snap = snapshot(git_dir, work_tree, message=f"shadow baseline for {scope_id}")
        out["head"] = str(snap.get("sha") or "")
    else:
        out["head"] = _head(git_dir, work_tree)
    out["ok"] = True
    return out


def _head(git_dir: str, work_tree: str) -> str:
    res = _git(git_dir, work_tree, ["rev-parse", "HEAD"])
    return str(res.stdout or "").strip() if res.returncode == 0 else ""


def _has_head(git_dir: str, work_tree: str) -> bool:
    return bool(_head(git_dir, work_tree))


def changed_paths(git_dir: str, work_tree: str) -> dict[str, Any]:
    """Return ``{ok, head, paths}`` for the shadow repo's working tree, or an error."""
    res = _git(git_dir, work_tree, ["status", "--porcelain=v1", "-z"])
    if res.returncode != 0:
        return {"ok": False, "head": "", "paths": {}, "error": (res.stderr or "status failed").strip()[:200]}
    paths: dict[str, str] = {}
    toks = [t for t in str(res.stdout or "").split("\x00") if t]
    idx = 0
    while idx < len(toks):
        tok = toks[idx]
        idx += 1
        if len(tok) < 4:
            continue
        xy = tok[:2]
        rel = tok[3:].replace("\\", "/")
        if "R" in xy or "C" in xy:
            idx += 1
        target = os.path.join(work_tree, rel)
        try:
            st = os.stat(target)
            paths[rel] = f"{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            paths[rel] = "missing"
    return {"ok": True, "head": _head(git_dir, work_tree), "paths": paths, "error": ""}


def snapshot(git_dir: str, work_tree: str, *, message: str = "shadow snapshot") -> dict[str, Any]:
    """Stage everything and commit into the shadow repo; returns ``{ok, sha, tree, error}``."""
    add = _git(git_dir, work_tree, ["add", "-A"])
    if add.returncode != 0:
        return {"ok": False, "sha": "", "tree": "", "error": (add.stderr or "git add failed").strip()[:200]}
    commit = _git(git_dir, work_tree, ["commit", "--quiet", "--no-gpg-sign", "-m", str(message or "shadow snapshot")])
    # "nothing to commit" is a success for our purposes: the tree is already captured.
    if commit.returncode != 0 and "nothing to commit" not in (commit.stdout + commit.stderr).lower():
        return {"ok": False, "sha": "", "tree": "", "error": (commit.stderr or "git commit failed").strip()[:200]}
    sha = _head(git_dir, work_tree)
    tree_res = _git(git_dir, work_tree, ["rev-parse", f"{sha}^{{tree}}"] if sha else ["write-tree"])
    tree = str(tree_res.stdout or "").strip() if tree_res.returncode == 0 else ""
    return {"ok": bool(sha), "sha": sha, "tree": tree, "error": "" if sha else "no commit produced"}


def tree_sha(git_dir: str, work_tree: str) -> str:
    """Tree object id of the *current* working tree (evidence binding, no commit)."""
    add = _git(git_dir, work_tree, ["add", "-A"])
    if add.returncode != 0:
        return ""
    res = _git(git_dir, work_tree, ["write-tree"])
    return str(res.stdout or "").strip() if res.returncode == 0 else ""


def diff_stat(git_dir: str, work_tree: str) -> dict[str, Any]:
    """``{ok, stat, error}`` diff summary of the shadow working tree against HEAD."""
    res = _git(git_dir, work_tree, ["diff", "--stat", "HEAD"])
    if res.returncode != 0:
        return {"ok": False, "stat": "", "error": (res.stderr or "git diff failed").strip()[:200]}
    return {"ok": True, "stat": str(res.stdout or "").strip(), "error": ""}


def diff(git_dir: str, work_tree: str, *, max_chars: int = 60_000) -> dict[str, Any]:
    """Unified diff of the shadow working tree against HEAD (bounded)."""
    res = _git(git_dir, work_tree, ["diff", "HEAD"])
    if res.returncode != 0:
        return {"ok": False, "diff": "", "error": (res.stderr or "git diff failed").strip()[:200]}
    text = str(res.stdout or "")
    if len(text) > max_chars:
        text = text[:max_chars] + "\n[... diff truncated]"
    return {"ok": True, "diff": text, "error": ""}


def undo(git_dir: str, work_tree: str, *, sha: str = "") -> dict[str, Any]:
    """Restore the shadow work tree to *sha* (default: HEAD) — the ``/swarm undo`` primitive."""
    target = str(sha or "").strip() or _head(git_dir, work_tree)
    if not target:
        return {"ok": False, "sha": "", "error": "no shadow commit to restore"}
    res = _git(git_dir, work_tree, ["reset", "--hard", "--quiet", target])
    if res.returncode != 0:
        return {"ok": False, "sha": target, "error": (res.stderr or "git reset failed").strip()[:200]}
    return {"ok": True, "sha": target, "error": ""}


def probe(
    project_root: Any,
    *,
    bus_roots: Iterable[str] = (),
) -> dict[str, Any]:
    """Snapshot a *non-git* project root through its shadow repo, if one is registered.

    Returns the same shape the git probe returns (``ok/head/digest/paths``) plus
    ``shadow: True``, so a caller can use it as a drop-in fallback: HEAD is the shadow
    commit and the digest covers the shadow status entries.
    """
    root = str(project_root or "").strip()
    out: dict[str, Any] = {"ok": False, "head": "", "digest": "", "paths": {}, "error": "no shadow repo", "shadow": True}
    found = find_shadow_repo(root, bus_roots=bus_roots)
    if not found:
        return out
    st = changed_paths(found["git_dir"], root)
    if not st.get("ok"):
        return {**out, "error": str(st.get("error") or "shadow status failed")}
    import hashlib

    payload = json.dumps({"head": st["head"], "status": sorted((st.get("paths") or {}).items())}, sort_keys=True)
    return {
        "ok": True,
        "head": str(st.get("head") or ""),
        "digest": hashlib.sha256(payload.encode("utf-8", "replace")).hexdigest()[:16],
        "paths": dict(st.get("paths") or {}),
        "error": "",
        "shadow": True,
        "git_dir": found["git_dir"],
    }


def _read_registry(bus_root: str) -> dict[str, Any]:
    reg_path = os.path.join(os.path.abspath(str(bus_root)), SHADOW_DIRNAME, SHADOW_REGISTRY)
    try:
        parsed = json.loads(Path(reg_path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def find_shadow_repo(project_root: Any, *, bus_roots: Iterable[str] = ()) -> dict[str, Any] | None:
    """Locate the registered shadow repo for *project_root* under any candidate bus root."""
    key = _norm(project_root)
    if not key:
        return None
    for bus_root in bus_roots:
        base = str(bus_root or "").strip()
        if not base:
            continue
        entry = _read_registry(base).get(key)
        if isinstance(entry, dict) and str(entry.get("git_dir") or "").strip():
            git_dir = str(entry["git_dir"]).strip()
            if os.path.isfile(os.path.join(git_dir, "HEAD")):
                return {"git_dir": git_dir, "scope_id": str(entry.get("scope_id") or ""), "bus_root": base}
        # Registry missing (older scope): fall back to a bounded scan of shadow-git/*/config.
        shadow_parent = os.path.join(os.path.abspath(base), SHADOW_DIRNAME)
        try:
            children = sorted(os.listdir(shadow_parent))[:_MAX_SCAN_DIRS]
        except Exception:
            continue
        for child in children:
            git_dir = os.path.join(shadow_parent, child)
            cfg_path = os.path.join(git_dir, "config")
            if not os.path.isfile(cfg_path):
                continue
            with contextlib.suppress(Exception):
                cfg = Path(cfg_path).read_text(encoding="utf-8", errors="replace")
                for line in cfg.splitlines():
                    if line.strip().lower().startswith("worktree ="):
                        if _norm(line.split("=", 1)[1]) == key:
                            return {"git_dir": git_dir, "scope_id": "", "bus_root": base}
    return None

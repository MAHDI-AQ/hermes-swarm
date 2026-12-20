"""Fast, order-independent git fixtures: one golden repo template per process.

Why this exists
---------------
Dozens of test fixtures used to build a throwaway repository with 6-7 ``git``
subprocesses each (``init``, two ``config`` calls, ``add``, ``commit``,
``rev-parse``).  On Windows one ``git`` process costs 80-250 ms, so a git-heavy
file spent most of its wall clock re-creating the *same* one-commit repository.

Instead, the canonical repository for a given file layout is created once per
process (a "golden" template) and every fixture gets its own copy via a plain
filesystem copy (``shutil.copytree``), which costs ~10-30 ms on Windows and
spawns zero ``git`` processes.  The copy is a complete, independent repository:
``.git/config`` carries no absolute paths for a non-worktree repo, so the copy
is immediately usable and `git status` is clean.

Determinism
-----------
The template commit pins the author/committer identity and dates, so the base
SHA is identical on every run and can be cached.  ``_gitkit.init_repo`` returns
that SHA without shelling out.

Isolation
---------
Templates live in a per-process temp directory (``tempfile.mkdtemp``), so two
``pytest-xdist`` workers never share one, and each worker tears its own down at
interpreter exit.  Copies are made with ``copy_function=shutil.copyfile`` so git's
read-only packfile bits are not propagated into a fixture the test then deletes.

Nothing here is production code: the plugin never imports this module.
"""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

# ── canonical file layouts shared by the git fixtures ────────────────────────

#: ``src/app.py`` + ``docs/readme.md`` (the git-isolation / wrapper suites).
FILES_DOCS: dict[str, str] = {"src/app.py": "VALUE = 1\n", "docs/readme.md": "# docs\n"}

#: ``src/app.py`` only (escape-ack / shell-path suites).
FILES_SRC: dict[str, str] = {"src/app.py": "VALUE = 1\n"}

GITIGNORE_MIN = "dist/\ncoverage/\n"
GITIGNORE_DIST = "dist/\n__pycache__/\n.pytest_cache/\n"
GITIGNORE_STD = "dist/\ncoverage/\n__pycache__/\n.pytest_cache/\n"

_FIXED_ENV = {
    "GIT_AUTHOR_NAME": "Test User",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test User",
    "GIT_COMMITTER_EMAIL": "test@example.com",
    "GIT_AUTHOR_DATE": "2020-01-01T00:00:00 +0000",
    "GIT_COMMITTER_DATE": "2020-01-01T00:00:00 +0000",
    "GIT_TERMINAL_PROMPT": "0",
}

_TEMPLATE_LOCK = threading.RLock()
_TEMPLATES: dict[tuple, tuple[str, str]] = {}
_TEMPLATE_ROOTS: list[str] = []
_TEMPLATE_BUILDS = 0
_GIT_SPAWNS = 0


# ── git process helpers ──────────────────────────────────────────────────────


def git(
    cwd: Path | str,
    *args: str,
    timeout: int = 60,
    env: dict[str, str] | None = None,
    text: bool = True,
    input_data: str | bytes | None = None,
) -> subprocess.CompletedProcess:
    """Run ``git -C <cwd> <args>`` exactly like the fixtures used to (returncode not checked)."""
    global _GIT_SPAWNS
    cmd: list[str] = ["git"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    cmd.extend(["-C", str(cwd), *args])
    run_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if env:
        run_env.update(env)
    _GIT_SPAWNS += 1
    return subprocess.run(
        cmd,
        input=input_data,
        capture_output=True,
        text=text,
        timeout=timeout,
        check=False,
        env=run_env,
    )


def git_spawn_count() -> int:
    """Number of ``git`` subprocesses this module has started in this process."""
    return _GIT_SPAWNS


def template_build_count() -> int:
    """Number of golden templates initialised in this process (one per file layout)."""
    return _TEMPLATE_BUILDS


# ── template creation / copy ─────────────────────────────────────────────────


def _layout_key(files: dict[str, str] | None, gitignore: str | None) -> tuple:
    return (tuple(sorted((files or {}).items())), gitignore)


def _remove_tree(path: str) -> None:
    """rmtree that also clears the read-only bits git may leave on objects/packfiles."""
    def _retry(func, target, _exc):
        try:
            os.chmod(target, 0o700)
            func(target)
        except Exception:
            pass

    try:  # Python >= 3.12 renamed the handler
        shutil.rmtree(path, onexc=_retry)
    except TypeError:  # pragma: no cover - older interpreters
        shutil.rmtree(path, onerror=_retry)


_REPO_ROOT = os.path.normcase(os.path.realpath(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def _is_inside_repo(path: str) -> bool:
    if not path:
        return True
    try:
        resolved = os.path.normcase(os.path.realpath(os.path.expanduser(os.path.expandvars(path))))
    except Exception:
        return True
    return resolved == _REPO_ROOT or resolved.startswith(_REPO_ROOT + os.sep)


def _safe_temp_base() -> str:
    """Return a writable temp base strictly outside ``<REPO_ROOT>`` (EL-13)."""
    candidates: list[str] = []
    for key in ("TMPDIR", "TEMP", "TMP"):
        val = (os.environ.get(key) or "").strip()
        if val:
            candidates.append(val)
    try:
        current = tempfile.gettempdir()
        if current:
            candidates.append(current)
    except Exception:
        pass
    local_app = (os.environ.get("LOCALAPPDATA") or "").strip()
    if local_app:
        candidates.append(os.path.join(local_app, "Temp"))
    candidates.append(os.path.join(os.path.expanduser("~"), ".cache", "hermes-swarm-tmp"))
    for cand in candidates:
        if _is_inside_repo(cand):
            continue
        try:
            os.makedirs(cand, exist_ok=True)
            if os.path.isdir(cand) and os.access(cand, os.W_OK):
                return cand
        except OSError:
            continue
    fallback = os.path.join(os.path.expanduser("~"), ".cache", "hermes-swarm-tmp")
    os.makedirs(fallback, exist_ok=True)
    return fallback


def cleanup_templates() -> int:
    """Remove all golden template directories created in this process and clear caches."""
    with _TEMPLATE_LOCK:
        roots = list(_TEMPLATE_ROOTS)
        _TEMPLATE_ROOTS.clear()
        _TEMPLATES.clear()
    removed = 0
    for root in roots:
        if os.path.exists(root):
            _remove_tree(root)
            removed += 1
    return removed


@atexit.register
def _cleanup_templates() -> None:  # pragma: no cover - interpreter shutdown
    cleanup_templates()


def _build_template(files: dict[str, str], gitignore: str | None) -> tuple[str, str]:
    """Create one committed repository holding *files* and return ``(path, base_sha)``."""
    global _TEMPLATE_BUILDS
    root = tempfile.mkdtemp(prefix="swarm-golden-repo-", dir=_safe_temp_base())
    _TEMPLATE_ROOTS.append(root)
    base = Path(root)
    for rel, content in sorted(files.items()):
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    if gitignore is not None:
        (base / ".gitignore").write_text(gitignore, encoding="utf-8", newline="\n")

    if git(base, "init", "-q", "-b", "main").returncode != 0:
        # ``-b`` needs git >= 2.28; fall back to the host default for older clients.
        assert git(base, "init", "-q").returncode == 0, "git init failed for golden template"
    assert git(base, "config", "user.email", "test@example.com").returncode == 0
    assert git(base, "config", "user.name", "Test User").returncode == 0
    assert git(base, "add", "-A").returncode == 0
    commit = git(base, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init", env=_FIXED_ENV)
    assert commit.returncode == 0, commit.stderr
    sha_proc = git(base, "rev-parse", "HEAD")
    assert sha_proc.returncode == 0 and sha_proc.stdout.strip()
    sha = sha_proc.stdout.strip()

    # `git init` seeds ~14 sample hooks nobody needs in a fixture; they would be
    # copied into every per-test repository for no benefit.
    hooks = base / ".git" / "hooks"
    if hooks.is_dir():
        _remove_tree(str(hooks))
    hooks.mkdir(parents=True, exist_ok=True)
    _TEMPLATE_BUILDS += 1
    return root, sha


def _template(files: dict[str, str] | None, gitignore: str | None) -> tuple[str, str]:
    key = _layout_key(files, gitignore)
    with _TEMPLATE_LOCK:
        found = _TEMPLATES.get(key)
        if found is None:
            found = _build_template(dict(files or {}), gitignore)
            _TEMPLATES[key] = found
        return found


def _copy_template(template: str, path: Path | str) -> Path:
    dest = Path(path)
    if dest.exists():
        if dest.is_dir() and not any(dest.iterdir()):
            dest.rmdir()
        elif dest.is_dir():
            _remove_tree(str(dest))
        else:
            dest.unlink()
    dest.parent.mkdir(parents=True, exist_ok=True)
    # copyfile (not copy2) so git's read-only packfile mode bits are not inherited.
    shutil.copytree(template, dest, copy_function=shutil.copyfile)
    return dest


# ── public fixture API ───────────────────────────────────────────────────────


def init_repo(
    path: Path | str,
    *,
    files: dict[str, str] | None = None,
    gitignore: str | None = GITIGNORE_STD,
) -> str:
    """Materialise a one-commit repository at *path* and return its base SHA.

    ``files`` maps repo-relative POSIX paths to file content; ``gitignore`` is the
    content of ``.gitignore`` (``None`` = no file).  Identical layouts reuse the
    same golden template, so this spawns **zero** ``git`` processes after warm-up.
    """
    template, sha = _template(files, gitignore)
    _copy_template(template, path)
    return sha


def empty_repo(path: Path | str, *, branch: str = "main") -> Path:
    """Create a repository with no commit (unborn ``HEAD``); one ``git init``, no template."""
    dest = Path(path)
    dest.mkdir(parents=True, exist_ok=True)
    proc = git(dest, "init", "-q", "-b", branch)
    if proc.returncode != 0:
        assert git(dest, "init", "-q").returncode == 0, proc.stderr
    git(dest, "config", "user.email", "test@example.com")
    git(dest, "config", "user.name", "Test User")
    return dest


def commit_all(repo: Path | str, message: str = "update") -> str:
    """Stage everything and commit; returns the new HEAD SHA (asserts success)."""
    assert git(repo, "add", "-A").returncode == 0
    proc = git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message)
    assert proc.returncode == 0, proc.stderr
    return git(repo, "rev-parse", "HEAD").stdout.strip()

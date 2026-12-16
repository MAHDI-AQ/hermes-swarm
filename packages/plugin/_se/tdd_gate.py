"""Wave 28.12 — Enforced Red-first TDD gate + test-tamper lock.

When ``require_red_first`` is on, the coder only unlocks after the test command fails on the
base SHA (``returncode != 0``). At verification time the tests snapshotted during the red
phase are locked: modifying or deleting them fails the gate even if the suite now passes.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Iterable

_TEST_FILE_PATTERNS = (
    "test_*.py", "*_test.py", "conftest.py",
    "*.test.js", "*.test.mjs", "*.test.cjs", "*.test.ts", "*.test.tsx", "*.test.jsx",
    "*.spec.js", "*.spec.mjs", "*.spec.ts", "*.spec.tsx", "*.spec.jsx",
)
_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".swarm", ".pytest_cache", ".mypy_cache", "dist", "build"}
DEFAULT_SNAPSHOT_RELPATH = ".swarm/tdd_snapshot.json"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def _coerce_result(res: Any) -> tuple[int, str, str]:
    if isinstance(res, dict):
        rc = res.get("returncode", res.get("return_code", res.get("rc")))
        return int(rc if rc is not None else -1), str(res.get("stdout") or ""), str(res.get("stderr") or "")
    if isinstance(res, (tuple, list)):
        vals = list(res) + ["", ""]
        return int(vals[0] if vals[0] is not None else -1), str(vals[1] or ""), str(vals[2] or "")
    rc = getattr(res, "returncode", None)
    return int(rc if rc is not None else -1), str(getattr(res, "stdout", "") or ""), str(getattr(res, "stderr", "") or "")


def _default_runner(command: Any, *, cwd: str = "", timeout: int = 300, env: dict[str, str] | None = None) -> Any:
    shell = isinstance(command, str)
    return subprocess.run(
        command,
        shell=shell,
        cwd=cwd or None,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        errors="replace",
    )


def _call_runner(runner: Any, command: Any, *, cwd: str, timeout: int, env: dict[str, str] | None) -> Any:
    fn = runner or _default_runner
    try:
        return fn(command, cwd=cwd, timeout=timeout, env=env)
    except TypeError:
        try:
            return fn(command, cwd=cwd, timeout=timeout)
        except TypeError:
            try:
                return fn(command)
            except TypeError:
                return fn(command)


def run_tests(
    command: Any,
    *,
    cwd: str | os.PathLike[str] = "",
    runner: Any = None,
    timeout: int = 300,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run the test command (never raises); returns returncode/stdout/stderr."""
    cmd_cwd = str(cwd or "")
    started = time.time()
    try:
        raw = _call_runner(runner, command, cwd=cmd_cwd, timeout=int(timeout), env=env)
        rc, out, err = _coerce_result(raw)
        error = ""
    except subprocess.TimeoutExpired as exc:
        rc, out, err = 124, str(exc.stdout or ""), f"timeout after {timeout}s"
        error = "timeout"
    except Exception as exc:  # noqa: BLE001
        rc, out, err = -1, "", f"{type(exc).__name__}: {exc}"
        error = f"{type(exc).__name__}: {exc}"
    res: dict[str, Any] = {
        "ok": rc == 0,
        "returncode": rc,
        "stdout": out,
        "stderr": err,
        "command": command if isinstance(command, str) else list(command),
        "cwd": cmd_cwd,
        "duration_s": round(time.time() - started, 6),
    }
    if error:
        res["error"] = error
    return res


def check_red_first(base_result: dict[str, Any] | None, *, require_red_first: bool = True) -> dict[str, Any]:
    """Gate opens only when the base run failed (``returncode != 0``)."""
    if not require_red_first:
        return {
            "ok": True,
            "required": False,
            "red": None,
            "unlocked": True,
            "base_returncode": (base_result or {}).get("returncode"),
            "reason": "require_red_first disabled",
        }
    rc = (base_result or {}).get("returncode")
    if rc is None:
        return {
            "ok": False,
            "required": True,
            "red": False,
            "unlocked": False,
            "base_returncode": None,
            "reason": "missing base test result",
        }
    rc = int(rc)
    if rc == 0:
        return {
            "ok": False,
            "required": True,
            "red": False,
            "unlocked": False,
            "base_returncode": rc,
            "reason": "tests already pass on the base SHA; write a failing test first (red-first required)",
        }
    return {
        "ok": True,
        "required": True,
        "red": True,
        "unlocked": True,
        "base_returncode": rc,
        "reason": "base tests fail (red) — coder unlocked",
    }


def discover_test_files(root: str | os.PathLike[str], paths: Iterable[str] | None = None) -> list[str]:
    """List test files under *root* (or explicit *paths*) in POSIX relative form."""
    root_path = Path(root).expanduser().resolve()
    out: set[str] = set()
    if paths is not None:
        for raw in paths:
            p = (root_path / str(raw)).resolve()
            if p.is_file():
                out.add(p.relative_to(root_path).as_posix())
            elif p.is_dir():
                for dp, dns, fns in os.walk(p):
                    dns[:] = sorted(d for d in dns if d not in _SKIP_DIRS)
                    for fn in fns:
                        if any(Path(fn).match(pat) for pat in _TEST_FILE_PATTERNS):
                            out.add((Path(dp) / fn).resolve().relative_to(root_path).as_posix())
        return sorted(out)
    for dp, dns, fns in os.walk(root_path):
        dns[:] = sorted(d for d in dns if d not in _SKIP_DIRS)
        for fn in sorted(fns):
            if any(Path(fn).match(pat) for pat in _TEST_FILE_PATTERNS):
                out.add((Path(dp) / fn).resolve().relative_to(root_path).as_posix())
    return sorted(out)


def snapshot_test_files(root: str | os.PathLike[str], paths: Iterable[str] | None = None) -> dict[str, str]:
    """Hash test files at red time -> ``{relpath: sha256}``."""
    root_path = Path(root).expanduser()
    snap: dict[str, str] = {}
    for rel in discover_test_files(root_path, paths):
        digest = _sha256_file(root_path / rel)
        if digest:
            snap[rel] = digest
    return snap


def save_snapshot(
    root: str | os.PathLike[str],
    snapshot: dict[str, str],
    *,
    path: str = DEFAULT_SNAPSHOT_RELPATH,
) -> str:
    """Persist the red-phase snapshot (default ``.swarm/tdd_snapshot.json``)."""
    root_path = Path(root).expanduser()
    dest = root_path / path if not os.path.isabs(path) else Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = {"created_ts": time.time(), "tests": dict(sorted(snapshot.items()))}
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(dest)
    return str(dest)


def load_snapshot(root: str | os.PathLike[str], *, path: str = DEFAULT_SNAPSHOT_RELPATH) -> dict[str, str]:
    root_path = Path(root).expanduser()
    src = root_path / path if not os.path.isabs(path) else Path(path)
    if not src.is_file():
        return {}
    try:
        data = json.loads(src.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    tests = data.get("tests") if isinstance(data, dict) else None
    if not isinstance(tests, dict):
        return {}
    return {str(k): str(v) for k, v in tests.items()}


def check_test_tamper(
    snapshot: dict[str, str] | None,
    root: str | os.PathLike[str],
    *,
    allow_new_files: bool = True,
) -> dict[str, Any]:
    """Test-tamper lock: any modified/deleted snapshotted test fails the gate."""
    root_path = Path(root).expanduser()
    snap = dict(snapshot or {})
    violations: list[dict[str, str]] = []
    for rel, old_hash in sorted(snap.items()):
        p = root_path / rel
        if not p.is_file():
            violations.append({"path": rel, "kind": "deleted"})
            continue
        current = _sha256_file(p)
        if current != old_hash:
            violations.append({"path": rel, "kind": "modified", "expected_sha256": old_hash, "actual_sha256": current})
    new_files = sorted(set(discover_test_files(root_path)) - set(snap.keys())) if snap else []
    if not allow_new_files and snap:
        for rel in new_files:
            violations.append({"path": rel, "kind": "unexpected_new_test"})
    return {
        "ok": not violations,
        "locked": True,
        "checked": len(snap),
        "violations": violations,
        "new_files": new_files,
    }


def evaluate_tdd_gate(
    root: str | os.PathLike[str],
    test_cmd: Any,
    *,
    base_sha: str = "",
    runner: Any = None,
    require_red_first: bool = True,
    head_result: dict[str, Any] | None = None,
    test_paths: Iterable[str] | None = None,
    snapshot: dict[str, str] | None = None,
    allow_new_files: bool = True,
    timeout: int = 300,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """One-shot gate: red run on base -> snapshot tests -> green run + tamper check."""
    root_path = Path(root).expanduser()
    base_result = run_tests(test_cmd, cwd=root_path, runner=runner, timeout=timeout, env=env)
    red = check_red_first(base_result, require_red_first=require_red_first)
    if not red["ok"]:
        return {
            "ok": False,
            "gate": "red_first",
            "unlocked": False,
            "require_red_first": bool(require_red_first),
            "base_sha": base_sha,
            "base": base_result,
            "red": red,
            "green": False,
            "tamper": {"ok": True, "locked": False, "checked": 0, "violations": [], "new_files": []},
            "snapshot": {},
        }
    snap = dict(snapshot) if snapshot is not None else snapshot_test_files(root_path, test_paths)
    head = head_result if head_result is not None else run_tests(test_cmd, cwd=root_path, runner=runner, timeout=timeout, env=env)
    tamper = check_test_tamper(snap, root_path, allow_new_files=allow_new_files)
    green = int(head.get("returncode", -1)) == 0
    ok = bool(red["ok"]) and bool(tamper["ok"]) and green
    if not green:
        gate = "green"
    elif not tamper["ok"]:
        gate = "test_tamper"
    else:
        gate = "passed"
    return {
        "ok": ok,
        "gate": gate,
        "unlocked": bool(red["unlocked"]),
        "require_red_first": bool(require_red_first),
        "base_sha": base_sha,
        "base": base_result,
        "head": head,
        "red": red,
        "green": green,
        "tamper": tamper,
        "snapshot": snap,
    }


class TddGate:
    """Stateful gate for a coding lane: ``start()`` -> coder edits -> ``verify()``."""

    def __init__(
        self,
        root: str | os.PathLike[str],
        test_cmd: Any,
        *,
        base_sha: str = "",
        runner: Any = None,
        require_red_first: bool = True,
        test_paths: Iterable[str] | None = None,
        allow_new_files: bool = True,
        timeout: int = 300,
        env: dict[str, str] | None = None,
    ) -> None:
        self.root = Path(root).expanduser()
        self.test_cmd = test_cmd
        self.base_sha = base_sha
        self.runner = runner
        self.require_red_first = bool(require_red_first)
        self.test_paths = list(test_paths) if test_paths is not None else None
        self.allow_new_files = bool(allow_new_files)
        self.timeout = int(timeout)
        self.env = env
        self.base_result: dict[str, Any] | None = None
        self.red: dict[str, Any] | None = None
        self.snapshot: dict[str, str] = {}
        self.unlocked = False

    def start(self) -> dict[str, Any]:
        """Run the test command on the base tree and record the red evidence + snapshot."""
        self.base_result = run_tests(self.test_cmd, cwd=self.root, runner=self.runner, timeout=self.timeout, env=self.env)
        self.red = check_red_first(self.base_result, require_red_first=self.require_red_first)
        self.snapshot = snapshot_test_files(self.root, self.test_paths) if self.red["ok"] else {}
        self.unlocked = bool(self.red["ok"])
        return {
            "ok": bool(self.red["ok"]),
            "unlocked": self.unlocked,
            "base_sha": self.base_sha,
            "base": self.base_result,
            "red": self.red,
            "snapshot": self.snapshot,
        }

    def verify(self, head_result: dict[str, Any] | None = None) -> dict[str, Any]:
        """Verify green + test-tamper lock after the coder's change."""
        if self.red is None:
            self.start()
        assert self.red is not None
        if not self.unlocked:
            return {
                "ok": False,
                "gate": "red_first",
                "unlocked": False,
                "base_sha": self.base_sha,
                "base": self.base_result,
                "red": self.red,
                "green": False,
                "tamper": {"ok": True, "locked": False, "checked": 0, "violations": [], "new_files": []},
                "snapshot": self.snapshot,
            }
        head = head_result if head_result is not None else run_tests(self.test_cmd, cwd=self.root, runner=self.runner, timeout=self.timeout, env=self.env)
        tamper = check_test_tamper(self.snapshot, self.root, allow_new_files=self.allow_new_files)
        green = int(head.get("returncode", -1)) == 0
        ok = bool(green and tamper["ok"])
        gate = "passed" if ok else ("green" if not green else "test_tamper")
        return {
            "ok": ok,
            "gate": gate,
            "unlocked": True,
            "base_sha": self.base_sha,
            "base": self.base_result,
            "head": head,
            "red": self.red,
            "green": green,
            "tamper": tamper,
            "snapshot": self.snapshot,
        }

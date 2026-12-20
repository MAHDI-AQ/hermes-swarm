"""Post-Wave `@chore` Pit-Crew (Wave 28.8 Orchestration 2.0).

Automates repo hygiene after a wave lands and before independent verification:

* detect and run the repo's own formatters/autofixers on touched files only
  (``ruff``, ``prettier``, ``eslint --fix``, ``gofmt``, ``cargo fmt``);
* remove debug prints / breakpoints introduced by the wave;
* check export + i18n parity (Python ``__all__``, JS exports, locale key sets);
* expose the ``/swarm chore <mode>`` maintenance lanes:
  ``deps-upgrade``, ``dead-code-prune``, ``lint-debt``, ``docs-sync``, ``changelog-prep``.

Every command is injectable (``runner`` / ``which_fn``) so tests never mutate the host.
"""
from __future__ import annotations

import ast
import contextlib
import json
import os
import re
import shutil
import subprocess
from typing import Any, Callable, Iterable, Mapping

CHORE_MODES: tuple[str, ...] = (
    "deps-upgrade",
    "dead-code-prune",
    "lint-debt",
    "docs-sync",
    "changelog-prep",
)

_IGNORED_DIRS = frozenset(
    {
        ".git", ".hg", ".svn", "node_modules", "vendor", ".venv", "venv", "env", "__pycache__",
        ".pytest_cache", ".mypy_cache", ".ruff_cache", "dist", "build", "target", ".next",
        ".turbo", "coverage",
    }
)
_SOURCE_EXTS = frozenset(
    {
        ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs",
        ".css", ".scss", ".html", ".md", ".mdx", ".json", ".yaml", ".yml",
    }
)
_DEBUG_LINE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*debugger\s*;?\s*$"),
    re.compile(r"^\s*breakpoint\s*\(\s*\)\s*$"),
    re.compile(r"^\s*(?:import\s+pdb\s*;\s*)?pdb\.set_trace\s*\(\s*\)\s*$"),
    re.compile(r"^\s*dbg!\s*\(.*\)\s*;?\s*$"),
)
_DEBUG_PRINT_RE = re.compile(
    r"^\s*(?:print|console\.(?:log|debug|trace)|System\.out\.println|fmt\.Println|println!)\s*\((.*)\)\s*;?\s*$",
    re.IGNORECASE,
)
_DEBUG_TOKENS = ("debug", "dbg", "xxx", "temporary", "temp print", "todo debug", "trace here", "test print")


def _which_default(tool: str) -> str:
    return shutil.which(str(tool or "")) or ""


def _default_runner(cmd: list[str], cwd: str, timeout: int = 60) -> tuple[int, str, str]:
    try:
        import os as _os

        kw: dict[str, Any] = {
            "cwd": cwd,
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": timeout,
        }
        if _os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(list(cmd), **kw)
        return int(res.returncode or 0), str(res.stdout or ""), str(res.stderr or "")
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout}s"
    except Exception as exc:
        return 1, "", str(exc)


def _runner_result(res: Any) -> tuple[int, str, str]:
    if isinstance(res, tuple) and len(res) >= 3:
        return int(res[0] or 0), str(res[1] or ""), str(res[2] or "")
    if hasattr(res, "returncode"):
        return int(getattr(res, "returncode", 0) or 0), str(getattr(res, "stdout", "") or ""), str(getattr(res, "stderr", "") or "")
    return 0, str(res or ""), ""


def _rel(project_root: str, path: str) -> str:
    raw = str(path or "").strip().replace("\\", "/")
    if not raw:
        return ""
    if os.path.isabs(raw):
        with contextlib.suppress(Exception):
            rel = os.path.relpath(raw, project_root).replace("\\", "/")
            if not rel.startswith(".."):
                return rel
        return raw
    return raw.lstrip("./")


def _bucket_files(project_root: str, touched: Iterable[str], exts: set[str], *, limit: int = 40) -> list[str]:
    out: list[str] = []
    for raw in touched:
        rel = _rel(project_root, raw)
        if not rel or not os.path.isfile(os.path.join(project_root, rel)):
            continue
        if os.path.splitext(rel)[1].lower() in exts and rel not in out:
            out.append(rel)
    return sorted(out)[:limit]


def _exists(project_root: str, *names: str) -> bool:
    return any(os.path.isfile(os.path.join(project_root, n)) for n in names)


def _read(project_root: str, name: str, limit: int = 20000) -> str:
    try:
        with open(os.path.join(project_root, name), "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except Exception:
        return ""


def detect_formatters(
    project_root: str,
    touched_files: Iterable[str] | None = None,
    *,
    which_fn: Callable[[str], str] | None = None,
) -> list[dict[str, Any]]:
    """Detect formatter/autofixer specs for the repo's toolchain.

    Each spec: ``{name, kind, cmd, available, files, reason}`` where ``cmd`` is the command
    prefix and ``files`` the touched files that tool owns.
    """
    root = str(project_root or "").strip()
    which = which_fn or _which_default
    touched = list(touched_files or [])
    py_files = _bucket_files(root, touched, {".py", ".pyi"})
    js_files = _bucket_files(root, touched, {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".css", ".scss", ".html", ".json", ".md"})
    go_files = _bucket_files(root, touched, {".go"})
    rs_files = _bucket_files(root, touched, {".rs"})
    pyproject = _read(root, "pyproject.toml", 12000)
    pkg_txt = _read(root, "package.json", 20000)
    specs: list[dict[str, Any]] = []

    has_python = bool(py_files) or _exists(root, "pyproject.toml", "requirements.txt", "setup.cfg", "pytest.ini")
    if has_python and (py_files or "[tool.ruff" in pyproject or "ruff" in pyproject):
        if "[tool.ruff" in pyproject or "ruff" in pyproject or py_files or which("ruff"):
            specs.append(
                {
                    "name": "ruff",
                    "kind": "formatter",
                    "cmd": ["ruff", "format"],
                    "files": py_files,
                    "available": bool(which("ruff")),
                    "reason": "python files / pyproject ruff config",
                }
            )
            specs.append(
                {
                    "name": "ruff-check-fix",
                    "kind": "autofixer",
                    "cmd": ["ruff", "check", "--fix"],
                    "files": py_files,
                    "available": bool(which("ruff")),
                    "reason": "python autofix",
                }
            )

    has_js = bool(js_files) or os.path.isfile(os.path.join(root, "package.json"))
    if has_js and ("prettier" in pkg_txt or _exists(root, ".prettierrc", ".prettierrc.json", "prettier.config.js") or js_files):
        wants_prettier = "prettier" in pkg_txt or _exists(root, ".prettierrc", ".prettierrc.json", "prettier.config.js") or bool(which("prettier"))
        if wants_prettier:
            specs.append(
                {
                    "name": "prettier",
                    "kind": "formatter",
                    "cmd": ["prettier", "--write"],
                    "files": js_files,
                    "available": bool(which("prettier")),
                    "reason": "javascript/ts/css files",
                }
            )
    if has_js and ("eslint" in pkg_txt or _exists(root, ".eslintrc", ".eslintrc.json", ".eslintrc.js", "eslint.config.js")):
        specs.append(
            {
                "name": "eslint-fix",
                "kind": "autofixer",
                "cmd": ["eslint", "--fix"],
                "files": _bucket_files(root, touched, {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"}),
                "available": bool(which("eslint")),
                "reason": "eslint config/dependency",
            }
        )
    if go_files or _exists(root, "go.mod"):
        specs.append(
            {
                "name": "gofmt",
                "kind": "formatter",
                "cmd": ["gofmt", "-w"],
                "files": go_files,
                "available": bool(which("gofmt")),
                "reason": "go files",
            }
        )
    if rs_files or _exists(root, "Cargo.toml"):
        specs.append(
            {
                "name": "cargo-fmt",
                "kind": "formatter",
                "cmd": ["cargo", "fmt"],
                "files": rs_files,
                "available": bool(which("cargo")),
                "reason": "rust crate",
            }
        )
    return specs


def _default_touched_files(project_root: str, runner: Callable[..., Any], which_fn: Callable[[str], str]) -> list[str]:
    git = which_fn("git")
    files: list[str] = []
    if git:
        for args in (["git", "status", "--porcelain"], ["git", "diff", "--name-only", "HEAD"]):
            with contextlib.suppress(Exception):
                rc, out, _err = _runner_result(runner(args, project_root, 20))
                if rc == 0:
                    for line in out.splitlines():
                        text = line.strip()
                        if not text:
                            continue
                        if args[1] == "status":
                            text = text[3:].strip() if len(text) > 3 else text
                            if " -> " in text:
                                text = text.split(" -> ", 1)[1]
                        text = text.strip('"')
                        ext = os.path.splitext(text)[1].lower()
                        if ext in _SOURCE_EXTS and text not in files:
                            files.append(text)
    if files:
        return sorted(files)
    found: list[str] = []
    for abs_dir, dirs, names in os.walk(project_root):
        dirs[:] = sorted(d for d in dirs if d.lower() not in _IGNORED_DIRS and not d.startswith("."))
        for n in sorted(names):
            if os.path.splitext(n)[1].lower() in _SOURCE_EXTS:
                rel = os.path.relpath(os.path.join(abs_dir, n), project_root).replace("\\", "/")
                found.append(rel)
        if len(found) >= 60:
            break
    return sorted(found)[:60]


def clean_debug_prints(
    project_root: str,
    touched_files: Iterable[str],
    *,
    dry_run: bool = False,
    apply: bool = True,
) -> dict[str, Any]:
    """Remove debug prints / breakpoints from touched files (line-based, safe on strings)."""
    root = str(project_root or "")
    removed: list[dict[str, Any]] = []
    changed: list[str] = []
    for raw in touched_files or []:
        rel = _rel(root, raw)
        if not rel:
            continue
        abs_p = os.path.join(root, rel)
        if not os.path.isfile(abs_p):
            continue
        if os.path.splitext(rel)[1].lower() not in _SOURCE_EXTS:
            continue
        try:
            with open(abs_p, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
        except Exception:
            continue
        keep: list[str] = []
        file_removed = 0
        for idx, line in enumerate(lines, 1):
            stripped = line.strip()
            do_remove = False
            if any(p.match(line) for p in _DEBUG_LINE_PATTERNS):
                do_remove = True
            else:
                m = _DEBUG_PRINT_RE.match(line)
                if m:
                    low = m.group(1).lower()
                    if any(tok in low for tok in _DEBUG_TOKENS) or stripped.endswith("# debug") or stripped.endswith("// debug"):
                        do_remove = True
            if do_remove:
                removed.append({"path": rel, "line": idx, "text": stripped[:200]})
                file_removed += 1
                continue
            keep.append(line)
        if file_removed and apply and not dry_run:
            try:
                with open(abs_p, "w", encoding="utf-8", newline="") as fh:
                    fh.writelines(keep)
                changed.append(rel)
            except Exception:
                pass
        elif file_removed:
            changed.append(rel)
    return {
        "removed_count": len(removed),
        "removed": removed[:80],
        "files_changed": sorted(set(changed)),
        "dry_run": bool(dry_run),
        "applied": bool(apply and not dry_run),
    }


def _python_export_errors(rel: str, text: str) -> list[str]:
    errors: list[str] = []
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return [f"{rel}: syntax error line {exc.lineno}: {exc.msg}"]
    all_names: list[str] | None = None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "__all__" and isinstance(node.value, (ast.List, ast.Tuple)):
                    vals: list[str] = []
                    for elt in node.value.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            vals.append(elt.value)
                    all_names = vals
    if all_names is None:
        return errors
    defined: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    defined.add(tgt.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            defined.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                defined.add(alias.asname or alias.name.split(".")[0])
    for name in all_names:
        if name not in defined:
            errors.append(f"{rel}: __all__ exports missing symbol {name!r}")
    return errors


def _js_export_errors(rel: str, text: str) -> list[str]:
    errors: list[str] = []
    for m in re.finditer(r"export\s*\{([^}]*)\}", text):
        names = [n.strip().split(" as ")[0].strip() for n in m.group(1).split(",") if n.strip()]
        for name in names:
            if not name:
                continue
            if not re.search(rf"(?:function|class|const|let|var)\s+{re.escape(name)}\b", text):
                errors.append(f"{rel}: export {name!r} has no declaration")
    return errors


def _i18n_section_keys(text: str, marker: str) -> set[str]:
    idx = text.find(marker)
    if idx < 0:
        return set()
    tail = text[idx:]
    end = tail.find("\n};")
    body = tail[: end if end > 0 else len(tail)]
    return set(re.findall(r"^  ([A-Za-z0-9_]+)\s*:", body, re.MULTILINE))


def check_export_i18n_parity(
    project_root: str,
    touched_files: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Export + i18n parity pre-verify checks (Python __all__, JS exports, locale key sets)."""
    root = str(project_root or "")
    export_errors: list[str] = []
    i18n_errors: list[str] = []
    checked: list[str] = []
    files = [_rel(root, f) for f in (touched_files or []) if _rel(root, f)]
    for rel in files:
        abs_p = os.path.join(root, rel)
        if not os.path.isfile(abs_p):
            continue
        ext = os.path.splitext(rel)[1].lower()
        if ext == ".py":
            checked.append(rel)
            with open(abs_p, "r", encoding="utf-8", errors="replace") as fh:
                export_errors.extend(_python_export_errors(rel, fh.read()))
        elif ext in (".js", ".mjs", ".cjs"):
            checked.append(rel)
            with open(abs_p, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            export_errors.extend(_js_export_errors(rel, text))
            if "const EN" in text or "const AR" in text:
                en = _i18n_section_keys(text, "const EN")
                ar = _i18n_section_keys(text, "const AR")
                if en or ar:
                    missing = sorted(en - ar)
                    extra = sorted(ar - en)
                    for key in missing:
                        i18n_errors.append(f"{rel}: EN section {key!r} missing in AR")
                    for key in extra:
                        i18n_errors.append(f"{rel}: AR section {key!r} missing in EN")
    # JSON locale bundles anywhere in the workspace (bounded walk)
    locale_dirs: dict[str, dict[str, set[str]]] = {}
    if root and os.path.isdir(root):
        for abs_dir, dirs, names in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d.lower() not in _IGNORED_DIRS and not d.startswith("."))
            base = os.path.basename(abs_dir).lower()
            if base not in ("locales", "i18n", "lang", "translations"):
                continue
            for n in sorted(names):
                if not n.lower().endswith(".json"):
                    continue
                fp = os.path.join(abs_dir, n)
                with contextlib.suppress(Exception):
                    data = json.loads(open(fp, "r", encoding="utf-8").read())
                    if not isinstance(data, dict):
                        continue
                    flat: set[str] = set()

                    def _walk(obj: Any, prefix: str = "") -> None:
                        if isinstance(obj, dict):
                            for k, v in obj.items():
                                key = f"{prefix}.{k}" if prefix else str(k)
                                if isinstance(v, dict):
                                    _walk(v, key)
                                else:
                                    flat.add(key)

                    _walk(data)
                    locale_dirs.setdefault(abs_dir, {})[os.path.splitext(n)[0]] = flat
    for d, bundles in sorted(locale_dirs.items()):
        if len(bundles) < 2:
            continue
        base_locale = sorted(bundles)[0]
        base_keys = bundles[base_locale]
        for loc in sorted(bundles)[1:]:
            missing = sorted(base_keys - bundles[loc])
            extra = sorted(bundles[loc] - base_keys)
            rel_d = _rel(root, d) or d
            for key in missing[:20]:
                i18n_errors.append(f"{rel_d}: {loc}.json missing key {key!r} (present in {base_locale}.json)")
            for key in extra[:20]:
                i18n_errors.append(f"{rel_d}: {loc}.json has extra key {key!r} (absent from {base_locale}.json)")
    return {
        "ok": not export_errors and not i18n_errors,
        "checked_files": checked,
        "export_errors": export_errors,
        "i18n_errors": i18n_errors,
        "error_count": len(export_errors) + len(i18n_errors),
    }


def run_chore_sweep(
    project_root: str,
    touched_files: Iterable[str] | None = None,
    *,
    dry_run: bool = False,
    runner: Callable[..., Any] | None = None,
    which_fn: Callable[[str], str] | None = None,
    timeout: int = 60,
    clean_debug: bool = True,
    check_parity: bool = True,
    extra_tools: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Pre-verify `@chore` sweep: formatters/autofixers on touched files, debug cleanup, parity."""
    root = str(project_root or "").strip()
    run = runner or _default_runner
    which = which_fn or _which_default
    if not root or not os.path.isdir(root):
        return {"ok": False, "error": "project_root is not a directory", "ran": [], "skipped": [], "summary": "no project"}
    touched = list(touched_files) if touched_files is not None else _default_touched_files(root, run, which)
    touched = [r for r in (_rel(root, f) for f in touched) if r]
    specs = detect_formatters(root, touched, which_fn=which)
    for extra in extra_tools or []:
        if isinstance(extra, Mapping):
            specs.append(dict(extra))
    ran: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    planned: list[dict[str, Any]] = []
    for spec in specs:
        name = str(spec.get("name") or "")
        files = [str(f) for f in (spec.get("files") or []) if str(f or "").strip()]
        if not files:
            skipped.append({"tool": name, "reason": "no touched files for this tool"})
            continue
        if not spec.get("available"):
            skipped.append({"tool": name, "reason": "tool not installed/detected"})
            continue
        cmd = [*list(spec.get("cmd") or []), *files]
        entry = {"tool": name, "cmd": cmd, "files": files}
        if dry_run:
            planned.append(entry)
            continue
        try:
            rc, out, err = _runner_result(run(cmd, root, timeout))
        except Exception as exc:
            rc, out, err = 1, "", str(exc)
        ran.append(
            {
                "tool": name,
                "cmd": cmd,
                "ok": rc == 0,
                "returncode": rc,
                "stdout_tail": out[-500:],
                "stderr_tail": err[-500:],
            }
        )
    debug_report = clean_debug_prints(root, touched, dry_run=dry_run) if clean_debug else {"removed_count": 0, "removed": [], "files_changed": []}
    parity = check_export_i18n_parity(root, touched) if check_parity else {"ok": True, "export_errors": [], "i18n_errors": [], "checked_files": []}
    changed = sorted(set(debug_report.get("files_changed") or []))
    lint_ok = all(bool(r.get("ok")) for r in ran)
    summary_bits = [
        f"touched={len(touched)}",
        f"formatters_run={len(ran)}",
        f"skipped={len(skipped)}",
        f"planned={len(planned)}",
        f"debug_prints_removed={int(debug_report.get('removed_count') or 0)}",
        f"parity={'ok' if parity.get('ok') else 'failed'}",
    ]
    return {
        "ok": bool(lint_ok and parity.get("ok")),
        "project_root": root,
        "touched_files": touched,
        "dry_run": bool(dry_run),
        "ran": ran,
        "skipped": skipped,
        "planned": planned,
        "debug_cleanup": debug_report,
        "parity": parity,
        "changed_files": changed,
        "summary": "; ".join(summary_bits),
    }


#: Post-wave sweep alias.
run_chore = run_chore_sweep
run_post_wave_chore = run_chore_sweep


# ── /swarm chore <mode> maintenance lanes ───────────────────────────────────


def _chore_plan(mode: str, project_root: str) -> dict[str, Any]:
    root = str(project_root or "")
    if mode == "deps-upgrade":
        commands: list[list[str]] = []
        if _exists(root, "requirements.txt", "pyproject.toml", "setup.cfg"):
            commands.append(["python", "-m", "pip", "list", "--outdated"])
        if _exists(root, "package.json"):
            commands.append(["npm", "outdated"])
        if _exists(root, "Cargo.toml"):
            commands.append(["cargo", "outdated"])
        return {
            "title": "Dependency upgrade audit",
            "commands": commands,
            "steps": [
                "Review outdated direct dependencies and pin compatible upgrades.",
                "Run the full verification suite before committing lockfile changes.",
            ],
        }
    if mode == "dead-code-prune":
        candidates: list[str] = []
        if root and os.path.isdir(root):
            for abs_dir, dirs, names in os.walk(root):
                dirs[:] = sorted(d for d in dirs if d.lower() not in _IGNORED_DIRS and not d.startswith("."))
                for n in sorted(names):
                    if not n.endswith(".py"):
                        continue
                    rel = os.path.relpath(os.path.join(abs_dir, n), root).replace("\\", "/")
                    if n.startswith("test_"):
                        continue
                    with contextlib.suppress(Exception):
                        tree = ast.parse(open(os.path.join(abs_dir, n), "r", encoding="utf-8", errors="replace").read())
                        for node in tree.body:
                            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("_") and not node.name.startswith("__"):
                                if len(candidates) < 40:
                                    candidates.append(f"{rel}:{node.name}")
                if len(candidates) >= 40:
                    break
        return {
            "title": "Dead-code prune audit",
            "commands": [],
            "candidates": candidates,
            "steps": ["Confirm each candidate has zero callers/tests before removal.", "Remove only private helpers proven unused; keep public API."],
        }
    if mode == "lint-debt":
        return {
            "title": "Lint-debt audit",
            "commands": [["ruff", "check"], ["ruff", "format", "--check"], ["eslint", "."]],
            "steps": ["Run detected lint tools, triage by rule, fix the highest-signal rule family first."],
        }
    if mode == "docs-sync":
        missing_docs: list[str] = []
        for name, doc in (("README.md", "README.md"), ("package.json", "README.md"), ("pyproject.toml", "README.md")):
            if _exists(root, name) and not os.path.isfile(os.path.join(root, doc)):
                missing_docs.append(doc)
        return {
            "title": "Docs sync audit",
            "commands": [],
            "missing_docs": missing_docs,
            "steps": [
                "Update README/ARCHITECTURE/ROADMAP for changed public surfaces.",
                "Verify schema/version claims against source; fix stale references.",
            ],
        }
    if mode == "changelog-prep":
        return {
            "title": "Changelog prep",
            "commands": [["git", "log", "--oneline", "-30"]],
            "steps": [
                "Collect landed commits since the last tag.",
                "Group by feature/fix/docs and draft the next release section.",
            ],
        }
    return {"title": f"Chore {mode}", "commands": [], "steps": []}


def chore_mode(
    mode: str,
    project_root: str,
    *,
    dry_run: bool = True,
    runner: Callable[..., Any] | None = None,
    which_fn: Callable[[str], str] | None = None,
    timeout: int = 60,
) -> dict[str, Any]:
    """Run one ``/swarm chore <mode>`` lane and return a structured report."""
    m = str(mode or "").strip().lower().replace("_", "-")
    if m not in CHORE_MODES:
        return {"ok": False, "error": f"unknown chore mode {mode!r}", "modes": list(CHORE_MODES)}
    root = str(project_root or "").strip()
    plan = _chore_plan(m, root)
    run = runner or _default_runner
    which = which_fn or _which_default
    executed: list[dict[str, Any]] = []
    for cmd in plan.get("commands") or []:
        tool = str(cmd[0] if cmd else "")
        if not which(tool):
            executed.append({"cmd": cmd, "skipped": True, "reason": f"{tool} not installed"})
            continue
        if dry_run:
            executed.append({"cmd": cmd, "planned": True})
            continue
        rc, out, err = _runner_result(run(cmd, root, timeout))
        executed.append({"cmd": cmd, "ok": rc == 0, "returncode": rc, "stdout_tail": out[-800:], "stderr_tail": err[-400:]})
    changed: list[str] = []
    if m == "lint-debt" and not dry_run:
        # `ruff check` is advisory; do not auto-format in lint-debt mode.
        pass
    lines = [f"Chore · {m} — {plan.get('title')}", f"  project: {root or '(none)'} · dry_run={bool(dry_run)}"]
    for step in plan.get("steps") or []:
        lines.append(f"  · {step}")
    for cand in (plan.get("candidates") or [])[:10]:
        lines.append(f"  candidate: {cand}")
    for ex in executed[:10]:
        if ex.get("skipped"):
            lines.append(f"  - skipped {ex.get('cmd')}: {ex.get('reason')}")
        elif ex.get("planned"):
            lines.append(f"  → would run: {' '.join(str(x) for x in ex.get('cmd') or [])}")
        else:
            lines.append(f"  {'✓' if ex.get('ok') else '✗'} {' '.join(str(x) for x in ex.get('cmd') or [])}")
    return {
        "ok": True,
        "mode": m,
        "title": plan.get("title") or m,
        "project_root": root,
        "dry_run": bool(dry_run),
        "plan": plan,
        "commands": executed,
        "changed_files": changed,
        "text": "\n".join(lines),
    }


def chore_usage() -> str:
    return (
        "Usage: /swarm chore <mode> [--apply]\n"
        "  modes: " + " | ".join(CHORE_MODES) + "\n"
        "  default is a dry-run plan; pass --apply to execute detected commands."
    )


__all__ = [
    "CHORE_MODES",
    "check_export_i18n_parity",
    "chore_mode",
    "chore_usage",
    "clean_debug_prints",
    "detect_formatters",
    "run_chore",
    "run_chore_sweep",
    "run_post_wave_chore",
]

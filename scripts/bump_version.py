#!/usr/bin/env python3
"""Single-source version manager and lockstep gate for hermes-swarm.

Canonical source of truth: root ``plugin.yaml`` (pre-1.0 semver ``0.<minor>.<patch>``).

Usage::

    python scripts/bump_version.py --patch            # 0.31.0 -> 0.31.1
    python scripts/bump_version.py --minor            # 0.31.0 -> 0.32.0
    python scripts/bump_version.py --set 0.31.2       # validate & set exact 0.X.Y
    python scripts/bump_version.py --sync             # re-sync all derived carriers from plugin.yaml
    python scripts/bump_version.py --check            # CI gate: exit 0 if aligned, 1 on drift
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST = REPO_ROOT / "plugin.yaml"
PYPROJECT = REPO_ROOT / "pyproject.toml"
DESKTOP_BUILD = REPO_ROOT / "desktop-src" / "build.mjs"
DESKTOP_BUNDLE = REPO_ROOT / "desktop" / "plugin.js"
README_MD = REPO_ROOT / "README.md"
SUPPORT_MATRIX_MD = REPO_ROOT / "docs" / "SUPPORT-MATRIX.md"
VERIFY_DOC_TRUTH = REPO_ROOT / "scripts" / "verify_doc_truth.py"
SKILLS = (
    REPO_ROOT / "skills" / "swarm" / "SKILL.md",
    REPO_ROOT / "skills" / "swarm-cooperation" / "SKILL.md",
)

PRE1_SEMVER_RE = re.compile(r"^0\.(\d+)\.(\d+)$")
ANY_SEMVER_LITERAL_RE = re.compile(r"^\d+\.\d+\.\d+$")
YAML_VERSION_RE = re.compile(r'^(version:\s*)["\']?([^"\'\r\n#]+)["\']?', re.MULTILINE)
TOML_VERSION_RE = re.compile(r'^(version\s*=\s*)["\']([^"\']+)["\']', re.MULTILINE)
BUNDLE_VERSION_RE = re.compile(r"PLUGIN_VERSION_FALLBACK\s*=\s*['\"]([^'\"]+)['\"]")
README_VERSION_RE = re.compile(r"(`plugin\.yaml` at the repository root is canonical \(`)([0-9]+\.[0-9]+\.[0-9]+)(`\)\.)")
SUPPORT_MATRIX_TREE_RE = re.compile(r"(\*\*Current tree:\s*`)([0-9]+\.[0-9]+\.[0-9]+)(`\s+in development\*\*)")
SUPPORT_MATRIX_BUILD_RE = re.compile(r"(`node desktop-src/build\.mjs` → `v)([0-9]+\.[0-9]+\.[0-9]+)(`)")

_SKIP_DIRS = frozenset(
    {
        ".git",
        "__pycache__",
        ".pytest_cache",
        "node_modules",
        "tests",
        "scripts",
        "docs",
        "desktop",
        "desktop-src",
        ".venv",
        ".venv311",
        ".venv-check",
    }
)


def _read_canonical(manifest: Path = MANIFEST) -> str:
    text = manifest.read_text(encoding="utf-8")
    match = YAML_VERSION_RE.search(text)
    if not match:
        raise SystemExit(f"bump_version: no version field found in {manifest}")
    ver = match.group(2).strip()
    if not PRE1_SEMVER_RE.match(ver):
        raise SystemExit(f"bump_version: canonical version {ver!r} violates pre-1.0 semver 0.<minor>.<patch>")
    return ver


def _catalog_draft(version: str) -> Path:
    minor = version.split(".")[1]
    return REPO_ROOT / "docs" / f"v{minor}" / "plugin-catalog-entry.yaml"


def _set_yaml_version(path: Path, version: str) -> bool:
    text = path.read_text(encoding="utf-8")
    new_text, count = YAML_VERSION_RE.subn(rf'\g<1>"{version}"', text, count=1)
    if count != 1:
        raise SystemExit(f"bump_version: could not update version in {path}")
    if new_text != text:
        path.write_text(new_text, encoding="utf-8")
        return True
    return False


def _set_toml_version(path: Path, version: str) -> bool:
    text = path.read_text(encoding="utf-8")
    new_text, count = TOML_VERSION_RE.subn(rf'\g<1>"{version}"', text, count=1)
    if count != 1:
        raise SystemExit(f"bump_version: could not update version in {path}")
    if new_text != text:
        path.write_text(new_text, encoding="utf-8")
        return True
    return False


def _runtime_py_files(root: Path = REPO_ROOT) -> list[Path]:
    files: list[Path] = []
    for path in sorted(root.rglob("*.py")):
        rel_parts = path.relative_to(root).parts
        if any(
            part in _SKIP_DIRS or part.startswith("pytest-of-") or part.startswith("swarm-golden-repo-")
            for part in rel_parts
        ):
            continue
        files.append(path)
    return files


def _set_doc_pattern(path: Path, pattern: re.Pattern[str], version: str) -> bool:
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    new_text, count = pattern.subn(rf"\g<1>{version}\g<3>", text, count=1)
    if count and new_text != text:
        path.write_text(new_text, encoding="utf-8")
        return True
    return False


def _is_version_target_name(name: str) -> bool:
    return bool(re.search(r"version", name, re.IGNORECASE))


def _ast_hardcoded_semver_violations(root: Path = REPO_ROOT) -> list[str]:
    """Flag hardcoded X.Y.Z string literals assigned to *version* targets, dicts, or readers."""
    violations: list[str] = []
    for path in _runtime_py_files(root):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        except SyntaxError as exc:
            violations.append(f"{path.relative_to(root).as_posix()}: SyntaxError: {exc}")
            continue
        rel = path.relative_to(root).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                targets = {t.id for t in node.targets if isinstance(t, ast.Name)}
                if any(_is_version_target_name(t) for t in targets):
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        val = node.value.value.strip()
                        if ANY_SEMVER_LITERAL_RE.match(val):
                            violations.append(f"{rel}:{node.lineno}: hardcoded version literal {val!r}")
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if _is_version_target_name(node.target.id):
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        val = node.value.value.strip()
                        if ANY_SEMVER_LITERAL_RE.match(val):
                            violations.append(f"{rel}:{node.lineno}: hardcoded annotated version literal {val!r}")
            elif isinstance(node, ast.Dict):
                for key, val_node in zip(node.keys, node.values):
                    if (
                        isinstance(key, ast.Constant)
                        and isinstance(key.value, str)
                        and key.value.lower() == "version"
                        and isinstance(val_node, ast.Constant)
                        and isinstance(val_node.value, str)
                    ):
                        val = val_node.value.strip()
                        if ANY_SEMVER_LITERAL_RE.match(val):
                            violations.append(f"{rel}:{node.lineno}: hardcoded dict version literal {val!r}")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and "version" in node.name.lower():
                for default in (*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)):
                    if isinstance(default, ast.Constant) and isinstance(default.value, str):
                        val = default.value.strip()
                        if ANY_SEMVER_LITERAL_RE.match(val):
                            violations.append(f"{rel}:{node.lineno}: hardcoded version default {val!r} in {node.name}()")
            elif isinstance(node, ast.Call):
                fn = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                if fn in {"_read_manifest_version", "_read_plugin_yaml_version", "_policy_config_value"}:
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            val = arg.value.strip()
                            if ANY_SEMVER_LITERAL_RE.match(val):
                                violations.append(f"{rel}:{node.lineno}: hardcoded version fallback {val!r} in {fn}()")
                elif fn == "get" and len(node.args) >= 2:
                    key_arg, default_arg = node.args[0], node.args[1]
                    if (
                        isinstance(key_arg, ast.Constant)
                        and isinstance(key_arg.value, str)
                        and key_arg.value.lower() == "version"
                        and isinstance(default_arg, ast.Constant)
                        and isinstance(default_arg.value, str)
                    ):
                        val = default_arg.value.strip()
                        if ANY_SEMVER_LITERAL_RE.match(val):
                            violations.append(f"{rel}:{node.lineno}: hardcoded .get('version', {val!r}) fallback")
    return violations


def _check_all(root: Path = REPO_ROOT) -> list[str]:
    problems: list[str] = []
    manifest = root / "plugin.yaml"
    ver = _read_canonical(manifest)

    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        m = TOML_VERSION_RE.search(pyproject.read_text(encoding="utf-8"))
        actual = m.group(2).strip() if m else ""
        if actual != ver:
            problems.append(f"pyproject.toml: {actual!r} != plugin.yaml {ver!r}")
    else:
        problems.append("missing pyproject.toml at repo root")

    for skill in (root / "skills" / "swarm" / "SKILL.md", root / "skills" / "swarm-cooperation" / "SKILL.md"):
        if not skill.is_file():
            problems.append(f"missing {skill.relative_to(root).as_posix()}")
            continue
        m = YAML_VERSION_RE.search(skill.read_text(encoding="utf-8"))
        actual = m.group(2).strip() if m else ""
        if actual != ver:
            problems.append(f"{skill.relative_to(root).as_posix()}: {actual!r} != plugin.yaml {ver!r}")

    bundle = root / "desktop" / "plugin.js"
    if bundle.is_file():
        m = BUNDLE_VERSION_RE.search(bundle.read_text(encoding="utf-8"))
        actual = m.group(1).strip() if m else ""
        if actual != ver:
            problems.append(f"desktop/plugin.js: PLUGIN_VERSION_FALLBACK={actual!r} != plugin.yaml {ver!r}")
    else:
        problems.append("missing desktop/plugin.js")

    catalog = root / "docs" / f"v{ver.split('.')[1]}" / "plugin-catalog-entry.yaml"
    if catalog.is_file():
        m = YAML_VERSION_RE.search(catalog.read_text(encoding="utf-8"))
        actual = m.group(2).strip() if m else ""
        if actual != ver:
            problems.append(f"{catalog.relative_to(root).as_posix()}: {actual!r} != plugin.yaml {ver!r}")

    for doc_rel, patterns in (
        ("README.md", (README_VERSION_RE,)),
        ("docs/SUPPORT-MATRIX.md", (SUPPORT_MATRIX_TREE_RE, SUPPORT_MATRIX_BUILD_RE)),
    ):
        doc_path = root / doc_rel
        if not doc_path.is_file():
            continue
        doc_text = doc_path.read_text(encoding="utf-8")
        if ver not in doc_text:
            problems.append(f"{doc_rel}: does not mention canonical version {ver!r}")
        for pat in patterns:
            dm = pat.search(doc_text)
            if dm and dm.group(2).strip() != ver:
                problems.append(f"{doc_rel}: version marker {dm.group(2)!r} != plugin.yaml {ver!r}")

    for stray in (
        root / "desktop" / ".hermes-package.json",
        root / "desktop-src" / ".hermes-package.json",
        root / "package.json",
    ):
        if stray.exists():
            problems.append(f"forbidden file present: {stray.relative_to(root).as_posix()}")

    problems.extend(_ast_hardcoded_semver_violations(root))
    return problems


def _sync_all(version: str, *, rebuild: bool = True, write_docs: bool = True) -> None:
    _set_yaml_version(MANIFEST, version)
    _set_toml_version(PYPROJECT, version)
    for skill in SKILLS:
        if skill.is_file():
            _set_yaml_version(skill, version)
    catalog = _catalog_draft(version)
    if catalog.is_file():
        _set_yaml_version(catalog, version)
    _set_doc_pattern(README_MD, README_VERSION_RE, version)
    _set_doc_pattern(SUPPORT_MATRIX_MD, SUPPORT_MATRIX_TREE_RE, version)
    _set_doc_pattern(SUPPORT_MATRIX_MD, SUPPORT_MATRIX_BUILD_RE, version)

    nt_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if (os.name == "nt" and getattr(subprocess, "CREATE_NO_WINDOW", 0)) else {}
    if rebuild and DESKTOP_BUILD.is_file():
        node = shutil.which("node")
        if not node:
            raise SystemExit("bump_version: node is required to rebuild desktop/plugin.js")
        res = subprocess.run([node, str(DESKTOP_BUILD)], cwd=str(REPO_ROOT), check=False, **nt_kw)
        if res.returncode != 0:
            raise SystemExit(f"bump_version: desktop-src/build.mjs failed (exit {res.returncode})")

    if write_docs and VERIFY_DOC_TRUTH.is_file():
        doc_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        res = subprocess.run(
            [sys.executable, str(VERIFY_DOC_TRUTH), "--write"],
            cwd=str(REPO_ROOT),
            env=doc_env,
            check=False,
            **nt_kw,
        )
        if res.returncode != 0:
            raise SystemExit(f"bump_version: verify_doc_truth.py --write failed (exit {res.returncode})")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        rec = getattr(stream, "reconfigure", None)
        if callable(rec):
            try:
                rec(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--patch", action="store_true", help="Bump patch octet (0.X.Y -> 0.X.Y+1)")
    group.add_argument("--minor", action="store_true", help="Bump minor octet (0.X.Y -> 0.X+1.0)")
    group.add_argument("--set", dest="exact", metavar="0.X.Y", help="Set exact pre-1.0 semver")
    group.add_argument("--sync", action="store_true", help="Re-sync all carriers from plugin.yaml")
    group.add_argument("--check", action="store_true", help="Read-only lockstep + AST literal check")
    parser.add_argument("--no-build", action="store_true", help="Skip desktop-src/build.mjs rebuild")
    parser.add_argument("--no-docs", action="store_true", help="Skip verify_doc_truth.py --write")
    args = parser.parse_args(argv)

    if args.check:
        problems = _check_all(REPO_ROOT)
        if problems:
            print("bump_version --check: FAILED", file=sys.stderr)
            for item in problems:
                print(f"  - {item}", file=sys.stderr)
            return 1
        print(f"bump_version --check: OK (all carriers aligned at {_read_canonical(MANIFEST)})")
        return 0

    current = _read_canonical(MANIFEST)
    m = PRE1_SEMVER_RE.match(current)
    assert m is not None
    minor, patch = int(m.group(1)), int(m.group(2))

    if args.patch:
        target = f"0.{minor}.{patch + 1}"
    elif args.minor:
        target = f"0.{minor + 1}.0"
    elif args.exact:
        target = args.exact.strip().lstrip("v")
        if not PRE1_SEMVER_RE.match(target):
            print(f"bump_version: refused non pre-1.0 semver {args.exact!r} (expected 0.<minor>.<patch>)", file=sys.stderr)
            return 1
    else:
        target = current

    _sync_all(target, rebuild=not args.no_build, write_docs=not args.no_docs)
    problems = _check_all(REPO_ROOT)
    if problems:
        print("bump_version: post-sync check FAILED", file=sys.stderr)
        for item in problems:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print(f"bump_version: OK ({current} -> {target})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

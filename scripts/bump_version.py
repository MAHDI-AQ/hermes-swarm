#!/usr/bin/env python3
"""Single-source SemVer version manager and lockstep gate for hermes-swarm.

Canonical source of truth: root ``plugin.yaml`` (standard ``X.Y.Z`` SemVer).

Usage::

    python scripts/bump_version.py --patch            # 1.0.0 -> 1.0.1
    python scripts/bump_version.py --minor            # 1.0.0 -> 1.1.0
    python scripts/bump_version.py --major            # 1.0.0 -> 2.0.0
    python scripts/bump_version.py --set 1.0.0        # validate & set exact X.Y.Z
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
SECURITY_MD = REPO_ROOT / "SECURITY.md"
CATALOG_YAML = REPO_ROOT / "docs" / "plugin-catalog-hermes-swarm.yaml"
SKILL_MD = REPO_ROOT / "skills" / "swarm" / "SKILL.md"
VERIFY_DOC_TRUTH = REPO_ROOT / "scripts" / "verify_doc_truth.py"

SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
YAML_VERSION_RE = re.compile(r'^(version:\s*)["\']?([^"\'\r\n#]+)["\']?', re.MULTILINE)
TOML_VERSION_RE = re.compile(r'^(version\s*=\s*)["\']([^"\']+)["\']', re.MULTILINE)
BUNDLE_VERSION_RE = re.compile(r"PLUGIN_VERSION_FALLBACK\s*=\s*['\"]([^'\"]+)['\"]")
README_BADGE_RE = re.compile(r"(\[!\[Version )([0-9]+\.[0-9]+\.[0-9]+)(\]\(https://img\.shields\.io/badge/version-)([0-9]+\.[0-9]+\.[0-9]+)(-[^)]+\))")
README_CANONICAL_RE = re.compile(r"(Canonical version in `plugin\.yaml`: `)([0-9]+\.[0-9]+\.[0-9]+)(`\.)")
SECURITY_CANONICAL_RE = re.compile(r"(The canonical source version in `plugin\.yaml` is `)([0-9]+\.[0-9]+\.[0-9]+)(`\.)")

_SKIP_DIRS = frozenset(
    {
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "node_modules",
        "tests",
        "scripts",
        "docs",
        "desktop",
        "desktop-src",
        ".swarm",
        ".worktrees",
        ".venv",
        "venv",
    }
)


def _read_canonical(manifest: Path = MANIFEST) -> str:
    if not manifest.is_file():
        raise SystemExit(f"bump_version: missing manifest {manifest}")
    text = manifest.read_text(encoding="utf-8")
    match = YAML_VERSION_RE.search(text)
    if not match:
        raise SystemExit(f"bump_version: no version field found in {manifest}")
    ver = match.group(2).strip()
    if not SEMVER_RE.match(ver):
        raise SystemExit(f"bump_version: canonical version {ver!r} is not valid X.Y.Z semver")
    return ver


def _set_yaml_version(path: Path, version: str) -> bool:
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    new_text, count = YAML_VERSION_RE.subn(rf'\g<1>"{version}"', text, count=1)
    if count != 1:
        return False
    if new_text != text:
        path.write_text(new_text, encoding="utf-8", newline="\n")
        return True
    return False


def _set_toml_version(path: Path, version: str) -> bool:
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    new_text, count = TOML_VERSION_RE.subn(rf'\g<1>"{version}"', text, count=1)
    if count != 1:
        raise SystemExit(f"bump_version: could not update version in {path}")
    if new_text != text:
        path.write_text(new_text, encoding="utf-8", newline="\n")
        return True
    return False


def _set_readme_version(path: Path, version: str) -> bool:
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    updated = README_BADGE_RE.sub(rf"\g<1>{version}\g<3>{version}\g<5>", text, count=1)
    updated = README_CANONICAL_RE.sub(rf"\g<1>{version}\g<3>", updated, count=1)
    if updated != text:
        path.write_text(updated, encoding="utf-8", newline="\n")
        return True
    return False


def _set_doc_pattern(path: Path, pattern: re.Pattern[str], version: str) -> bool:
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    new_text, count = pattern.subn(rf"\g<1>{version}\g<3>", text, count=1)
    if count and new_text != text:
        path.write_text(new_text, encoding="utf-8", newline="\n")
        return True
    return False


def _runtime_py_files(root: Path = REPO_ROOT) -> list[Path]:
    files: list[Path] = []
    for path in sorted(root.rglob("*.py")):
        rel_parts = path.relative_to(root).parts
        if any(
            part in _SKIP_DIRS
            or part.startswith(".venv")
            or part.startswith("pytest-of-")
            or part.startswith(".pytest-of-")
            for part in rel_parts
        ):
            continue
        files.append(path)
    return files


def _is_version_target_name(name: str) -> bool:
    return bool(re.search(r"version", name, re.IGNORECASE))


def _ast_hardcoded_semver_violations(root: Path = REPO_ROOT) -> list[str]:
    """Flag hardcoded X.Y.Z string literals assigned to *version* targets or dicts."""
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
                        if SEMVER_RE.match(val):
                            violations.append(f"{rel}:{node.lineno}: hardcoded version literal {val!r}")
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if _is_version_target_name(node.target.id):
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        val = node.value.value.strip()
                        if SEMVER_RE.match(val):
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
                        if SEMVER_RE.match(val):
                            violations.append(f"{rel}:{node.lineno}: hardcoded dict version literal {val!r}")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and "version" in node.name.lower():
                for default in (*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)):
                    if isinstance(default, ast.Constant) and isinstance(default.value, str):
                        val = default.value.strip()
                        if SEMVER_RE.match(val):
                            violations.append(f"{rel}:{node.lineno}: hardcoded version default {val!r} in {node.name}()")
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

    skill = root / "skills" / "swarm" / "SKILL.md"
    if skill.is_file():
        m = YAML_VERSION_RE.search(skill.read_text(encoding="utf-8"))
        if m:
            actual = m.group(2).strip()
            if actual != ver:
                problems.append(f"skills/swarm/SKILL.md: {actual!r} != plugin.yaml {ver!r}")

    bundle = root / "desktop" / "plugin.js"
    if bundle.is_file():
        m = BUNDLE_VERSION_RE.search(bundle.read_text(encoding="utf-8"))
        actual = m.group(1).strip() if m else ""
        if actual != ver:
            problems.append(f"desktop/plugin.js: PLUGIN_VERSION_FALLBACK={actual!r} != plugin.yaml {ver!r}")
    else:
        problems.append("missing desktop/plugin.js")

    catalog = root / "docs" / "plugin-catalog-hermes-swarm.yaml"
    if catalog.is_file():
        m = YAML_VERSION_RE.search(catalog.read_text(encoding="utf-8"))
        actual = m.group(2).strip() if m else ""
        if actual != ver:
            problems.append(f"docs/plugin-catalog-hermes-swarm.yaml: {actual!r} != plugin.yaml {ver!r}")
    else:
        problems.append("missing docs/plugin-catalog-hermes-swarm.yaml")

    readme = root / "README.md"
    if readme.is_file():
        readme_text = readme.read_text(encoding="utf-8")
        if ver not in readme_text:
            problems.append(f"README.md: does not mention canonical version {ver!r}")
        bm = README_BADGE_RE.search(readme_text)
        if bm and (bm.group(2) != ver or bm.group(4) != ver):
            problems.append(f"README.md: version badge {bm.group(2)!r}/{bm.group(4)!r} != plugin.yaml {ver!r}")
        cm = README_CANONICAL_RE.search(readme_text)
        if cm and cm.group(2) != ver:
            problems.append(f"README.md: canonical marker {cm.group(2)!r} != plugin.yaml {ver!r}")
    else:
        problems.append("missing README.md")

    security = root / "SECURITY.md"
    if security.is_file():
        sec_text = security.read_text(encoding="utf-8")
        sm = SECURITY_CANONICAL_RE.search(sec_text)
        if sm and sm.group(2) != ver:
            problems.append(f"SECURITY.md: canonical marker {sm.group(2)!r} != plugin.yaml {ver!r}")

    for stray in (
        root / "desktop" / ".hermes-package.json",
        root / "desktop-src" / ".hermes-package.json",
        root / "package.json",
    ):
        if stray.exists():
            problems.append(f"forbidden file present: {stray.relative_to(root).as_posix()}")

    problems.extend(_ast_hardcoded_semver_violations(root))
    return problems


def _sync_all(version: str, *, rebuild: bool = True, check_docs: bool = True) -> None:
    if not _set_yaml_version(MANIFEST, version):
        if _read_canonical(MANIFEST) != version:
            raise SystemExit(f"bump_version: could not update {MANIFEST}")
    _set_toml_version(PYPROJECT, version)
    _set_yaml_version(SKILL_MD, version)
    _set_yaml_version(CATALOG_YAML, version)
    _set_readme_version(README_MD, version)
    _set_doc_pattern(SECURITY_MD, SECURITY_CANONICAL_RE, version)

    nt_kw: dict[str, object] = {}
    if os.name == "nt":
        cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if cf:
            nt_kw["creationflags"] = cf

    if rebuild and DESKTOP_BUILD.is_file():
        node = shutil.which("node")
        if not node:
            raise SystemExit("bump_version: node is required to rebuild desktop/plugin.js")
        res = subprocess.run([node, str(DESKTOP_BUILD)], cwd=str(REPO_ROOT), check=False, timeout=120, **nt_kw)  # type: ignore[arg-type]
        if res.returncode != 0:
            raise SystemExit(f"bump_version: desktop-src/build.mjs failed (exit {res.returncode})")

    if check_docs and VERIFY_DOC_TRUTH.is_file():
        doc_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        res = subprocess.run(
            [sys.executable, str(VERIFY_DOC_TRUTH)],
            cwd=str(REPO_ROOT),
            env=doc_env,
            check=False,
            timeout=120,
            **nt_kw,  # type: ignore[arg-type]
        )
        if res.returncode != 0:
            raise SystemExit(f"bump_version: verify_doc_truth.py failed (exit {res.returncode})")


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
    group.add_argument("--patch", action="store_true", help="Bump patch octet (X.Y.Z -> X.Y.Z+1)")
    group.add_argument("--minor", action="store_true", help="Bump minor octet (X.Y.Z -> X.Y+1.0)")
    group.add_argument("--major", action="store_true", help="Bump major octet (X.Y.Z -> X+1.0.0)")
    group.add_argument("--set", dest="exact", metavar="X.Y.Z", help="Set exact SemVer version")
    group.add_argument("--sync", action="store_true", help="Re-sync all derived carriers from plugin.yaml")
    group.add_argument("--check", action="store_true", help="Read-only lockstep + AST literal check")
    parser.add_argument("--no-build", action="store_true", help="Skip desktop-src/build.mjs rebuild")
    parser.add_argument("--no-docs", action="store_true", help="Skip verify_doc_truth.py verification")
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
    m = SEMVER_RE.match(current)
    assert m is not None
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))

    if args.patch:
        target = f"{major}.{minor}.{patch + 1}"
    elif args.minor:
        target = f"{major}.{minor + 1}.0"
    elif args.major:
        target = f"{major + 1}.0.0"
    elif args.exact:
        target = args.exact.strip().lstrip("v")
        if not SEMVER_RE.match(target):
            print(f"bump_version: invalid semver {args.exact!r} (expected X.Y.Z)", file=sys.stderr)
            return 1
    else:
        target = current

    _sync_all(target, rebuild=not args.no_build, check_docs=not args.no_docs)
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

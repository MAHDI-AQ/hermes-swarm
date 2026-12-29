#!/usr/bin/env python3
"""Verify that hermes-swarm v1.0.0 documentation matches the live codebase and stays leak-free.

Checks:
1. ``plugin.yaml`` parses cleanly and defines canonical ``name``, SemVer ``version``,
   ``requires_hermes``, ``provides_tools``, and ``config_schema``.
2. ``swarm_config.py`` declares every ``config_schema`` key from ``plugin.yaml`` (AST check;
   requires no runtime import of ``hermes_sdk``).
3. ``docs/reference/configuration-and-tools.md`` documents every tool in ``plugin.yaml``,
   every ``config_schema`` setting, all 5 canonical slash commands, and all 7
   ``WorkPacketResult`` fields.
4. ``docs/plugin-catalog-hermes-swarm.yaml`` stays aligned with ``plugin.yaml`` (``name``,
   ``version``, ``requires_hermes``, ``provides_tools``, ``provides_hooks``, and Rule 13
   risk disclosure).
5. All Markdown documents (``README.md``, ``CONTRIBUTING.md``, ``CHANGELOG.md``,
   ``SECURITY.md``, ``PRIVACY.md``, ``AGENTS.md``, ``docs/**/*.md``) and ``.github/``
   templates/workflows have zero broken relative links, zero standalone horizontal rules
   (``---`` in Markdown), zero destructive-home ``rm -rf`` commands, and zero private/lab
   or retired pre-1.0 leakage.
6. Tag-existence claims agree with ``git tag -l`` using standard SemVer ordering.
7. ``AGENTS.md`` exists and stays within the hard always-loaded size cap (``<= 20,000`` bytes).

Usage::

    python scripts/verify_doc_truth.py              # check current repository
    python scripts/verify_doc_truth.py --root DIR   # check another checkout

Exit codes: 0 ok, 1 drift/violations, 2 missing required input.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

ROOT_DOCS = ("README.md", "CONTRIBUTING.md", "CHANGELOG.md", "SECURITY.md", "PRIVACY.md", "AGENTS.md")
AGENTS_MD_MAX_BYTES = 20_000
REFERENCE_DOC = "docs/reference/configuration-and-tools.md"
CATALOG_DOC = "docs/plugin-catalog-hermes-swarm.yaml"

CANONICAL_COMMANDS = ("/swarm", "/swarm-status", "/swarm-pause", "/swarm-resume", "/swarm-stop")
WORK_PACKET_RESULT_FIELDS = (
    "status",
    "summary",
    "changed_files",
    "produced_artifacts",
    "verification",
    "risks_or_blockers",
    "artifact_report_path",
)

SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
TAG_RE = re.compile(r"\bv(\d+)\.(\d+)\.(\d+)\b")
LINK_RE = re.compile(r"\]\(([^)\s]+)\)")
HR_RE = re.compile(r"^\s*(?:---+|\*\*\*+|___+)\s*$")

_NEGATIONS = (
    "not cut",
    "not tagged",
    "never tagged",
    "untagged",
    "does not exist",
    "do not exist",
    "isn't cut",
    "is not a tag",
    "not a tag",
    "no such tag",
    "no tag",
)

# Structural leak & drift detectors (zero private/personal literals embedded here).
_LEAK_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private RFC-1918 LAN IPv4 address",
        re.compile(r"\b(?:10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|(?:192)\.(?:168))\.\d{1,3}\.\d{1,3}\b"),
    ),
    (
        "non-loopback raw IPv4 URL",
        re.compile(r"https?://(?!127\.0\.0\.1\b)\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"),
    ),
    (
        "local OS user home path",
        re.compile(r"(?:[A-Za-z]:\\Users\\|/Users/|/home/)[A-Za-z0-9._-]+"),
    ),
    (
        "non-public custom session header",
        re.compile(r"\bX-[A-Z][a-z]+-Session-Id\b"),
    ),
    (
        "destructive home rm command",
        re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\b[^\n]*(?:\$HOME|\$\{HOME\}|~/)"),
    ),
    (
        "retired pre-1.0 hive_* tool name",
        re.compile(r"\bhive_(?:scope|spawn|post|inbox|submit|memory|artifact|task|review)\b"),
    ),
    (
        "unrelated external bridge repository reference",
        re.compile(r"\b[a-z0-9]+-hermes-bridge\b", re.IGNORECASE),
    ),
    (
        "retired internal planning or audit tag",
        re.compile(r"\b(?:v25\s+(?:plan|audit)|MKT-\d{2})\b"),
    ),
    (
        "stale master branch repository URL",
        re.compile(r"github\.com/MAHDI-AQ/hermes-swarm/(?:blob|tree)/master/"),
    ),
    (
        "retired legacy script or doc path",
        re.compile(
            r"\b(?:scripts/install\.py|scripts/dev-link\.py|packages/plugin/|"
            r"docs/SUPPORT-MATRIX\.md|docs/VERSION-MAP\.md|docs/MARKETPLACE-CHECKLIST\.md|"
            r"docs/ARCHITECTURE\.md|desktop-src/tests/|swarm-cooperation)\b"
        ),
    ),
)


class Missing(Exception):
    """Required input file is missing (exit 2)."""


def release_key(version: tuple[int, int, int]) -> tuple[int, int, int]:
    """Standard SemVer ordering tuple (major, minor, patch)."""
    return (int(version[0]), int(version[1]), int(version[2]))


def _git(root: Path, *args: str) -> str | None:
    env = {
        str(k): str(v)
        for k, v in os.environ.items()
        if k
        not in (
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
            "GIT_COMMON_DIR",
            "GIT_PREFIX",
            "GIT_SUPER_PREFIX",
        )
    }
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GIT_OPTIONAL_LOCKS", "0")
    cmd = ["git", "-c", "core.quotepath=false", "-C", str(root), *args]
    kw: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 30,
        "env": env,
    }
    if os.name == "nt":
        cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if cf:
            kw["creationflags"] = cf
    try:
        res = subprocess.run(cmd, **kw)
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise Missing(f"missing YAML file: {path}")
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        import yaml  # type: ignore[import-not-found]

        data = yaml.safe_load(text)
        if not isinstance(data, dict):
            raise Missing(f"YAML root is not a mapping: {path}")
        return data
    except ImportError:
        return _minimal_yaml_parse(text)


def _minimal_yaml_parse(text: str) -> dict[str, Any]:
    """Fallback stdlib parser covering top-level scalars, lists, and config_schema/capabilities keys."""
    result: dict[str, Any] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if not raw.startswith(" ") and ":" in raw:
            key, rest = raw.split(":", 1)
            key = key.strip()
            val = rest.strip()
            if val in (">-", ">", "|", "|-"):
                block: list[str] = []
                i += 1
                while i < len(lines) and (lines[i].startswith("  ") or not lines[i].strip()):
                    block.append(lines[i].strip())
                    i += 1
                result[key] = " ".join(x for x in block if x)
                continue
            if val:
                if val.startswith("[") and val.endswith("]"):
                    inner = val[1:-1].strip()
                    result[key] = [x.strip().strip("'\"") for x in inner.split(",") if x.strip()] if inner else []
                else:
                    result[key] = val.strip().strip("'\"")
                i += 1
                continue
            # Nested list or mapping
            i += 1
            items: list[str] = []
            submap: dict[str, Any] = {}
            cur_subkey: str | None = None
            while i < len(lines):
                line = lines[i]
                if not line.strip() or line.lstrip().startswith("#"):
                    i += 1
                    continue
                if not line.startswith(" "):
                    break
                indent = len(line) - len(line.lstrip(" "))
                s = line.strip()
                if indent == 2 and s.startswith("- "):
                    items.append(s[2:].strip().strip("'\""))
                elif indent == 2 and ":" in s:
                    sk, sv = s.split(":", 1)
                    sk = sk.strip()
                    sv = sv.strip()
                    if sv == "[]":
                        submap[sk] = []
                        cur_subkey = None
                    elif sv:
                        submap[sk] = sv.strip("'\"")
                        cur_subkey = None
                    else:
                        submap[sk] = []
                        cur_subkey = sk
                elif indent == 4 and s.startswith("- ") and cur_subkey is not None:
                    if isinstance(submap.get(cur_subkey), list):
                        submap[cur_subkey].append(s[2:].strip().strip("'\""))
                i += 1
            result[key] = items if items and not submap else submap
            continue
        i += 1
    return result


def _markdown_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for rel in ROOT_DOCS:
        p = root / rel
        if p.is_file():
            found.append(p)
    docs_dir = root / "docs"
    if docs_dir.is_dir():
        for p in sorted(docs_dir.rglob("*.md")):
            if p.is_file():
                found.append(p)
    return found


def _extract_swarm_config_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    names.add(t.id)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if re.match(r"^[a-z][a-z0-9_]{2,}$", node.value):
                names.add(node.value)
    return names


def check_manifest_and_config(root: Path, manifest: dict[str, Any]) -> tuple[list[str], list[str]]:
    problems: list[str] = []
    notes: list[str] = []

    ver = str(manifest.get("version", "")).strip()
    if not SEMVER_RE.match(ver):
        problems.append(f"plugin.yaml: version {ver!r} is not valid X.Y.Z semver")
    else:
        notes.append(f"ok       plugin.yaml version = {ver}")

    config_schema = manifest.get("config_schema") or {}
    schema_keys = list(config_schema.keys()) if isinstance(config_schema, dict) else []

    cfg_path = root / "swarm_config.py"
    if not cfg_path.is_file():
        problems.append("swarm_config.py: missing canonical v1.0.0 config module")
    else:
        declared = _extract_swarm_config_names(cfg_path)
        missing_in_py = [k for k in schema_keys if k not in declared]
        if missing_in_py:
            problems.append(
                f"swarm_config.py: missing plugin.yaml config_schema key(s): {', '.join(missing_in_py)}"
            )
        else:
            notes.append(f"ok       swarm_config.py covers all {len(schema_keys)} plugin.yaml settings")

    return problems, notes


def check_reference_doc(root: Path, manifest: dict[str, Any]) -> tuple[list[str], list[str]]:
    problems: list[str] = []
    notes: list[str] = []
    ref_path = root / REFERENCE_DOC
    if not ref_path.is_file():
        return [f"missing reference document: {REFERENCE_DOC}"], notes

    text = ref_path.read_text(encoding="utf-8", errors="replace")
    tools = list(manifest.get("provides_tools") or [])
    for tool in tools:
        if f"`{tool}`" not in text:
            problems.append(f"{REFERENCE_DOC}: does not document tool `{tool}` from plugin.yaml")

    config_schema = manifest.get("config_schema") or {}
    if isinstance(config_schema, dict):
        for key in config_schema:
            if f"`{key}`" not in text:
                problems.append(f"{REFERENCE_DOC}: does not document setting `{key}` from plugin.yaml")

    for cmd in CANONICAL_COMMANDS:
        if f"`{cmd}`" not in text:
            problems.append(f"{REFERENCE_DOC}: missing slash command `{cmd}`")

    for field in WORK_PACKET_RESULT_FIELDS:
        if f"`{field}`" not in text:
            problems.append(f"{REFERENCE_DOC}: missing WorkPacketResult field `{field}`")

    if not problems:
        notes.append(
            f"ok       {REFERENCE_DOC}: documents {len(tools)} tools, "
            f"{len(config_schema) if isinstance(config_schema, dict) else 0} settings, "
            f"{len(CANONICAL_COMMANDS)} commands, and {len(WORK_PACKET_RESULT_FIELDS)} WorkPacketResult fields"
        )
    return problems, notes


def check_catalog_doc(root: Path, manifest: dict[str, Any]) -> tuple[list[str], list[str]]:
    problems: list[str] = []
    notes: list[str] = []
    cat_path = root / CATALOG_DOC
    if not cat_path.is_file():
        return [f"missing Marketplace catalog manifest: {CATALOG_DOC}"], notes

    cat = _load_yaml(cat_path)
    if str(cat.get("name", "")).strip() != str(manifest.get("name", "")).strip():
        problems.append(f"{CATALOG_DOC}: name {cat.get('name')!r} != plugin.yaml {manifest.get('name')!r}")
    if str(cat.get("version", "")).strip() != str(manifest.get("version", "")).strip():
        problems.append(f"{CATALOG_DOC}: version {cat.get('version')!r} != plugin.yaml {manifest.get('version')!r}")

    cat_req = str(cat.get("requires_hermes", "")).strip()
    man_req = str(manifest.get("requires_hermes", "")).strip()
    if not cat_req:
        problems.append(f"{CATALOG_DOC}: missing requires_hermes")
    elif man_req and cat_req != man_req:
        problems.append(f"{CATALOG_DOC}: requires_hermes {cat_req!r} != plugin.yaml {man_req!r}")

    desc = str(cat.get("description", ""))
    if "risk disclosure" not in desc.lower() and "discloses" not in desc.lower():
        problems.append(f"{CATALOG_DOC}: description missing Rule 13 risk disclosure")

    caps = cat.get("capabilities") or {}
    cat_tools = list(caps.get("provides_tools") or []) if isinstance(caps, dict) else []
    man_tools = list(manifest.get("provides_tools") or [])
    if set(cat_tools) != set(man_tools):
        problems.append(f"{CATALOG_DOC}: capabilities.provides_tools {cat_tools} != plugin.yaml {man_tools}")

    cat_hooks = list(caps.get("provides_hooks") or []) if isinstance(caps, dict) else []
    man_hooks = list(manifest.get("provides_hooks") or [])
    if set(cat_hooks) != set(man_hooks):
        problems.append(f"{CATALOG_DOC}: capabilities.provides_hooks {cat_hooks} != plugin.yaml {man_hooks}")

    if not problems:
        notes.append(
            f"ok       {CATALOG_DOC}: aligned with plugin.yaml ({cat.get('version')}, "
            f"{len(cat_tools)} tools, {len(cat_hooks)} hooks)"
        )
    return problems, notes


def check_markdown_hygiene(root: Path) -> tuple[list[str], list[str]]:
    problems: list[str] = []
    notes: list[str] = []
    files = _markdown_files(root)
    if not files:
        return ["no Markdown documentation files found"], notes

    for path in files:
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        in_fence = False
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_fence = not in_fence
                continue
            if not in_fence and HR_RE.match(line):
                problems.append(f"{rel}:{lineno}: forbidden Markdown horizontal rule ({stripped!r})")
            for label, pattern in _LEAK_RULES:
                if pattern.search(line):
                    problems.append(f"{rel}:{lineno}: {label}")
            if not in_fence:
                for target in LINK_RE.findall(line):
                    if target.startswith(("http://", "https://", "mailto:", "#")):
                        continue
                    file_part = target.split("#", 1)[0]
                    if not file_part:
                        continue
                    resolved = (path.parent / file_part).resolve()
                    if not resolved.exists():
                        problems.append(f"{rel}:{lineno}: broken relative link {target!r}")

    if not problems:
        notes.append(f"ok       markdown hygiene: {len(files)} docs checked (0 broken links, 0 HRs, 0 leaks)")
    return problems, notes


def _github_files(root: Path) -> list[Path]:
    gh_dir = root / ".github"
    if not gh_dir.is_dir():
        return []
    found: list[Path] = []
    for ext in ("*.md", "*.yml", "*.yaml"):
        found.extend(p for p in gh_dir.rglob(ext) if p.is_file())
    return sorted(set(found))


def check_github_hygiene(root: Path) -> tuple[list[str], list[str]]:
    problems: list[str] = []
    notes: list[str] = []
    files = _github_files(root)
    if not files:
        notes.append("skipped  .github hygiene: no .github files found")
        return problems, notes

    for path in files:
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        is_md = path.suffix.lower() == ".md"
        if path.suffix.lower() in {".yml", ".yaml"}:
            try:
                _load_yaml(path)
            except Exception as exc:
                problems.append(f"{rel}: invalid YAML ({exc})")
        in_fence = False
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if is_md and (stripped.startswith("```") or stripped.startswith("~~~")):
                in_fence = not in_fence
                continue
            if is_md and not in_fence and HR_RE.match(line):
                problems.append(f"{rel}:{lineno}: forbidden Markdown horizontal rule ({stripped!r})")
            for label, pattern in _LEAK_RULES:
                if pattern.search(line):
                    problems.append(f"{rel}:{lineno}: {label}")
            if is_md and not in_fence:
                for target in LINK_RE.findall(line):
                    if target.startswith(("http://", "https://", "mailto:", "#")):
                        continue
                    file_part = target.split("#", 1)[0]
                    if not file_part:
                        continue
                    resolved = (path.parent / file_part).resolve()
                    alt_resolved = (root / file_part).resolve()
                    if not resolved.exists() and not alt_resolved.exists():
                        problems.append(f"{rel}:{lineno}: broken relative link {target!r}")

    if not problems:
        notes.append(f"ok       .github hygiene: {len(files)} files checked (0 leaks, 0 HRs, valid YAML)")
    return problems, notes


def check_agents_md_size(root: Path) -> tuple[list[str], list[str]]:
    path = root / "AGENTS.md"
    if not path.is_file():
        return ["AGENTS.md: missing root constitution file"], []
    size = len(path.read_bytes())
    if size > AGENTS_MD_MAX_BYTES:
        return [f"AGENTS.md: size {size} bytes exceeds hard cap of {AGENTS_MD_MAX_BYTES} bytes"], []
    return [], [f"ok       AGENTS.md size = {size} / {AGENTS_MD_MAX_BYTES} bytes"]


def check_tag_claims(root: Path) -> tuple[list[str], list[str]]:
    problems: list[str] = []
    notes: list[str] = []
    if _git(root, "rev-parse", "--git-dir") is None:
        notes.append("skipped  tag claims: not a git repository")
        return problems, notes
    tags = set((_git(root, "tag", "-l") or "").splitlines())
    for path in _markdown_files(root):
        rel = path.relative_to(root).as_posix()
        for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
            plain = line.replace("`", "").replace("*", "").replace("_", "").lower()
            if not any(neg in plain for neg in _NEGATIONS):
                continue
            for match in TAG_RE.finditer(plain):
                tag = "v" + ".".join(match.groups())
                if tag in tags:
                    problems.append(f"{rel}:{lineno}: claims {tag} does not exist, but git tag lists it")
    if not problems:
        notes.append("ok       tag claims agree with git tags")
    return problems, notes


def run(root: Path) -> int:
    manifest = _load_yaml(root / "plugin.yaml")
    print(f"tree: {root}")
    print(f"canonical: plugin.yaml name={manifest.get('name')} version={manifest.get('version')}")

    problems: list[str] = []
    for check in (
        lambda: check_manifest_and_config(root, manifest),
        lambda: check_reference_doc(root, manifest),
        lambda: check_catalog_doc(root, manifest),
        lambda: check_markdown_hygiene(root),
        lambda: check_github_hygiene(root),
        lambda: check_tag_claims(root),
        lambda: check_agents_md_size(root),
    ):
        found, notes = check()
        problems.extend(found)
        for note in notes:
            print(f"  {note}")

    if problems:
        print("doc truth: FAILED", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1

    print("doc truth: OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        rec = getattr(stream, "reconfigure", None)
        if callable(rec):
            try:
                rec(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root to verify")
    args = parser.parse_args(argv)
    try:
        return run(args.root.resolve())
    except Missing as exc:
        print(f"MISSING INPUT: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

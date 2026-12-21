#!/usr/bin/env python3
"""Assert the documents describe the tree that is actually here.

Three claims are checked, because each one has been wrong in a shipped release:

1. **Schema versions.**  Every ``SCHEMA_VERSION`` / ``LINEAGE_SCHEMA_VERSION`` a
   document claims *about the current tree* must equal ``store_schema.py``.
2. **Tag existence.**  No document may claim a ``vX.Y.Z`` tag is missing when
   ``git tag -l`` lists it (``docs/v27`` shipped a log that said the tag it was
   describing did not exist).
3. **§2 inventory.**  ``docs/ARCHITECTURE.md`` carries a generated module/LOC/table
   inventory, stamped with the commit it was measured at.  The block below the
   ``BEGIN GENERATED INVENTORY`` marker must equal a fresh measurement.

A claim is *about the current tree* unless the document says otherwise.  A document
whose title names an older release (``docs/BOARD-API.md`` — "v25.0.0 Reference"), a
section whose heading names one (``docs/ARCHITECTURE.md`` §2.2 — "v23 baseline"), or
the claim's own line naming one is a historical record: it is reported as
``skipped`` with its reason and never rewritten.  Nothing is skipped silently — the
run prints every claim it checked and every claim it skipped.

Usage::

    python scripts/verify_doc_truth.py            # check (exit 0 = true)
    python scripts/verify_doc_truth.py --write    # regenerate the ARCHITECTURE block
    python scripts/verify_doc_truth.py --root DIR # check another checkout

Exit codes: 0 true, 1 drift, 2 a required input is missing.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

BEGIN_MARK = "<!-- BEGIN GENERATED INVENTORY (scripts/verify_doc_truth.py"
END_MARK = "<!-- END GENERATED INVENTORY -->"

#: Docs scanned for current-state claims.  ``docs/consultation/**`` is excluded: it is an
#: audit record that *quotes* the wrong text it found, so it must keep the quotation.
#: ``CHANGELOG.md`` is a record of past releases (each entry describes the tree it shipped
#: at), so it is swept for tag claims only — never for "the schema is N" claims.
DOC_GLOBS = ("README.md", "docs/**/*.md")
CHANGELOG = "CHANGELOG.md"
EXCLUDED_PREFIXES = ("docs/consultation/",)

#: Areas measured for the §2 inventory: (label, directory, glob, recursive).
AREAS = (
    ("`*.py` (top level)", ".", "*.py", False),
    ("`_board/`", "_board", "*.py", True),
    ("`_brain/`", "_brain", "*.py", True),
    ("`_bus/`", "_bus", "*.py", True),
    ("`_devops/`", "_devops", "*.py", True),
    ("`_guard/`", "_guard", "*.py", True),
    ("`_hooks/`", "_hooks", "*.py", True),
    ("`_host/`", "_host", "*.py", True),
    ("`_hub/`", "_hub", "*.py", True),
    ("`_hygiene/`", "_hygiene", "*.py", True),
    ("`_oracles/`", "_oracles", "*.py", True),
    ("`_policies/`", "_policies", "*.py", True),
    ("`_protocols/`", "_protocols", "*.py", True),
    ("`_runner/`", "_runner", "*.py", True),
    ("`_se/`", "_se", "*.py", True),
    ("`_spaces/`", "_spaces", "*.py", True),
    ("`_stewards/`", "_stewards", "*.py", True),
    ("`_tools/`", "_tools", "*.py", True),
    ("`_watchdog/`", "_watchdog", "*.py", True),
    ("`dashboard/`", "dashboard", "*.py", True),
    ("`scripts/`", "scripts", "*.py", True),
    ("`desktop-src/src/`", "desktop-src/src", "*.js", True),
    ("`tests/`", "tests", "*.py", True),
)

_VERSION_RE = re.compile(r"\bv(\d+)\.(\d+)\.(\d+)\b")
_BARE_VERSION_RE = re.compile(r"\b(\d+)\.(\d+)\.(\d+)\b")
_SCHEMA_CLAIM_RE = re.compile(r"\b(LINEAGE_SCHEMA_VERSION|SCHEMA_VERSION)\b[^0-9\n]{0,40}?(\d+)\b")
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


class Missing(Exception):
    """A required input (manifest, schema module, git) is absent: exit 2."""


# ── small helpers ───────────────────────────────────────────────────────────


def git(root: Path, *args: str) -> str | None:
    """Return stdout of ``git -C root ...`` or ``None`` when git is unusable there."""
    env = {
        str(k): str(v)
        for k, v in os.environ.items()
        if k not in (
            "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_PREFIX", "GIT_SUPER_PREFIX",
        )
    }
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GIT_OPTIONAL_LOCKS", "0")
    cmd = ["git", "-c", "core.quotepath=false"]
    kw: dict[str, object] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 60,
        "env": env,
    }
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
        cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if cf:
            kw["creationflags"] = cf
    cmd.extend(["-C", str(root), *args])
    try:
        out = subprocess.run(cmd, **kw)  # type: ignore[arg-type]
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip()


def version_tuple(text: str) -> tuple[int, int, int] | None:
    match = _VERSION_RE.search(text.replace("`", ""))
    return (int(match.group(1)), int(match.group(2)), int(match.group(3))) if match else None


def release_key(version: tuple[int, int, int]) -> tuple[int, int, int]:
    """Order pre-1.0 semver and legacy ``N.0.P`` tags on one axis.

    The repository uses ``0.<minor>.<patch>`` permanently, while older documents were stamped
    with legacy tags such as ``v25.0.0``.  A raw tuple compare would order ``25.0.0`` after
    ``0.28.0`` and treat every historical document as a claim about the current tree.  Legacy
    ``N.0.P`` tags alias ``0.N.P`` (see ``docs/VERSION-MAP.md``), so map major >= 1 onto the
    pre-1.0 minor axis before comparing.
    """
    major, minor, patch = version
    if major >= 1:
        return (0, major, patch)
    return (major, minor, patch)


def current_version(root: Path) -> tuple[int, int, int]:
    """Read the canonical version out of ``plugin.yaml`` without needing PyYAML."""
    path = root / "plugin.yaml"
    if not path.is_file():
        raise Missing(f"missing manifest: {path}")
    match = re.search(r'^version:\s*["\']?([0-9][0-9.]*)', path.read_text(encoding="utf-8"), re.M)
    if not match:
        raise Missing(f"no version line in {path}")
    bare = _BARE_VERSION_RE.search(match.group(1))
    if not bare:
        raise Missing(f"unparseable version in {path}: {match.group(1)!r}")
    return (int(bare.group(1)), int(bare.group(2)), int(bare.group(3)))


def load_store_schema(root: Path):
    path = root / "store_schema.py"
    if not path.is_file():
        raise Missing(f"missing schema module: {path}")
    spec = importlib.util.spec_from_file_location("_doc_truth_store_schema", path)
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise Missing(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def docs_to_scan(root: Path, include_changelog: bool = False) -> list[Path]:
    seen: dict[Path, None] = {}
    patterns = (*DOC_GLOBS, CHANGELOG) if include_changelog else DOC_GLOBS
    for pattern in patterns:
        for path in sorted(root.glob(pattern)):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            if any(rel.startswith(prefix) for prefix in EXCLUDED_PREFIXES):
                continue
            if "__pycache__" in rel or "/node_modules/" in rel:
                continue
            seen[path] = None
    return list(seen)


_SCOPE_PREFIXES = ("repository:", "scope:", "baseline:", "audience:")


def doc_is_snapshot(text: str, version: tuple[int, int, int]) -> str:
    """Return the reason this document is a historical record, or ``""`` when it is live.

    Two things make a document a record: its title names an older release, or the
    ``**Repository:**`` / ``**Scope:**`` line of its header block does (every dossier in
    ``docs/architecture/`` declares the release it was measured against).  A blockquote
    that merely *mentions* an older release — `docs/ARCHITECTURE.md`'s canonical-baseline
    note — does not make the document historical.
    """
    lines = text.splitlines()
    first_heading = next((line for line in lines if line.startswith("# ")), "")
    stamped = version_tuple(first_heading)
    if stamped and release_key(stamped) < release_key(version):
        return f"document title names an older release: {first_heading.strip('# ').strip()!r}"
    for line in lines[:24]:
        if line.startswith("## "):
            break
        stripped = line.lstrip("-* ").strip()
        if not stripped.lower().startswith(_SCOPE_PREFIXES):
            continue
        stamped = version_tuple(stripped)
        if stamped and release_key(stamped) < release_key(version):
            label = "v" + ".".join(str(n) for n in stamped)
            return f"header scope line names {label}: {stripped[:70]!r}"
    return ""


_PATH_VERSION_RE = re.compile(r"^v(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-._]|$)")


def path_is_snapshot(rel: str, version: tuple[int, int, int]) -> str:
    """A document that lives under ``docs/v26/`` or is named ``v24-sprint-report.md`` is a record.

    Frozen release directories are history by location: ``docs/v27/**`` describes the
    release it shipped (the current one), ``docs/v26/**`` describes v26 and must not be
    rewritten to match a later tree.
    """
    for part in rel.split("/"):
        match = _PATH_VERSION_RE.match(part)
        if not match:
            continue
        stamped = (int(match.group(1)), int(match.group(2) or 0), int(match.group(3) or 0))
        if release_key(stamped) < release_key(version):
            label = "v" + ".".join(str(n) for n in stamped)
            return f"path marks it as a {label} record: {part!r}"
        return ""
    return ""


def snapshot_reason(rel: str, text: str, version: tuple[int, int, int]) -> str:
    return path_is_snapshot(rel, version) or doc_is_snapshot(text, version)


def section_is_snapshot(
    lines: list[str], index: int, version: tuple[int, int, int], claim_pos: int = -1
) -> str:
    """Return the reason the enclosing section/line is historical, or ``""``.

    A version token only scopes a claim when it precedes it ("at `v25.0.0` the schema is 8").
    A token after the claim is usually a diff range or a link target on the same line
    (`git diff --stat v26.0.0..HEAD`), which says nothing about *this* claim.
    """
    head = lines[index] if claim_pos < 0 else lines[index][:claim_pos]
    stamped = version_tuple(head)
    if stamped and release_key(stamped) < release_key(version):
        return f"claim line names an older release: v{stamped[0]}.{stamped[1]}.{stamped[2]}"
    for line in reversed(lines[:index]):
        if line.startswith("#"):
            stamped = version_tuple(line)
            if stamped and release_key(stamped) < release_key(version):
                return f"section heading names an older release: {line.strip('# ').strip()!r}"
            break
    return ""


# ── check 1: schema claims ──────────────────────────────────────────────────


def check_schema_claims(root: Path, version: tuple[int, int, int], schema) -> tuple[list[str], list[str]]:
    problems: list[str] = []
    notes: list[str] = []
    expected = {
        "SCHEMA_VERSION": int(schema.SCHEMA_VERSION),
        "LINEAGE_SCHEMA_VERSION": int(schema.LINEAGE_SCHEMA_VERSION),
    }
    for path in docs_to_scan(root):
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        reason = snapshot_reason(rel, text, version)
        if reason:
            notes.append(f"skipped  {rel}: {reason}")
            continue
        lines = text.splitlines()
        for index, line in enumerate(lines):
            for match in _SCHEMA_CLAIM_RE.finditer(line):
                name, value = match.group(1), int(match.group(2))
                reason = section_is_snapshot(lines, index, version, match.start())
                if reason:
                    notes.append(f"skipped  {rel}:{index + 1} {name} = {value} — {reason}")
                    continue
                if value != expected[name]:
                    problems.append(
                        f"{rel}:{index + 1}: claims {name} = {value}, "
                        f"store_schema.py says {expected[name]}"
                    )
                else:
                    notes.append(f"ok       {rel}:{index + 1} {name} = {value}")
    return problems, notes


# ── check 2: tag-existence claims ───────────────────────────────────────────


def _current_release_indexes(lines: list[str]) -> range:
    """The CHANGELOG entry that describes *this* release: the first ``## [`` section.

    Older entries are records of releases that shipped, so a "not tagged yet" sentence
    inside one is history.  The top entry is the live claim a reader checks against
    ``git tag -l``, which is the defect ``docs/v27`` shipped (D3).
    """
    heads = [i for i, line in enumerate(lines) if line.startswith("## [")]
    if not heads:
        return range(len(lines))
    end = heads[1] if len(heads) > 1 else len(lines)
    return range(heads[0], end)


def check_tag_claims(root: Path, version: tuple[int, int, int]) -> tuple[list[str], list[str]]:
    problems: list[str] = []
    notes: list[str] = []
    if git(root, "rev-parse", "--git-dir") is None:
        notes.append("skipped  tag claims: not a git repository")
        return problems, notes
    tags = set((git(root, "tag", "-l") or "").splitlines())
    for path in docs_to_scan(root, include_changelog=True):
        rel = path.relative_to(root).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        if rel == CHANGELOG:
            indexes: range = _current_release_indexes(lines)
        else:
            reason = snapshot_reason(rel, "\n".join(lines), version)
            if reason:
                notes.append(f"skipped  {rel}: {reason}")
                continue
            indexes = range(len(lines))
        for index in indexes:
            line = lines[index]
            plain = line.replace("`", "").replace("*", "").replace("_", "").lower()
            if not any(negation in plain for negation in _NEGATIONS):
                continue
            for match in _VERSION_RE.finditer(plain):
                tag = "v" + ".".join(match.groups())
                if tag in tags:
                    problems.append(
                        f"{rel}:{index + 1}: says {tag} does not exist, but `git tag -l {tag}` lists it"
                    )
                else:
                    notes.append(f"ok       {rel}:{index + 1} {tag} is genuinely absent")
    return problems, notes


# ── check 3: the generated §2 inventory ─────────────────────────────────────


def _files(directory: Path, pattern: str, recursive: bool) -> list[Path]:
    if not directory.is_dir():
        return []
    found = directory.rglob(pattern) if recursive else directory.glob(pattern)
    return sorted(p for p in found if p.is_file() and "__pycache__" not in p.parts)


def _loc(path: Path) -> int:
    """Lines in ``path`` counted from bytes, so CRLF checkouts measure identically."""
    data = path.read_bytes()
    return data.count(b"\n") + (0 if data.endswith(b"\n") or not data else 1)


_NON_RUNTIME_ROOT_DIRS = frozenset(
    {
        "tests",
        "scripts",
        "desktop",
        "desktop-src",
        "docs",
        ".git",
        ".github",
        ".pytest_cache",
        ".swarm",
        ".venv",
        ".venv311",
        ".venv-check",
        "hermes-swarm-brain-locks",
        "hermes-swarm-mem-blobs",
    }
)


def measure(root: Path) -> tuple[dict[str, tuple[int, int]], int, int, int, int]:
    rows: dict[str, tuple[int, int]] = {}
    for label, directory, pattern, recursive in AREAS:
        files = _files(root / directory, pattern, recursive)
        rows[label] = (len(files), sum(_loc(p) for p in files))
    # Runtime = every Python module the plugin ships at repo root, excluding tests,
    # scripts, desktop sources, docs, and local virtualenv/temp directories.
    runtime = [
        path
        for path in _files(root, "*.py", True)
        if not any(
            part in _NON_RUNTIME_ROOT_DIRS
            or part.startswith("pytest-of-")
            or part.startswith("swarm-golden-repo-")
            for part in path.relative_to(root).parts
        )
    ]
    schema = load_store_schema(root)
    tables = len(getattr(schema, "ALL_TABLES", ()))
    return rows, len(runtime), sum(_loc(p) for p in runtime), tables, int(schema.SCHEMA_VERSION)


def render_inventory(root: Path, sha: str) -> str:
    rows, runtime_files, runtime_loc, tables, schema_version = measure(root)
    lineage_version = int(load_store_schema(root).LINEAGE_SCHEMA_VERSION)
    lines = [
        f"{BEGIN_MARK} — do not edit by hand) -->",
        f"**Measured inventory, `git rev-parse --short HEAD` = `{sha}`.** This block is generated from the",
        "tree it is committed in; `python scripts/verify_doc_truth.py --write` regenerates it and CI fails",
        "when it disagrees with the checkout. Line counts are bytes-counted `\\n`, so a CRLF checkout",
        "measures the same as an LF one.",
        "",
        "| Area | Files | LOC |",
        "|---|---:|---:|",
    ]
    for label, (files, loc) in rows.items():
        lines.append(f"| {label} | {files} | {loc:,} |")
    lines.append(f"| **runtime Python (no tests)** | **{runtime_files}** | **{runtime_loc:,}** |")
    lines += [
        "",
        f"`store_schema.py`: `SCHEMA_VERSION = {schema_version}`, "
        f"`LINEAGE_SCHEMA_VERSION = {lineage_version}`, "
        f"`{tables}` tables in `ALL_TABLES` (measured by import, not transcribed).",
        END_MARK,
    ]
    return "\n".join(lines)


def _inventory_drift(committed: str, measured: str) -> list[str]:
    """Name the rows that moved, so a reader sees *what* changed, not just that it did."""

    def rows(text: str) -> dict[str, str]:
        parsed: dict[str, str] = {}
        for line in text.splitlines():
            if not line.startswith("|"):
                continue
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            parsed[cells[0]] = " | ".join(cells[1:])
        return parsed

    old, new = rows(committed), rows(measured)
    drift: list[str] = []
    for key in sorted(set(old) | set(new)):
        if old.get(key) != new.get(key):
            drift.append(f"{key}: committed {old.get(key, '(missing)')} · measured {new.get(key, '(missing)')}")
    return drift[:12]


def _block(text: str) -> tuple[int, int] | None:
    start = text.find(BEGIN_MARK)
    end = text.find(END_MARK)
    if start < 0 or end < 0 or end < start:
        return None
    return start, end + len(END_MARK)


def check_inventory(root: Path) -> tuple[list[str], list[str]]:
    problems: list[str] = []
    notes: list[str] = []
    path = root / "docs/ARCHITECTURE.md"
    if not path.is_file():
        raise Missing(f"missing document: {path}")
    text = path.read_text(encoding="utf-8")
    span = _block(text)
    if span is None:
        return [f"docs/ARCHITECTURE.md: no `{BEGIN_MARK}` … `{END_MARK}` block to check"], notes
    block = text[span[0] : span[1]]
    stamped = re.search(r"`git rev-parse --short HEAD` = `([0-9a-f]{7,40})`", block)
    if not stamped:
        return ["docs/ARCHITECTURE.md: the inventory block carries no measured-SHA stamp"], notes
    sha = stamped.group(1)
    if git(root, "cat-file", "-e", f"{sha}^{{commit}}") is None:
        # A shallow checkout (CI's default `fetch-depth: 1`) contains only the tip, so an
        # ancestor stamp cannot be resolved there. That is "unverifiable", not "wrong": failing
        # on it made the gate accuse a correct document, and being lenient unconditionally would
        # let a fabricated stamp through. The distance from the tip is the honest discriminator.
        if git(root, "rev-parse", "--is-shallow-repository") == "true":
            notes.append(
                f"docs/ARCHITECTURE.md: stamp `{sha}` is outside this shallow checkout; "
                "cannot verify it here (CI checks it with full history)"
            )
        else:
            problems.append(
                f"docs/ARCHITECTURE.md: inventory is stamped `{sha}`, which is not a commit in this repository"
            )
    expected = render_inventory(root, sha)
    if block.strip() != expected.strip():
        problems.append(
            "docs/ARCHITECTURE.md: the §2 inventory does not match this tree "
            "(regenerate with `python scripts/verify_doc_truth.py --write`)"
        )
        problems.extend(f"    {row}" for row in _inventory_drift(block, expected))
    else:
        notes.append(f"ok       docs/ARCHITECTURE.md §2 inventory measured at {sha}")
    return problems, notes


def write_inventory(root: Path) -> int:
    path = root / "docs/ARCHITECTURE.md"
    if not path.is_file():
        raise Missing(f"missing document: {path}")
    sha = git(root, "rev-parse", "--short", "HEAD")
    if not sha:
        raise Missing("cannot stamp the inventory without a git HEAD")
    text = path.read_text(encoding="utf-8")
    span = _block(text)
    fresh = render_inventory(root, sha)
    if span is None:
        raise Missing(f"docs/ARCHITECTURE.md has no `{BEGIN_MARK}` … `{END_MARK}` block to replace")
    path.write_text(text[: span[0]] + fresh + text[span[1] :], encoding="utf-8")
    print(f"wrote docs/ARCHITECTURE.md §2 inventory measured at {sha}")
    return 0


# ── check 4: wave-status / release-doc truth after a release tag exists ──────

_WAVE_ROW_RE = re.compile(r"^\s*[-*]\s*\*\*(?P<wave>\d+\.\d+[A-Za-z]?)\*\*")
_STATUS_CELLS = ("in progress", "not started")
_TAGGING_OPEN_RE = re.compile(
    r"\b(?:tagging|release\s+tagging|tag)\b[^.\n]{0,80}\b(?:still\s+)?(?:remain|remains|is|are)\s+open\b",
    re.IGNORECASE,
)
_TAGGING_NOT_TAGGED_RE = re.compile(
    r"\b(?:not\s+(?:yet\s+)?tagged|tag\s+(?:is\s+)?(?:still\s+)?(?:missing|pending|open))\b", re.IGNORECASE
)


def _release_doc_dir(version: tuple[int, int, int]) -> str:
    """``docs/v28`` for 0.28.x and legacy 28.0.0 tags; ``docs/v29`` for 0.29.x."""
    major, minor, _patch = version
    return f"v{major}" if major >= 1 else f"v{minor}"


def _wave_status_problems(rel: str, lines: list[str]) -> list[str]:
    """Table rows / bullet rows that still describe a wave as in progress / not started."""
    problems: list[str] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if len(cells) < 3:
                continue
            first = cells[0].replace("*", "").strip()
            if not re.match(r"^\d+\.\d+[A-Za-z]?$", first):
                continue
            for pos, cell in enumerate(cells[2:], start=2):
                if cell.strip().strip("`*_ ").lower() in _STATUS_CELLS:
                    problems.append(
                        f"{rel}:{index + 1}: wave row {first} still says {cell.strip()!r} in column {pos + 1} "
                        "while the release tag exists"
                    )
                    break
            continue
        if _WAVE_ROW_RE.match(line):
            plain = stripped.replace("`", "").replace("*", "").lower()
            if any(cell in plain for cell in _STATUS_CELLS):
                problems.append(
                    f"{rel}:{index + 1}: wave row still reads in progress / not started while the release tag exists"
                )
    return problems


def check_wave_status(root: Path, version: tuple[int, int, int]) -> tuple[list[str], list[str]]:
    """No wave row in the current release's log/README may still be in progress after the tag.

    Only runs when ``v<version>`` is listed by ``git tag -l``: before the tag exists, "in
    progress" is a truthful description of the release in flight. Covers ``docs/v<minor>/
    IMPLEMENTATION-LOG.md`` and ``docs/v<minor>/README.md`` for the canonical version.
    """
    problems: list[str] = []
    notes: list[str] = []
    if git(root, "rev-parse", "--git-dir") is None:
        notes.append("skipped  wave status: not a git repository")
        return problems, notes
    tag = "v" + ".".join(str(n) for n in version)
    tags = set((git(root, "tag", "-l") or "").splitlines())
    if tag not in tags:
        notes.append(f"skipped  wave status: release tag {tag} does not exist yet")
        return problems, notes
    doc_dir = _release_doc_dir(version)
    checked = 0
    for rel in (f"docs/{doc_dir}/IMPLEMENTATION-LOG.md", f"docs/{doc_dir}/README.md"):
        path = root / rel
        if not path.is_file():
            continue
        checked += 1
        lines = path.read_text(encoding="utf-8").splitlines()
        found = _wave_status_problems(rel, lines)
        problems.extend(found)
        if not found:
            notes.append(f"ok       {rel}: no wave row still in progress/not started at {tag}")
    if checked == 0:
        notes.append(f"skipped  wave status: no docs/{doc_dir}/IMPLEMENTATION-LOG.md or README.md")
    return problems, notes


def check_changelog_tagging_claims(root: Path, version: tuple[int, int, int]) -> tuple[list[str], list[str]]:
    """The live CHANGELOG entry may not claim tagging is open on a commit that is tagged."""
    problems: list[str] = []
    notes: list[str] = []
    path = root / CHANGELOG
    if not path.is_file():
        notes.append("skipped  changelog tagging claims: no CHANGELOG.md")
        return problems, notes
    tag = "v" + ".".join(str(n) for n in version)
    tags = set((git(root, "tag", "-l") or "").splitlines())
    if tag not in tags:
        notes.append(f"skipped  changelog tagging claims: release tag {tag} does not exist yet")
        return problems, notes
    lines = path.read_text(encoding="utf-8").splitlines()
    for index in _current_release_indexes(lines):
        line = lines[index]
        plain = line.replace("`", "").replace("*", "")
        if _TAGGING_OPEN_RE.search(plain) or _TAGGING_NOT_TAGGED_RE.search(plain):
            problems.append(
                f"{CHANGELOG}:{index + 1}: current release entry claims tagging is still open, "
                f"but `git tag -l {tag}` lists it"
            )
    if not problems:
        notes.append(f"ok       {CHANGELOG}: current entry does not claim tagging is open at {tag}")
    return problems, notes


# ── main ────────────────────────────────────────────────────────────────────


def run(root: Path, write: bool = False) -> int:
    version = current_version(root)
    schema = load_store_schema(root)
    print(f"tree: {root}")
    print(
        f"canonical: plugin.yaml version {'.'.join(map(str, version))}, "
        f"store_schema SCHEMA_VERSION {schema.SCHEMA_VERSION} / "
        f"LINEAGE_SCHEMA_VERSION {schema.LINEAGE_SCHEMA_VERSION}"
    )
    if write:
        return write_inventory(root)

    problems: list[str] = []
    for check in (lambda: check_schema_claims(root, version, schema), lambda: check_tag_claims(root, version),
                  lambda: check_inventory(root), lambda: check_wave_status(root, version),
                  lambda: check_changelog_tagging_claims(root, version)):
        found, notes = check()
        problems.extend(found)
        for note in notes:
            print(f"  {note}")
    if problems:
        print("doc truth: FAILED")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("doc truth: OK (schema versions, tag claims and the §2 inventory all match this tree)")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="checkout to verify (default: this repo)")
    parser.add_argument("--write", action="store_true", help="regenerate the docs/ARCHITECTURE.md §2 block")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        return run(root, write=args.write)
    except Missing as exc:
        print(f"MISSING INPUT: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

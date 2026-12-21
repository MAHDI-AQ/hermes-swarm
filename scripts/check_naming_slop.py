#!/usr/bin/env python3
"""Permanent anti-archaeology naming lint gate for hermes-swarm.

Blocks NEW sprint/wave/version/cut/iter/pod/ticket identifiers from entering:
  * production Python filenames, defs, classes, module constants, params, locals
  * production JS filenames, identifiers, CSS ``.hsw-*`` classes, i18n keys
  * ``scripts/*.py``, ``skills/**``, and ``desktop-src/tests/*.mjs`` filenames
  * ``tests/test_v<N>_*.py`` / ``tests/test_*_v<N>.py`` when ``--check-test-names`` is passed

Legitimate technical version/domain tokens are explicitly allowed (see
``ALLOWED_TOKENS``): ``manifest_version``, ``api_version``, ``API_VERSION``,
``--porcelain=v1``, SVG ``v1h``, vector coords ``v1x``/``v1y``/``v2x``/``v2y``,
V4A patch helpers, DAG-batch keys (``wave_num``, ``wave_steps``,
``wave_fingerprint``, ``reassigned_from_wave``), and ``gen1``/``gen2`` cursors.

Existing grandfathered legacy debt lives in shrinking baseline tuples below so
CI blocks every *new* regression immediately while allowing incremental cleanup.
Pass ``--strict-shrink`` to also fail when a grandfathered entry has been
removed and should be pruned from the baseline.

Usage::

    python scripts/check_naming_slop.py --check
    python scripts/check_naming_slop.py --check --strict-shrink
    python scripts/check_naming_slop.py --root /path/to/checkout --check
    python scripts/check_naming_slop.py --check --print-baseline

Exit codes: 0 clean, 1 violation(s), 2 missing/invalid root.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Match sprint/release/wave/cut/iter/pod/ticket archaeology inside identifiers.
_IDENT_ARCH_RE = re.compile(
    r"(?:^|[_.-]|\b)(?:"
    r"wave\d+[a-z]?|"
    r"v\d+(?:_\d+)*[a-z]?|"
    r"cut\d+[a-z]?|"
    r"iter(?:ation)?\d+[a-z]?|"
    r"sprint\d+[a-z]?|"
    r"phase_[a-z]{1,2}\d?|"
    r"pod_[a-d]|"
    r"livefix\d*|"
    r"(?:ci|mf|rt|ux|ui|tp|gen|fric|leak|hsw)\d+[a-z]?|"
    r"sd_\d+[a-z]?"
    r")(?:$|[_.-]|\b)",
    re.IGNORECASE,
)

_CAMEL_ARCH_RE = re.compile(
    r"(?:^|(?<=[a-z_]))(?:"
    r"Wave\d+|V\d+|Cut\d+|Iter\d+|Sprint\d+|Phase[A-D]|"
    r"Ci\d+|Mf\d+|Rt\d+|Ux\d+|Ui\d+|Tp\d+|Gen\d+|Sd\d+|Fric\d+|Leak\d+"
    r")(?=[A-Z_]|$)"
)

_TEST_ARCH_NAME_RE = re.compile(
    r"^(?:test_v\d+|test_.*_v\d+[a-z]?\.py$|s\d+_wave\d+)",
    re.IGNORECASE,
)

_JS_DEF_RE = re.compile(r"\b(?:function|class|const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)")
_JS_CSS_RE = re.compile(r"\.?(hsw-[A-Za-z0-9_-]+)")
_JS_I18N_KEY_RE = re.compile(r"^  ([A-Za-z_][A-Za-z0-9_]*)\s*:\s*\{")

_SKIP_PROD_PREFIXES = ("tests/", "scripts/", "docs/", "desktop-src/", "desktop/", ".github/", "skills/")

# Technical / domain tokens that must NEVER be flagged as sprint archaeology.
ALLOWED_IDENT_EXACT: frozenset[str] = frozenset(
    {
        "v1x",
        "v1y",
        "v2x",
        "v2y",
        "v1h",
        "gen1",
        "gen2",
        "_V4A_PATCH_PATH_RE",
        "_V4A_PATH_LINE_RE",
        "m_v4a",
        "wave_num",
        "wave_steps",
        "wave_fingerprint",
        "reassigned_from_wave",
    }
)

# Grandfathered legacy filenames (shrinking baseline — do NOT add new entries).
GRANDFATHERED_FILENAMES: frozenset[str] = frozenset(
    {
        "_runner/v30_contracts.py",  # compatibility shim for _runner.verify_contracts
        "legacy_v6_migrate.py",
        "desktop-src/tests/wave4c.test.mjs",
    }
)

# Grandfathered production Python identifiers: "<rel_path>:<symbol>" (shrinking).
GRANDFATHERED_PY_SYMBOLS: frozenset[str] = frozenset(
    {
        "_board/base_slices.py:board_v2_slot",
        "_board/base_slices.py:v19_meta",
        "_board/base_slices.py:v20_meta",
        "_board/graph_timeline.py:_build_v19_metadata",
        "_board/graph_timeline.py:_build_v20_metadata",
        "_board/graph_timeline.py:v19_core",
        "_board/graph_timeline.py:v19_meta",
        "_board/graph_timeline.py:v20_meta",
        "_bus/lineage.py:LINEAGE_SCHEMA_VERSION_V1",
        "_bus/lineage.py:LINEAGE_V2_TABLES",
        "_bus/lineage.py:_LINEAGE_V2_STATEMENTS",
        "_bus/lineage.py:ensure_lineage_v2",
        "_bus/lineage.py:lineage_v2_ready",
        "_bus/messaging.py:parse_mentions_v2",
        "_hooks/lifecycle.py:_install_live_v295_scope_hooks",
        "_hooks/lifecycle.py:_wrapped_scope_cancel_v295",
        "_hooks/lifecycle.py:_wrapped_scope_close_v295",
        "_hooks/lifecycle.py:_wrapped_scope_get_or_open_v295",
        "_hooks/lifecycle.py:_wrapped_scope_open_v295",
        "_runner/sync_baton.py:_pod_b_launch_seams",
        "_tools/common.py:loose_in_v2",
        "commands.py:_V28_RPC_REGISTERED",
        "commands.py:_ensure_v28_services",
        "legacy_v6_migrate.py:migrate_legacy_v6",
        "store_schema.py:SCHEMA_V7",
        "store_schema.py:SCHEMA_V8",
        "store_schema.py:SCHEMA_V9",
        "store_schema.py:V10_TABLES",
        "store_schema.py:V11_TABLES",
        "store_schema.py:V12_RSI_TABLES",
        "store_schema.py:V12_TABLES",
        "store_schema.py:V18_TABLES",
        "store_schema.py:V19_TABLES",
        "store_schema.py:V24_TABLES",
        "store_schema.py:V7_TABLES",
        "store_schema.py:V8_TABLES",
        "store_schema.py:V9_TABLES",
        "store_schema.py:_V10_COLUMNS",
        "store_schema.py:_V10_MESSAGE_COLUMNS",
        "store_schema.py:_V10_SCHEMA_STATEMENTS",
        "store_schema.py:_V11_COLUMNS",
        "store_schema.py:_V11_WORKSTREAM_SCHEMA_STATEMENTS",
        "store_schema.py:_V12_COLUMNS",
        "store_schema.py:_V12_RSI_SCHEMA_STATEMENTS",
        "store_schema.py:_V18_COLUMNS",
        "store_schema.py:_V19_COLUMNS",
        "store_schema.py:_V20_COLUMNS",
        "store_schema.py:_V71_COLUMNS",
        "store_schema.py:_V8_COLUMNS",
        "store_schema.py:_V9_COLUMNS",
        "store_schema.py:_ensure_all_v8",
        "store_schema.py:ensure_v10_board_schema",
        "store_schema.py:ensure_v10_columns",
        "store_schema.py:ensure_v11_columns",
        "store_schema.py:ensure_v11_workstreams_schema",
        "store_schema.py:ensure_v12_rsi_schema",
        "store_schema.py:ensure_v12_schema",
        "store_schema.py:ensure_v18_schema",
        "store_schema.py:ensure_v19_schema",
        "store_schema.py:ensure_v20_schema",
        "store_schema.py:ensure_v24_schema",
        "store_schema.py:ensure_v7_columns",
        "store_schema.py:ensure_v8_schema",
        "store_schema.py:ensure_v9_schema",
        "store_schema.py:has_v6_shared",
        "store_schema.py:migrate_to_v8",
        "store_schema.py:migrate_v6_to_v7",
    }
)

# Grandfathered JS identifiers, CSS classes, and top-level i18n keys (shrinking).
GRANDFATHERED_JS_ITEMS: frozenset[str] = frozenset(
    {
        "desktop-src/src/07c-overview-panels.js:css:.hsw-v19-pack",
        "desktop-src/src/07c-overview-panels.js:css:.hsw-v19-strip",
        "desktop-src/src/07c-overview-panels.js:css:.hsw-v19-wrap",
        "desktop-src/src/08-board.js:css:.hsw-board-v2",
        "desktop-src/src/08-board.js:ident:boardV2Text",
        "desktop-src/src/12-styles.js:css:.hsw-board-v2",
        "desktop-src/src/12-styles.js:css:.hsw-v19-pack",
        "desktop-src/src/12-styles.js:css:.hsw-v19-strip",
        "desktop-src/src/12-styles.js:css:.hsw-v19-wrap",
        "desktop-src/src/13-i18n.js:i18n:boardV2",
        "desktop-src/src/13-i18n.js:i18n:v19",
        "desktop-src/src/13-i18n.js:i18n:v20",
    }
)

# Legacy version-named test files (populated lazily at import/run? No — pinned list so
# ANY new test_v99_*.py fails immediately!).
GRANDFATHERED_TEST_FILES: frozenset[str] = frozenset()


def _has_arch_token(name: str) -> str | None:
    if name in ALLOWED_IDENT_EXACT:
        return None
    m = _IDENT_ARCH_RE.search(name)
    if m:
        return m.group(0).strip("_.-")
    cm = _CAMEL_ARCH_RE.search(name)
    if cm:
        return cm.group(0)
    return None


def _list_repo_files(root: Path) -> list[str]:
    """Return tracked files via ``git ls-files``, falling back to filesystem walk."""
    if (root / ".git").exists():
        try:
            env = {
                str(k): str(v)
                for k, v in os.environ.items()
                if k not in (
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
            kw: dict[str, object] = {
                "capture_output": True,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "timeout": 30,
                "check": False,
                "env": env,
            }
            cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            if os.name == "nt" and cf:
                kw["creationflags"] = cf
            out = subprocess.run(["git", "-C", str(root), "ls-files"], **kw)  # type: ignore[arg-type]
            if out.returncode == 0 and out.stdout.strip():
                return [line.strip().replace("\\", "/") for line in out.stdout.splitlines() if line.strip()]
        except (OSError, subprocess.SubprocessError):
            pass
    files: list[str] = []
    skip_dirs = {".git", "__pycache__", ".pytest_cache", "node_modules", ".venv", ".venv311", ".venv-check"}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(root).parts
        if any(part in skip_dirs for part in rel_parts):
            continue
        files.append(path.relative_to(root).as_posix())
    return files


def scan_python_source(text: str, rel: str) -> set[str]:
    """Return ``'<rel>:<symbol>'`` archaeology hits found in Python source text."""
    hits: set[str] = set()
    tree = ast.parse(text, filename=rel)

    for stmt in tree.body:
        targets = stmt.targets if isinstance(stmt, ast.Assign) else ([stmt.target] if isinstance(stmt, ast.AnnAssign) else [])
        for target in targets:
            if isinstance(target, ast.Name) and _has_arch_token(target.id):
                hits.add(f"{rel}:{target.id}")

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if _has_arch_token(node.name):
                hits.add(f"{rel}:{node.name}")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs)
                if node.args.vararg:
                    args.append(node.args.vararg)
                if node.args.kwarg:
                    args.append(node.args.kwarg)
                for arg in args:
                    if _has_arch_token(arg.arg):
                        hits.add(f"{rel}:{arg.arg}")
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Assign):
                        for t in sub.targets:
                            if isinstance(t, ast.Name) and _has_arch_token(t.id):
                                hits.add(f"{rel}:{t.id}")
                    elif isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name):
                        if _has_arch_token(sub.target.id):
                            hits.add(f"{rel}:{sub.target.id}")
        elif isinstance(node, ast.Dict):
            for key in node.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str) and _has_arch_token(key.value):
                    hits.add(f"{rel}:{key.value}")
    return hits


def scan_js_source(text: str, rel: str) -> set[str]:
    """Return ``'<rel>:<kind>:<name>'`` archaeology hits found in JS/CSS source text."""
    hits: set[str] = set()
    is_i18n = rel.endswith("13-i18n.js")
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("//") or stripped.startswith("/*") or stripped.startswith("*"):
            continue
        code = re.sub(r"(?<!:)//.*$", "", raw_line)
        for m in _JS_DEF_RE.finditer(code):
            name = m.group(1)
            if _has_arch_token(name):
                hits.add(f"{rel}:ident:{name}")
        for m in _JS_CSS_RE.finditer(code):
            cls = m.group(1)
            if _has_arch_token(cls):
                hits.add(f"{rel}:css:.{cls}")
        if is_i18n:
            im = _JS_I18N_KEY_RE.match(raw_line)
            if im and _has_arch_token(im.group(1)):
                hits.add(f"{rel}:i18n:{im.group(1)}")
    return hits


def scan_tree(root: Path, *, check_test_names: bool = False) -> dict[str, set[str]]:
    """Scan *root* and return sets of hits by category."""
    files = _list_repo_files(root)
    filenames: set[str] = set()
    py_symbols: set[str] = set()
    js_items: set[str] = set()
    test_names: set[str] = set()

    for rel in files:
        basename = Path(rel).name
        is_test = rel.startswith("tests/")
        is_desktop_test = rel.startswith("desktop-src/tests/")
        is_prod_py = rel.endswith(".py") and not rel.startswith(_SKIP_PROD_PREFIXES)
        is_prod_js = rel.startswith("desktop-src/src/") and rel.endswith((".js", ".mjs"))
        is_script = rel.startswith("scripts/") and rel.endswith(".py")
        is_skill = rel.startswith("skills/")

        if (is_prod_py or is_prod_js or is_script or is_skill or is_desktop_test) and _has_arch_token(Path(basename).stem):
            filenames.add(rel)

        if check_test_names and is_test and _TEST_ARCH_NAME_RE.match(basename):
            test_names.add(rel)

        path = root / rel
        if not path.is_file():
            continue
        if is_prod_py:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            py_symbols.update(scan_python_source(text, rel))
        elif is_prod_js:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            js_items.update(scan_js_source(text, rel))

    return {
        "filenames": filenames,
        "py_symbols": py_symbols,
        "js_items": js_items,
        "test_names": test_names,
    }


def check_repo(
    root: Path,
    *,
    strict_shrink: bool = False,
    allow_filenames: frozenset[str] = GRANDFATHERED_FILENAMES,
    allow_py_symbols: frozenset[str] = GRANDFATHERED_PY_SYMBOLS,
    allow_js_items: frozenset[str] = GRANDFATHERED_JS_ITEMS,
    allow_test_names: frozenset[str] = GRANDFATHERED_TEST_FILES,
    check_test_names: bool = False,
) -> tuple[list[str], list[str]]:
    """Return ``(violations, stale_allowlist_entries)`` for *root*."""
    found = scan_tree(root, check_test_names=check_test_names)
    violations: list[str] = []
    stale: list[str] = []

    categories = [
        ("filename", found["filenames"], allow_filenames),
        ("py-symbol", found["py_symbols"], allow_py_symbols),
        ("js-item", found["js_items"], allow_js_items),
    ]
    if check_test_names:
        categories.append(("test-name", found["test_names"], allow_test_names))

    for label, actual, allowed in categories:
        for item in sorted(actual - allowed):
            violations.append(f"[{label}] {item}")
        for item in sorted(allowed - actual):
            stale.append(f"[{label}] {item}")

    if strict_shrink and stale:
        violations.extend(f"stale-allowlist {s}" for s in stale)
    return violations, stale


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="checkout to scan (default: this repo)")
    parser.add_argument("--check", action="store_true", help="fail with exit 1 on any new naming archaeology")
    parser.add_argument(
        "--strict-shrink",
        action="store_true",
        help="also fail with exit 1 if grandfathered entries were removed without pruning the allowlist",
    )
    parser.add_argument(
        "--check-test-names",
        action="store_true",
        help="also enforce naming lint on tests/test_v<N>_*.py filenames",
    )
    parser.add_argument(
        "--print-baseline",
        action="store_true",
        help="print current hits (useful when reviewing baseline shrinkage)",
    )
    args = parser.parse_args(argv)

    root = args.root.resolve()
    if not root.is_dir():
        print(f"MISSING INPUT: root directory not found: {root}", file=sys.stderr)
        return 2

    if args.print_baseline:
        found = scan_tree(root, check_test_names=args.check_test_names)
        for key in ("filenames", "py_symbols", "js_items", *(() if not args.check_test_names else ("test_names",))):
            print(f"# {key} ({len(found[key])})")
            for item in sorted(found[key]):
                print(f'    "{item}",')
        return 0

    violations, stale = check_repo(root, strict_shrink=args.strict_shrink, check_test_names=args.check_test_names)
    if stale and not args.strict_shrink:
        print(f"check_naming_slop: note — {len(stale)} grandfathered entries can be pruned from allowlist")
    if violations:
        print("check_naming_slop: FAILED", file=sys.stderr)
        for v in violations:
            print(f"  - {v}", file=sys.stderr)
        return 1
    print("check_naming_slop: OK (zero new archaeology identifiers)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Track M8/M1: Public repository purity, zero private core imports, and de-bloat verification."""

from __future__ import annotations

import ast
import base64
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Exact 14 public hermes_sdk modules allowed under --require-sdk.
ALLOWED_HERMES_SDK_MODULES: frozenset[str] = frozenset(
    {
        "hermes_sdk",
        "hermes_sdk.commands",
        "hermes_sdk.context",
        "hermes_sdk.gemini",
        "hermes_sdk.hooks",
        "hermes_sdk.memory",
        "hermes_sdk.middleware",
        "hermes_sdk.models",
        "hermes_sdk.platform",
        "hermes_sdk.providers",
        "hermes_sdk.services",
        "hermes_sdk.surface",
        "hermes_sdk.terminal",
        "hermes_sdk.testing",
    }
)

FORBIDDEN_CORE_ROOTS: frozenset[str] = frozenset(
    {
        "agent",
        "tools",
        "browser",
        "speech",
        "approval",
        "bots",
        "terminal_backends",
        "hermes_cli",
        "gateway",
        "cron",
        "providers",
        "plugins",
        "tui_gateway",
        "acp_adapter",
        "run_agent",
        "cli",
        "model_tools",
        "toolsets",
        "hermes_state",
        "hermes_constants",
        "hermes_logging",
        "hermes_time",
        "utils",
        "registration_lifecycle",
        "hermes_platform",
        "hermes_agent",
        "persistence",
        "persistence_assembly",
        "hermes_yaml",
    }
)

# Encoded forbidden public-release leak markers (zero verbatim private literals in test source).
_FORBIDDEN_PUBLIC_TERMS_B64: tuple[str, ...] = (
    "c3RyYXRh",
    "WC1TdHJhdGE=",
    "c2FsaXlh",
    "dGhlcm1hbA==",
    "YWktc2VydmVy",
    "aGVybWVzLWxhYg==",
    "YW50aWdyYXZpdHktaGVybWVzLWJyaWRnZQ==",
    "VHJ1ZU5BUw==",
    "MjMgb2YgMjQgc2xvdHM=",
    "c2xvdCAyNA==",
)
FORBIDDEN_PUBLIC_TERMS: tuple[str, ...] = tuple(
    base64.b64decode(item).decode("ascii") for item in _FORBIDDEN_PUBLIC_TERMS_B64
)

_LAB_PORTS = "|".join(str(p) for p in (8000 + 96, 8000 + 98, 9400 + 5, 18400 + 43))

FORBIDDEN_REGEXES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_lan_ip", re.compile(r"\b192\.168\.\d{1,3}\.\d{1,3}\b")),
    ("hardcoded_lab_port", re.compile(r":(?:" + _LAB_PORTS + r")\b")),
    ("hardcoded_windows_user_path", re.compile(r"[A-Za-z]:\\Users\\[^\\\s\"']+")),
)

LEGACY_DELETED_PATHS: tuple[str, ...] = (
    "_board",
    "_brain",
    "_bus",
    "_commands",
    "_compat",
    "_devops",
    "_guard",
    "_hooks",
    "_host",
    "_hub",
    "_hygiene",
    "_oracles",
    "_policies",
    "_protocols",
    "_runner",
    "_se",
    "_spaces",
    "_stewards",
    "_tools",
    "_watchdog",
    "packs",
    "i18n",
    "locales",
    "tools.py",
    "bus.py",
    "board_state.py",
    "playbooks.py",
    "legacy_v6_migrate.py",
    "domain_packs.py",
    "skills/swarm-cooperation",
)


def _owned_python_files() -> list[Path]:
    files: list[Path] = []
    for path in sorted(REPO_ROOT.glob("*.py")):
        files.append(path)
    for folder in ("dashboard", "tests"):
        sub = REPO_ROOT / folder
        if sub.is_dir():
            files.extend(sorted(sub.rglob("*.py")))
    return files


def test_zero_private_hermes_core_imports_in_all_python_files() -> None:
    violations: list[str] = []
    for path in _owned_python_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_pkg = alias.name.partition(".")[0]
                    if root_pkg in FORBIDDEN_CORE_ROOTS:
                        violations.append(f"{rel}:{node.lineno} import {alias.name}")
                    elif root_pkg == "hermes_sdk" and alias.name not in ALLOWED_HERMES_SDK_MODULES:
                        violations.append(f"{rel}:{node.lineno} unexported SDK module {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                root_pkg = node.module.partition(".")[0]
                if root_pkg in FORBIDDEN_CORE_ROOTS:
                    violations.append(f"{rel}:{node.lineno} from {node.module}")
                elif root_pkg == "hermes_sdk" and node.module not in ALLOWED_HERMES_SDK_MODULES:
                    violations.append(f"{rel}:{node.lineno} unexported SDK module {node.module}")
    assert violations == []


def test_zero_private_or_lab_terms_across_owned_files() -> None:
    github_dir = REPO_ROOT / ".github"
    github_files = (
        [p for p in sorted(github_dir.rglob("*")) if p.is_file()]
        if github_dir.is_dir()
        else []
    )
    targets = [
        *_owned_python_files(),
        *github_files,
        REPO_ROOT / "plugin.yaml",
        REPO_ROOT / "pyproject.toml",
        REPO_ROOT / "skills" / "swarm" / "SKILL.md",
        REPO_ROOT / "dashboard" / "manifest.json",
    ]
    hits: list[str] = []
    for path in targets:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        lowered = text.lower()
        rel = path.relative_to(REPO_ROOT).as_posix()
        for term in FORBIDDEN_PUBLIC_TERMS:
            if term.lower() in lowered:
                hits.append(f"{rel}: matched forbidden term {term!r}")
        for label, pattern in FORBIDDEN_REGEXES:
            if pattern.search(text):
                hits.append(f"{rel}: matched forbidden pattern {label}")
    assert hits == []


def test_legacy_bloat_and_root_tools_py_are_removed() -> None:
    leftovers = [rel for rel in LEGACY_DELETED_PATHS if (REPO_ROOT / rel).exists()]
    assert leftovers == []

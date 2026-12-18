"""Wave 28.22 — Hermes Marketplace validation, packaging compliance & catalog admission gate.

Hermetic tests: throwaway ``HERMES_HOME`` / SQLite bus, zero LLM calls. The live host-CLI
checks (``hermes plugins doctor`` / ``validate``) run only when a ``hermes`` CLI is on PATH
(CI runs them as blocking steps in the ``host-doctor`` job).

| id | boundary |
|---|---|
| `MC-01` | manifest v2 is doctor/validate clean: every middleware ``register()`` adds is declared in ``provides_middleware`` |
| `MC-02` | registration makes zero network socket calls (in-process profile) |
| `MC-03` | ``pyproject.toml`` declares zero dependencies, ``requires-python >=3.11``, no build backend, version lockstep |
| `MC-04` | private Hermes-core import audit: exact documented guarded-fallback baseline, zero new private imports |
| `MC-05` | desktop source/bundle carries zero ``eval``/``new Function`` and no disallowed dynamic import |
| `MC-06` | no raw ``.env`` / ``auth.json`` reads in plugin runtime code |
| `MC-07` | catalog entry draft is admission-shaped, mirrors the manifest capabilities, pins a 40-hex SHA, and carries the Rule 13 disclosure |
| `MC-08` | ``scripts/install.py --lifecycle`` cold install -> verify -> enable -> config -> idle-tasks -> update -> remove with ``plugin_data_dir("hermes-swarm")`` intact |
| `MC-09` | ``scripts/install.py --uninstall`` reports and preserves ``plugin-data`` |
| `MC-10` | CI has blocking ``hermes plugins doctor packages/plugin --ci`` and ``validate packages/plugin --install-deps`` gates plus the 3-OS clean-profile lifecycle |
| `MC-11` | ``docs/MARKETPLACE-CHECKLIST.md`` has 36 rows and its summary matches the row statuses |
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from _kit import PLUGIN_DIR, REPO_ROOT, canonical_version, load

init = load("__init__")
bus = load("bus")
tools = load("tools")
rs = load("runtime_state")

MANIFEST_PATH = PLUGIN_DIR / "plugin.yaml"
PYPROJECT_PATH = PLUGIN_DIR / "pyproject.toml"
DESKTOP_DIR = REPO_ROOT / "packages" / "desktop"
CI_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"
CATALOG_DRAFT = REPO_ROOT / "docs" / f"v{canonical_version().split('.')[1]}" / "plugin-catalog-entry.yaml"
CHECKLIST = REPO_ROOT / "docs" / "MARKETPLACE-CHECKLIST.md"
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install.py"

# FROZEN from hermes_cli/data/plugin_api.json (the published plugin API). A Hermes import is
# public when its module is listed here (any non-underscore name) or the exact module:name is
# listed. Update BOTH this snapshot and the private baseline together when the host API moves.
PUBLIC_MODULES = frozenset(
    {
        "agent.acp_client",
        "agent.delegation_backends",
        "agent.delegation_provider",
        "agent.memory_provider",
        "agent.runtime_cwd",
        "gateway.session_context",
        "hermes_cli.config",
        "hermes_cli.config_effective",
        "hermes_cli.plugin_events",
        "hermes_constants",
        "persistence.conversation.messages",
        "persistence_assembly",
    }
)
PUBLIC_NAMES = frozenset(
    {
        "hermes_cli.auth:resolve_external_process_provider_credentials",
        "persistence_assembly:open_persistence",
        "persistence_assembly:profile_scope",
        "persistence_assembly:store_exists",
    }
)


# ── 1. MC-01: manifest v2 completeness & middleware parity ────────────────────


def _manifest() -> dict:
    yaml = pytest.importorskip("yaml", reason="the test matrix installs PyYAML")
    data = yaml.safe_load(MANIFEST_PATH.read_text(encoding="utf-8")) or {}
    assert isinstance(data, dict)
    return data


def test_manifest_v2_declares_registered_middleware():
    manifest = _manifest()
    assert manifest["manifest_version"] == 2 and manifest["api_version"] == 1
    assert manifest["version"] == canonical_version()
    assert manifest["kind"] == "standalone"
    assert manifest["license"] == "MIT"
    assert manifest["requires_hermes"].strip()
    # Wave 28.18B registers ``tool_request`` through ``ctx.register_middleware``; validate's
    # "declared middleware" check fails admission until the manifest declares it.
    assert manifest["provides_middleware"] == ["tool_request"]
    assert manifest["requires_env"] == []
    # Manifest v2 stays complete: every doctor-shaped key the wave owns is present.
    for key in (
        "capabilities",
        "config_keys",
        "requires_plugins",
        "provides_tools",
        "provides_hooks",
        "provides_commands",
        "provides_skills",
        "provides_locales",
        "config_schema",
    ):
        assert key in manifest, f"plugin.yaml missing manifest-v2 key {key!r}"
    assert set(manifest["provides_tools"]) == set(init.PUBLIC_HIVE_TOOL_NAMES)
    assert len(manifest["provides_tools"]) == 9
    assert len(manifest["provides_hooks"]) == 29
    # Every config_schema type stays inside the host's accepted set.
    known = {"str", "string", "int", "integer", "float", "number", "bool", "boolean", "list", "array", "dict", "object", "secret"}
    for key, spec in manifest["config_schema"].items():
        declared = spec.get("type")
        assert declared is None or str(declared).lower() in known, f"config_schema[{key}] type {declared!r}"


# ── 2. MC-02: network-free registration ───────────────────────────────────────


class _RecordingCtx:
    """Minimal host ctx: records registrations, answers the config/cwd probes."""

    def __init__(self, cwd: Path) -> None:
        self._cwd = str(cwd)
        self.config: dict = {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, dict] = {}
        self.middlewares: dict[str, list] = {}
        self.sections: dict[str, object] = {}

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd

    def register_tool(self, *, name, toolset="", schema=None, handler=None, **_kw):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_middleware(self, kind, fn, **_kw):
        self.middlewares.setdefault(str(kind), []).append(fn)

    def register_skill(self, name, path, description="", frontmatter=None):
        self.skills[f"hermes-swarm:{name}"] = {"path": Path(path), "description": description, "frontmatter": frontmatter}

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.sections[name] = fn

    def on_unload(self, fn):
        pass


@pytest.fixture
def clean_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "plugin-data"))
    monkeypatch.delenv("SWARM_LEASE_DIR", raising=False)
    monkeypatch.delenv("HERMES_SWARM_LEASE_DIR", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    tools.set_ctx(None)
    init._PLUGIN_CTX = None  # noqa: SLF001
    yield tmp_path
    tools.set_ctx(None)
    init._PLUGIN_CTX = None  # noqa: SLF001


def test_registration_is_network_free_and_matches_declared_capabilities(clean_home, monkeypatch):
    import socket

    def _no_network(*_a, **_kw):
        raise AssertionError("register() attempted a network socket call")

    monkeypatch.setattr(socket, "socket", _no_network)
    monkeypatch.setattr(socket, "create_connection", _no_network)

    ctx = _RecordingCtx(clean_home)
    init.register(ctx)

    manifest = _manifest()
    assert {t["name"] for t in ctx.tools} == set(manifest["provides_tools"])
    assert set(ctx.hooks) == set(manifest["provides_hooks"])
    assert set(ctx.middlewares) == set(manifest["provides_middleware"]) == {"tool_request"}
    assert set(manifest["provides_skills"]) == {"swarm", "swarm-cooperation"}
    assert "hermes-swarm:swarm" in ctx.skills and "hermes-swarm:swarm-cooperation" in ctx.skills


# ── 3. MC-03: pyproject packaging declaration ─────────────────────────────────


def test_pyproject_is_zero_dependency_and_python311_floor():
    document = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    project = document["project"]
    assert project["name"] == "hermes-swarm"
    assert project["version"] == canonical_version() == _manifest()["version"]
    assert project["requires-python"] == ">=3.11"
    assert project["dependencies"] == []
    assert "build-system" not in document
    assert "optional-dependencies" not in project
    assert not document.get("dependency-groups")


# ── 4. MC-04: private core import audit ───────────────────────────────────────

# Every private Hermes-core import that remains is a guarded try/except fallback for hosts
# that lack the newer public seam. Exact baseline: a new private import fails this test, and
# removing one requires updating the baseline (so the list never silently rots).
PRIVATE_BASELINE = sorted(
    [
        "_guard/paths.py:398 tools.env_var_tools.get_current_working_directory",
        "_hooks/db_queries.py:683 agent.subagents.registry",
        "_hooks/lifecycle.py:633 tools.calls.suppress_post_tool_call_hook",
        "_hooks/lifecycle.py:658 agent.subagents.sessions.stored_child_session",
        "_hooks/opt_in.py:245 agent.title_generator",
        "_hooks/telemetry_store.py:271 agent.usage_pricing.CanonicalUsage",
        "_hooks/telemetry_store.py:271 agent.usage_pricing.estimate_usage_cost",
        "_hooks/telemetry_store.py:271 agent.usage_pricing.normalize_usage",
        "_host/delegation_compat.py:344 hermes_cli.profiles",
        "_host/delegation_compat.py:369 hermes_cli.profiles",
        "_policies/capability.py:363 agent.subagents.toolsets._expand_parent_toolsets",
        "_runner/hermes_bridge.py:85 agent.daemon_pool.DaemonThreadPoolExecutor",
        "_runner/spawn.py:724 agent.subagents.sessions.stored_child_session",
        "_runner/stream_callbacks.py:79 agent.display.get_tool_emoji",
    ]
)

HERMES_ROOTS = frozenset(
    {
        "agent",
        "cli",
        "gateway",
        "hermes_agent",
        "hermes_cli",
        "hermes_constants",
        "hermes_platform",
        "hermes_state",
        "hermes_time",
        "hermes_yaml",
        "model_tools",
        "persistence",
        "persistence_assembly",
        "plugins",
        "pm",
        "process_identity",
        "providers",
        "run_agent",
        "sqlite_support",
        "storage_errors",
        "storage_limits",
        "storage_user_copy",
        "tools",
        "toolsets",
    }
)


def _runtime_files() -> list[tuple[Path, Path]]:
    files = []
    for path in sorted(PLUGIN_DIR.rglob("*.py")):
        rel = path.relative_to(PLUGIN_DIR)
        if any(part in ("tests", "__pycache__") or part.startswith(".") for part in rel.parts):
            continue
        files.append((path, rel))
    return files


def _local_modules(files: list[tuple[Path, Path]]) -> set[str]:
    names: set[str] = set()
    for _path, rel in files:
        parts = list(rel.with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        for start in range(len(parts)):
            for end in range(start + 1, len(parts) + 1):
                names.add(".".join(parts[start:end]))
    return names


def _is_public(module: str, name: str) -> bool:
    if module in PUBLIC_MODULES and (not name or not name.startswith("_")):
        return True
    return f"{module}:{name}" in PUBLIC_NAMES


def _hermes_import_sites() -> list[tuple[str, int, str, str, ast.AST, ast.AST]]:
    """(rel, line, module, name, node, tree) for every Hermes-core import in runtime files."""
    files = _runtime_files()
    local = _local_modules(files)
    sites: list[tuple[str, int, str, str, ast.AST, ast.AST]] = []
    for path, rel in files:
        tree = ast.parse(path.read_text(encoding="utf-8-sig", errors="replace"))
        skipped: set[int] = set()
        for node in ast.walk(tree):
            test = getattr(node, "test", None)
            if isinstance(node, ast.If) and (getattr(test, "id", None) or getattr(test, "attr", None)) == "TYPE_CHECKING":
                skipped |= {id(n) for stmt in node.body for n in ast.walk(stmt)}
        for node in ast.walk(tree):
            if id(node) in skipped:
                continue
            pairs: list[tuple[str, str]] = []
            if isinstance(node, ast.Import):
                pairs = [(alias.name, "") for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                pairs = [(node.module, alias.name) for alias in node.names]
            elif (
                isinstance(node, ast.Call)
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
                and ast.unparse(node.func) in ("importlib.import_module", "import_module")
            ):
                pairs = [(node.args[0].value, "")]
            for module, name in pairs:
                if module.split(".")[0] in HERMES_ROOTS and module not in local:
                    sites.append((rel.as_posix(), node.lineno, module, name, node, tree))
    return sites


def _is_guarded_private_import(node: ast.AST, tree: ast.AST) -> bool:
    """True when the node sits inside a try/except catching Exception/ImportError.

    A ``_load_*`` helper is the documented deferred-loader shape (``_load_hermes_title_helpers``
    is called inside the caller's try/except, returning early when the private module is
    absent), so an import there counts as guarded too.
    """
    parents: dict[int, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[id(child)] = parent
    current = node
    while id(current) in parents:
        current = parents[id(current)]
        if isinstance(current, ast.Try):
            for handler in current.handlers:
                caught = handler.type
                if caught is None:
                    return True
                names = []
                if isinstance(caught, ast.Tuple):
                    names = [ast.unparse(elt) for elt in caught.elts]
                else:
                    names = [ast.unparse(caught)]
                if {n.rpartition(".")[2] for n in names} & {"Exception", "ImportError", "ModuleNotFoundError", "BaseException"}:
                    return True
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if current.name.startswith("_load_"):
                return True
            continue
    return False


def test_private_core_import_audit_is_exact_and_guarded():
    sites = _hermes_import_sites()
    private_sites = [s for s in sites if not _is_public(s[2], s[3])]
    actual = sorted(
        f"{rel}:{line} {f'{module}.{name}' if name else module}"
        for rel, line, module, name, _node, _tree in private_sites
    )
    assert actual == PRIVATE_BASELINE, (
        "private Hermes-core imports drifted from the documented baseline; use public ctx.*/plugin APIs "
        f"or update PRIVATE_BASELINE with a reason.\nnew: {sorted(set(actual) - set(PRIVATE_BASELINE))}\n"
        f"gone: {sorted(set(PRIVATE_BASELINE) - set(actual))}"
    )
    # Every remaining private import must be a guarded fallback that degrades when the host
    # module is absent — never an unconditional dependency on a core internal.
    for rel_s, line, module, name, node, tree in private_sites:
        assert _is_guarded_private_import(node, tree), f"unguarded private import {rel_s}:{line} {module}.{name}"


# ── 5. MC-05: desktop surface has no eval / new Function ──────────────────────


def test_desktop_source_and_bundle_have_no_eval_or_new_function():
    js_files = sorted((DESKTOP_DIR / "src").glob("*.js")) + [DESKTOP_DIR / "plugin.js"]
    assert js_files and (DESKTOP_DIR / "plugin.js").is_file()
    patterns = [
        (re.compile(r"(?<![\w.$])eval\s*\("), "eval("),
        (re.compile(r"\bnew\s+Function\s*\("), "new Function("),
        (re.compile(r"(?<![\w.$])Function\s*\("), "Function("),
    ]
    for path in js_files:
        text = path.read_text(encoding="utf-8", errors="replace")
        for rx, label in patterns:
            match = rx.search(text)
            assert match is None, f"{path.relative_to(REPO_ROOT)} contains {label} near offset {match.start() if match else 0}"
    # Dynamic import() may only name the SDK or React; app chunks/blob/http URLs are refused.
    import_re = re.compile(r"""(?<![\w.$])import\s*\(\s*['"]([^'"]+)['"]""")
    allowed = {"@hermes/plugin-sdk", "react"}
    for path in js_files:
        for target in import_re.findall(path.read_text(encoding="utf-8", errors="replace")):
            assert target in allowed, f"{path.relative_to(REPO_ROOT)} dynamically imports {target!r}"


# ── 6. MC-06: no raw .env / auth.json reads ───────────────────────────────────


def test_plugin_runtime_never_reads_dotenv_or_auth_json_directly():
    offenders: list[str] = []
    for path, rel in _runtime_files():
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name not in {"open", "read_text", "read_bytes", "load", "safe_load", "read_string"}:
                continue
            for arg in [*node.args, *(kw.value for kw in node.keywords)]:
                for sub in ast.walk(arg):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                        low = sub.value.replace("\\", "/").lower()
                        if low == ".env" or low.endswith("/.env") or "auth.json" in low:
                            offenders.append(f"{rel.as_posix()}:{node.lineno} {name}({sub.value!r})")
    assert offenders == [], f"raw .env/auth.json reads are refused by Catalog Rule 11: {offenders}"


# ── 7. MC-07: catalog entry draft ─────────────────────────────────────────────


def test_catalog_draft_is_admission_shaped_and_mirrors_manifest():
    yaml = pytest.importorskip("yaml")
    data = yaml.safe_load(CATALOG_DRAFT.read_text(encoding="utf-8")) or {}
    manifest = _manifest()
    for key in ("name", "repo", "sha", "subdir", "description", "maintainer", "capabilities"):
        assert data.get(key), f"catalog draft missing {key!r}"
    assert data["name"] == "hermes-swarm"
    assert data["repo"].startswith("https://github.com/")
    assert re.fullmatch(r"[0-9a-f]{40}", str(data["sha"]))
    assert data["subdir"] == "packages/plugin"
    assert data["requires_hermes"] == manifest["requires_hermes"]
    assert data["version"] == manifest["version"]
    assert data["tier"] in ("community", "verified", "official")
    assert data["tier"] == "community"  # only Nous maintainers set official/verified
    assert data["default"] in (False, None) and data.get("onboarding") in (False, None)
    assert "Disclosure" in data["description"] and "Rule 13" in data["description"]

    caps = data["capabilities"]
    assert set(caps) == {"provides_tools", "provides_hooks", "provides_middleware", "requires_env"}
    assert caps["provides_tools"] == manifest["provides_tools"]
    assert caps["provides_hooks"] == manifest["provides_hooks"]
    assert caps["provides_middleware"] == manifest["provides_middleware"] == ["tool_request"]
    assert caps["requires_env"] == manifest["requires_env"] == []

    text = CATALOG_DRAFT.read_text(encoding="utf-8")
    assert not re.search(r"(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|BEGIN (RSA|OPENSSH|EC) PRIVATE KEY)", text)
    assert not re.search(r"C:[\\/]Users[\\/](?!user)", text)
    assert not re.search(r"/home/[a-z]", text)


# ── 8. MC-08 / MC-09: clean-profile lifecycle & plugin-data persistence ───────


def _shim(tmp_path: Path) -> tuple[Path, Path]:
    log = tmp_path / "hermes-shim.log"
    shim = tmp_path / "hermes_shim.py"
    shim.write_text(
        "import os, shutil, sys\n"
        "from pathlib import Path\n"
        "log = Path(os.environ['LIFECYCLE_SHIM_LOG'])\n"
        "with log.open('a', encoding='utf-8') as fh:\n"
        "    fh.write(' '.join(sys.argv[1:]) + '\\n')\n"
        "args = sys.argv[1:]\n"
        "home = Path(os.environ['HERMES_HOME'])\n"
        "if args[:2] == ['plugins', 'remove']:\n"
        "    shutil.rmtree(home / 'plugins' / 'hermes-swarm', ignore_errors=True)\n"
        "if args[:2] == ['plugins', 'enable']:\n"
        "    raise SystemExit(0)\n"
        "print('shim:', ' '.join(args))\n",
        encoding="utf-8",
    )
    return shim, log


def _run_install(*args: str, env: dict | None = None, timeout: int = 300) -> subprocess.CompletedProcess:
    full_env = dict(os.environ)
    full_env["PYTHONUTF8"] = "1"
    full_env.update(env or {})
    return subprocess.run(
        [sys.executable, str(INSTALL_SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=full_env,
        check=False,
        timeout=timeout,
    )


def test_install_lifecycle_clean_profile_preserves_plugin_data(tmp_path):
    home = tmp_path / "life-home"
    shim, log = _shim(tmp_path)
    env = {"HERMES_SWARM_HERMES_CLI": str(shim), "LIFECYCLE_SHIM_LOG": str(log)}
    proc = _run_install("--hermes-home", str(home), "--lifecycle", "--require-hermes-cli", env=env)
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    out = proc.stdout
    assert "lifecycle: OK" in out
    assert "plugin_data_dir" in out or "plugin-data preserved" in out
    # A clean profile is required: the same home now has no installed plugin, but a second run
    # after a manual re-install must refuse instead of overwriting the user's profile.
    calls = log.read_text(encoding="utf-8").splitlines()
    assert "plugins enable hermes-swarm --no-allow-tool-override" in calls
    assert "plugins config hermes-swarm" in calls
    assert "plugins idle-tasks hermes-swarm" in calls
    assert "plugins remove hermes-swarm" in calls
    # plugin_data_dir("hermes-swarm") persisted across remove/uninstall
    canary = home / "plugin-data" / "hermes-swarm" / "lifecycle-canary.txt"
    assert canary.is_file() and canary.read_text(encoding="utf-8").startswith("hermes-swarm-lifecycle:")
    assert not (home / "plugins" / "hermes-swarm").exists()
    assert not (home / "desktop-plugins" / "hermes-swarm").exists()
    assert not (home / "skills" / "swarm").exists()

    # Non-clean profile refusal (install into a fresh home, then re-run lifecycle there).
    dirty = tmp_path / "dirty-home"
    install = _run_install("--hermes-home", str(dirty))
    assert install.returncode == 0, install.stderr[-1000:]
    again = _run_install("--hermes-home", str(dirty), "--lifecycle", env=env)
    assert again.returncode == 1
    assert "needs a clean profile" in (again.stdout + again.stderr)


def test_install_lifecycle_without_host_cli_skips_cli_steps(tmp_path):
    home = tmp_path / "nohome"
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    env = {"PATH": str(empty_bin), "HERMES_SWARM_HERMES_CLI": ""}
    proc = _run_install("--hermes-home", str(home), "--lifecycle", env=env)
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert "lifecycle: OK" in proc.stdout
    assert "hermes CLI not found" in proc.stdout
    # --require-hermes-cli must fail closed when no CLI can be found.
    missing = _run_install("--hermes-home", str(tmp_path / "nohome2"), "--lifecycle", "--require-hermes-cli", env=env)
    assert missing.returncode == 1


def test_installer_uninstall_reports_and_preserves_plugin_data(tmp_path):
    home = tmp_path / "uninstall-home"
    install = _run_install("--hermes-home", str(home))
    assert install.returncode == 0, install.stderr[-1000:]
    data_dir = home / "plugin-data" / "hermes-swarm"
    data_dir.mkdir(parents=True, exist_ok=True)
    canary = data_dir / "keep.db"
    canary.write_bytes(b"sqlite-canary")
    uninstall = _run_install("--hermes-home", str(home), "--uninstall")
    assert uninstall.returncode == 0, uninstall.stderr[-1000:]
    assert "db: plugin-data is never touched" in uninstall.stdout
    assert canary.is_file() and canary.read_bytes() == b"sqlite-canary"
    assert not (home / "plugins" / "hermes-swarm").exists()


# ── 9. MC-10: CI gates ────────────────────────────────────────────────────────


def test_ci_has_blocking_doctor_validate_gates_and_three_os_lifecycle():
    yaml = pytest.importorskip("yaml")
    workflow = yaml.safe_load(CI_PATH.read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    test_job = jobs["test"]
    matrix_os = test_job["strategy"]["matrix"]["os"]
    assert set(matrix_os) == {"ubuntu-latest", "macos-latest", "windows-latest"}

    def steps(job: dict) -> list[dict]:
        return [step for step in job["steps"] if isinstance(step, dict)]

    all_runs = [(job_name, step) for job_name, job in jobs.items() for step in steps(job)]

    def find_run(needle: str) -> list[tuple[str, dict]]:
        return [(name, step) for name, step in all_runs if needle in str(step.get("run", ""))]

    doctor = find_run("hermes plugins doctor packages/plugin --ci")
    validate = find_run("hermes plugins validate packages/plugin --install-deps")
    assert doctor, "CI must run `hermes plugins doctor packages/plugin --ci`"
    assert validate, "CI must run `hermes plugins validate packages/plugin --install-deps`"
    for command, hits in (("doctor", doctor), ("validate", validate)):
        for job_name, step in hits:
            assert not step.get("continue-on-error"), f"{command} gate in {job_name} must be blocking"
            assert not step.get("if"), f"{command} gate in {job_name} must not be conditional"

    lifecycle_steps = find_run("scripts/install.py --hermes-home \"$LIFE_HOME\" --lifecycle")
    assert lifecycle_steps, "clean-profile lifecycle step missing from CI"
    # 3-OS matrix: the lifecycle runs in the test job on all three runners ...
    in_test_job = [step for step in steps(test_job) if "--lifecycle" in str(step.get("run", ""))]
    assert in_test_job, "the 3-OS test job must run the clean-profile lifecycle"
    # ... and the host-doctor job runs it against the real bootstrapped CLI, required.
    host_steps = [step for step in steps(jobs["host-doctor"]) if "--lifecycle" in str(step.get("run", ""))]
    assert host_steps and any("--require-hermes-cli" in str(step.get("run", "")) for step in host_steps)
    # Fresh bundle parity gate exists so a stale committed plugin.js cannot pass.
    assert find_run("git diff --exit-code -- packages/desktop/plugin.js")


# ── 10. MC-11: marketplace checklist truth ────────────────────────────────────


def test_marketplace_checklist_has_36_rows_and_summary_matches():
    text = CHECKLIST.read_text(encoding="utf-8")
    rows: dict[int, str] = {}
    for line in text.splitlines():
        match = re.match(r"^\|\s*(\d+)\s*\|[^|]*\|\s*\*\*([^*]+)\*\*\s*\|", line)
        if match:
            rows[int(match.group(1))] = match.group(2).strip()
    assert sorted(rows) == list(range(1, 37)), f"checklist rows: {sorted(rows)}"
    statuses = list(rows.values())
    pass_count = sum(1 for s in statuses if s.startswith("PASS"))
    unverified_count = sum(1 for s in statuses if s.startswith("UNVERIFIED"))
    assert pass_count + unverified_count == 36
    summary = dict(re.findall(r"^\|\s*(PASS|UNVERIFIED)\s*\|\s*(\d+)\s*\|", text, re.MULTILINE))
    assert int(summary["PASS"]) == pass_count, f"summary PASS {summary['PASS']} != rows {pass_count}"
    assert int(summary["UNVERIFIED"]) == unverified_count, f"summary UNVERIFIED {summary['UNVERIFIED']} != rows {unverified_count}"
    assert "**Total** | **36**" in text
    # Rows this wave closes truthfully; rows still open must not be claimed as PASS.
    assert rows[3] == "PASS"
    assert rows[29] == "PASS"
    assert rows[33] == "UNVERIFIED"  # no marketplace listing is published by this wave


# ── 11. Optional live host-CLI gates (host-doctor job runs these blocking) ────


@pytest.mark.skipif(shutil.which("hermes") is None, reason="no hermes CLI on PATH (CI host-doctor job runs the gates)")
def test_live_host_doctor_and_validate_pass_on_packages_plugin(tmp_path):
    env = dict(os.environ)
    env["HERMES_HOME"] = str(tmp_path / "host-home")
    env["PYTHONUTF8"] = "1"
    doctor = subprocess.run(
        ["hermes", "plugins", "doctor", str(PLUGIN_DIR), "--ci"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )
    assert doctor.returncode == 0, (doctor.stdout or "") + (doctor.stderr or "")
    validate = subprocess.run(
        ["hermes", "plugins", "validate", str(PLUGIN_DIR), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )
    assert validate.returncode == 0, (validate.stdout or "")[-2000:] + (validate.stderr or "")[-2000:]
    payload = json.loads(validate.stdout)
    assert payload["ok"] is True
    failed = [c for c in payload.get("checks", []) if not c.get("ok")]
    assert failed == [], f"validate failed checks: {failed}"

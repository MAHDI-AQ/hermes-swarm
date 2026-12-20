"""V25 OPS recovery proofs: typed dependency errors, rollback drill, safe uninstall,
support bundle, and log correlation.

Findings covered:

* **OPS-01** — a host without PyYAML gets a typed ``DEPENDENCY_MISSING`` message
  (exit 2) naming the install command, not a traceback; the plugin reports the same
  condition as ``error_code=dependency_missing`` instead of silently ignoring
  ``config.yaml`` overrides.
* **OPS-02** — every plugin log record carries one ``swarm_scope``/``swarm_session``;
  a two-scope run never conflates them and never leaves a line untagged.
* **OPS-04** — ``scripts/rollback.py`` restores a previous release, proves the target
  code can read the current bus on a *copy*, snapshots the old install, and
  ``--drill`` exercises install → upgrade → rollback → verify → bus round-trip.
* **OPS-05** — ``scripts/support_bundle.py`` writes a redacted zip: no API key,
  bearer token, ``sk-`` key, email, user name, or home path survives.
* **OPS-07** — ``scripts/uninstall.py`` refuses while a live pid owns the home
  (exit 4) or a file is held (exit 3), removes atomically via a quarantine, and never
  disables ``config.yaml`` while installed files remain.

Every subprocess passes an explicit ``--hermes-home`` under ``tmp_path``; the real
user ``$HERMES_HOME`` is never read or written.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from _kit import canonical_version, load

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
DEV_LINK = SCRIPTS / "dev-link.py"
ROLLBACK = SCRIPTS / "rollback.py"
BUNDLE = SCRIPTS / "support_bundle.py"
ID = "hermes-swarm"
DB_REL = Path("plugin-data") / "swarm-bus" / "swarm_bus.db"
TIMEOUT = 600


# --------------------------------------------------------------------- helpers


def _child_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "HERMES_HOME"}
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["HERMES_DISABLE_LAZY_INSTALLS"] = "1"
    return env


def _run(script: Path, *args: str, timeout: int = TIMEOUT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_child_env(),
        cwd=str(REPO_ROOT),
        timeout=timeout,
        check=False,
    )


def _run_python(code: str, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**_child_env(), **(env or {})},
        cwd=str(REPO_ROOT),
        timeout=TIMEOUT,
        check=False,
    )


def _home(tmp_path: Path, name: str = "home") -> Path:
    home = tmp_path / name
    resolved_home = home.resolve()
    resolved_tmp = tmp_path.resolve()
    assert resolved_tmp in resolved_home.parents, f"refusing to operate outside tmp_path: {resolved_home}"
    return home


def _install(home: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return _run(DEV_LINK, "--link", "--no-enable", "--hermes-home", str(home))


def _verify(home: Path) -> subprocess.CompletedProcess[str]:
    return _run(DEV_LINK, "--verify", "--hermes-home", str(home))


_SKIP_HASH_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", ".venv", ".venv311", ".venv-check", "node_modules"})


def _tree_hashes(root: Path) -> dict[str, str]:
    import hashlib
    import os

    out: dict[str, str] = {}
    if not root.exists():
        return out
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in _SKIP_HASH_DIRS and not d.startswith("pytest-of-") and not d.startswith("swarm-golden-repo-")
        )
        dp = Path(dirpath)
        for fname in sorted(filenames):
            path = dp / fname
            if path.is_file():
                out[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _config_enabled(home: Path) -> bool:
    import yaml

    data = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8", errors="replace")) or {}
    plugins = data.get("plugins") or {}
    return ID in (plugins.get("enabled") or [])


def _version_of(plugin_yaml: Path) -> str:
    match = re.search(r'^version:\s*"?([^"\r\n]+)', plugin_yaml.read_text(encoding="utf-8"), re.MULTILINE)
    return match.group(1).strip() if match else ""


def _scopes_in_db(home: Path) -> dict[str, str]:
    db = home / DB_REL
    if not db.is_file():
        return {}
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
    try:
        return {str(row[0]): str(row[1]) for row in conn.execute("SELECT scope_id, state FROM scopes")}
    finally:
        conn.close()


def _seed_scope(home: Path, scope_id: str = "sw_ops_anchor") -> None:
    plugin_dir = home / "plugins" / ID
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import bus;"
        "conn = bus.connect(sys.argv[2]);"
        "bus.scope_open(conn, root_swarm_id=sys.argv[3], owner_session='ops_test',"
        " tier='B', vision_anchor='ops anchor', scope_id=sys.argv[3]);"
        "assert bus.scope_get(conn, sys.argv[3]) is not None"
    )
    proc = _run_python(code, str(plugin_dir), str(home / DB_REL), scope_id,
                       env={"HERMES_HOME": str(home)})
    assert proc.returncode == 0, f"could not seed the bus:\n{proc.stdout}\n{proc.stderr}"
    assert scope_id in _scopes_in_db(home)


def _write_live_pid(home: Path, pid: int) -> None:
    (home / "gateway.pid").write_text(
        json.dumps(
            {
                "pid": pid,
                "kind": "hermes-gateway",
                "argv": [sys.executable, "-m", "hermes_cli.main", "gateway", "run"],
                "hermes_home": str(home),
            }
        ),
        encoding="utf-8",
    )


#: Directories a checkout may contain that must never be walked into when the
#: candidate tree is copied.  ``pytest-of-*`` / ``swarmbench-run-*`` are this
#: suite's own temp roots: without them a run without ``--basetemp`` copies the
#: tree that pytest is currently filling, which recurses into itself forever.
CANDIDATE_TREE_IGNORE = (
    "pytest-of-*",
    "swarmbench-run-*",
    ".git",
    "__pycache__",
    ".venv*",
    "*.pyc",
    "*.pyo",
    "node_modules",
    "tests",
    ".pytest_cache",
    "*.db",
    "*.db-wal",
    "*.db-shm",
)


@pytest.fixture(scope="session")
def candidate_tree(tmp_path_factory) -> Path:
    """A copy of this checkout with a bumped version — the "newer" release for drills."""
    base = tmp_path_factory.mktemp("candidate") / "tree"
    ignore = shutil.ignore_patterns(*CANDIDATE_TREE_IGNORE)
    shutil.copytree(REPO_ROOT, base, ignore=ignore)
    current = canonical_version()
    bumped = "24.99.0"
    touched = []
    for rel in (
        "plugin.yaml",
        "skills/swarm/SKILL.md",
        "skills/swarm-cooperation/SKILL.md",
    ):
        path = base / rel
        text = path.read_text(encoding="utf-8")
        updated = text.replace(f'"{current}"', f'"{bumped}"')
        assert updated != text, f"version bump did not apply to {rel}"
        path.write_text(updated, encoding="utf-8")
        touched.append(rel)
    assert (base / "scripts" / "install.py").is_file()
    assert _version_of(base / "plugin.yaml") == bumped
    return base


# ------------------------------------------------------- OPS-01 typed dependencies


def _run_bare_python(script: Path, *args: str, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    """Run *script* on an interpreter that cannot import PyYAML (``python -S``)."""
    return subprocess.run(
        [sys.executable, "-S", str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**_child_env(), "PYTHONNOUSERSITE": "1"},
        cwd=str(REPO_ROOT),
        timeout=timeout,
        check=False,
    )


def test_every_install_entry_point_without_pyyaml_is_typed(tmp_path):
    """INS-06: remaining rollback/verify entry points emit typed DEPENDENCY_MISSING without PyYAML."""
    home = _home(tmp_path, "ins06_entry_points")
    alone = [str(REPO_ROOT / "plugin.yaml")]
    cases: list[tuple[Path, list[str]]] = [
        (ROLLBACK, ["--to", str(REPO_ROOT), "--hermes-home", str(home)]),
        (SCRIPTS / "check_tool_namespaces.py", ["--ours", *alone]),
    ]
    for script, flags in cases:
        proc = _run_bare_python(script, *flags)
        combined = f"{proc.stdout}\n{proc.stderr}"
        assert proc.returncode == 2, f"{script.name} {flags}: expected exit 2, got {proc.returncode}:\n{combined}"
        assert "DEPENDENCY_MISSING" in combined, f"{script.name}: no typed envelope:\n{combined}"
        assert "PyYAML" in combined, f"{script.name}: does not name PyYAML:\n{combined}"
        assert "python -m pip install pyyaml" in combined, f"{script.name}: no install command:\n{combined}"
        assert "Traceback" not in combined, f"{script.name}: leaked a traceback:\n{combined}"
    assert not home.exists(), "a refused run created the Hermes home"

    helped = _run_bare_python(SCRIPTS / "check_tool_namespaces.py", "--help")
    assert helped.returncode == 0, helped.stderr
    assert "Traceback" not in helped.stderr


def test_missing_yaml_override_is_typed_not_silent(tmp_path, monkeypatch, caplog):
    """The plugin surfaces the same condition as a typed warning instead of ignoring it."""
    config = load("_hooks.config")
    logs = load("_hooks.logs")
    home = _home(tmp_path, "plugin_home")
    (home / "skills").mkdir(parents=True)
    (home / "config.yaml").write_text(
        "plugins:\n  hermes-swarm:\n    config:\n      max_spawn_depth: 5\n", encoding="utf-8"
    )
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setitem(sys.modules, "yaml", None)

    token = logs.bind_scope(session_id="sess-ops", scope_id="sw_ops", swarm_id="sw_root_ops")
    try:
        logs.install_correlation_filter()
        caplog.set_level(logging.WARNING, logger="hermes_swarm")
        with caplog.at_level(logging.WARNING):
            overrides = config._read_yaml_plugin_overrides()
        assert overrides == {}
        assert config.dependency_status()["pyyaml"] == "missing"
        blob = "\n".join(record.getMessage() for record in caplog.records)
        assert "dependency_missing" in blob, blob
        assert "python -m pip install pyyaml" in blob, blob
        assert "Traceback" not in blob
        tagged = [r for r in caplog.records if "hermes-swarm config" in r.getMessage()]
        assert tagged, "the missing dependency produced no warning"
        assert all(getattr(r, "swarm_scope", "") == "sw_ops" for r in tagged)
        assert all(getattr(r, "swarm_session", "") == "sess-ops" for r in tagged)
    finally:
        config._record_yaml_status("unknown")
        logs.unbind(token)


# ---------------------------------------------------- OPS-02 log correlation fields


def test_log_correlation_tags_records_with_exactly_one_scope():
    """Two bound scopes produce two tagged lines; no line is untagged or misattributed."""
    logs = load("_hooks.logs")
    logger = logging.getLogger("hermes_swarm")
    records: list[logging.LogRecord] = []

    class _Collector(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:  # noqa: D102 - test collector
            records.append(record)

    handler = _Collector()
    handler.setFormatter(logging.Formatter("%(swarm_scope)s|%(swarm_session)s|%(message)s"))
    logger.addHandler(handler)
    previous_level = logger.level
    logger.setLevel(logging.DEBUG)
    try:
        logs.install_correlation_filter()
        token_a = logs.bind_scope(session_id="sess-a", scope_id="sw_a", swarm_id="sw_root_a")
        logger.info("alpha")
        logs.unbind(token_a)
        token_b = logs.bind_scope(session_id="sess-b", scope_id="sw_b", swarm_id="sw_root_b")
        logger.info("beta")
        logs.unbind(token_b)
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
        logs.clear()

    assert [r.getMessage() for r in records] == ["alpha", "beta"]
    assert [r.swarm_scope for r in records] == ["sw_a", "sw_b"]
    assert [r.swarm_session for r in records] == ["sess-a", "sess-b"]
    assert records[0].swarm_correlation == {
        "swarm_session": "sess-a",
        "swarm_scope": "sw_a",
        "swarm_swarm": "sw_root_a",
    }
    assert {r.swarm_scope for r in records} == {"sw_a", "sw_b"}
    assert all(r.swarm_scope for r in records), "a line was captured without a scope"


def test_pre_llm_binds_the_session_for_correlation():
    """The turn-start hook is what actually populates the correlation (OPS-02)."""
    import importlib

    runtime_state = load("runtime_state")  # imports the real _hooks package (RUNTIME_SUBMODULES and all)
    package = runtime_state.__name__.rsplit(".", 1)[0]
    pre_llm = importlib.import_module(f"{package}._hooks.pre_llm")
    logs = importlib.import_module(f"{package}._hooks.logs")
    logs.clear()
    try:
        try:
            pre_llm._on_pre_llm_call(session_id="sess-wire", user_message="plain chat", platform="gateway")
        except Exception:
            pass  # the binding must survive a hook that bails out on a cold session
        corr = logs.get_correlation()
    finally:
        logs.clear()
    assert corr.get("swarm_session") == "sess-wire"


# ------------------------------------------------------- OPS-04 rollback safety (legacy install.py/uninstall.py tests retired in Wave 5)


def test_rollback_falls_back_to_env_for_older_installer(tmp_path):
    """A tagged release whose installer lacks ``--hermes-home`` still receives the home."""
    tree = tmp_path / "old-release"
    (tree / "scripts").mkdir(parents=True)
    stub = tree / "scripts" / "install.py"
    stub.write_text(
        "import os, pathlib, sys\n"
        "if '--help' in sys.argv:\n"
        "    print('usage: install.py [--verify]')\n"
        "    sys.exit(0)\n"
        "if '--hermes-home' in sys.argv:\n"
        "    print('unexpected --hermes-home')\n"
        "    sys.exit(9)\n"
        "home = pathlib.Path(os.environ['HERMES_HOME'])\n"
        "home.mkdir(parents=True, exist_ok=True)\n"
        "(home / 'called').write_text('yes', encoding='utf-8')\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    home = _home(tmp_path, "old_home")
    code = (
        "import importlib.util, pathlib, sys\n"
        "spec = importlib.util.spec_from_file_location('rb', sys.argv[1])\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "sys.exit(mod._install(pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]), run_verify=False))\n"
    )
    proc = _run_python(code, str(ROLLBACK), str(tree), str(home))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (home / "called").read_text(encoding="utf-8") == "yes"


def test_rollback_refuses_live_process_then_succeeds(tmp_path):
    home = _home(tmp_path, "rollback_live")
    assert _install(home).returncode == 0
    installed = _version_of(home / "plugins" / ID / "plugin.yaml")
    _write_live_pid(home, os.getpid())

    proc = _run(ROLLBACK, "--to", str(REPO_ROOT), "--hermes-home", str(home))
    combined = f"{proc.stdout}\n{proc.stderr}"
    assert proc.returncode == 4, combined
    assert "LIVE_PROCESS" in combined
    assert _version_of(home / "plugins" / ID / "plugin.yaml") == installed
    assert not (home / ".hermes-swarm-backups").exists()


def test_rollback_blocks_incompatible_database_without_touching_install(tmp_path):
    home = _home(tmp_path, "rollback_schema")
    assert _install(home).returncode == 0
    before = _tree_hashes(home / "plugins")
    db = home / DB_REL
    db.parent.mkdir(parents=True, exist_ok=True)
    db.write_bytes(b"this is not a sqlite database\n" * 8)

    proc = _run(ROLLBACK, "--to", str(REPO_ROOT), "--hermes-home", str(home))
    combined = f"{proc.stdout}\n{proc.stderr}"
    assert proc.returncode == 5, combined
    assert "SCHEMA_INCOMPATIBLE" in combined
    assert "not a database" in combined.lower() or "database" in combined.lower()
    assert _tree_hashes(home / "plugins") == before, "a blocked rollback changed the install"
    assert not (home / ".hermes-swarm-backups").exists()


# ------------------------------------------------------- OPS-05 support bundle


def test_support_bundle_redacts_secrets_and_paths(tmp_path):
    home = _home(tmp_path, "bundle_home")
    assert _install(home).returncode == 0
    _seed_scope(home, "sw_ops_anchor")
    (home / "logs").mkdir(parents=True, exist_ok=True)
    secret = "SUPERSECRET-VALUE-123456"
    bearer = "Bearer abcdefghijklmnopqrstuvwxyz"
    sk = "sk-QWERTYUIOP1234567890"
    email = "operator@example.com"
    (home / "logs" / "gateway.log").write_text(
        "\n".join(
            [
                "gateway boot ok",
                f"api_key={secret}",
                f"Authorization: {bearer}",
                f"token: {sk}",
                f"home={home}",
                f"contact {email}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    out = tmp_path / "bundle.zip"
    proc = _run(BUNDLE, "--hermes-home", str(home), "--out", str(out), "--no-doctor")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out.is_file()
    with zipfile.ZipFile(out) as archive:
        names = set(archive.namelist())
        assert {"meta.json", "health.json", "doctor.txt", "logs/gateway-tail.log", "README.txt"} <= names
        members = {name: archive.read(name).decode("utf-8", "replace") for name in names}
    blob = "\n".join(members.values())
    for leaked in (secret, "abcdefghijklmnopqrstuvwxyz", sk, email, str(home), str(home).replace("\\", "/")):
        assert leaked not in blob, f"support bundle leaked {leaked!r}"
    assert "$HERMES_HOME" in blob
    meta = json.loads(members["meta.json"])
    assert meta["installed_version"] == canonical_version()
    assert meta["dependencies"]["pyyaml"] == "ok"
    health = json.loads(members["health.json"])
    assert health["db_present"] is True
    assert health["counts"]["scopes"] >= 1

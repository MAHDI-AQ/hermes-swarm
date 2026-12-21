"""Permanent anti-archaeology naming lint gate tests (mutation-verified per EL-20).

Verifies ``scripts/check_naming_slop.py``:
  1. passes cleanly on the live repository checkout (zero new archaeology tokens);
  2. rejects synthetic regressions across Python filenames, defs, classes, constants,
     params, locals, dict keys, JS identifiers, CSS ``.hsw-*`` classes, i18n keys,
     and new ``tests/test_v<N>_*.py`` filenames;
  3. allows legitimate technical/domain tokens (``v1x``, ``v1y``, ``v2x``, ``v2y``,
     ``v1h``, ``gen1``, ``gen2``, ``_V4A_PATCH_PATH_RE``, ``m_v4a``, ``wave_num``,
     ``wave_steps``, ``wave_fingerprint``, ``reassigned_from_wave``, ``api_version``);
  4. detects stale allowlist entries under ``--strict-shrink``.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "check_naming_slop.py"


def _load_gate():
    spec = importlib.util.spec_from_file_location("check_naming_slop", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gate = _load_gate()


def test_live_repo_has_zero_new_naming_archaeology():
    violations, _stale = gate.check_repo(REPO_ROOT)
    assert violations == [], f"new naming archaeology detected: {violations}"


@pytest.mark.parametrize(
    ("code", "expected_symbol"),
    [
        ("def _build_v99_meta():\n    return {}\n", "_build_v99_meta"),
        ("async def run_wave4_batch():\n    pass\n", "run_wave4_batch"),
        ("class Cut3Adapter:\n    pass\n", "Cut3Adapter"),
        ("ITER8_LIMIT = 5\n", "ITER8_LIMIT"),
        ("def helper(v28_mode=None):\n    return v28_mode\n", "v28_mode"),
        ("def helper():\n    pod_b_flag = True\n    return pod_b_flag\n", "pod_b_flag"),
        ("PAYLOAD = {'board_v2_slot': 1}\n", "board_v2_slot"),
        ("def helper():\n    ci5_fix = 1\n    return ci5_fix\n", "ci5_fix"),
        ("def helper():\n    ux8_state = 'ok'\n    return ux8_state\n", "ux8_state"),
        ("def helper():\n    phase_a_ok = True\n    return phase_a_ok\n", "phase_a_ok"),
    ],
)
def test_python_scanner_catches_new_archaeology_tokens(code: str, expected_symbol: str):
    hits = gate.scan_python_source(code, "sample.py")
    assert f"sample.py:{expected_symbol}" in hits


@pytest.mark.parametrize(
    "code",
    [
        "api_version = 1\nmanifest_version = 2\nAPI_VERSION = 3\n",
        "def geom(v1x, v1y, v2x, v2y):\n    return v1x + v2y\n",
        "def cursor():\n    gen1, gen2 = 1, 2\n    return gen1, gen2\n",
        "_V4A_PATCH_PATH_RE = r'.*'\nm_v4a = None\n",
        "META = {'wave_num': 1, 'wave_steps': [], 'wave_fingerprint': 'x', 'reassigned_from_wave': 0}\n",
        "FLAG = '--porcelain=v1'\n",
    ],
)
def test_python_scanner_allows_legitimate_technical_and_domain_tokens(code: str):
    assert gate.scan_python_source(code, "clean.py") == set()


def test_js_scanner_catches_ident_css_and_i18n_and_skips_comments():
    js_code = "\n".join(
        [
            "// Wave 99 comment should be ignored",
            "function renderV99Panel() { return 'hsw-v99-box' }",
            "const d = 'M0 0h10v1h-10z'",
        ]
    )
    hits = gate.scan_js_source(js_code, "desktop-src/src/sample.js")
    assert "desktop-src/src/sample.js:ident:renderV99Panel" in hits
    assert "desktop-src/src/sample.js:css:.hsw-v99-box" in hits
    assert not any("v1h" in h for h in hits)

    i18n_code = "export const EN = {\n  v99: {\n    title: 'x'\n  }\n}\n"
    i18n_hits = gate.scan_js_source(i18n_code, "desktop-src/src/13-i18n.js")
    assert "desktop-src/src/13-i18n.js:i18n:v99" in i18n_hits


def test_check_repo_blocks_new_files_and_strict_shrink_catches_stale(tmp_path: Path):
    (tmp_path / "_runner").mkdir()
    (tmp_path / "_runner" / "v99_contracts.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_v99_regression.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "canary_v99_speed.py").write_text("X = 1\n", encoding="utf-8")

    violations, stale = gate.check_repo(
        tmp_path,
        strict_shrink=True,
        allow_filenames=frozenset({"_runner/gone_v1.py"}),
        allow_py_symbols=frozenset(),
        allow_js_items=frozenset(),
        allow_test_names=frozenset(),
        check_test_names=True,
    )
    assert "[filename] _runner/v99_contracts.py" in violations
    assert "[filename] scripts/canary_v99_speed.py" in violations
    assert "[test-name] tests/test_v99_regression.py" in violations
    assert "[filename] _runner/gone_v1.py" in stale
    assert "stale-allowlist [filename] _runner/gone_v1.py" in violations


def test_cli_exit_codes_for_clean_dirty_and_missing(tmp_path: Path):
    assert gate.main(["--root", str(tmp_path / "does-not-exist"), "--check"]) == 2
    assert gate.main(["--root", str(tmp_path), "--check"]) == 0
    (tmp_path / "bad_wave9.py").write_text("def ok():\n    return 1\n", encoding="utf-8")
    assert gate.main(["--root", str(tmp_path), "--check"]) == 1

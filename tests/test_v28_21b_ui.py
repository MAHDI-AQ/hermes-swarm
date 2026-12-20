"""Wave 28.21B desktop UI contract tests.

Covers the five desktop-only deliverables:
  1. standalone `GET /ui` shell mount compatibility (config/context/mount API);
  2. lazy tab hydration + < 400 KB compressed initial boot budget;
  3. keyboard `j/k/r/a/u/1-5/Esc` + ARIA a11y;
  4. `plugin.hermes-swarm.settings.changed` live reload wiring;
  5. EN/AR RTL locale UI parity + direction metadata.
"""

from __future__ import annotations

import gzip
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "desktop-src"
SRC = DESKTOP / "src"
PLUGIN_JS = ROOT / "desktop" / "plugin.js"
NODE = shutil.which("node")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _run_node(tmp_path: Path, name: str, source: str) -> subprocess.CompletedProcess:
    if not NODE:
        pytest.skip("node is required for the desktop UI contract tests")
    script = tmp_path / name
    script.write_text(source, encoding="utf-8")
    return subprocess.run(
        [NODE, str(script)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


def test_plugin_bundle_exists_and_is_syntactically_valid(tmp_path):
    assert PLUGIN_JS.is_file(), "desktop/plugin.js must be built"
    if not NODE:
        pytest.skip("node is required for the desktop UI contract tests")
    res = subprocess.run([NODE, "--check", str(PLUGIN_JS)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert res.returncode == 0, res.stderr or res.stdout


def test_initial_boot_budget_and_lazy_tab_hydration():
    raw = PLUGIN_JS.read_bytes()
    compressed = gzip.compress(raw, compresslevel=9)
    assert len(compressed) < 400 * 1024, f"compressed initial boot is {len(compressed)} B (budget 400 KB)"

    bundled = raw.decode("utf-8")
    for marker in (
        "LAZY_TAB_BOOT_BUDGET_BYTES",
        "data-hsw-lazy-tab",
        "data-hsw-hydrated-tabs",
        "data-hsw-lazy-budget",
        "markTabHydrated",
        "LAZY_TAB_HYDRATION",
    ):
        assert marker in bundled, f"missing lazy hydration marker: {marker}"

    keyboard = _read(SRC / "10z-keyboard.js")
    assert "LAZY_TAB_BOOT_BUDGET_BYTES = 400 * 1024" in keyboard
    assert "overview: 'eager'" in keyboard
    assert "on-demand" in keyboard


def test_keyboard_shortcuts_and_lazy_hydration_behavior(tmp_path):
    src = (SRC / "10z-keyboard.js").resolve().as_uri()
    script = f"""
import * as kb from {json.dumps(src)};
const ev = (key, extra = {{}}) => ({{ key, target: {{ tagName: 'BODY' }}, preventDefault() {{}}, ...extra }});
const results = {{
  keys: ['j','k','r','a','u','1','2','3','4','5','Escape'].map(k => (kb.resolveCockpitShortcut(ev(k)) || {{}}).type || null),
  typing: kb.resolveCockpitShortcut({{ key: 'j', target: {{ tagName: 'INPUT' }} }}),
  modified: kb.resolveCockpitShortcut(ev('j', {{ ctrlKey: true }})),
  next: kb.cycleCockpitTab('overview', 1),
  prev: kb.cycleCockpitTab('overview', -1),
  select5: kb.resolveCockpitShortcut(ev('5')).tab,
  arrow: kb.resolveTablistNavigation({{ key: 'ArrowRight' }}, 'overview', false),
  arrowRtl: kb.resolveTablistNavigation({{ key: 'ArrowRight' }}, 'overview', true),
  parent: kb.parentScopeOf({{ scopes_tree: [{{ scope_id: 'root', depth: 0 }}, {{ scope_id: 'child', depth: 1 }}], active_scope: {{ scope_id: 'child' }} }}, 'child'),
  budget: kb.LAZY_TAB_BOOT_BUDGET_BYTES,
  hydrated: [kb.isTabHydrated('overview'), kb.isTabHydrated('board')],
  marked: [kb.markTabHydrated('board'), kb.isTabHydrated('board'), kb.hydratedTabCount()],
}};
console.log(JSON.stringify(results));
"""
    res = _run_node(tmp_path, "kb_probe.mjs", script)
    assert res.returncode == 0, res.stderr or res.stdout
    out = json.loads(res.stdout.strip().splitlines()[-1])
    assert out["keys"] == [
        "tab.step",
        "tab.step",
        "refresh",
        "palette",
        "scope.up",
        "tab.select",
        "tab.select",
        "tab.select",
        "tab.select",
        "tab.select",
        "escape",
    ]
    assert out["typing"] is None
    assert out["modified"] is None
    assert out["next"] == "board" and out["prev"] == "past"
    assert out["select5"] == "graph"
    assert out["arrow"] == "board" and out["arrowRtl"] == "past"
    assert out["parent"] == "root"
    assert out["budget"] == 400 * 1024
    assert out["hydrated"] == [True, False]
    assert out["marked"] == [True, True, 2]


def test_aria_roles_and_keyboard_wiring_in_bundle():
    bundled = _read(PLUGIN_JS)
    for marker in (
        "role: 'tablist'",
        "role: 'tab'",
        "role: 'tabpanel'",
        "'aria-selected'",
        "'aria-controls'",
        "'aria-keyshortcuts'",
        "'aria-live': 'polite'",
        "data-hsw-announcer",
        "resolveCockpitShortcut",
        "resolveTablistNavigation",
        "tabIndex: tab === name ? 0 : -1",
        "event.key === '?'",
        "ArrowRight",
        "Escape",
    ):
        assert marker in bundled, f"missing accessibility marker: {marker}"
    panel = _read(SRC / "11-panel.js")
    for key in ("'j'", "'k'", "'r'", "'a'", "'u'", "'escape'", "tab.step", "tab.select", "refresh", "palette", "scope.up"):
        assert key in _read(SRC / "10z-keyboard.js") or key in panel
    assert "a11y.closed" in panel and "a11y.refreshed" in panel and "a11y.tabOpened" in panel


def test_standalone_shell_mount_compatibility():
    """Wave 4 retired 13c-standalone.js in favor of Pillar 5 placement (13a-placement.js)."""
    assert not (SRC / "13c-standalone.js").exists(), "retired standalone module should not be resurrected"
    assert (SRC / "13a-placement.js").is_file(), "Pillar 5 placement controller must exist"
    bundled = _read(PLUGIN_JS)
    assert "SwarmSidecarSurface" in bundled and "SwarmComposerSurface" in bundled


def test_settings_changed_live_reload_event_wiring():
    index = _read(SRC / "14-index.js")
    settings = _read(SRC / "13b-settings.js")
    bundled = _read(PLUGIN_JS)
    assert "plugin.hermes-swarm.settings.changed" in index
    assert "applySwarmSettingsChanged" in index
    assert "ctx.onEvent('plugin.hermes-swarm.settings.changed'" in index
    assert "subscribeSwarmSettingsChanged" in settings
    assert "settings.reloaded" in settings
    for marker in ("applySwarmSettingsChanged", "subscribeSwarmSettingsChanged", "settings.changed", "hermes-swarm:settings-changed"):
        assert marker in bundled, f"missing live settings marker in bundle: {marker}"
    assert "function applySwarmSettingsChanged" in settings
    # The mounted surface refetches on the same event.
    assert "subscribeSwarmSettingsChanged(() => {" in _read(SRC / "11-panel.js")


def test_en_ar_rtl_locale_ui_parity(tmp_path):
    i18n_path = (SRC / "13-i18n.js").resolve()
    i18n_src = _read(i18n_path)
    assert "export function lookupSwarmCopy" in i18n_src
    script = f"""
import fs from 'node:fs';
const raw = fs.readFileSync({json.dumps(str(i18n_path))}, 'utf8')
  .replace('export function lookupSwarmCopy', 'function lookupSwarmCopy');
const code = "const PLUGIN_VERSION_FALLBACK='x';\\n" + raw + `
const flat = (obj, pfx = '') => Object.keys(obj || {{}}).flatMap(k => {{
  const v = obj[k]; const p = pfx ? pfx + '.' + k : k;
  return v && typeof v === 'object' && !Array.isArray(v) ? flat(v, p) : [p];
}}).sort();
console.log(JSON.stringify({{
  en: flat(EN), ar: flat(AR),
  enA11y: EN.a11y && EN.a11y.shortcutsHint,
  arA11y: AR.a11y && AR.a11y.shortcutsHint,
  arLocaleSwitch: AR.a11y && AR.a11y.localeSwitch,
  enReloaded: EN.settings && EN.settings.reloaded,
  arReloaded: AR.settings && AR.settings.reloaded,
  lookupAr: lookupSwarmCopy('ar', 'panel.title'),
  lookupEn: lookupSwarmCopy('en', 'panel.title'),
  lookupMissing: lookupSwarmCopy('ar', 'does.not.exist') ?? null,
}}));
`;
const out = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'));
"""
    res = _run_node(tmp_path, "i18n_probe.mjs", script)
    assert res.returncode == 0, res.stderr or res.stdout
    out = json.loads(res.stdout.strip().splitlines()[-1])
    assert out["en"] == sorted(out["en"]) and out["ar"] == sorted(out["ar"])
    assert set(out["en"]) == set(out["ar"]), "EN/AR key sets must match exactly"
    assert "a11y.shortcutsHint" in out["en"]
    assert "lazy.hydrated" in out["en"]
    assert "settings.reloaded" in out["en"]
    assert re.search(r"[\u0600-\u06FF]", out["arA11y"]), "Arabic a11y copy must be localized"
    assert re.search(r"[\u0600-\u06FF]", out["arLocaleSwitch"])
    assert re.search(r"[\u0600-\u06FF]", out["arReloaded"])
    assert out["enA11y"].startswith("j / k")
    assert out["lookupAr"] and re.search(r"[\u0600-\u06FF]", out["lookupAr"])
    assert out["lookupEn"] == "Swarm"
    assert out["lookupMissing"] is None

    # RTL + locale UI wiring in source and bundle.
    rtl = _read(SRC / "00-rtl.js")
    bundled = _read(PLUGIN_JS)
    styles = _read(SRC / "12-styles.js")
    for marker in ("useCockpitLocale", "makeCockpitTranslator", "setLocaleOverride", "dir", "rtl"):
        assert marker in rtl
    for marker in ("data-hsw-locale", "useCockpitLocale", "makeCockpitTranslator"):
        assert marker in bundled, f"missing locale UI marker in bundle: {marker}"
    assert '[dir="rtl"] .hsw-root' in styles

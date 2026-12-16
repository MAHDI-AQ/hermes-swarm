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
DESKTOP = ROOT / "packages" / "desktop"
SRC = DESKTOP / "src"
PLUGIN_JS = DESKTOP / "plugin.js"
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
    assert PLUGIN_JS.is_file(), "packages/desktop/plugin.js must be built"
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


def test_standalone_shell_mount_compatibility(tmp_path):
    bundled = _read(PLUGIN_JS)
    for marker in (
        "mountStandalone",
        "standaloneAutoMount",
        "executeStandaloneMount",
        "createStandaloneContext",
        "readStandaloneConfig",
        "STANDALONE_MOUNT_ID",
        "__HERMES_SWARM_STANDALONE__",
        "hermes-swarm-standalone",
        "data-hsw-standalone",
        "HermesSwarmStandalone",
        "__HSW_STANDALONE_MOUNT__",
        "Standalone swarm cockpit",
    ):
        assert marker in bundled, f"missing standalone-shell contract marker: {marker}"
    assert "standalone: {" in bundled and "budgetBytes: STANDALONE_MOUNT_BUDGET_BYTES" in bundled

    # Runtime probe: config merge + context bridge + mounting via injected createRoot.
    src = (SRC / "13c-standalone.js").resolve().as_uri()
    script = f"""
globalThis.PLUGIN_VERSION_FALLBACK = '0.28.21';
globalThis.lookupSwarmCopy = () => undefined;
globalThis.SdkNs = {{}};
const mod = await import({json.dumps(src)});
const el = {{
  dataset: {{ viewer: 'sess-standalone', session: 'sess-standalone', locale: 'ar', dir: 'rtl', scope: 'sc-1' }},
  attrs: {{}},
  getAttribute(k) {{ return this.attrs[k] || (k === 'data-hsw-mounted' ? '' : null); }},
  setAttribute(k, v) {{ this.attrs[k] = String(v); }},
  removeAttribute(k) {{ delete this.attrs[k]; }},
}};
const doc = {{
  getElementById: id => (id === 'hermes-swarm-standalone' ? el : null),
  querySelector: sel => (sel === '[data-hsw-standalone]' || sel === '#hermes-swarm-ui' ? el : null),
  defaultView: {{ location: {{ search: '' }} }},
  documentElement: {{ setAttribute() {{}} }},
}};
const cfg = mod.readStandaloneConfig(doc);
const ctx = mod.createStandaloneContext({{ document: doc, config: cfg, fetch: async url => ({{ ok: true, status: 200, headers: {{ get: () => 'application/json' }}, json: async () => ({{ ok: true, url }}) }}) }});
ctx.i18n.register({{ en: {{ a: 'A' }}, ar: {{ a: 'ع' }} }});
const rest = await ctx.rest('/state?viewer=x');
let seen = 0;
ctx.i18n.onLocaleChange(() => {{ seen += 1; }});
ctx.i18n.setLocale('ar', 'rtl');
const tAr = ctx.i18n.t('a');
let eventSeen = null;
ctx.onEvent('plugin.hermes-swarm.settings.changed', ev => {{ eventSeen = ev.payload.reload; }});
ctx.emit('plugin.hermes-swarm.settings.changed', {{ reload: true }});
let mounted = null;
const fakePlugin = {{ register(c) {{ c.register({{ area: 'composer.top', render: () => ({{
  type: 'div', props: {{ children: 'ok' }},
}}) }}); }} }};
const handle = mod.executeStandaloneMount(fakePlugin, el, {{
  document: doc,
  config: cfg,
  createRoot: () => ({{ render() {{ mounted = 'rendered'; }}, unmount() {{ mounted = 'unmounted'; }} }}),
}});
console.log(JSON.stringify({{
  cfg: {{ viewer: cfg.viewer, sessionId: cfg.sessionId, locale: cfg.locale, dir: cfg.dir, scopeId: cfg.scopeId }},
  restOk: rest.ok && rest.url === '/api/plugins/hermes-swarm/state?viewer=x',
  tAr, seen, eventSeen,
  standalone: ctx.standalone === true,
  mounted, attr: el.attrs['data-hsw-mounted'],
  budget: mod.STANDALONE_MOUNT_BUDGET_BYTES,
  signal: mod.hasStandaloneBootSignal(doc),
}}));
"""
    res = _run_node(tmp_path, "standalone_probe.mjs", script)
    assert res.returncode == 0, res.stderr or res.stdout
    out = json.loads(res.stdout.strip().splitlines()[-1])
    assert out["cfg"] == {
        "viewer": "sess-standalone",
        "sessionId": "sess-standalone",
        "locale": "ar",
        "dir": "rtl",
        "scopeId": "sc-1",
    }
    assert out["restOk"] is True
    assert out["tAr"] == "ع"
    assert out["seen"] == 1
    assert out["eventSeen"] is True
    assert out["standalone"] is True
    assert out["mounted"] == "rendered"
    assert out["attr"] == "1"
    assert out["budget"] == 400 * 1024
    assert out["signal"] is True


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
    assert "standalone.mounted" in out["en"]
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
    for marker in ("useCockpitLocale", "toggleLocale", "makeCockpitTranslator", "setLocaleOverride", "dir", "rtl"):
        assert marker in rtl
    for marker in ("hsw-lang-btn", "data-hsw-locale", "a11y.localeSwitch", "useCockpitLocale", "makeCockpitTranslator", "data-hsw-locale-toggle"):
        assert marker in bundled, f"missing locale UI marker in bundle: {marker}"
    assert '[dir="rtl"] .hsw-root' in styles
    assert ".hsw-lang-btn" in styles

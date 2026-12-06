// Contract harness for the hermes-swarm desktop plugin.
//
// Renders the real plugin file in Node with the SDK stubbed, so the two facts
// that matter are proven without the GUI:
//   1. registration declares a composer.top surface (+ palette and keybind) and
//      nothing window-level;
//   2. the surface draws a band when THIS session owns a room, and NOTHING at
//      all when it does not — the regression that started this work.
//
// Run: node --experimental-vm-modules test-surface.mjs

import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
// The desktop app's node_modules are not part of this repo. Point at the
// installed Hermes desktop app, or set HERMES_DESKTOP_NODE_MODULES to a copy of
// its node_modules. Default: $HERMES_HOME/hermes-agent/apps/desktop/node_modules,
// where HERMES_HOME is ~/.hermes (or %LOCALAPPDATA%\hermes on Windows).
const HERMES_HOME =
  process.env.HERMES_HOME ||
  (process.platform === 'win32' && process.env.LOCALAPPDATA
    ? join(process.env.LOCALAPPDATA, 'hermes')
    : join(homedir(), '.hermes'))
const APP =
  process.env.HERMES_DESKTOP_NODE_MODULES ||
  join(HERMES_HOME, 'hermes-agent', 'apps', 'desktop', 'node_modules')
if (!existsSync(APP)) {
  console.error(`desktop node_modules not found: ${APP}`)
  console.error('set HERMES_DESKTOP_NODE_MODULES to the app\'s node_modules directory')
  process.exit(2)
}
const SRC = process.argv[2] || join(HERE, '..', 'plugin.js')

const react = await import(pathToFileURL(join(APP, 'react/index.js')).href)
const jsxRuntime = await import(pathToFileURL(join(APP, 'react/jsx-runtime.js')).href)
const { renderToStaticMarkup } = await import(pathToFileURL(join(APP, 'react-dom/server.node.js')).href)

// ── the stub SDK ────────────────────────────────────────────────────────────
const store = {
  current: { expanded: {}, tab: {} },
  get() {
    return this.current
  },
  set(v) {
    this.current = v
  },
  listen() {
    return () => {}
  }
}

let composerSession = { sessionId: null, storedSessionId: null }
const DEFAULT_LOCALE_GUESS = 'ar'
let queryResult = { data: undefined, isError: false }

const h = react.createElement

const passthrough = (tag, cls) =>
  function Stub({ children, className, title, ...rest }) {
    return h(tag, { className: cls || className, title: typeof title === 'string' ? title : undefined, ...rest }, children)
  }

const sdk = {
  atom: initial => {
    const a = { current: initial, get() { return this.current }, set(v) { this.current = v }, listen() { return () => {} } }
    globalThis.__HSW_ATOM = a
    return a
  },
  useValue: a => a.get(),
  // Mirrors i18n/runtime.ts exactly: a STRING is returned verbatim, only a
  // FUNCTION is called with the args. Anything else would hide the very bug
  // where a placeholder reaches the user as "{0}".
  usePluginI18n: () => (key, ...args) => {
    const bundles = globalThis.__HSW_BUNDLES || {}
    const walk = src => key.split('.').reduce((cur, part) => (cur && typeof cur === 'object' ? cur[part] : undefined), src)
    const value = walk(bundles.en) ?? walk(bundles[DEFAULT_LOCALE_GUESS])
    if (typeof value === 'function') return String(value(...args))
    if (typeof value === 'string') return value
    return key
  },
  useComposerSession: () => composerSession,
  useQuery: ({ enabled }) => (enabled ? queryResult : { data: undefined, isError: false }),
  cn: (...parts) => parts.filter(Boolean).join(' '),
  host: {
    state: {
      focusedStoredSessionId: { get: () => 'stored-1' },
      focusedSessionId: { get: () => 'rt-1' }
    }
  },
  PALETTE_AREA: 'palette',
  KEYBINDS_AREA: 'keybinds',
  StatusDot: ({ tone, ...rest }) => h('span', { className: 'dot-' + tone, ...rest }),
  PanelList: ({ children, onSearchChange }) => h('div', { className: 'panel-list' }, children),
  PanelListRow: ({ title, meta, onSelect, active }) => h('div', { className: 'row', 'data-active': active, onClick: onSelect }, title, meta),
  PanelEmpty: ({ title, description }) => h('div', { className: 'empty' }, title, description),
  SearchField: () => h('input', { className: 'search' })
}

const stubs = { sdk, react, jsxRuntime }
writeFileSync(join(HERE, '.sdk-stub.mjs'), `export const atom = globalThis.__HSW.sdk.atom
export const useValue = globalThis.__HSW.sdk.useValue
export const usePluginI18n = globalThis.__HSW.sdk.usePluginI18n
export const useComposerSession = (...a) => globalThis.__HSW.sdk.useComposerSession(...a)
export const useQuery = (...a) => globalThis.__HSW.sdk.useQuery(...a)
export const cn = (...a) => globalThis.__HSW.sdk.cn(...a)
export const host = globalThis.__HSW.sdk.host
export const PALETTE_AREA = globalThis.__HSW.sdk.PALETTE_AREA
export const KEYBINDS_AREA = globalThis.__HSW.sdk.KEYBINDS_AREA
export const StatusDot = (p) => globalThis.__HSW.sdk.StatusDot(p)
export const PanelList = (p) => globalThis.__HSW.sdk.PanelList(p)
export const PanelListRow = (p) => globalThis.__HSW.sdk.PanelListRow(p)
export const PanelEmpty = (p) => globalThis.__HSW.sdk.PanelEmpty(p)
export const SearchField = (p) => globalThis.__HSW.sdk.SearchField(p)
`)
globalThis.__HSW = stubs

let source = readFileSync(SRC, 'utf8')
  .replace("from '@hermes/plugin-sdk'", "from './.sdk-stub.mjs'")
  .replace("from 'react'", `from '${pathToFileURL(join(APP, 'react/index.js')).href}'`)
  .replace("from 'react/jsx-runtime'", `from '${pathToFileURL(join(APP, 'react/jsx-runtime.js')).href}'`)
writeFileSync(join(HERE, '.plugin-under-test.mjs'), source)

const mod = await import(pathToFileURL(join(HERE, '.plugin-under-test.mjs')).href + '?t=' + Date.now())
const plugin = mod.default

// ── assertions ──────────────────────────────────────────────────────────────
let failures = 0
const check = (name, ok, detail = '') => {
  if (!ok) {
    failures++
    console.log(`FAIL  ${name}${detail ? ' — ' + detail : ''}`)
  } else console.log(`ok    ${name}`)
}

check('default export carries id + register', plugin && plugin.id === 'hermes-swarm' && typeof plugin.register === 'function')

// registration
const registered = []
const ctx = {
  onDispose: () => {},
  storage: { get: (k, d) => d, set: () => {} },
  i18n: {
    register: bundles => {
      globalThis.__HSW_BUNDLES = bundles
    },
    t: k => k,
    onLocaleChange: () => {}
  },
  register: c => {
    registered.push(c)
    return () => {}
  },
  registerMany: cs => {
    registered.push(...cs)
    return () => {}
  },
  rest: async () => ({ ok: false })
}
plugin.register(ctx)

const areas = registered.map(c => c.area)
check('registers exactly one in-session surface', areas.filter(a => a === 'composer.top').length === 1, areas.join(','))
check('registers no route / nav / pane / status chip', !areas.some(a => /route|sidebar|panes|statusBar/.test(a)), areas.join(','))
check('registers a palette row and one keybind', areas.includes('palette') && areas.includes('keybinds'))

// the surface is a component we can render
const surface = registered.find(c => c.area === 'composer.top').render

// 1. no room in this session -> renders nothing at all
composerSession = { sessionId: 'rt-this-chat', storedSessionId: 'stored-this-chat' }
globalThis.__HSW_STORE = store
queryResult = { data: { ok: false, error: 'no swarm room in this session yet' }, isError: false }
const empty = renderToStaticMarkup(h(surface, { ctx }))
check('a chat with no room renders nothing (the reported bug)', empty === '', JSON.stringify(empty).slice(0, 120))

// 2. a room -> the band
queryResult = {
  data: {
    ok: true,
    swarm: { id: 'local-abc', short: '466b3c0d' },
    viewer: { session: 'rt-this-chat', unread: 2 },
    status: { run_status: 'running' },
    counts: { active: 2, members: 6, messages: 14, claims: 1, notes: 3 },
    members: [
      { session: 'rt-a', child: 'a', name: 'backend', role: 'backend', kind: 'worker', state: 'active', status: 'active', unread: 1, last_seen_s: 4 },
      { session: 'rt-b', child: 'b', name: 'tester', role: 'tester', kind: 'worker', state: 'idle', status: 'active', unread: 0, last_seen_s: 61 }
    ],
    messages: [],
    claims: [],
    notes: [],
    head_seq: 42
  },
  isError: false
}
const collapsed = renderToStaticMarkup(h(surface, { ctx }))
check('a room draws the band', collapsed.includes('hsw-band'), collapsed.slice(0, 80))
check('the band names the room', collapsed.includes('466b3c0d'))
check('the band counts active/total', collapsed.includes('2/6 active'), collapsed.slice(0, 300))
check('the band shows unread', collapsed.includes('hsw-pill'))
check('collapsed by default (no panel)', !collapsed.includes('class="hsw-panel"'))

// 3. expanded -> the panel
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'agents' } }
const expanded = renderToStaticMarkup(h(surface, { ctx }))
check('expanded draws the panel', expanded.includes('hsw-panel'))
check('the panel has the four views', ['Agents', 'Inbox', 'Tasks', 'Notes'].every(x => expanded.includes(x)))
check('the panel lists the lanes', expanded.includes('backend') && expanded.includes('tester'))
check('the panel footer carries the head seq', expanded.includes('seq 42'))

// 4. the CSS ships in the file (a disk plugin is not Tailwind-scanned)
const css = source.slice(source.indexOf('const CSS = `'), source.indexOf('const STYLE_ID'))
check('ships its own stylesheet', css.includes('.hsw-panel'))
check('styles use app tokens', css.includes('var(--ui-text-primary)') && css.includes('var(--ui-stroke-tertiary)'))
const hex = [...css.matchAll(/#[0-9a-fA-F]{3,8}/g)].map(m => m[0])
check('no raw colours beyond documented fallbacks', hex.every(x => ['#0b0b0c', '#d9a441'].includes(x)), hex.join(','))

console.log(failures === 0 ? '\nALL CHECKS PASSED' : `\n${failures} CHECK(S) FAILED`)
process.exit(failures === 0 ? 0 : 1)

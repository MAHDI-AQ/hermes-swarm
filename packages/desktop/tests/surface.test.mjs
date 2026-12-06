// Contract harness for the hermes-swarm v7.0 desktop plugin.
//
// Renders the real plugin file in Node with the SDK stubbed, proving:
//   1. registration declares a composer.top surface (+ palette and keybind) and
//      nothing window-level;
//   2. no room -> renders nothing at all;
//   3. collapsed band shows room id, counts, unread, and needs_you indicator;
//   4. expanded panel renders ALL 5 v7.0 tabs (Overview, Agents, Steps, Inbox, Claims),
//      Scope Breadcrumb Bar (Primary -> Coordinator -> auth-team [iter 1/2]) with scope_id
//      switching on /state, Overview goal/vision/threads/needs_you/cost strip,
//      and nested sub-swarm accordions + 2-Fail Freeze badge on Steps.
//
// Run: node packages/desktop/tests/surface.test.mjs

import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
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
  console.error("set HERMES_DESKTOP_NODE_MODULES to the app's node_modules directory")
  process.exit(2)
}
const SRC = process.argv[2] || join(HERE, '..', 'plugin.js')

const react = await import(pathToFileURL(join(APP, 'react/index.js')).href)
const jsxRuntime = await import(pathToFileURL(join(APP, 'react/jsx-runtime.js')).href)
const { renderToStaticMarkup } = await import(pathToFileURL(join(APP, 'react-dom/server.node.js')).href)

// ── the stub SDK ────────────────────────────────────────────────────────────
const store = {
  current: { expanded: {}, tab: {}, scopeId: {}, openSteps: {} },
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
let queryHandler = ({ queryKey }) => ({ data: undefined, isError: false })
const recordedRestCalls = []

const h = react.createElement

const sdk = {
  atom: initial => {
    const a = { current: initial, get() { return this.current }, set(v) { this.current = v }, listen() { return () => {} } }
    globalThis.__HSW_ATOM = a
    return a
  },
  useValue: a => a.get(),
  usePluginI18n: () => (key, ...args) => {
    const bundles = globalThis.__HSW_BUNDLES || {}
    const walk = src => key.split('.').reduce((cur, part) => (cur && typeof cur === 'object' ? cur[part] : undefined), src)
    const value = walk(bundles.en) ?? walk(bundles[DEFAULT_LOCALE_GUESS])
    if (typeof value === 'function') return String(value(...args))
    if (typeof value === 'string') return value
    return key
  },
  useComposerSession: () => composerSession,
  useQuery: opts => {
    if (!opts.enabled) return { data: undefined, isError: false }
    if (typeof opts.queryFn === 'function') opts.queryFn()
    return queryHandler(opts)
  },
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
  PanelList: ({ children }) => h('div', { className: 'panel-list' }, children),
  PanelListRow: ({ title, meta, onSelect, active }) => h('div', { className: 'row', 'data-active': active, onClick: onSelect }, title, meta),
  PanelEmpty: ({ title, description }) => h('div', { className: 'empty' }, title, description),
  SearchField: () => h('input', { className: 'search' })
}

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
globalThis.__HSW = { sdk, react, jsxRuntime }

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
check('no legacy /canvas references in plugin.js', !source.includes("'/canvas'"))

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
  rest: async path => {
    recordedRestCalls.push(path)
    return { ok: false }
  }
}
plugin.register(ctx)

const areas = registered.map(c => c.area)
check('registers exactly one in-session surface', areas.filter(a => a === 'composer.top').length === 1, areas.join(','))
check('registers no route / nav / pane / status chip', !areas.some(a => /route|sidebar|panes|statusBar/.test(a)), areas.join(','))
check('registers a palette row and one keybind', areas.includes('palette') && areas.includes('keybinds'))

const surface = registered.find(c => c.area === 'composer.top').render

// 1. no room in this session -> renders nothing at all
composerSession = { sessionId: 'rt-this-chat', storedSessionId: 'stored-this-chat' }
globalThis.__HSW_STORE = store
queryHandler = () => ({ data: { ok: false, error: 'no swarm room in this session yet' }, isError: false })
const empty = renderToStaticMarkup(h(surface, { ctx }))
check('a chat with no room renders nothing', empty === '', JSON.stringify(empty).slice(0, 120))

// 2. rich v7.0 state fixtures (root + auth-team sub-scope)
const makeState = scopeId => ({
  ok: true,
  v: 3,
  root_swarm: { id: 'local-abc', short: '466b3c0d', owner: 'rt-this-chat', owner_short: 'his-chat' },
  swarm: { id: 'local-abc', short: '466b3c0d', owner: 'rt-this-chat', owner_short: 'his-chat' },
  active_scope: {
    scope_id: scopeId || 'local-abc',
    label: scopeId === 'scope-auth' ? 'auth-team' : 'Primary',
    depth: scopeId === 'scope-auth' ? 2 : 0,
    tier: 'B',
    state: 'open',
    cost_usd: scopeId === 'scope-auth' ? 0.45 : 1.25,
    vision_anchor: { title: 'Zero-trust auth v7' },
    breadcrumbs: [
      { scope_id: 'local-abc', label: 'Primary', depth: 0, attempt: 1, max_attempts: 1 },
      { scope_id: 'scope-coord', label: 'Coordinator', depth: 1, attempt: 1, max_attempts: 1 },
      { scope_id: 'scope-auth', label: 'auth-team', depth: 2, attempt: 1, max_attempts: 2 }
    ]
  },
  scopes_tree: [
    { scope_id: 'local-abc', label: 'Primary', depth: 0, attempt: 1, max_attempts: 1, member_count: 1, active_count: 0 },
    { scope_id: 'scope-coord', label: 'Coordinator', depth: 1, attempt: 1, max_attempts: 1, member_count: 3, active_count: 1 },
    { scope_id: 'scope-auth', label: 'auth-team', depth: 2, attempt: 1, max_attempts: 2, member_count: 2, active_count: 1 }
  ],
  overview: {
    goal: scopeId === 'scope-auth' ? 'Ship OAuth token verification' : 'Deliver hermes-swarm v7.0 cockpit',
    vision_anchor: { title: 'Zero-trust auth v7' },
    needs_you: true,
    threads: [
      { id: 'th-1', title: 'Auth subsystem', state: 'review', scope_id: 'scope-auth', done: 1, total: 2 },
      { id: 'th-2', title: 'Store migration', state: 'done', scope_id: 'local-abc', done: 2, total: 2 }
    ],
    tasks: [
      { id: 1, title: 'auth-team', goal: 'Implement auth', state: 'blocked', role_profile: 'coordinator', attempt: 2, max_attempts: 2, child_scope_id: 'scope-auth' },
      { id: 2, title: 'docs-pass', goal: 'Update docs', state: 'queued', role_profile: 'documenter', attempt: 1, max_attempts: 2 }
    ]
  },
  viewer: { session: 'rt-this-chat', unread: 2, is_primary: true },
  status: { run_status: 'running', closed: false },
  counts: { active: 2, members: 6, steps: 2, messages: 14, claims: 1, artifacts: 1 },
  tree_counts: { scopes: 3, active: 2, members: 6, steps: 2, messages: 14, claims: 1, artifacts: 1 },
  members: [
    { session: 'rt-a', child: 'a', scope_id: 'scope-auth', scope_label: 'auth-team', name: 'backend', role: 'backend', kind: 'coder', state: 'active', status: 'active', unread: 1, last_seen_s: 4 },
    { session: 'rt-b', child: 'b', scope_id: 'scope-coord', scope_label: 'Coordinator', name: 'tester', role: 'tester', kind: 'verifier', state: 'idle', status: 'done', unread: 0, last_seen_s: 61 }
  ],
  steps: [
    {
      id: 10,
      step_id: 10,
      scope_id: scopeId === 'all' ? 'scope-coord' : (scopeId || 'local-abc'),
      scope_label: 'Coordinator',
      name: 'auth-team',
      role: 'auth-team',
      role_profile: 'coordinator',
      state: 'waiting',
      status: 'waiting',
      attempt: 2,
      max_attempts: 2,
      gate: 'verdict',
      child_scope_id: 'scope-auth',
      sub_progress: { done: 1, total: 2, attempt: 2, max_attempts: 2, frozen: true, cost_usd: 0.45 },
      sub_steps: [
        { id: 101, name: 'design-auth', role_profile: 'coder', status: 'done', attempt: 1, max_attempts: 2 },
        { id: 102, name: 'verify-auth', role_profile: 'verifier', status: 'waiting', attempt: 2, max_attempts: 2 }
      ]
    },
    {
      id: 11,
      step_id: 11,
      scope_id: scopeId === 'all' ? 'scope-auth' : (scopeId || 'local-abc'),
      scope_label: 'auth-team',
      name: 'docs-pass',
      role: 'docs-pass',
      role_profile: 'documenter',
      state: 'pending',
      status: 'pending',
      attempt: 1,
      max_attempts: 2,
      gate: ''
    }
  ],
  messages: [
    { seq: 41, scope_id: 'scope-coord', scope_label: 'Coordinator', sender: 'coordinator', sender_session: 'rt-coord', sender_name: 'coordinator', sender_role: 'coordinator', kind: 'need_decision', channel: 'auth', body: 'Approve token TTL?' }
  ],
  claims: [
    { item: 'src/auth.py', holder: 'rt-a', holder_label: 'backend', lease_gen: 2, expires_in: 420 }
  ],
  artifacts: [
    { id: 7, name: 'auth-delta', type: 'delta', producer_label: 'backend', git_tree_sha: 'deadbeef1234' }
  ],
  awaiting: { steps: 1, escalations: 1, needs_you: true, total: 2 },
  metrics: { steps: { done: 1, total: 2 }, unverified_completion_rate: 0, redundant_work_rate: 0.5 },
  head_seq: 42
})

const telemetryFixture = {
  ok: true,
  swarm_id: 'local-abc',
  scope_id: 'local-abc',
  totals: { pure: 1000, cached: 1500, out: 500, proc: 3000, calls: 8, cost: 1.25, cacheHitRate: 0.6 },
  scopes: {
    'local-abc': { pure: 1000, cached: 1500, out: 500, proc: 3000, calls: 8, cost: 1.25, cacheHitRate: 0.6 },
    'scope-auth': { pure: 400, cached: 600, out: 200, proc: 1200, calls: 3, cost: 0.45, cacheHitRate: 0.6 }
  },
  members: []
}

queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  const requestedScope = queryKey[3] || ''
  return { data: makeState(requestedScope), isError: false }
}

// 3. Collapsed band
const collapsed = renderToStaticMarkup(h(surface, { ctx }))
check('a room draws the band', collapsed.includes('hsw-band'), collapsed.slice(0, 80))
check('the band names the room', collapsed.includes('466b3c0d'))
check('the band counts active/total', collapsed.includes('2/6 active'), collapsed.slice(0, 300))
check('the band shows unread and needs_you badge', collapsed.includes('hsw-pill') && collapsed.includes('Needs you'))
check('collapsed by default (no panel)', !collapsed.includes('class="hsw-panel"'))

// 4. Expanded -> Overview tab (default) + Auto All-Scopes + Full Scope Tree Bar
recordedRestCalls.length = 0
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: {}, openSteps: {} }
const expandedOverview = renderToStaticMarkup(h(surface, { ctx }))
check('auto-selects scope_id=all when no single scope chosen', recordedRestCalls.some(p => p.includes('/state?') && p.includes('scope_id=all')), recordedRestCalls.join(', '))
check('expanded draws the panel', expandedOverview.includes('hsw-panel'))
check('panel has ALL 5 v7.0 tabs', ['Overview', 'Agents', 'Steps', 'Inbox', 'Claims'].every(x => expandedOverview.includes(x)))
check('panel drops legacy Tasks/Notes tabs', !expandedOverview.includes('>Tasks<') && !expandedOverview.includes('>Notes<'))
check('Head renders tree-wide agent counts', expandedOverview.includes('2/6 agents'))
check('Overview renders needs_you banner', expandedOverview.includes('hsw-needs-you') && expandedOverview.includes('Needs your decision'))
check('Overview renders goal + vision anchor chip', expandedOverview.includes('Deliver hermes-swarm v7.0 cockpit') && expandedOverview.includes('Zero-trust auth v7'))
check('Overview renders threads with derived status pills', expandedOverview.includes('Auth subsystem') && expandedOverview.includes('review') && expandedOverview.includes('blocked'))
check('Overview renders per-scope cost & cache strip', expandedOverview.includes('$1.25') && expandedOverview.includes('60% cached'))
check('Scope Tree Bar renders All Scopes + Primary -> Coordinator -> auth-team [iter 1/2]',
  expandedOverview.includes('hsw-breadcrumbs') &&
  expandedOverview.includes('All Scopes') &&
  expandedOverview.includes('Primary') &&
  expandedOverview.includes('Coordinator') &&
  expandedOverview.includes('auth-team') &&
  expandedOverview.includes('[iter 1/2]') &&
  expandedOverview.includes('(1/3)')
)
check('panel footer carries the head seq', expandedOverview.includes('seq 42'))

// 5. Scope breadcrumb switching triggers scope_id query param on /state and updates view
recordedRestCalls.length = 0
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: { 'stored-this-chat': 'scope-auth' }, openSteps: {} }
const scopedOverview = renderToStaticMarkup(h(surface, { ctx }))
check('switching scope_id queries /state with scope_id=scope-auth', recordedRestCalls.some(p => p.includes('/state?') && p.includes('scope_id=scope-auth')), recordedRestCalls.join(', '))
check('scoped view renders child scope goal and cost', scopedOverview.includes('Ship OAuth token verification') && scopedOverview.includes('$0.45'))

// 6. Steps tab -> nested sub-swarm accordions + 2-Fail Freeze badge + scope chips
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'steps' }, scopeId: {}, openSteps: {} }
const stepsHtml = renderToStaticMarkup(h(surface, { ctx }))
check('Steps tab renders parent step + sub-progress + cost', stepsHtml.includes('auth-team') && stepsHtml.includes('1/2') && stepsHtml.includes('iter 2/2') && stepsHtml.includes('$0.45'))
check('Steps tab renders 2-Fail Freeze badge', stepsHtml.includes('2-Fail Freeze') && stepsHtml.includes('hsw-freeze-badge'))
check('Steps tab renders expandable nested sub-swarm accordion stages', stepsHtml.includes('hsw-substeps') && stepsHtml.includes('design-auth') && stepsHtml.includes('verify-auth'))
check('Steps tab renders clickable scope chips', stepsHtml.includes('hsw-scope-chip') && stepsHtml.includes('Coordinator'))

// 7. Agents tab
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'agents' }, scopeId: {}, openSteps: {} }
const agentsHtml = renderToStaticMarkup(h(surface, { ctx }))
check('Agents tab lists the lanes and scope chips', agentsHtml.includes('backend') && agentsHtml.includes('tester') && agentsHtml.includes('hsw-scope-chip'))

// 8. Inbox tab
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'inbox' }, scopeId: {}, openSteps: {} }
const inboxHtml = renderToStaticMarkup(h(surface, { ctx }))
check('Inbox tab shows messages + channel + kind + scope chip', inboxHtml.includes('Approve token TTL?') && inboxHtml.includes('#auth') && inboxHtml.includes('need_decision') && inboxHtml.includes('hsw-scope-chip'))

// 9. Claims tab
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'claims' }, scopeId: {}, openSteps: {} }
const claimsHtml = renderToStaticMarkup(h(surface, { ctx }))
check('Claims tab shows leases + lease_gen + artifacts', claimsHtml.includes('src/auth.py') && claimsHtml.includes('gen 2') && claimsHtml.includes('auth-delta'))

// 10. CSS stylesheet & token checks
const css = source.slice(source.indexOf('const CSS = `'), source.indexOf('const STYLE_ID'))
check('ships its own stylesheet', css.includes('.hsw-panel'))
check('styles use app tokens', css.includes('var(--ui-text-primary)') && css.includes('var(--ui-stroke-tertiary)'))
const hex = [...css.matchAll(/#[0-9a-fA-F]{3,8}/g)].map(m => m[0])
check('no raw colours beyond documented fallbacks', hex.every(x => ['#0b0b0c', '#d9a441'].includes(x)), hex.join(','))

console.log(failures === 0 ? '\nALL CHECKS PASSED' : `\n${failures} CHECK(S) FAILED`)
process.exit(failures === 0 ? 0 : 1)

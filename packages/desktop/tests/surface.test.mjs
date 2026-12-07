// Contract harness for the hermes-swarm v7.0 Antigravity-parity desktop plugin.
//
// Renders the real plugin file in Node with the SDK stubbed, proving:
//   1. registration declares a composer.top surface (+ palette and keybind) and
//      nothing window-level;
//   2. no room -> renders nothing at all;
//   3. collapsed band shows room id, counts, unread, and needs_you indicator;
//   4. expanded panel renders ALL 4 Antigravity tabs (Overview, Board, Members, Graph)
//      and drops legacy Agents/Steps/Inbox/Claims tabs;
//   5. Overview renders NeedsYou (resolved @name, zero hex), Goal card, collapsible
//      "X of Y tasks done" bar, grouped workstreams with progress bars + is_child_scope
//      gated "Open scope ↗", and "The team" preview;
//   6. Board renders resolved @sender -> @to, #seq, safe markdown (code/bold),
//      dark custom filters (zero <select>, zero --ui-bg-input), and Reply;
//   7. Members renders full-width TEAM + RETIRED cards (auto-expanding RETIRED
//      when TEAM is empty) with full readable @name, objective, model, and preview;
//   8. Graph renders Hive SVG hexagons, Mentions toggle, Timeline Scrubber, and legend.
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
  SearchField: ({ placeholder, value }) => h('input', { className: 'search', placeholder: placeholder || '', defaultValue: value || '' })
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
check('zero native <select> elements in plugin.js', !/jsx[s]?\(\s*['"]select['"]/.test(source) && !source.includes("createElement('select'"))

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

// 2. rich Antigravity-parity state fixtures (root + auth-team sub-scope)
const makeState = (scopeId, { allRetired = false } = {}) => ({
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
    goal:
      scopeId === 'scope-auth'
        ? 'Ship OAuth token verification across API and middleware.'
        : 'Deliver hermes-swarm v7.0 cockpit. Build Antigravity-parity 4-tab UI and verify cleanly.',
    goal_title: scopeId === 'scope-auth' ? 'Ship OAuth token verification' : 'Deliver hermes-swarm v7.0 cockpit',
    goal_subtitle:
      scopeId === 'scope-auth'
        ? 'Across API and middleware.'
        : 'Build Antigravity-parity 4-tab UI and verify cleanly.',
    vision_anchor: { title: 'Zero-trust auth v7' },
    needs_you: true,
    summary_progress: { done: 1, total: 2, active: 0, blocked: 1, review: 0, queued: 0 },
    workstreams: [
      {
        id: 'ws-auth',
        title: 'Auth subsystem',
        description: 'backend, tester',
        state: 'blocked',
        done: 1,
        total: 2,
        progress: 0.5,
        scope_id: 'scope-auth',
        is_child_scope: true,
        member_sessions: ['rt-a', 'rt-b'],
        step_ids: [10],
        deliverables_count: 1,
        raw_evidence_count: 4
      },
      {
        id: 'ws-docs',
        title: 'Documentation & Polish',
        description: 'docs-pass',
        state: 'done',
        done: 1,
        total: 1,
        progress: 1.0,
        scope_id: 'local-abc',
        is_child_scope: false,
        member_sessions: ['rt-c'],
        step_ids: [11],
        deliverables_count: 0,
        raw_evidence_count: 2
      }
    ],
    team_preview: [
      {
        session: 'rt-coord',
        name: 'coordinator',
        role_profile: 'coordinator',
        avatar_role: 'coordinator',
        state: 'active',
        last_message_preview: 'Approve token TTL in auth-team?',
        last_seq: 41
      }
    ],
    claims_summary: {
      active: [{ item: 'src/auth.py', holder: 'rt-a', holder_label: 'backend', lease_gen: 2, expires_in: 420 }],
      deliverables: [{ id: 7, name: 'auth-delta', type: 'delta', producer_label: 'backend', scope_id: 'scope-auth', step_id: 10 }],
      raw_evidence_count: 6
    }
  },
  viewer: { session: 'rt-this-chat', unread: 2, is_primary: true },
  status: { run_status: 'running', closed: false },
  counts: { active: allRetired ? 0 : 2, members: 6, steps: 2, messages: 14, claims: 1, artifacts: 7 },
  tree_counts: { scopes: 3, active: allRetired ? 0 : 2, members: 6, steps: 2, messages: 14, claims: 1, artifacts: 7 },
  members: [
    {
      session: 'rt-a',
      child: 'a',
      scope_id: 'scope-auth',
      scope_label: 'auth-team',
      name: 'backend',
      role: 'backend',
      kind: 'coder',
      role_profile: 'coder',
      avatar_role: 'coder',
      group: allRetired ? 'retired' : 'team',
      state: allRetired ? 'retired' : 'active',
      status: allRetired ? 'departed' : 'active',
      objective: 'Implement OAuth verifier and token store',
      model: 'gemini-4-hydrogen',
      last_seq: 42,
      last_message_preview: 'Implemented token check in src/auth.py.',
      active_claims: ['src/auth.py'],
      unread: 1,
      last_seen_s: 4
    },
    {
      session: 'rt-b',
      child: 'b',
      scope_id: 'scope-coord',
      scope_label: 'Coordinator',
      name: 'storage-conformance-engineer',
      role: 'storage-conformance-engineer',
      kind: 'verifier',
      role_profile: 'verifier',
      avatar_role: 'verifier',
      group: 'retired',
      state: 'retired',
      status: 'departed',
      objective: 'Verify storage schema and lease cleanup',
      model: 'gemini-4-hydrogen',
      last_seq: 39,
      last_message_preview: 'PASS: all storage conformance tests green.',
      active_claims: [],
      unread: 0,
      last_seen_s: 61
    }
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
      state: 'done',
      status: 'done',
      attempt: 1,
      max_attempts: 2,
      gate: ''
    }
  ],
  messages: [
    {
      seq: 41,
      scope_id: 'scope-coord',
      scope_label: 'Coordinator',
      sender: 'coordinator',
      sender_session: 'rt-coord',
      sender_name: 'coordinator',
      sender_label: 'coordinator',
      to_session: 'rt-this-chat',
      to_label: 'primary',
      kind: 'need_decision',
      channel: 'auth',
      ts: 1796594543,
      body: 'Approve **token TTL** in `src/auth.py`?\n- Keep 15m default\n- Refresh on `verify`'
    },
    {
      seq: 42,
      scope_id: 'scope-auth',
      scope_label: 'auth-team',
      sender: 'backend',
      sender_session: 'rt-a',
      sender_name: 'backend',
      sender_label: 'backend',
      to_session: 'rt-coord',
      to_label: 'coordinator',
      kind: 'info',
      channel: 'main',
      ts: 1796595543,
      body: 'Long report '.repeat(60)
    }
  ],
  claims: [
    { item: 'src/auth.py', holder: 'rt-a', holder_label: 'backend', lease_gen: 2, expires_in: 420 }
  ],
  artifacts: [
    { id: 7, name: 'auth-delta', type: 'delta', producer_label: 'backend', scope_id: 'scope-auth', step_id: 10, git_tree_sha: 'deadbeef1234' },
    { id: 8, name: 'evidence:deadbeef', type: 'evidence', producer_label: 'backend', scope_id: 'scope-auth', step_id: 10 }
  ],
  awaiting: {
    steps: 1,
    escalations: 1,
    needs_you: true,
    total: 2,
    escalations_resolved: [
      { seq: 41, sender_label: 'coordinator', to_label: 'primary', summary: 'Approve token TTL in src/auth.py?' }
    ]
  },
  graph: {
    center: { id: 'rt-coord', session: 'rt-coord', label: 'Coordinator', avatar_role: 'coordinator', done: 1, total: 2, state: 'waiting' },
    clusters: [
      { id: 'ws-auth', title: 'Auth subsystem', state: 'blocked', done: 1, total: 2, scope_id: 'scope-auth', member_ids: ['rt-a', 'rt-b'], step_ids: [10] },
      { id: 'ws-docs', title: 'Documentation & Polish', state: 'done', done: 1, total: 1, scope_id: 'local-abc', member_ids: [], step_ids: [11] }
    ],
    nodes: [
      { id: 'rt-a', session: 'rt-a', label: 'backend', role_profile: 'coder', avatar_role: 'coder', cluster_id: 'ws-auth', state: 'active', final_step_state: 'active', retired: false, started_ts: 1796594000, ended_ts: 0, last_seq: 42 },
      { id: 'rt-b', session: 'rt-b', label: 'storage-conformance-engineer', role_profile: 'verifier', avatar_role: 'verifier', cluster_id: 'ws-auth', state: 'retired', final_step_state: 'done', retired: true, started_ts: 1796593800, ended_ts: 1796594300, last_seq: 39 }
    ],
    edges: [
      { from_id: 'rt-coord', to_id: 'rt-this-chat', kind: 'need_decision', count: 1, last_seq: 41 },
      { from_id: 'rt-a', to_id: 'rt-coord', kind: 'info', count: 1, last_seq: 42 }
    ],
    timeline: {
      total_posts: 2,
      start_ts: 1796594543,
      end_ts: 1796595543,
      span_seconds: 1000,
      events: [
        { seq: 41, ts: 1796594543, from_id: 'rt-coord', from_label: 'coordinator', to_id: 'rt-this-chat', to_label: 'primary', kind: 'need_decision', step_id: 10, summary: 'Approve token TTL?' },
        { seq: 42, ts: 1796595543, from_id: 'rt-a', from_label: 'backend', to_id: 'rt-coord', to_label: 'coordinator', kind: 'info', step_id: 10, summary: 'Implemented token check.' }
      ]
    }
  },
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

let stateOpts = {}
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  const requestedScope = queryKey[3] || ''
  return { data: makeState(requestedScope, stateOpts), isError: false }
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
check('panel has ALL 4 Antigravity tabs', ['Overview', 'Board', 'Members', 'Graph'].every(x => expandedOverview.includes(x)))
check(
  'panel drops legacy Agents/Steps/Inbox/Claims tabs',
  !expandedOverview.includes('>Agents<') &&
    !expandedOverview.includes('>Steps<') &&
    !expandedOverview.includes('>Inbox<') &&
    !expandedOverview.includes('>Claims<')
)
check('Footer renders tree-wide agent counts, cost, cache & head seq', expandedOverview.includes('2/6 agents') && expandedOverview.includes('$1.25') && expandedOverview.includes('60% cached') && expandedOverview.includes('seq 42'))
check('Overview renders needs_you banner with resolved @coordinator #41', expandedOverview.includes('hsw-needs-you') && expandedOverview.includes('Needs your decision') && expandedOverview.includes('@coordinator') && expandedOverview.includes('#41'))
check('Overview renders GOAL card + vision anchor chip', expandedOverview.includes('GOAL') && expandedOverview.includes('Deliver hermes-swarm v7.0 cockpit') && expandedOverview.includes('Zero-trust auth v7'))
check('Overview renders collapsible X of Y tasks done bar + file locks badge', expandedOverview.includes('hsw-tasks-bar') && expandedOverview.includes('1 of 2 tasks done') && expandedOverview.includes('1 file lock'))
check('Overview renders grouped workstreams with progress bars', expandedOverview.includes('Auth subsystem') && expandedOverview.includes('Documentation &amp; Polish') && expandedOverview.includes('hsw-prog-fill') && expandedOverview.includes('1/2'))
check('Overview omits bogus Open scope on top-level cards', !expandedOverview.includes('Open scope'))
check('Overview hides raw evidence:deadbeef hash list by default', !expandedOverview.includes('evidence:deadbeef'))
check('Overview renders The team preview card with RoleAvatar', expandedOverview.includes('The team') && expandedOverview.includes('hsw-team-card') && expandedOverview.includes('hsw-avatar'))
check('Scope Tree Bar renders All Scopes + Primary -> Coordinator -> auth-team [iter 1/2]',
  expandedOverview.includes('hsw-breadcrumbs') &&
  expandedOverview.includes('All Scopes') &&
  expandedOverview.includes('Primary') &&
  expandedOverview.includes('Coordinator') &&
  expandedOverview.includes('auth-team') &&
  expandedOverview.includes('[iter 1/2]') &&
  expandedOverview.includes('(1/3)')
)

// 5. Scope breadcrumb switching triggers scope_id query param on /state and updates view
recordedRestCalls.length = 0
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: { 'stored-this-chat': 'scope-auth' }, openSteps: {} }
const scopedOverview = renderToStaticMarkup(h(surface, { ctx }))
check('switching scope_id queries /state with scope_id=scope-auth', recordedRestCalls.some(p => p.includes('/state?') && p.includes('scope_id=scope-auth')), recordedRestCalls.join(', '))
check('scoped view renders child scope goal', scopedOverview.includes('Ship OAuth token verification'))

// 6. Board tab
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'board' }, scopeId: {}, openSteps: {} }
const boardHtml = renderToStaticMarkup(h(surface, { ctx }))
check('Board tab renders resolved @coordinator -> @primary and #41', boardHtml.includes('@coordinator') && boardHtml.includes('→ @primary') && boardHtml.includes('#41'))
check('Board tab renders safe markdown (bold, code, bullet list)', boardHtml.includes('hsw-md-bold') && boardHtml.includes('hsw-md-code') && boardHtml.includes('hsw-md-list'))
check('Board tab renders dark custom filter button & zero <select>', boardHtml.includes('hsw-filter-btn') && !/<select[\s>]/i.test(boardHtml))
check('Board tab renders explicit Show full message & Reply controls', boardHtml.includes('Show full message') && boardHtml.includes('>Reply<'))

// 7. Members tab (TEAM + RETIRED, plus auto-expand RETIRED when TEAM empty)
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'members' }, scopeId: {}, openSteps: {} }
const membersHtml = renderToStaticMarkup(h(surface, { ctx }))
check('Members tab renders TEAM and RETIRED sections with full @backend name, model, #seq & claim pill',
  membersHtml.includes('TEAM') &&
  membersHtml.includes('RETIRED') &&
  membersHtml.includes('@backend') &&
  membersHtml.includes('gemini-4-hydrogen') &&
  membersHtml.includes('#42') &&
  membersHtml.includes('src/auth.py') &&
  membersHtml.includes('Implemented token check in src/auth.py.')
)
stateOpts = { allRetired: true }
const retiredOnlyHtml = renderToStaticMarkup(h(surface, { ctx }))
check('Members tab auto-expands RETIRED when TEAM is empty', retiredOnlyHtml.includes('@storage-conformance-engineer') && retiredOnlyHtml.includes('PASS: all storage conformance tests green.'))
stateOpts = {}

// 8. Graph tab
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'graph' }, scopeId: {}, openSteps: {} }
const graphHtml = renderToStaticMarkup(h(surface, { ctx }))
check('Graph tab renders Hive SVG, hexagons, avatars, scrubber & legend',
  graphHtml.includes('<svg') &&
  graphHtml.includes('hsw-hive-svg') &&
  graphHtml.includes('hsw-hex') &&
  graphHtml.includes('Auth subsystem') &&
  graphHtml.includes('hsw-scrubber-track') &&
  graphHtml.includes('2 posts over') &&
  graphHtml.includes('Hive') &&
  graphHtml.includes('Mentions') &&
  graphHtml.includes('Tasks done') &&
  graphHtml.includes('Waiting on')
)

// 9. CSS stylesheet & token checks
const css = source.slice(source.indexOf('const CSS = `'), source.indexOf('const STYLE_ID'))
check('ships its own stylesheet', css.includes('.hsw-panel'))
check('styles use app tokens', css.includes('var(--ui-text-primary)') && css.includes('var(--ui-stroke-tertiary)'))
check('CSS never references --ui-bg-input', !css.includes('--ui-bg-input'))
const hex = [...css.matchAll(/#[0-9a-fA-F]{3,8}/g)].map(m => m[0])
check('no raw colours beyond documented fallbacks', hex.every(x => ['#0b0b0c', '#d9a441'].includes(x)), hex.join(','))

console.log(failures === 0 ? '\nALL CHECKS PASSED' : `\n${failures} CHECK(S) FAILED`)
process.exit(failures === 0 ? 0 : 1)

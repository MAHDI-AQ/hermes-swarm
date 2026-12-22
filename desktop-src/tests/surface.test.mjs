// Contract harness for the hermes-swarm v12.0.0 Flagship ADE Cockpit desktop plugin.
//
// Renders the real plugin file in Node with the SDK stubbed, proving:
//   1. registration declares a composer.top surface (+ palette, keybind, actions, middleware)
//      and nothing window-level;
//   2. no room -> renders nothing at all;
//   3. collapsed band shows room id, counts, unread, and human-only needs_you indicator;
//   4. expanded panel renders ALL 5 Antigravity tabs (Overview, Board, Members, Files, Graph)
//      plus Palette & Export buttons and drops legacy Agents/Steps/Inbox/Claims tabs;
//      Wave 2.1 adds the sixth Past tab (owner-only cross-session history) beside them;
//   5. Overview enforces Human = Vision ONLY, Blackboard Panel (Open/Resolved/Facts/Checks),
//      Goal card, collapsible tasks bar, grouped workstreams, and The team preview;
//   6. Board renders @sender -> @to, #seq, safe markdown, Open decisions pill, dark custom
//      filters (zero <select>, zero --ui-bg-input), InlineDiffBlock, and Reply;
//   7. Members & LaneDetail render enlarged 40x40 workstation mascot SVGs across 26 roles,
//      zero $0 Standby slop, zero duplicate JSON below InlineDiffBlock, and archived bars;
//   8. Files tab renders lock banner, deduped Media gallery, FileChip diff/check previews & jumps;
//   9. Graph renders Hive SVG, Mentions view, Timeline waterfall (critical path + handoffs),
//      Timeline Scrubber, and legend.
//
// Run: node packages/desktop/tests/surface.test.mjs

import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, isAbsolute, join, relative, sep } from 'node:path'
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
const SRC = process.argv[2] || join(HERE, '..', '..', 'desktop', 'plugin.js')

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
const recordedSocketCalls = []
const recordedEventListeners = []
const recordedWorkspaceOpens = []
let overlayContextState = {
  sessionId: 'rt-this-chat',
  busy: false,
  focused: true,
  landing: false,
  width: 640,
  height: 720,
  composer: { left: 16, top: 620, width: 608 },
  scrolledUp: false,
  focusComposer: () => {},
  onActivity: () => () => {},
  playTextEffect: () => () => {}
}
let overlayLastClearance = 0
let portalShellFlag = true
let liveTranscriptData = {
  ok: true,
  items: [
    { id: 1, role: 'user', content: 'Implement auth verifier', timestamp: 1796594400 },
    {
      id: 2,
      role: 'assistant',
      reasoning: 'Checking existing token verifier helpers first.',
      content: 'Updating auth middleware and running suite.',
      tool_calls: [
        { id: 'tc_1', name: 'read_file', arguments: { path: 'src/auth.py' } },
        {
          id: 'tc_2',
          name: 'tool_call',
          arguments: {
            calls: [
              { name: 'terminal', arguments: { command: 'pytest -q' } },
              { name: 'hive_post', arguments: { to: 'coordinator', body: 'Tests pass' } }
            ]
          }
        }
      ],
      tool_call_labels: {
        tc_1: [{ emoji: '📄', text: 'Read auth.py', preview: 'src/auth.py', kind: 'read' }]
      },
      timestamp: 1796594410
    },
    { id: 3, role: 'tool', tool_call_id: 'tc_1', tool_name: 'read_file', content: 'def verify(): return True', timestamp: 1796594411 },
    { id: 4, role: 'tool', tool_call_id: 'tc_2', tool_name: 'tool_call', content: '4 passed in 0.2s', timestamp: 1796594412 }
  ]
}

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
    },
    openWorkspace: (id, opts) => {
      const entry = { id, opts, closed: false }
      recordedWorkspaceOpens.push(entry)
      return () => {
        entry.closed = true
        if (opts && typeof opts.onClose === 'function') opts.onClose()
      }
    }
  },
  PALETTE_AREA: 'palette',
  KEYBINDS_AREA: 'keybinds',
  STATUSBAR_AREAS: { left: 'statusBar.left', right: 'statusBar.right' },
  COMPOSER_AREAS: { top: 'composer.top' },
  KANBAN_CARD_AREAS: { badges: 'kanban.card.badges' },
  PANES_AREA: 'panes',
  CHAT_OVERLAY_AREA: 'chat.overlay',
  useChatOverlay: (clearance = 0) => {
    overlayLastClearance = clearance
    return overlayContextState
  },
  $portalShell: { get: () => portalShellFlag },
  StatusDot: ({ tone, className, ...rest }) => h('span', { className: ['dot-' + tone, className].filter(Boolean).join(' '), ...rest }),
  PanelList: ({ children }) => h('div', { className: 'panel-list' }, children),
  PanelListRow: ({ title, meta, onSelect, active }) => h('div', { className: 'row', 'data-active': active, onClick: onSelect }, title, meta),
  PanelEmpty: ({ title, description }) => h('div', { className: 'empty' }, title, description),
  SearchField: ({ placeholder, value }) => h('input', { className: 'search', placeholder: placeholder || '', defaultValue: value || '' }),
  MessageTextContent: p => h('div', { className: 'sdk-msg-text' }, String((p && p.text) || '')),
  GlyphSpinner: p => h('span', { className: 'sdk-glyph-spinner', 'data-variant': p && p.variant }),
  DisclosureCaret: p => h('span', { className: 'sdk-caret', 'data-open': Boolean(p && p.open) }),
  CopyButton: () => h('button', { type: 'button', className: 'sdk-copy' }, 'Copy')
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
export const STATUSBAR_AREAS = globalThis.__HSW.sdk.STATUSBAR_AREAS
export const COMPOSER_AREAS = globalThis.__HSW.sdk.COMPOSER_AREAS
export const KANBAN_CARD_AREAS = globalThis.__HSW.sdk.KANBAN_CARD_AREAS
export const PANES_AREA = globalThis.__HSW.sdk.PANES_AREA
export const CHAT_OVERLAY_AREA = globalThis.__HSW.sdk.CHAT_OVERLAY_AREA
export const useChatOverlay = (...a) => globalThis.__HSW.sdk.useChatOverlay(...a)
export const $portalShell = globalThis.__HSW.sdk.$portalShell
export const StatusDot = (p) => globalThis.__HSW.sdk.StatusDot(p)
export const PanelList = (p) => globalThis.__HSW.sdk.PanelList(p)
export const PanelListRow = (p) => globalThis.__HSW.sdk.PanelListRow(p)
export const PanelEmpty = (p) => globalThis.__HSW.sdk.PanelEmpty(p)
export const SearchField = (p) => globalThis.__HSW.sdk.SearchField(p)
export const MessageTextContent = (p) => globalThis.__HSW.sdk.MessageTextContent(p)
export const GlyphSpinner = (p) => globalThis.__HSW.sdk.GlyphSpinner(p)
export const DisclosureCaret = (p) => globalThis.__HSW.sdk.DisclosureCaret(p)
export const CopyButton = (p) => globalThis.__HSW.sdk.CopyButton(p)
export class QueryClient {
  constructor() { this._map = new Map(); this._subs = new Map() }
  getQueryData(k) { return this._map.get(JSON.stringify(k)) }
  setQueryData(k, v) {
    const key = JSON.stringify(k)
    const prev = this._map.get(key)
    const next = typeof v === 'function' ? v(prev) : v
    this._map.set(key, next)
    for (const cb of this._subs.get(key) || []) cb(next)
    return next
  }
  invalidateQueries() {}
}
`)
globalThis.__HSW = { sdk, react, jsxRuntime }

// Import specifier for a file in the host's node_modules. A repo-relative path
// keeps the generated `.plugin-under-test.mjs` free of absolute user paths;
// only a cross-drive target (relative() returns an absolute path) falls back.
const toImportSpecifier = (abs) => {
  const rel = relative(HERE, abs).split(sep).join('/')
  if (!rel || isAbsolute(rel) || /^[A-Za-z]:/.test(rel)) return pathToFileURL(abs).href
  return rel.startsWith('.') ? rel : `./${rel}`
}

let source = readFileSync(SRC, 'utf8')
  .replace("from '@hermes/plugin-sdk'", "from './.sdk-stub.mjs'")
  .replace("from 'react'", `from '${toImportSpecifier(join(APP, 'react/index.js'))}'`)
  .replace("from 'react/jsx-runtime'", `from '${toImportSpecifier(join(APP, 'react/jsx-runtime.js'))}'`)
writeFileSync(join(HERE, '.plugin-under-test.mjs'), source)

const mod = await import(pathToFileURL(join(HERE, '.plugin-under-test.mjs')).href + '?t=' + Date.now())
const plugin = mod.default
const {
  RoleAvatar,
  LaneDetail,
  GraphTab,
  MASCOT_STATES,
  IDLE_VARIANTS,
  MASCOT_ROLES,
  SKIN_TONES,
  FACE_STYLES,
  CODER_PERSONAS,
  getMemberPersona
} = mod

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
  },
  socket: (path, onMessage) => {
    recordedSocketCalls.push({ path, onMessage })
    return () => {}
  },
  onEvent: (pattern, handler) => {
    recordedEventListeners.push({ pattern, handler })
    return () => {}
  }
}
plugin.register(ctx)
check('useSwarmEvents subscribes via ctx.socket(/ws) and queryKeys contain zero tick',
  typeof ctx.socket === 'function' &&
  source.includes("WS_PATH = '/ws'") &&
  (source.includes('ctx.socket(`${WS_PATH}?viewer=') || source.includes('acquireTransportLease')) &&
  [...source.matchAll(/queryKey:\s*\[([^\]]+)\]/g)].every(m => !/\btick\b/.test(m[1]))
)

check('zero broken SDK methods or publishOverviewContribution calls in plugin.js',
  !source.includes('publishOverviewContribution') &&
  !source.includes('registerStatusBarItem') &&
  !source.includes('registerSlot') &&
  !source.includes('registerKanbanCardBadges')
)

const areas = registered.map(c => c.area)
check('registers exactly one in-session composer.top surface', areas.filter(a => a === 'composer.top').length === 1, areas.join(','))
check('registers official STATUSBAR_AREAS.right, KANBAN_CARD_AREAS.badges, and CHAT_OVERLAY_AREA',
  areas.includes('statusBar.right') &&
  areas.includes('kanban.card.badges') &&
  areas.includes('chat.overlay'),
  areas.join(',')
)
check('registers no route / sidebar nav contributions', !areas.some(a => /route|sidebar/.test(a)), areas.join(','))
check('registers palette rows (incl. placement commands), one keybind, composer.actions and NO composer.middleware /swarm stop rewrite',
  areas.includes('palette') &&
  registered.some(c => c.data && c.data.id === 'hermes-swarm.placement.sidecar') &&
  registered.some(c => c.data && c.data.id === 'hermes-swarm.placement.composer') &&
  registered.some(c => c.data && c.data.id === 'hermes-swarm.placement.chat') &&
  areas.includes('keybinds') &&
  areas.includes('composer.actions') &&
  !areas.includes('composer.middleware') &&
  !source.includes('/swarm-status ')
)

// INV-B4: default placement is 'sidecar', but MUST NOT auto-open on a cold/empty chat.
check('INV-B4: default sidecar placement does NOT auto-open an empty pane on cold register',
  recordedWorkspaceOpens.length === 0,
  JSON.stringify(recordedWorkspaceOpens.map(w => ({ id: w.id, surface: w.opts && w.opts.surface })))
)
// Simulate scope.opened event for the focused session -> auto-opens Portal tool-panel beside native Overview!
const starEventEntry = recordedEventListeners.find(e => e.pattern === '*')
if (starEventEntry) starEventEntry.handler({ type: 'plugin.hermes-swarm.scope.opened', payload: { scope_id: 'sw-init', session_id: 'rt-1' } })
check('default placement opens Portal sidecar via host.openWorkspace with surface=tool-panel when room appears',
  recordedWorkspaceOpens.length === 1 &&
  recordedWorkspaceOpens[0].id === 'hermes-swarm:cockpit' &&
  recordedWorkspaceOpens[0].opts.surface === 'tool-panel' &&
  recordedWorkspaceOpens[0].opts.minWidth === '22rem' &&
  typeof recordedWorkspaceOpens[0].opts.tabLead === 'function' &&
  typeof recordedWorkspaceOpens[0].opts.render === 'function' &&
  typeof recordedWorkspaceOpens[0].opts.onClose === 'function',
  JSON.stringify(recordedWorkspaceOpens.map(w => ({ id: w.id, surface: w.opts && w.opts.surface })))
)

// Kanban badge decorator returns null for cards without swarm id and badge object otherwise
const kbContrib = registered.find(c => c.area === 'kanban.card.badges')
check('KANBAN_CARD_AREAS.badges decorate returns null without swarm_id and badge with it',
  kbContrib &&
  kbContrib.data &&
  typeof kbContrib.data.decorate === 'function' &&
  kbContrib.data.decorate({ id: 't_1', status: 'ready', tenant: null, assignee: null }) === null &&
  kbContrib.data.decorate({ id: 't_2', swarm_id: 'sw-abcdef1234', status: 'running' }).label === 'Swarm sw-abcde'
)

// Switch placement to 'composer' for the full composer.top contract suite below, then test live switching at the end.
const cmdComposer = registered.find(c => c.data && c.data.id === 'hermes-swarm.placement.composer')
cmdComposer.data.run()
check('switching placement to composer cleanly disposes the sidecar pane',
  recordedWorkspaceOpens[0].closed === true
)

const surface = registered.find(c => c.area === 'composer.top').render
const swarmAction = registered.find(c => c.area === 'composer.actions').render
const chatOverlayRender = registered.find(c => c.area === 'chat.overlay').render
const statusBarRender = registered.find(c => c.area === 'statusBar.right').render

// 1. no room in this session -> renders nothing at all + SwarmActionButton is visible
composerSession = { sessionId: 'rt-this-chat', storedSessionId: 'stored-this-chat' }
globalThis.__HSW_STORE = store
queryHandler = () => ({ data: { ok: false, error: 'no swarm room in this session yet' }, isError: false })
const empty = renderToStaticMarkup(h(surface, { ctx }))
const actionWhenNoSwarm = renderToStaticMarkup(h(swarmAction, { ctx }))
check('a chat with no room renders nothing', empty === '', JSON.stringify(empty).slice(0, 120))
check('SwarmActionButton renders Swarm pill when no open swarm exists',
  actionWhenNoSwarm.includes('hsw-composer-btn') && actionWhenNoSwarm.includes('Swarm')
)

// 2. rich v7.1 Persistent-Teammates state fixture
const capacityFixture = {
  profile: 'depth',
  configured: true,
  active: 2,
  active_sessions: 6,
  decode_slots: 4,
  context_limit: 200000,
  tps_class: 'nominal-range',
  parked: 0,
  queued: 1,
  queued_by_context: { '<=limit': 1, '>limit': 0, unspecified: 0 },
  queued_by_class: { control: 0, verify: 0, lead: 0, worker: 1, helper: 0 },
  latency_class: 'nominal',
  degraded_latency_factor: 2,
  used_by_class: { control: 1, verify: 0, lead: 0, worker: 1, helper: 0 },
  preemptions: 0,
  wait_p95: 0.42,
  reservations: { control: 1, verify: 1, lead: 1, elastic: 3 },
  restore_latency_s: 2,
  total: 3,
  retired: 0,
  leases: 2,
  deadlocks: 0,
  leases_expired: 0,
  unparks: 0,
  draining: false,
  pending_profile: null
}

const makeState = (scopeId, { allRetired = false, needsYou = true, closed = false, internalOnly = false, capacityUnconfigured = false, paused = false, landed = false } = {}) => {
  const effectiveNeedsYou = !closed && !internalOnly && needsYou
  return {
    ok: true,
    v: 3,
    capacity: capacityUnconfigured
      ? {
          ...capacityFixture,
          profile: '',
          configured: false,
          active: 0,
          active_sessions: 0,
          decode_slots: 0,
          context_limit: 0,
          tps_class: '',
          parked: 0,
          queued: 0,
          latency_class: 'nominal',
          wait_p95: 0
        }
      : capacityFixture,
    root_swarm: { id: 'local-abc', short: '466b3c0d', owner: 'rt-this-chat', owner_short: 'his-chat' },
    swarm: { id: 'local-abc', short: '466b3c0d', owner: 'rt-this-chat', owner_short: 'his-chat' },
    git_landed_sha: landed ? 'deadbeefdeadbeefdeadbeefdeadbeefdeadbeef' : '',
    git_base_sha: landed ? 'cafebabecafebabecafebabecafebabecafebabe' : '',
    active_scope: {
      scope_id: scopeId || 'local-abc',
      label: scopeId === 'scope-auth' ? 'auth-team' : 'Primary',
      depth: scopeId === 'scope-auth' ? 2 : 0,
      tier: 'B',
      state: closed ? 'closed' : 'open',
      cost_usd: scopeId === 'scope-auth' ? 0.45 : 1.25,
      vision_anchor: { title: 'Zero-trust auth v7' },
      loop_spec: paused ? { suspended: true, primary_unlocked: true } : { suspended: false },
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
          : 'Deliver hermes-swarm v7.1 cockpit. Build Antigravity-parity persistent teammates and verify cleanly.',
      goal_title: scopeId === 'scope-auth' ? 'Ship OAuth token verification' : 'Deliver hermes-swarm v7.1 cockpit',
      goal_subtitle:
        scopeId === 'scope-auth'
          ? 'Across API and middleware.'
          : 'Build Antigravity-parity persistent teammates and verify cleanly.',
      vision_anchor: { title: 'Zero-trust auth v7' },
      needs_you: effectiveNeedsYou,
      summary_progress: { done: 1, total: 3, active: 1, review: 0, waiting: 1, blocked: 0, queued: 0 },
      workstreams: [
        {
          id: 'ws-auth',
          title: 'Auth subsystem',
          description: 'backend, cli',
          state: 'active',
          done: 1,
          total: 2,
          progress: 0.5,
          scope_id: 'scope-auth',
          is_child_scope: true,
          member_sessions: ['rt-a', 'rt-cli'],
          members: [
            { session: 'rt-a', name: 'backend', role_profile: 'coder', state: allRetired ? 'retired' : 'active', display_state: allRetired ? 'retired' : 'working' },
            { session: 'rt-cli', name: 'cli', role_profile: 'coder', state: allRetired ? 'retired' : 'waiting', display_state: allRetired ? 'retired' : 'waiting_escalation', waiting_on_label: allRetired ? '' : 'coordinator' }
          ],
          telemetry: { tool_calls: 12, tokens: 4200, cost_usd: 0.45 },
          active_activity: allRetired ? null : { kind: 'edit', label: 'Editing src/auth.py', detail: 'src/auth.py' },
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
          member_sessions: ['rt-b'],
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
          display_state: 'working',
          live_activity: { kind: 'edit', label: 'Editing src/auth.py', detail: 'src/auth.py' },
          last_message_preview: 'Coordinating Auth subsystem wave 2.',
          last_seq: 42
        },
        {
          session: 'rt-docs',
          name: 'docs',
          role_profile: 'documenter',
          avatar_role: 'documenter',
          state: 'waiting',
          display_state: 'waiting',
          last_message_preview: 'Parked after API docs pass.',
          last_seq: 38
        }
      ],
      claims_summary: {
        active: [{ item: 'src/auth.py', holder: 'rt-a', holder_label: 'backend', lease_gen: 2, expires_in: 420 }],
        deliverables: [{ id: 7, name: 'auth-delta', type: 'delta', producer_label: 'backend', scope_id: 'scope-auth', step_id: 10 }],
        raw_evidence_count: 6
      }
    },
    viewer: { session: 'rt-this-chat', unread: 2, is_primary: true },
    status: { run_status: closed ? 'closed' : 'running', closed },
    counts: { active: allRetired || closed ? 0 : 1, members: 6, steps: 2, messages: 14, claims: 1, artifacts: 7 },
    tree_counts: { scopes: 3, active: allRetired || closed ? 0 : 1, members: 6, steps: 2, messages: 14, claims: 1, artifacts: 7 },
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
        display_state: allRetired ? 'retired' : 'working',
        status: allRetired ? 'departed' : 'active',
        live_activity: allRetired ? null : { kind: 'edit', label: 'Editing src/auth.py', detail: 'src/auth.py' },
        objective: 'Implement OAuth verifier and token store',
        model: 'gemini-4-hydrogen',
        wake_count: 2,
        tasks_done: 1,
        tasks_total: 2,
        task_history: [
          { step_id: 10, name: 'auth-schema', status: 'done', attempt: 1 },
          { step_id: 12, name: 'oauth-token', status: 'active', attempt: 1 }
        ],
        last_seq: 42,
        last_message_preview: 'Implemented token check in src/auth.py.',
        active_claims: ['src/auth.py'],
        unread: 1,
        last_seen_s: 4
      },
      {
        session: 'rt-cli',
        child: 'cli',
        scope_id: 'scope-coord',
        scope_label: 'Coordinator',
        name: 'cli',
        role: 'cli',
        kind: 'coder',
        role_profile: 'coder',
        avatar_role: 'coder',
        group: allRetired ? 'retired' : 'team',
        state: allRetired ? 'retired' : 'waiting',
        display_state: allRetired ? 'retired' : 'waiting_escalation',
        waiting_on: allRetired ? '' : 'coordinator',
        waiting_on_label: allRetired ? '' : 'coordinator',
        status: allRetired ? 'departed' : 'waiting',
        objective: 'Build pulse CLI commands and flags',
        model: 'gemini-4-hydrogen',
        wake_count: 3,
        tasks_done: 2,
        tasks_total: 3,
        task_history: [
          { step_id: 20, name: 'cli-core', status: 'done', attempt: 1 },
          { step_id: 21, name: 'cli-filter', status: 'done', attempt: 2 },
          { step_id: 22, name: 'cli-json', status: 'waiting', attempt: 1 }
        ],
        last_seq: 40,
        last_message_preview: 'Waiting for schema confirmation from @coordinator.',
        active_claims: [],
        unread: 0,
        last_seen_s: 25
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
        display_state: 'retired',
        status: 'departed',
        objective: 'Verify storage schema and lease cleanup',
        model: 'gemini-4-hydrogen',
        wake_count: 1,
        tasks_done: 1,
        tasks_total: 1,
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
        seq: 40,
        scope_id: 'scope-coord',
        scope_label: 'Coordinator',
        sender: 'cli',
        sender_session: 'rt-cli',
        sender_name: 'cli',
        sender_label: 'cli',
        to_session: 'rt-coord',
        to_label: 'coordinator',
        kind: 'need_decision',
        audience: 'coordinator',
        channel: 'main',
        ts: 1796594400,
        body: 'Confirm `--json` schema field name?'
      },
      {
        seq: 41,
        scope_id: 'scope-coord',
        scope_label: 'Coordinator',
        sender: 'primary',
        sender_session: 'rt-this-chat',
        sender_name: 'primary',
        sender_label: 'primary',
        to_session: 'human',
        to_label: 'human',
        kind: 'need_decision',
        audience: 'human',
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
        kind: 'steer',
        woke_recipient: true,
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
      escalations: effectiveNeedsYou ? 1 : 0,
      needs_you: effectiveNeedsYou,
      total: effectiveNeedsYou ? 1 : 0,
      human_escalations: effectiveNeedsYou
        ? [{ seq: 41, sender_label: 'primary', to_label: 'human', summary: 'Approve token TTL in src/auth.py?', audience: 'human' }]
        : [],
      internal_escalations: closed
        ? []
        : [{ seq: 40, scope_id: 'scope-coord', sender_label: 'cli', waiting_on: 'coordinator', waiting_on_label: 'coordinator', summary: 'Confirm --json schema field name?', audience: 'coordinator' }],
      escalations_resolved: []
    },
    graph: {
      center: { id: 'rt-coord', session: 'rt-coord', label: 'Coordinator', avatar_role: 'coordinator', done: 1, total: 2, state: 'active' },
      clusters: [
        { id: 'ws-auth', title: 'Auth subsystem', state: 'active', done: 1, total: 2, scope_id: 'scope-auth', member_ids: ['rt-a', 'rt-cli', 'rt-b'], step_ids: [10] },
        { id: 'ws-docs', title: 'Documentation & Polish', state: 'done', done: 1, total: 1, scope_id: 'local-abc', member_ids: [], step_ids: [11] }
      ],
      nodes: [
        { id: 'rt-this-chat', session: 'rt-this-chat', label: 'primary', role_profile: 'primary', avatar_role: 'lead', cluster_id: '__authority__', is_authority: true, state: 'active', retired: false, started_ts: 1796593700, last_seq: 41 },
        { id: 'rt-a', session: 'rt-a', label: 'backend', role_profile: 'coder', avatar_role: 'coder', cluster_id: 'ws-auth', state: 'active', final_step_state: 'active', retired: false, wake_count: 2, started_ts: 1796594000, ended_ts: null, retired_ts: null, last_seq: 42 },
        { id: 'rt-cli', session: 'rt-cli', label: 'cli', role_profile: 'coder', avatar_role: 'coder', cluster_id: 'ws-auth', state: 'waiting', waiting_on: 'coordinator', final_step_state: 'waiting', retired: false, wake_count: 3, started_ts: 1796593900, ended_ts: null, retired_ts: null, last_seq: 40 },
        { id: 'rt-b', session: 'rt-b', label: 'storage-conformance-engineer', role_profile: 'verifier', avatar_role: 'verifier', cluster_id: 'ws-auth', state: 'retired', final_step_state: 'done', retired: true, wake_count: 1, started_ts: 1796593800, ended_ts: 1796594300, retired_ts: 1796594300, last_seq: 39 }
      ],
      edges: [
        { from_id: 'rt-this-chat', to_id: 'rt-coord', kind: 'steer', count: 2, last_seq: 41 },
        { from_id: 'rt-cli', to_id: 'rt-coord', kind: 'need_decision', count: 1, last_seq: 40 },
        { from_id: 'rt-a', to_id: 'rt-cli', kind: 'info', count: 1, last_seq: 42 }
      ],
      timeline: {
        total_posts: 3,
        start_ts: 1796594400,
        end_ts: 1796595543,
        span_seconds: 1143,
        events: [
          { seq: 40, ts: 1796594400, from_id: 'rt-cli', from_label: 'cli', to_id: 'rt-coord', to_label: 'coordinator', to_ids: ['rt-coord'], to_labels: ['coordinator'], kind: 'need_decision', audience: 'coordinator', step_id: 10, summary: 'Confirm --json schema?' },
          { seq: 41, ts: 1796594543, from_id: 'rt-this-chat', from_label: 'primary', to_id: 'rt-coord', to_label: 'coordinator', to_ids: ['rt-coord'], to_labels: ['coordinator'], kind: 'steer', audience: '', step_id: 10, summary: 'Proceed with OAuth' },
          { seq: 42, ts: 1796595543, from_id: 'rt-a', from_label: 'backend', to_id: 'rt-cli', to_label: 'cli', to_ids: ['rt-cli', 'rt-b'], to_labels: ['cli', 'docs'], kind: 'info', audience: '', step_id: 10, summary: 'Token check ready.' }
        ]
      }
    },
    metrics: { steps: { done: 1, total: 2 }, unverified_completion_rate: 0, redundant_work_rate: 0.5 },
    head_seq: 42
  }
}

const telemetryFixture = {
  ok: true,
  swarm_id: 'local-abc',
  scope_id: 'local-abc',
  totals: { pure: 1000, cached: 1500, out: 500, proc: 3000, calls: 8, cost: 1.25, cacheHitRate: 0.6 },
  scopes: {
    'local-abc': { pure: 1000, cached: 1500, out: 500, proc: 3000, calls: 8, cost: 1.25, cacheHitRate: 0.6 },
    'scope-auth': { pure: 400, cached: 600, out: 200, proc: 1200, calls: 3, cost: 0.45, cacheHitRate: 0.6 }
  },
  members: [],
  forensics: {
    ok: true,
    found: true,
    totals: {
      total_tokens: 5880,
      domain_tool_calls: 3,
      protocol_tool_calls: 5,
      protocol_rejections_count: 1,
      wall_active_s: 7.5,
      resumption_idle_gap_s: 7.5,
      orchestration_overhead_ratio: 0.326531,
      orchestrator_seat_tokens: 1800,
      protocol_turn_tokens: 120,
      reported_cost_usd: 0.12,
      estimated_api_equiv_usd: 0.51
    },
    seats: [
      { session_id: 's1', role: 'coordinator', role_profile: 'coordinator', is_orchestrator: true, total_tokens: 1800, domain_tool_calls: 0, protocol_tool_calls: 2, resumption_idle_gap_s: 1.5 },
      { session_id: 's2', role: 'coder-1', role_profile: 'coder', is_orchestrator: false, total_tokens: 3720, domain_tool_calls: 2, protocol_tool_calls: 2, resumption_idle_gap_s: 7.5 }
    ]
  }
}

let stateOpts = {}
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  if (queryKey[1] === 'lane') return { data: liveTranscriptData, isError: false }
  const requestedScope = queryKey[3] || ''
  return { data: makeState(requestedScope, stateOpts), isError: false }
}

// 3. Collapsed band — human-only Needs you vs internal-only suppression vs closed
const collapsedHuman = renderToStaticMarkup(h(surface, { ctx }))
check('a room draws the band', collapsedHuman.includes('hsw-band'), collapsedHuman.slice(0, 80))
check('the band names the room', collapsedHuman.includes('466b3c0d'))
check('the band counts active/total', collapsedHuman.includes('1/6 active'), collapsedHuman.slice(0, 300))
check('the band shows unread and human Needs you badge', collapsedHuman.includes('hsw-pill') && collapsedHuman.includes('Needs you'))
check('collapsed by default (no panel)', !collapsedHuman.includes('class="hsw-panel"'))

stateOpts = { internalOnly: true }
const collapsedInternal = renderToStaticMarkup(h(surface, { ctx }))
check('Band suppresses Needs you and hourglass when only internal escalations exist', !collapsedInternal.includes('Needs you') && !collapsedInternal.includes('⏳'))

const actionWhenOpenSwarm = renderToStaticMarkup(h(swarmAction, { ctx }))
check('SwarmActionButton hides when an open swarm is active', actionWhenOpenSwarm === '')

stateOpts = { closed: true }
const collapsedClosed = renderToStaticMarkup(h(surface, { ctx }))
const actionWhenClosedSwarm = renderToStaticMarkup(h(swarmAction, { ctx }))
check('Band suppresses Needs you and shows closed on closed swarm', collapsedClosed.includes('closed') && !collapsedClosed.includes('Needs you') && !collapsedClosed.includes('⏳'))
check('SwarmActionButton shows again when swarm is closed', actionWhenClosedSwarm.includes('hsw-composer-btn'))
stateOpts = {}

// 4. Expanded -> Overview tab (Human-only NeedsYouBanner + calm internal handoff strip + closed suppression)
recordedRestCalls.length = 0
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: {}, openSteps: {} }
const expandedOverview = renderToStaticMarkup(h(surface, { ctx }))
check('auto-selects scope_id=all when no single scope chosen', recordedRestCalls.some(p => p.includes('/state?') && p.includes('scope_id=all')), recordedRestCalls.join(', '))
check('expanded draws the panel', expandedOverview.includes('hsw-panel'))
check(
  'v29.0 Seat & Protocol-Overhead HUD renders per-seat forensics, overhead ratio & split USD',
  expandedOverview.includes('data-finops-hud="1"') &&
    expandedOverview.includes('32.7% Overhead') &&
    expandedOverview.includes('Reported cost 0.1200 USD') &&
    expandedOverview.includes('API equivalent 0.5100 USD') &&
    expandedOverview.includes('@coder-1')
)
check('panel has ALL 6 cockpit tabs (5 Antigravity views + Past)', ['Overview', 'Board', 'Members', 'Files', 'Graph', 'Past'].every(x => expandedOverview.includes(x)))
const capField = field => {
  const m = expandedOverview.match(
    new RegExp(`data-cap-field="${field}"[^>]*>[\\s\\S]*?<span class="hsw-cap-v[^"]*">([^<]*)</span>`)
  )
  return m ? m[1] : ''
}
check(
  'Capacity strip renders configured host capacity (state · active · queued · parked)',
  expandedOverview.includes('hsw-cap-strip') &&
    expandedOverview.includes('data-capacity-state="configured"') &&
    capField('state') === 'configured' &&
    capField('active') === '2/6' &&
    capField('queued') === '1' &&
    capField('parked') === '0'
)
check(
  'Capacity strip reads decode slots, context limit, latency class & wait p95 from the payload',
  capField('decode_slots') === '4' &&
    capField('context_limit') === '200k' &&
    capField('latency_class') === 'Nominal' &&
    capField('wait_p95') === '420ms'
)
check(
  'Details drawer exposes active engine profile from capacity.profile',
  expandedOverview.includes('hsw-details-drawer') &&
    (expandedOverview.includes('hsw-cap-profile') || expandedOverview.includes('data-cap-profile="depth"') || expandedOverview.includes('depth'))
)

stateOpts = { capacityUnconfigured: true }
const expandedNoCapacity = renderToStaticMarkup(h(surface, { ctx }))
check(
  'Capacity strip and profile badge hide when capacity is unconfigured',
  !expandedNoCapacity.includes('hsw-cap-strip') && !expandedNoCapacity.includes('hsw-cap-profile')
)
stateOpts = {}
check(
  'panel drops legacy Agents/Steps/Inbox/Claims tabs',
  !expandedOverview.includes('>Agents<') &&
    !expandedOverview.includes('>Steps<') &&
    !expandedOverview.includes('>Inbox<') &&
    !expandedOverview.includes('>Claims<')
)
check('Footer renders tree-wide agent counts, cost, cache & posts', expandedOverview.includes('1/6 agents') && expandedOverview.includes('$1.25') && expandedOverview.includes('60% cache saved') && expandedOverview.includes('42 posts'))
check('Overview renders human-only needs_you banner with @primary #41', expandedOverview.includes('hsw-needs-you') && expandedOverview.includes('Needs your decision') && expandedOverview.includes('@primary') && expandedOverview.includes('#41'))

// 4b. Wave 3.3 reversibility surfaces: paused-scope Resume/Cancel card + capsule/undo strip.
stateOpts = { paused: true, landed: true }
const pausedOverview = renderToStaticMarkup(h(surface, { ctx }))
check(
  'paused scope renders a Resume/Cancel card from loop_spec.suspended',
  pausedOverview.includes('data-paused-scope') &&
    (pausedOverview.includes('Swarm paused') || pausedOverview.includes('Watchdog alert') || pausedOverview.includes('still running')) &&
    pausedOverview.includes('data-paused-action="resume"') &&
    pausedOverview.includes('data-paused-action="cancel"')
)
check(
  'reversibility strip offers the proof capsule and Undo merge',
  pausedOverview.includes('data-rev-strip') &&
    pausedOverview.includes('data-rev-action="capsule"') &&
    pausedOverview.includes('data-rev-action="undo"')
)
check(
  'cockpit wires the real gateway actions (resume_scope / undo_scope / export_capsule)',
  source.includes("'resume_scope'") && source.includes("'undo_scope'") && source.includes("'export_capsule'")
)
stateOpts = {}

check('Overview renders calm internal handoff strip (Waiting on @coordinator · #40)', expandedOverview.includes('hsw-handoff-strip') && expandedOverview.includes('Waiting on @coordinator') && expandedOverview.includes('#40'))
check('Overview renders GOAL card + vision anchor chip', expandedOverview.includes('GOAL') && expandedOverview.includes('Deliver hermes-swarm v7.1 cockpit') && expandedOverview.includes('Zero-trust auth v7'))
check('Overview renders collapsible X of Y tasks done bar + file locks badge', expandedOverview.includes('hsw-tasks-bar') && expandedOverview.includes('1 of 3 tasks done') && expandedOverview.includes('1 file lock'))
check('Overview renders grouped workstreams with progress bars', expandedOverview.includes('Auth subsystem') && expandedOverview.includes('Documentation &amp; Polish') && expandedOverview.includes('hsw-prog-fill') && expandedOverview.includes('1/2'))
check('v8.0 WorkstreamCard renders status-colored .hsw-ws-members + .hsw-ws-tele',
  expandedOverview.includes('hsw-ws-members') &&
  expandedOverview.includes('hsw-ws-chip is-working') &&
  expandedOverview.includes('hsw-ws-chip is-warn') &&
  expandedOverview.includes('hsw-ws-tele') &&
  expandedOverview.includes('12 steps') &&
  expandedOverview.includes('hsw-ws-whisper')
)
check('v7.2 LiveActivityPill + .hsw-eq-bars on active member and .hsw-parked-chip on parked member',
  expandedOverview.includes('hsw-activity-pill') &&
  expandedOverview.includes('Editing src/auth.py') &&
  expandedOverview.includes('hsw-eq-bars') &&
  expandedOverview.includes('hsw-parked-chip')
)
check('v8.0 AbsorbMetric renders animated stat wrapper and defines .hsw-absorb-chip + hsw-absorb-dive + hsw-impact-pop-a',
  expandedOverview.includes('hsw-stat-wrap hsw-absorb') &&
  expandedOverview.includes('hsw-absorb-val') &&
  source.includes('hsw-absorb-chip') &&
  source.includes('@keyframes hsw-absorb-dive') &&
  source.includes('@keyframes hsw-impact-pop-a')
)
check('Overview omits bogus Open scope on top-level cards', !expandedOverview.includes('Open scope'))
check('Overview hides raw evidence:deadbeef hash list by default', !expandedOverview.includes('evidence:deadbeef'))
check('Overview renders The team preview card with RoleAvatar', expandedOverview.includes('The team') && expandedOverview.includes('hsw-team-card') && expandedOverview.includes('hsw-avatar'))
check('Scope Tree Bar renders All teams + Primary -> Coordinator -> auth-team Try 1/2',
  expandedOverview.includes('hsw-breadcrumbs') &&
  expandedOverview.includes('All teams') &&
  expandedOverview.includes('Primary') &&
  expandedOverview.includes('Coordinator') &&
  expandedOverview.includes('auth-team') &&
  expandedOverview.includes('Try 1/2') &&
  expandedOverview.includes('(1/3)')
)

stateOpts = { internalOnly: true }
const overviewInternalOnly = renderToStaticMarkup(h(surface, { ctx }))
check('Overview suppresses NeedsYouBanner when only internal escalations exist, keeping calm strip', !overviewInternalOnly.includes('hsw-needs-you') && overviewInternalOnly.includes('hsw-handoff-strip') && overviewInternalOnly.includes('Waiting on @coordinator'))

stateOpts = { closed: true }
const overviewClosed = renderToStaticMarkup(h(surface, { ctx }))
check('Overview suppresses both NeedsYouBanner and handoff strip when swarm is closed', !overviewClosed.includes('hsw-needs-you') && !overviewClosed.includes('hsw-handoff-strip'))
stateOpts = {}

// 5. Scope breadcrumb switching triggers scope_id query param on /state and updates view
recordedRestCalls.length = 0
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: { 'stored-this-chat': 'scope-auth' }, openSteps: {} }
const scopedOverview = renderToStaticMarkup(h(surface, { ctx }))
check('switching scope_id queries /state with scope_id=scope-auth', recordedRestCalls.some(p => p.includes('/state?') && p.includes('scope_id=scope-auth')), recordedRestCalls.join(', '))
check('scoped view renders child scope goal', scopedOverview.includes('Ship OAuth token verification'))

// 6. Board tab
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'board' }, scopeId: {}, openSteps: {} }
const boardHtml = renderToStaticMarkup(h(surface, { ctx }))
check('Board tab renders resolved @primary -> @human, #41 and woke badge', boardHtml.includes('@primary') && boardHtml.includes('→ @human') && boardHtml.includes('#41') && boardHtml.includes('is-kind-woke'))
check('Board tab renders safe markdown (bold, code, bullet list)', boardHtml.includes('hsw-md-bold') && boardHtml.includes('hsw-md-code') && boardHtml.includes('hsw-md-list'))
check('Board tab renders dark custom filter button & zero <select>', boardHtml.includes('hsw-filter-btn') && !/<select[\s>]/i.test(boardHtml))
check('Board tab renders explicit Show full message & Reply controls', boardHtml.includes('Show full message') && boardHtml.includes('>Reply<'))

// 7. Members tab (TEAM + RETIRED, 6 calm states, multi-wave pills, auto-expand RETIRED when TEAM empty)
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'members' }, scopeId: {}, openSteps: {} }
const membersHtml = renderToStaticMarkup(h(surface, { ctx }))
check('Members tab renders TEAM + Completed & Archived with Working pulse, multi-wave tasks/wake pills, Waiting on @coordinator & claim pill',
  membersHtml.includes('TEAM') &&
  membersHtml.includes('Completed &amp; Archived') &&
  membersHtml.includes('@backend') &&
  membersHtml.includes('hsw-dot-pulse') &&
  membersHtml.includes('1/2 tasks') &&
  membersHtml.includes('Woke 2×') &&
  membersHtml.includes('Waiting on @coordinator') &&
  membersHtml.includes('gemini-4-hydrogen') &&
  membersHtml.includes('#42') &&
  membersHtml.includes('src/auth.py') &&
  membersHtml.includes('Implemented token check in src/auth.py.')
)
stateOpts = { allRetired: true }
const retiredOnlyHtml = renderToStaticMarkup(h(surface, { ctx }))
check('Members tab auto-expands RETIRED when TEAM is empty', retiredOnlyHtml.includes('@storage-conformance-engineer') && retiredOnlyHtml.includes('PASS: all storage conformance tests green.'))
stateOpts = {}

// 7b. LaneDetail Drawer: Wake & Send (parked), Steer (working), Retire button, multi-task strip, and read-only archived bar
const tFn = (key, ...args) => {
  const walk = src => key.split('.').reduce((cur, part) => (cur && typeof cur === 'object' ? cur[part] : undefined), globalThis.__HSW_BUNDLES.en)
  const val = walk()
  return typeof val === 'function' ? String(val(...args)) : typeof val === 'string' ? val : key
}
const sampleState = makeState('all')
const parkedMember = { ...sampleState.members[1], display_state: 'waiting', waiting_on: '', waiting_on_label: '' }
const activeMember = sampleState.members[0]
const retiredMember = sampleState.members[2]

recordedRestCalls.length = 0
const drawerParked = renderToStaticMarkup(h(LaneDetail, {
  t: tFn, ctx, viewer: 'rt-this-chat', scopeId: 'all', member: parkedMember, telemetry: { calls: 4, proc: 1200 }, closed: false, isRootOwner: false, onBack: () => {}, onAsk: () => {}, onOpenSession: () => {}, onMutate: () => {}
}))
check('LaneDetail normalizes scope_id=all to member.scope_id on /transcript',
  recordedRestCalls.some(p => p.includes('/transcript?') && p.includes('scope_id=scope-coord') && !p.includes('scope_id=all')),
  recordedRestCalls.join(', ')
)
check('LaneDetail for parked teammate renders Wake & message, Retire button & multi-task strip',
  drawerParked.includes('Wake &amp; message') &&
  drawerParked.includes('Wake @cli with a task or follow-up') &&
  drawerParked.includes('>Retire<') &&
  drawerParked.includes('Tasks (2/3)') &&
  drawerParked.includes('hsw-dot-parked')
)

recordedRestCalls.length = 0
const memberWithoutScope = { ...parkedMember, scope_id: '' }
renderToStaticMarkup(h(LaneDetail, {
  t: tFn, ctx, viewer: 'rt-this-chat', scopeId: 'all', member: memberWithoutScope, telemetry: {}, closed: false, isRootOwner: false, onBack: () => {}, onAsk: () => {}, onOpenSession: () => {}, onMutate: () => {}
}))
check('LaneDetail omits scope_id=all when member.scope_id is empty',
  recordedRestCalls.some(p => p.includes('/transcript?') && !p.includes('scope_id=all')),
  recordedRestCalls.join(', ')
)

const prevHandler = queryHandler
queryHandler = () => ({ data: undefined, isLoading: true, isError: false })
const drawerLoading = renderToStaticMarkup(h(LaneDetail, {
  t: tFn, ctx, viewer: 'rt-this-chat', scopeId: 'all', member: parkedMember, telemetry: {}, closed: false, isRootOwner: false, onBack: () => {}, onAsk: () => {}, onOpenSession: () => {}, onMutate: () => {}
}))
check('LaneDetail loading state shows calm loading text and never Nothing on this lane yet',
  drawerLoading.includes('Loading conversation') && !drawerLoading.includes('Nothing on this lane yet')
)

queryHandler = () => ({ data: { ok: false, error: 'owner only: room locked' }, isLoading: false, isError: false })
const drawerApiErr = renderToStaticMarkup(h(LaneDetail, {
  t: tFn, ctx, viewer: 'rt-this-chat', scopeId: 'all', member: parkedMember, telemetry: {}, closed: false, isRootOwner: false, onBack: () => {}, onAsk: () => {}, onOpenSession: () => {}, onMutate: () => {}
}))
check('LaneDetail surfaces q.data.ok===false error instead of empty state',
  drawerApiErr.includes('owner only: room locked') && !drawerApiErr.includes('Nothing on this lane yet')
)
queryHandler = prevHandler

// 7c. Flat 1-scope swarm cleanup: zero spurious PRIMARY scope chips, zero duplicated objective->preview, team preview fallback
const flatState = {
  ...makeState('all'),
  active_scope: { scope_id: 'all', label: 'All Scopes', depth: 0, state: 'open', cost_usd: 0.42, breadcrumbs: [] },
  scopes_tree: [{ scope_id: 'local-abc', label: 'Primary', depth: 0, member_count: 2, active_count: 1 }],
  overview: {
    ...makeState('all').overview,
    team_preview: [
      { session: 'rt-render', name: 'render', role_profile: 'coder', avatar_role: 'coder', state: 'active', objective: 'LANE @render — visuals + DOM shell', last_message_preview: '' }
    ]
  },
  members: [
    {
      session: 'rt-render',
      scope_id: 'local-abc',
      scope_label: 'Primary',
      name: 'render',
      role: 'render',
      role_profile: 'coder',
      avatar_role: 'coder',
      group: 'team',
      state: 'active',
      display_state: 'working',
      objective: 'LANE @render — visuals + DOM shell',
      goal: 'Project root: /tmp/game (vanilla ES modules). LANE @render — visuals + DOM shell',
      active_task: { step_id: 56, name: 'render', status: 'active', attempt: 1 },
      last_message_preview: '',
      active_claims: []
    }
  ],
  messages: [
    { seq: 1, scope_id: 'local-abc', scope_label: 'Primary', sender: 'render', sender_session: 'rt-render', sender_label: 'render', kind: 'info', ts: 1796594400, body: 'Canvas shell ready.' }
  ]
}
const flatPrevHandler = queryHandler
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  return { data: flatState, isError: false }
}
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: {}, openSteps: {} }
const flatOverviewHtml = renderToStaticMarkup(h(surface, { ctx }))
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'board' }, scopeId: {}, openSteps: {} }
const flatBoardHtml = renderToStaticMarkup(h(surface, { ctx }))
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'members' }, scopeId: {}, openSteps: {} }
const flatMembersHtml = renderToStaticMarkup(h(surface, { ctx }))
queryHandler = flatPrevHandler

check('Overview -> The team falls back subtitle to objective when no post yet',
  flatOverviewHtml.includes('hsw-team-preview') && flatOverviewHtml.includes('LANE @render — visuals + DOM shell')
)
check('Flat 1-scope swarm omits spurious PRIMARY chip on Board and Members',
  !flatBoardHtml.includes('hsw-scope-chip') && !flatMembersHtml.includes('hsw-scope-chip')
)
check('MemberCard never duplicates goal/Project root or repeats own name into preview',
  !flatMembersHtml.includes('Project root: /tmp/game') && flatMembersHtml.includes('No board posts yet')
)

const drawerActive = renderToStaticMarkup(h(LaneDetail, {
  t: tFn, ctx, viewer: 'rt-this-chat', scopeId: 'all', member: activeMember, telemetry: { calls: 4, proc: 1200 }, closed: false, isRootOwner: false, onBack: () => {}, onAsk: () => {}, onOpenSession: () => {}, onMutate: () => {}
}))
check('LaneDetail for working teammate renders Send guidance, live pulse dot & Retire button',
  drawerActive.includes('>Send guidance<') &&
  drawerActive.includes('delivers mid-turn') &&
  drawerActive.includes('>Retire<') &&
  drawerActive.includes('hsw-dot-pulse')
)

const drawerRetired = renderToStaticMarkup(h(LaneDetail, {
  t: tFn, ctx, viewer: 'rt-this-chat', scopeId: 'all', member: retiredMember, telemetry: {}, closed: false, isRootOwner: false, onBack: () => {}, onAsk: () => {}, onOpenSession: () => {}, onMutate: () => {}
}))
check('LaneDetail for retired teammate renders calm archived bar and hides Retire button',
  drawerRetired.includes('finished — archived transcript') && !drawerRetired.includes('>Retire<')
)

const drawerClosed = renderToStaticMarkup(h(LaneDetail, {
  t: tFn, ctx, viewer: 'rt-this-chat', scopeId: 'all', member: parkedMember, telemetry: {}, closed: true, isRootOwner: false, onBack: () => {}, onAsk: () => {}, onOpenSession: () => {}, onMutate: () => {}
}))
check('LaneDetail on closed swarm renders read-only closed bar and hides Retire button',
  drawerClosed.includes('Swarm closed — read-only') && !drawerClosed.includes('>Retire<')
)

// 8. Graph tab (Hive mode + Mentions mode)
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'graph' }, scopeId: {}, openSteps: {} }
const graphHtml = renderToStaticMarkup(h(surface, { ctx }))
check('Graph tab renders Hive SVG, working/wait/retired dots, wake count, omits 0-member clusters, scrubber & legend',
  graphHtml.includes('<svg') &&
  graphHtml.includes('hsw-hive-svg') &&
  graphHtml.includes('hsw-hex') &&
  graphHtml.includes('Auth subsystem') &&
  !graphHtml.includes('Documentation &amp; Polish') &&
  graphHtml.includes('hsw-hex-dot is-working') &&
  graphHtml.includes('hsw-hex-dot is-wait') &&
  graphHtml.includes('hsw-hex-dot is-retired') &&
  graphHtml.includes('hsw-hex-wake') &&
  graphHtml.includes('hsw-scrubber-track') &&
  graphHtml.includes('hsw-scrubber-fill') &&
  graphHtml.includes('scaleX(') &&
  graphHtml.includes('hsw-scrubber-thumb-pos') &&
  graphHtml.includes('translate3d(') &&
  source.includes('cursorSeq') &&
  graphHtml.includes('3 posts over') &&
  graphHtml.includes('Clusters') &&
  graphHtml.includes('Message flow') &&
  graphHtml.includes('Tasks done') &&
  graphHtml.includes('Waiting on')
)

const mentionsHtml = renderToStaticMarkup(h(GraphTab, {
  state: sampleState, initialMode: 'mentions', onSelectMember: () => {}, onOpenBoardSeq: () => {}, onSelectWorkstream: () => {}, t: tFn
}))
check('Graph Mentions mode renders primary authority node, x2 edge badge & multi-mention fan-out callout',
  mentionsHtml.includes('hsw-mentions-svg') &&
  mentionsHtml.includes('is-authority') &&
  mentionsHtml.includes('primary') &&
  mentionsHtml.includes('hsw-edge-badge') &&
  mentionsHtml.includes('×2') &&
  mentionsHtml.includes('@backend → @cli, @docs')
)

// 9. CSS stylesheet & token checks
const css = source.slice(source.indexOf('const CSS = `'), source.indexOf('const STYLE_ID'))
check('ships its own stylesheet', css.includes('.hsw-panel'))
check('styles use app tokens', css.includes('var(--ui-text-primary)') && css.includes('var(--ui-stroke-tertiary)'))
check('CSS never references --ui-bg-input', !css.includes('--ui-bg-input'))
check('CSS supports @media (prefers-reduced-motion: reduce) for telemetry, eq bars, and GPU transforms',
  css.includes('@media (prefers-reduced-motion: reduce)') &&
  css.includes('.hsw-eq-bar') &&
  css.includes('.hsw-stat-delta')
)
const hex = [...css.matchAll(/#[0-9a-fA-F]{3,8}/g)].map(m => m[0])
check('no raw colours beyond documented fallbacks', hex.every(x => ['#0b0b0c', '#d9a441'].includes(x)), hex.join(','))

// 10. v8.0.0 Deep Guarantees (AbsorbMetric, Live Session LaneDetail, Pending handoffs, @container, Narrow/Wide Graph, EN/AR parity)
check('v8 AbsorbMetric CSS preserves overflow:visible, pill/chip/hex-wake specificity, and excludes .hsw-prog-fill from transform:none',
  css.includes('.hsw-pill.hsw-absorb') &&
  css.includes('.hsw-chip.hsw-absorb') &&
  css.includes('overflow:visible') &&
  !/prefers-reduced-motion[^}]*\.hsw-prog-fill\{[^}]*transform:\s*none/.test(css)
)

check('v8 Pending handoffs auto-hides when internal_escalations is empty and never renders @@ or seq N',
  expandedOverview.includes('Pending handoffs') &&
  expandedOverview.includes('@cli → @coordinator') &&
  !expandedOverview.includes('@@') &&
  !/\bseq\s+\d+/i.test(expandedOverview) &&
  !/\bseq\s+\d+/i.test(graphHtml)
)
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  if (queryKey[1] === 'lane') return { data: liveTranscriptData, isError: false }
  const st = makeState(queryKey[3] || '')
  st.awaiting.internal_escalations = []
  return { data: st, isError: false }
}
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: {}, openSteps: {} }
const noHandoffsHtml = renderToStaticMarkup(h(surface, { ctx }))
check('v8 empty internal_escalations hides Pending handoffs strip completely',
  !noHandoffsHtml.includes('Pending handoffs') && !noHandoffsHtml.includes('hsw-handoff-strip')
)
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  if (queryKey[1] === 'lane') return { data: liveTranscriptData, isError: false }
  return { data: makeState(queryKey[3] || '', stateOpts), isError: false }
}

const activeStreamMember = {
  ...activeMember,
  live_stream: {
    phase: 'tool_running',
    thinking_text: 'Reviewing failing assertion...',
    assistant_draft: 'Running test suite now.',
    active_tools: [{ tool_call_id: 'tc_live', tool_name: 'terminal', label: 'Running tests', started_ts: 1796594420 }],
    updated_ts: 1796594421
  }
}
const drawerLiveHtml = renderToStaticMarkup(h(LaneDetail, {
  t: tFn, ctx, viewer: 'rt-this-chat', scopeId: 'all', member: activeStreamMember, telemetry: { calls: 4, tool_calls: 12, proc: 1200 }, closed: false, isRootOwner: false, onBack: () => {}, onAsk: () => {}, onOpenSession: () => {}, onMutate: () => {}
}))
const retiredWithStaleStream = renderToStaticMarkup(h(LaneDetail, {
  t: tFn, ctx, viewer: 'rt-this-chat', scopeId: 'all', member: { ...retiredMember, live_stream: activeStreamMember.live_stream }, telemetry: {}, closed: false, isRootOwner: false, onBack: () => {}, onAsk: () => {}, onOpenSession: () => {}, onMutate: () => {}
}))
check('v8 LaneDetail renders Live Session | Board Posts, ThinkingAccordion, ToolLabel[] & multi-call unpacking, and guards retired streamAlive',
  drawerLiveHtml.includes('Live Session') &&
  drawerLiveHtml.includes('Board Posts') &&
  drawerLiveHtml.includes('hsw-thinking-block') &&
  drawerLiveHtml.includes('Thinking') &&
  drawerLiveHtml.includes('Read auth.py') &&
  drawerLiveHtml.includes('pytest -q') &&
  drawerLiveHtml.includes('coordinator') &&
  drawerLiveHtml.includes('hsw-tool-card') &&
  drawerLiveHtml.includes('hsw-elapsed') &&
  !retiredWithStaleStream.includes('Running tests')
)

check('v8 ctx.onEvent subscribes to plugin.hermes-swarm.* and handles stream.clear tombstone + intent:tab',
  recordedEventListeners.some(l => l.pattern === '*') &&
  source.includes('clearedTsBySid') &&
  source.includes("intent: 'tab'") &&
  source.includes("type === 'ready'")
)

check('v8 Named @container responsive queries (hsw-root, hsw-panel, hsw-drawer, hsw-card) and @starting-style present',
  css.includes('container:hsw-root / inline-size') &&
  css.includes('container:hsw-panel / inline-size') &&
  css.includes('container:hsw-drawer / inline-size') &&
  css.includes('container:hsw-card / inline-size') &&
  css.includes('overflow-x:clip') &&
  css.includes('@container hsw-root (max-width: 420px)') &&
  css.includes('@container hsw-panel (max-width: 540px)') &&
  css.includes('@container hsw-panel (max-width: 380px)') &&
  css.includes('@container hsw-drawer (max-width: 680px)') &&
  css.includes('@container hsw-card (max-width: 420px)') &&
  css.includes('@container hsw-panel (min-width: 820px)') &&
  css.includes('.hsw-members-split') &&
  css.includes('@starting-style')
)

const graphNarrowHive = renderToStaticMarkup(h(GraphTab, {
  state: sampleState, initialMode: 'hive', initialWidth: 360, onSelectMember: () => {}, onOpenBoardSeq: () => {}, onSelectWorkstream: () => {}, t: tFn
}))
const graphNarrowMentions = renderToStaticMarkup(h(GraphTab, {
  state: sampleState, initialMode: 'mentions', initialWidth: 360, onSelectMember: () => {}, onOpenBoardSeq: () => {}, onSelectWorkstream: () => {}, t: tFn
}))
const graphWideZoom = renderToStaticMarkup(h(GraphTab, {
  state: sampleState, initialMode: 'hive', initialWidth: 620, onSelectMember: () => {}, onOpenBoardSeq: () => {}, onSelectWorkstream: () => {}, t: tFn
}))
check('v8 GraphTab renders narrow (<460px) Clusters & Message flow compact layouts, wide zoom controls, and slice_revs.graph memo',
  graphNarrowHive.includes('hsw-hive-compact') &&
  graphNarrowHive.includes('hsw-hive-hero') &&
  graphNarrowHive.includes('hsw-hive-cell') &&
  graphNarrowMentions.includes('hsw-mentions-compact') &&
  graphNarrowMentions.includes('hsw-mflow-lanes') &&
  graphWideZoom.includes('hsw-zoom-group') &&
  source.includes('GraphHoverInspector') &&
  css.includes('@keyframes hsw-flow-dash')
)

const flatKeys = (obj, pfx = '') => Object.keys(obj || {}).flatMap(k => {
  const v = obj[k]
  const p = pfx ? `${pfx}.${k}` : k
  return v && typeof v === 'object' && !Array.isArray(v) ? flatKeys(v, p) : [p]
}).sort()
const enKeys = flatKeys(globalThis.__HSW_BUNDLES.en)
const arKeys = flatKeys(globalThis.__HSW_BUNDLES.ar)
check('v8 EN and AR i18n bundles have 100% matching key parity and zero positional K() keys',
  enKeys.length > 150 &&
  enKeys.length === arKeys.length &&
  enKeys.every((k, i) => k === arKeys[i]) &&
  !/\bK\(/.test(source)
)

// 11. Wave 4: Instant AbsorbMetric, FX mode store, [⋯] Header Menu & StatusPulse contracts
check('Wave 4 FX mode store, Header overflow menu & StatusPulse contracts hold',
  source.includes("FX_MODE_KEY = 'hsw:fxMode'") &&
  source.includes('const StatusPulse =') &&
  source.includes('const FootUpdated =') &&
  source.includes('hsw-head-menu') &&
  expandedOverview.includes('data-hsw-fx="full"') &&
  expandedOverview.includes('hsw-foot-status is-running') &&
  Boolean(globalThis.__HSW_BUNDLES.en.panel.fxFull) &&
  Boolean(globalThis.__HSW_BUNDLES.en.panel.fxLite) &&
  Boolean(globalThis.__HSW_BUNDLES.ar.panel.fxFull) &&
  Boolean(globalThis.__HSW_BUNDLES.ar.panel.fxLite)
)

const hiPrecState = makeState('', { closed: false })
const hiPrecTeleM = {
  ok: true,
  swarm_id: 'local-abc',
  scope_id: 'local-abc',
  totals: { pure: 1000, cached: 1500, out: 500, proc: 3684100, tool_calls: 4825, calls: 8, cost: 1.25, cacheHitRate: 0.6 },
  scopes: {},
  members: []
}
const hiPrecTeleK = {
  ...hiPrecTeleM,
  totals: { ...hiPrecTeleM.totals, proc: 14250, tool_calls: 120 }
}
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: hiPrecTeleM, isError: false }
  if (queryKey[1] === 'lane') return { data: liveTranscriptData, isError: false }
  return { data: hiPrecState, isError: false }
}
globalThis.__HSW_ATOM.current = { expanded: {}, tab: {}, scopeId: {}, openSteps: {} }
const collapsedWithBandTele = renderToStaticMarkup(h(surface, { ctx }))
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: hiPrecTeleK, isError: false }
  if (queryKey[1] === 'lane') return { data: liveTranscriptData, isError: false }
  return { data: hiPrecState, isError: false }
}
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: {}, openSteps: {} }
const expandedMidTok = renderToStaticMarkup(h(surface, { ctx }))

check('v8.2.1 collapsed Band renders live compact telemetry pills (tok, tools, #posts, cache%) & CSS breakpoints',
  collapsedWithBandTele.includes('hsw-band-tele') &&
  collapsedWithBandTele.includes('hsw-band-m-tok') &&
  collapsedWithBandTele.includes('hsw-band-m-calls') &&
  collapsedWithBandTele.includes('hsw-band-m-posts') &&
  collapsedWithBandTele.includes('hsw-band-m-cache') &&
  collapsedWithBandTele.includes('#42') &&
  collapsedWithBandTele.includes('60%') &&
  css.includes('@container hsw-root (max-width: 560px)') &&
  css.includes('@container hsw-root (max-width: 480px)') &&
  css.includes('@container hsw-root (max-width: 420px)') &&
  css.includes('@container hsw-root (max-width: 340px)')
)
check('v8.2.1 num() high-precision formatting renders 3.684M, 14.25K, and 4,825',
  collapsedWithBandTele.includes('3.684M') &&
  collapsedWithBandTele.includes('4,825') &&
  expandedMidTok.includes('14.25K'),
  `has3.684M=${collapsedWithBandTele.includes('3.684M')} has4825=${collapsedWithBandTele.includes('4,825')} has14.25K=${expandedMidTok.includes('14.25K')}`
)

// 12. v10.0.0 Deep Contracts (Live Session Commentary/Dup/Draft/Docked Footer, Attachments/Diffs/SVG Security, Triage, Unit Controls, 36-Node Graph)
const v10ThinkingTranscript = {
  ok: true,
  name: 'backend',
  items: [
    { id: 1, role: 'user', content: 'Verify auth solver and inspect patch.', timestamp: 1796594500 },
    {
      id: 2,
      role: 'assistant',
      is_commentary: true,
      reasoning: 'Inspecting test runner first.',
      content: 'INTERMEDIATE_COMMENTARY_TEXT Running pytest next.',
      tool_calls: [{ id: 'tc_v10_1', name: 'terminal', arguments: { command: 'pytest -q' } }],
      tool_call_labels: {
        tc_v10_1: [{ emoji: '⚡', text: 'pytest -q', preview: 'pytest -q', kind: 'exec' }]
      },
      timestamp: 1796594505
    },
    { id: 3, role: 'tool', tool_call_id: 'tc_v10_1', tool_name: 'terminal', content: '8 passed in 0.14s', timestamp: 1796594506 },
    {
      id: 4,
      role: 'assistant',
      is_commentary: false,
      content: 'FINAL_PROSE_TEXT All narrowphase assertions passed.',
      timestamp: 1796594510
    }
  ]
}
const v10ThinkingMember = {
  ...activeMember,
  live_stream: {
    phase: 'thinking',
    thinking_text: 'Checking edge boundaries before finishing...',
    assistant_draft: 'STALE_EARLIER_DRAFT_SHOULD_NOT_HOIST',
    active_tools: [
      { tool_call_id: 'tc_v10_live', tool_name: 'terminal', label: 'git status', args_preview: 'git status', started_ts: 1796594512 }
    ],
    updated_ts: 1796594513
  }
}
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'lane') return { data: v10ThinkingTranscript, isError: false }
  return { data: makeState(''), isError: false }
}
const v10LaneHtml = renderToStaticMarkup(h(LaneDetail, {
  t: tFn,
  ctx,
  viewer: 'rt-this-chat',
  scopeId: 'all',
  member: v10ThinkingMember,
  telemetry: { tool_calls: 3, proc: 900 },
  artifacts: [{ id: 77, name: 'report.png', mime: 'image/png', bytes: 2048, producer_session: 'rt-a', producer_label: 'backend' }],
  closed: false,
  isRootOwner: false,
  onBack: () => {},
  onAsk: () => {},
  onOpenSession: () => {},
  onMutate: () => {}
}))
const pytestCount = (v10LaneHtml.match(/pytest -q/g) || []).length
const gitStatusCount = (v10LaneHtml.match(/git status/g) || []).length
check('v10 Bug #1: TurnCommentaryCard collapses commentary while final prose renders full hsw-turn-prose',
  v10LaneHtml.includes('hsw-commentary') &&
  v10LaneHtml.includes('aria-expanded="false"') &&
  v10LaneHtml.includes('hsw-commentary-tag">Note<') &&
  v10LaneHtml.includes('INTERMEDIATE_COMMENTARY_TEXT') &&
  !v10LaneHtml.includes('hsw-commentary-body') &&
  v10LaneHtml.includes('hsw-turn-prose') &&
  v10LaneHtml.includes('FINAL_PROSE_TEXT')
)
check('v10 Bug #1: Thinking phase suppresses stale assistant_draft below Thinking and dedupToolPreview prevents echo',
  v10LaneHtml.includes('Checking edge boundaries before finishing...') &&
  !v10LaneHtml.includes('STALE_EARLIER_DRAFT_SHOULD_NOT_HOIST') &&
  pytestCount === 1 &&
  gitStatusCount === 1,
  `pytestCount=${pytestCount} gitStatusCount=${gitStatusCount}`
)

const v10DupTranscript = {
  ok: true,
  name: 'backend',
  items: [
    { id: 1, role: 'user', content: 'Run checks', timestamp: 1796594500 },
    { id: 2, role: 'assistant', is_commentary: false, content: 'DEDUP_MATCH_PROSE checks green.', timestamp: 1796594508 }
  ]
}
const v10DupMember = {
  ...activeMember,
  live_stream: {
    phase: 'tool_running',
    thinking_text: '',
    assistant_draft: 'DEDUP_MATCH_PROSE checks green.',
    active_tools: [{ tool_call_id: 'tc_dup', tool_name: 'terminal', label: 'Run checks', started_ts: 1796594509 }],
    updated_ts: 1796594510
  }
}
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'lane') return { data: v10DupTranscript, isError: false }
  return { data: makeState(''), isError: false }
}
const v10DupHtml = renderToStaticMarkup(h(LaneDetail, {
  t: tFn, ctx, viewer: 'rt-this-chat', scopeId: 'all', member: v10DupMember, telemetry: {}, closed: false, isRootOwner: false, onBack: () => {}, onAsk: () => {}, onOpenSession: () => {}, onMutate: () => {}
}))
const dedupMatchCount = (v10DupHtml.match(/DEDUP_MATCH_PROSE/g) || []).length
check('v10 Bug #1: isPersistedTailDup suppresses duplicate live assistant draft while !streamSettled',
  dedupMatchCount === 1,
  `dedupMatchCount=${dedupMatchCount}`
)

const pausedMember = { ...activeMember, state: 'paused', display_state: 'paused' }
const v10PausedLaneHtml = renderToStaticMarkup(h(LaneDetail, {
  t: tFn, ctx, viewer: 'rt-this-chat', scopeId: 'all', member: pausedMember, telemetry: {}, closed: false, isRootOwner: false, onBack: () => {}, onAsk: () => {}, onOpenSession: () => {}, onMutate: () => {}
}))
check('v10 LaneDetail renders docked hsw-lane-sentinel, Nudge/Pause/Resume controls & memberArtifacts toggle',
  v10LaneHtml.includes('hsw-lane-scroll-wrap') &&
  v10LaneHtml.includes('hsw-lane-sentinel') &&
  v10LaneHtml.includes('hsw-unit-controls') &&
  v10LaneHtml.includes('>Nudge<') &&
  v10LaneHtml.includes('>Pause<') &&
  v10LaneHtml.includes('hsw-drawer-artifacts') &&
  v10PausedLaneHtml.includes('hsw-unit-btn is-resume') &&
  v10PausedLaneHtml.includes('>Resume<')
)

const jumpLatestCssRule = css.slice(css.indexOf('.hsw-jump-latest{'), css.indexOf('}', css.indexOf('.hsw-jump-latest{')) + 1)
const laneFooterCssRule = css.slice(css.indexOf('.hsw-lane-footer{'), css.indexOf('}', css.indexOf('.hsw-lane-footer{')) + 1)
const laneBodyCssRule = css.slice(css.indexOf('.hsw-lane-body{'), css.indexOf('}', css.indexOf('.hsw-lane-body{')) + 1)
check('v15 Floating bottom-right .hsw-lane-footer CSS eliminates solid bar clutter while keeping zero-anchor scrolling',
  css.includes('.hsw-lane-scroll-wrap{position:relative;display:flex;flex:1;min-height:0;flex-direction:column}') &&
  laneBodyCssRule.includes('overflow-anchor:none') &&
  laneBodyCssRule.includes('padding:10px 14px 48px') &&
  css.includes('.hsw-lane-sentinel{height:1px;width:100%;flex:none;pointer-events:none}') &&
  laneFooterCssRule.includes('position:absolute') &&
  laneFooterCssRule.includes('background:transparent') &&
  laneFooterCssRule.includes('pointer-events:none') &&
  jumpLatestCssRule.length > 0 &&
  jumpLatestCssRule.includes('pointer-events:auto') &&
  jumpLatestCssRule.includes('border-radius:999px')
)

// v10 Board attachments (PNG thumb, SVG FileChip inert security, .diff FileChip, inline ```diff block) + Overview Approve escalation_resolved + 16-agent Triage + Sparkline
const makeV10ScaleState = () => {
  const st = makeState('', { closed: false, needsYou: true })
  st.awaiting = {
    needs_you: true,
    steps: 1,
    escalations: 1,
    total: 1,
    human_escalations: [],
    escalations_resolved: [
      { seq: 99, scope_id: 'scope-coord', sender_label: 'primary', audience: 'human', resolved: false, summary: 'Approve shard migration rollout?' }
    ],
    internal_escalations: []
  }
  st.messages = [
    ...st.messages,
    {
      seq: 98,
      scope_id: 'scope-coord',
      scope_label: 'Coordinator',
      sender: 'backend',
      sender_session: 'rt-a',
      sender_label: 'backend',
      to_session: 'rt-coord',
      to_label: 'coordinator',
      kind: 'result',
      channel: 'main',
      ts: 1796595600,
      body: 'Patched shard router.\n\n```diff\n@@ -10,2 +10,2 @@\n-route = legacy()\n+route = sharded()\n```\n',
      attachments: [
        { sha256: 'sha_png_1', name: 'proof.png', mime: 'image/png', bytes: 4096, caption: 'Rendered UI' },
        { sha256: 'sha_svg_1', name: 'topology.svg', mime: 'image/svg+xml', bytes: 1024 },
        { sha256: 'sha_diff_1', name: 'router.diff', mime: 'text/x-diff', bytes: 512, text: 'diff --git a/r.py b/r.py\n-a\n+b' }
      ]
    }
  ]
  const members16 = []
  for (let i = 1; i <= 16; i++) {
    const tier = i <= 4 ? 'attention' : i <= 10 ? 'active' : 'standby'
    const stName = i <= 2 ? 'blocked' : i <= 4 ? 'paused' : i <= 10 ? 'active' : 'waiting'
    members16.push({
      session: `rt-w${i}`,
      child: `w${i}`,
      scope_id: `scope-c${(i - 1) % 8}`,
      scope_label: `cluster-${(i - 1) % 8}`,
      name: `worker-${i}`,
      role: `worker-${i}`,
      kind: i % 3 === 0 ? 'verifier' : 'coder',
      role_profile: i % 3 === 0 ? 'verifier' : 'coder',
      avatar_role: i % 3 === 0 ? 'verifier' : 'coder',
      group: 'team',
      state: stName,
      display_state: i <= 2 ? 'blocked' : i <= 4 ? 'paused' : i <= 10 ? 'working' : 'waiting',
      triage_tier: tier,
      activity_bins: [1, 3, 2, 5, 4, (i % 5) + 1],
      objective: `Shard lane ${i}`,
      model: 'gemini-4-hydrogen',
      wake_count: i,
      tasks_done: 1,
      tasks_total: 2,
      last_seq: 90 + i,
      last_seen_s: i * 3
    })
  }
  st.members = members16
  return st
}
const v10ScaleState = makeV10ScaleState()
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: hiPrecTeleK, isError: false }
  if (queryKey[1] === 'lane') return { data: v10ThinkingTranscript, isError: false }
  return { data: v10ScaleState, isError: false }
}
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: {}, openSteps: {} }
const v10OverviewHtml = renderToStaticMarkup(h(surface, { ctx }))
check('v10 Overview NeedsYou renders escalations_resolved Decision Card with Approve button',
  v10OverviewHtml.includes('hsw-esc-card') &&
  v10OverviewHtml.includes('hsw-esc-btn is-approve') &&
  v10OverviewHtml.includes('>Approve<') &&
  v10OverviewHtml.includes('#99')
)

globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'board' }, scopeId: {}, openSteps: {} }
const v10BoardHtml = renderToStaticMarkup(h(surface, { ctx }))
check('v10 Board renders InlineDiffBlock, PNG AttachmentThumb, inert SVG FileChip (never <img>) & .diff FileChip',
  v10BoardHtml.includes('hsw-diff-block') &&
  v10BoardHtml.includes('hsw-diff-line is-hunk') &&
  v10BoardHtml.includes('hsw-diff-line is-del') &&
  v10BoardHtml.includes('hsw-diff-line is-add') &&
  v10BoardHtml.includes('hsw-attach-thumb') &&
  v10BoardHtml.includes('proof.png') &&
  v10BoardHtml.includes('hsw-file-chip') &&
  v10BoardHtml.includes('topology.svg') &&
  v10BoardHtml.includes('hsw-file-chip is-diff') &&
  v10BoardHtml.includes('router.diff') &&
  !v10BoardHtml.includes('<img')
)

globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'members' }, scopeId: {}, openSteps: {} }
const v10MembersHtml = renderToStaticMarkup(h(surface, { ctx }))
check('v10 Members with 16 agents renders 3-pill TriageBar (Attention/Active/Standby), compact cards & MemberSparkline SVG',
  v10MembersHtml.includes('hsw-triage-bar') &&
  v10MembersHtml.includes('Attention') &&
  v10MembersHtml.includes('Active') &&
  v10MembersHtml.includes('Standby') &&
  v10MembersHtml.includes('hsw-member-card is-compact') &&
  v10MembersHtml.includes('hsw-spark-svg') &&
  v10MembersHtml.includes('<polyline')
)

// v10 GraphTab: 36 nodes distributed across 8 clusters (4+4+4+4+5+5+5+5 = 36), dual concentric rings, dep_edges
const v10GraphNodes = []
const v10GraphClusters = []
let gIdx = 1
for (let c = 0; c < 8; c++) {
  const cIds = []
  const count = c < 4 ? 4 : 5
  for (let m = 0; m < count; m++) {
    const idx = gIdx++
    const id = `rt-g${idx}`
    cIds.push(id)
    v10GraphNodes.push({
      id,
      session: id,
      label: `agent-${idx}`,
      role_profile: m === 0 ? 'verifier' : idx % 9 === 0 ? 'breaker' : 'coder',
      avatar_role: m === 0 ? 'verifier' : idx % 9 === 0 ? 'breaker' : 'coder',
      cluster_id: `cl-${c}`,
      state: idx % 3 === 0 ? 'waiting' : 'active',
      wake_count: (idx % 4) + 1
    })
  }
  v10GraphClusters.push({ id: `cl-${c}`, title: `Shard ${c + 1}`, member_ids: cIds, state: 'active' })
}
const v10GraphState = {
  ...v10ScaleState,
  graph: {
    center: { id: 'rt-coord', session: 'rt-coord', label: 'coordinator', avatar_role: 'coordinator' },
    nodes: v10GraphNodes,
    edges: [
      { from_id: 'rt-g1', to_id: 'rt-g2', kind: 'steer', count: 2 },
      { from_id: 'rt-g5', to_id: 'rt-g1', kind: 'result', count: 1 }
    ],
    dep_edges: [
      { from_id: 'rt-g1', to_id: 'rt-g5', step_id: 201, status: 'pending' },
      { from_id: 'rt-g2', to_id: 'rt-g9', step_id: 202, status: 'pending' }
    ],
    clusters: v10GraphClusters,
    timeline: [
      { seq: 101, from_id: 'rt-g1', from_label: 'agent-1', to_id: 'rt-g2', to_label: 'agent-2', kind: 'steer', summary: 'Shard check', ts: 1796595601 }
    ]
  }
}
const v10Mentions36 = renderToStaticMarkup(h(GraphTab, {
  state: v10GraphState, initialMode: 'mentions', initialWidth: 960, onSelectMember: () => {}, onOpenBoardSeq: () => {}, onSelectWorkstream: () => {}, t: tFn
}))
const v10Hive8 = renderToStaticMarkup(h(GraphTab, {
  state: v10GraphState, initialMode: 'hive', initialWidth: 960, onSelectMember: () => {}, onOpenBoardSeq: () => {}, onSelectWorkstream: () => {}, t: tFn
}))
const ringCount = (v10Mentions36.match(/hsw-mentions-ring/g) || []).length
const depEdgeCount = (v10Mentions36.match(/hsw-dep-edge/g) || []).length
const hexClusterCount = (v10Hive8.match(/class="hsw-hex-group"/g) || []).length
const nodeCount = (v10Mentions36.match(/hsw-mnode\b/g) || []).length
check('v10 GraphTab renders 36-node dual concentric rings, is-dense pills, dep_edges & 8-cluster Hive dep links',
  ringCount >= 2 &&
  depEdgeCount >= 2 &&
  nodeCount >= 36 &&
  v10Mentions36.includes('hsw-mnode is-dense') &&
  v10Mentions36.includes('agent-36') &&
  hexClusterCount === 8 &&
  v10Hive8.includes('hsw-hex-dep-link'),
  `rings=${ringCount} nodes=${nodeCount} depEdges=${depEdgeCount} clusters=${hexClusterCount}`
)

// 12. v12.0.0 Desktop ADE contract checks (40x40 pixel mascot avatars across 26 roles, zero-slop, multi-color chips,
//     chronological sticky-bottom Live Session & Board + lazy older, Files, Blackboard, Timeline waterfall, Palette & Export)
const v12AvatarRoles = [
  'coordinator', 'primary', 'lead', 'architect', 'strategist', 'planner', 'coder', 'designer',
  'documenter', 'verifier', 'auditor', 'breaker', 'debugger', 'security', 'perf', 'devops',
  'researcher', 'librarian', 'briefer', 'analyst', 'secretary', 'chore', 'editor', 'critic',
  'synthesizer', 'refinery'
]
const v11AvatarHtmls = v12AvatarRoles.map(role => ({
  role,
  html: renderToStaticMarkup(h(RoleAvatar, { role, size: 46, state: 'working', animated: true }))
}))
const v11FgColors = new Set(v11AvatarHtmls.map(x => (x.html.match(/color:(rgb\([^;"]+\))/) || [])[1]).filter(Boolean))
const v11ThinkAvHtml = renderToStaticMarkup(h(RoleAvatar, { role: 'coder', size: 46, state: 'working', phase: 'thinking', animated: true }))
const v11BlockedAvHtml = renderToStaticMarkup(h(RoleAvatar, { role: 'breaker', size: 46, state: 'blocked', animated: true }))
const v11DoneAvHtml = renderToStaticMarkup(h(RoleAvatar, { role: 'verifier', size: 46, state: 'done', animated: false }))
const v15CoderSamples = ['backend', 'engine', 'frontend-core', 'frontend-panels', 'bootstrap'].map(nm => getMemberPersona('coder', nm))
const v15CoderIds = new Set(v15CoderSamples.map(p => p.variantId))
const v15CoderVisuals = new Set(v15CoderSamples.map(p => `${p.skinTone}:${p.hairstyle}:${p.hairRamp}:${p.wardrobe}:${p.faceStyle}`))
check('v15 RoleAvatar renders 64x64 crispEdges true pixel-art mascots across all 26 roles + 8 coder personas (0 curves)',
  MASCOT_ROLES.length === 26 &&
  Object.keys(SKIN_TONES || {}).length === 6 &&
  Array.isArray(FACE_STYLES) && FACE_STYLES.length === 4 &&
  Array.isArray(CODER_PERSONAS) && CODER_PERSONAS.length === 8 &&
  v15CoderIds.size === 5 &&
  v15CoderVisuals.size === 5 &&
  css.includes('image-rendering:pixelated') &&
  v11AvatarHtmls.every(x =>
    x.html.includes('viewBox="0 0 64 64"') &&
    x.html.includes('shape-rendering="crispEdges"') &&
    x.html.includes('hsw-avatar-svg') &&
    !/<path[^>]*\sd="[^"]*[CcQqSsTtAa]/.test(x.html) &&
    x.html.includes('data-px-layer="desk-bg"') &&
    x.html.includes('data-px-layer="body-rig"') &&
    x.html.includes('data-px-layer="pose-a"') &&
    x.html.includes('data-px-layer="pose-b"') &&
    x.html.includes('data-px-layer="pose-blink"') &&
    x.html.includes('data-px-layer="screen-glow"') &&
    x.html.includes('data-px-layer="face-light"') &&
    x.html.includes('data-ms-layer="head-rig"') &&
    x.html.includes('data-ms-layer="eyes-rig"') &&
    x.html.includes('data-ms-layer="hair-front"') &&
    x.html.includes('data-ms-layer="torso-wardrobe"') &&
    x.html.includes('data-ms-role="') &&
    x.html.includes('data-ms-skin="') &&
    x.html.includes('data-ms-face="') &&
    x.html.includes('data-av-live="1"') &&
    !/#[0-9a-fA-F]{3,8}\b/.test(x.html)
  ) &&
  v11FgColors.size >= 18 &&
  v11ThinkAvHtml.includes('data-px-layer="fx-sparkle"') &&
  v11ThinkAvHtml.includes('data-av-live="1"') &&
  v11BlockedAvHtml.includes('data-px-layer="fx-alert"') &&
  v11DoneAvHtml.includes('data-px-layer="fx-check"') &&
  v11DoneAvHtml.includes('data-av-live="0"'),
  `roles=${v11AvatarHtmls.length} distinctFg=${v11FgColors.size} coderIds=${v15CoderIds.size}`
)

const v11Tones = ['tokens', 'tools', 'posts', 'activated', 'standby', 'retiring', 'attention']
const v11ToneColors = new Set(
  v11Tones.map(tn => {
    const m = css.match(new RegExp(`\\.hsw-absorb-chip\\.is-tone-${tn}\\{color:((?:rgb\\([^)]+\\)|var\\(--hsw-[^)]+\\)))`))
    return m ? m[1] : ''
  }).filter(Boolean)
)
check('v35.1 AbsorbMetric restores gamified flying chip portal + semantic pulse tones (zero #hex)',
  source.includes('hsw-absorb-chip is-fx-overlay') &&
  source.includes('spawnAbsorbFlight') &&
  v11ToneColors.size === v11Tones.length &&
  css.includes('hsw-impact-pop-a') &&
  css.includes('.hsw-fx-ring'),
  `tones=${v11ToneColors.size}/${v11Tones.length}`
)

const v11LaneTranscript = {
  ok: true,
  name: 'v11-coder',
  head: 145,
  oldest_id: 46,
  has_more_older: true,
  total_count: 145,
  items: [
    {
      id: 46,
      role: 'assistant',
      ts: 1796600100,
      tool_calls: [
        { id: 'call_p_dup', function: { name: 'read_file', arguments: JSON.stringify({ path: 'src/shared.py' }) } },
        { id: 'call_p_edit', function: { name: 'patch', arguments: JSON.stringify({ path: 'src/app.py', old_string: 'def old_v():\n  return 1', new_string: 'def new_v():\n  return 2' }) } },
        { id: 'call_p_write', function: { name: 'write_file', arguments: JSON.stringify({ path: 'src/new_mod.py', content: 'line1 = 1\nline2 = 2\nline3 = 3' }) } }
      ]
    },
    {
      id: 47,
      role: 'tool',
      tool_call_id: 'call_p_edit',
      tool_name: 'patch',
      ts: 1796600101,
      content: JSON.stringify({ ok: true, diff: '--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-def old_v():\n+def new_v():' })
    },
    {
      id: 48,
      role: 'tool',
      tool_call_id: 'call_p_write',
      tool_name: 'write_file',
      ts: 1796600102,
      content: JSON.stringify({ ok: true, stdout: 'wrote 3 lines' })
    }
  ]
}
const v11LaneMember = {
  ...activeMember,
  session: 'rt-v11-coder',
  name: 'v11-coder',
  avatar_role: 'coder',
  live_stream: {
    phase: 'thinking',
    thinking_text: 'LIVE_ACTIVE_THINKING_AT_BOTTOM',
    turn_started_ts: 1796600120,
    thinking_started_ts: 1796600121,
    recent_tools: [
      { tool_call_id: 'call_stream_dup_sig', tool_name: 'read_file', args_preview: 'src/shared.py', started_ts: 1796600100.5, duration_s: 0.2, ok: true },
      { tool_call_id: 'call_stream_unique', tool_name: 'terminal', label: 'RECENT_COMPLETED_TOOL_ABOVE', args_preview: 'pytest -q', started_ts: 1796600112, duration_s: 0.9, ok: true }
    ],
    active_tools: {},
    updated_ts: 1796600125
  }
}
const v11BaseState = makeState('all', {})
const v11Workstreams = [
  {
    id: 'ws-auth',
    title: 'Auth & Security Guard',
    state: 'blocked',
    done: 1,
    total: 3,
    done_only: 1,
    active_total: 3,
    issue_count: 2,
    has_issues: true,
    members: [
      { session: 'rt-v11-coder', name: 'v11-coder', role: 'coder', avatar_role: 'coder', state: 'active', display_state: 'working' },
      { session: 'rt-v11-breaker', name: 'v11-breaker', role: 'breaker', avatar_role: 'breaker', state: 'blocked', display_state: 'blocked' }
    ],
    member_sessions: ['rt-v11-coder', 'rt-v11-breaker']
  },
  {
    id: 'ws-docs',
    title: 'Docs Stream',
    state: 'active',
    done: 1,
    total: 2,
    done_only: 1,
    active_total: 2,
    members: [
      { session: 'rt-v11-doc', name: 'v11-doc', role: 'documenter', avatar_role: 'documenter', state: 'active', display_state: 'working' }
    ],
    member_sessions: ['rt-v11-doc']
  }
]
const v11State = {
  ...v11BaseState,
  overview: {
    ...v11BaseState.overview,
    workstreams: v11Workstreams
  },
  members: [
    v11LaneMember,
    { session: 'rt-v11-breaker', name: 'v11-breaker', role: 'breaker', avatar_role: 'breaker', state: 'blocked', display_state: 'blocked', workstream_id: 'ws-auth' },
    { session: 'rt-v11-doc', name: 'v11-doc', role: 'documenter', avatar_role: 'documenter', state: 'active', display_state: 'working', workstream_id: 'ws-docs' }
  ],
  board_has_older: true,
  board_oldest_id: 201,
  board_total: 145,
  messages: [
    { db_id: 201, seq: 201, board_seq: 201, kind: 'info', sender_session: 'rt-v11-coder', sender_label: 'v11-coder', workstream_id: 'ws-auth', body: 'CHAT_MSG_OLDEST_201', ts: 1796600001 },
    { db_id: 202, seq: 202, board_seq: 202, kind: 'steer', sender_session: 'rt-v11-doc', sender_label: 'v11-doc', workstream_id: 'ws-docs', body: 'CHAT_MSG_MIDDLE_202', ts: 1796600002 },
    { db_id: 203, seq: 203, board_seq: 203, kind: 'verdict', sender_session: 'rt-v11-coder', sender_label: 'v11-coder', workstream_id: 'ws-auth', body: 'CHAT_MSG_NEWEST_203', ts: 1796600003 }
  ],
  awaiting: {
    ...v11BaseState.awaiting,
    human_escalations: [
      {
        seq: 501,
        kind: 'watchdog_pause',
        is_watchdog: true,
        from_label: 'watchdog',
        summary: '[Watchdog Pause] Scope stalled — dismiss watchdog or cancel swarm',
        ts: 1796600050
      }
    ],
    escalations_resolved: []
  }
}
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: hiPrecTeleK, isError: false }
  if (queryKey[1] === 'lane') return { data: v11LaneTranscript, isError: false }
  return { data: v11State, isError: false }
}

const v11LaneHtml = renderToStaticMarkup(h(LaneDetail, {
  t: tFn, ctx, viewer: 'rt-this-chat', scopeId: 'all', member: v11LaneMember, telemetry: { calls: 6, tool_calls: 6, proc: 2400 }, closed: false, isRootOwner: false, onBack: () => {}, onAsk: () => {}, onOpenSession: () => {}, onMutate: () => {}
}))
const v11RecentIdx = v11LaneHtml.indexOf('RECENT_COMPLETED_TOOL_ABOVE')
const v11ThinkIdx = v11LaneHtml.indexOf('LIVE_ACTIVE_THINKING_AT_BOTTOM')
const v11SharedCount = (v11LaneHtml.match(/src\/shared\.py/g) || []).length
check('v11 LaneDetail puts completed recent_tools ABOVE active Thinking, dedups normToolSig, renders +3 lines & Load older',
  v11RecentIdx > 0 &&
  v11ThinkIdx > v11RecentIdx &&
  v11SharedCount === 1 &&
  v11LaneHtml.includes('hsw-load-older') &&
  v11LaneHtml.includes('hsw-tool-badge is-write hsw-mono') &&
  v11LaneHtml.includes('+3 lines') &&
  v11LaneHtml.includes('hsw-lane-sentinel') &&
  css.includes('.hsw-lane-footer'),
  `recentIdx=${v11RecentIdx} thinkIdx=${v11ThinkIdx} sharedCount=${v11SharedCount}`
)

globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: {}, openSteps: {} }
const v11OverviewHtml = renderToStaticMarkup(h(surface, { ctx }))
const v11WsSliceStart = v11OverviewHtml.indexOf('Auth &amp; Security Guard')
const v11WsSlice = v11WsSliceStart >= 0 ? v11OverviewHtml.slice(v11WsSliceStart, v11WsSliceStart + 700) : ''
check('v11 Overview shows honest Working + issue pill on active workstream (never Blocked) and Watchdog Pause controls',
  v11WsSlice.includes('hsw-ws-state is-active') &&
  v11WsSlice.includes('>Working<') &&
  !v11WsSlice.includes('>Blocked<') &&
  v11WsSlice.includes('hsw-issue-pill') &&
  v11WsSlice.includes('2 issues') &&
  v11OverviewHtml.includes('hsw-esc-btn is-dismiss') &&
  v11OverviewHtml.includes('Dismiss alert') &&
  v11OverviewHtml.includes('hsw-esc-btn is-cancel') &&
  v11OverviewHtml.includes('Cancel Swarm'),
  `ws=${v11WsSliceStart >= 0} stAct=${v11WsSlice.includes('hsw-ws-state is-active')} wrk=${v11WsSlice.includes('>Working<')} noBlk=${!v11WsSlice.includes('>Blocked<')} iss=${v11WsSlice.includes('hsw-issue-pill')} iss2=${v11WsSlice.includes('2 issues')} dis=${v11OverviewHtml.includes('Dismiss alert')}`
)

globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'board' }, scopeId: {}, openSteps: {} }
const v11BoardHtml = renderToStaticMarkup(h(surface, { ctx }))
const v11Idx201 = v11BoardHtml.indexOf('CHAT_MSG_OLDEST_201')
const v11Idx202 = v11BoardHtml.indexOf('CHAT_MSG_MIDDLE_202')
const v11Idx203 = v11BoardHtml.indexOf('CHAT_MSG_NEWEST_203')
const v11BoardLiveAvCount = (v11BoardHtml.match(/class="hsw-board-card[^"]*"[^>]*>[\s\S]{0,160}data-av-live="1"/g) || []).length
check('v11 Board renders WhatsApp ascending order (oldest top -> newest bottom), Load older, WorkstreamFilterBar & calm avatars',
  v11Idx201 > 0 &&
  v11Idx202 > v11Idx201 &&
  v11Idx203 > v11Idx202 &&
  v11BoardHtml.includes('hsw-load-older') &&
  v11BoardHtml.includes('hsw-ws-filter-bar') &&
  v11BoardHtml.includes('data-ws-filter="all"') &&
  v11BoardHtml.includes('data-ws-filter="ws-auth"') &&
  v11BoardLiveAvCount === 0,
  `idx=${v11Idx201}<${v11Idx202}<${v11Idx203} liveBoardAv=${v11BoardLiveAvCount}`
)

globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'members' }, scopeId: {}, openSteps: {} }
const v11MembersHtml = renderToStaticMarkup(h(surface, { ctx }))
check('v11 Members renders WorkstreamFilterBar with workstream pills',
  v11MembersHtml.includes('hsw-ws-filter-bar') &&
  v11MembersHtml.includes('data-ws-filter="ws-auth"') &&
  v11MembersHtml.includes('data-ws-filter="ws-docs"')
)

// 13. v12.0.0 Flagship ADE Cockpit SSR contracts (Zero-Slop, 0 hex, 0 girl, Enlarged Avatars, Files, Blackboard, Timeline, Palette/Export)
check('v12 Zero unauthorized #hex in CSS, zero forbidden desktop_surface constructs, zero girl strings & dead CSS pruned',
  hex.every(x => ['#0b0b0c', '#d9a441'].includes(x)) &&
  !/\bgirl\b|-girl\b/i.test(source) &&
  !/(?<![\w$.])eval\(|\bnew\s+Function\(|<script\b/i.test(source) &&
  !css.includes('.hsw-item-head') &&
  !css.includes('.hsw-item-body') &&
  !css.includes('width:26px!important') &&
  !source.includes('/hive_escalate/') &&
  source.includes('hive_memory') &&
  source.includes('hive_artifact') &&
  source.includes('hive_task') &&
  source.includes('hive_review'),
  `hex=${hex.filter(x => !['#0b0b0c', '#d9a441'].includes(x)).join(',')}`
)

check('v12 Zero $0 on Standby chips/tooltips and humanized EN/AR copy present',
  !expandedOverview.includes('$0') &&
  !membersHtml.includes('$0') &&
  !graphHtml.includes('$0') &&
  !source.includes('Standby · $0') &&
  !source.includes('using $0') &&
  source.includes('hsw-head-menu') &&
  globalThis.__HSW_BUNDLES.en.panel.fxFull === 'Motion' &&
  globalThis.__HSW_BUNDLES.en.panel.fxLite === 'Minimal' &&
  globalThis.__HSW_BUNDLES.en.scope.all === 'All teams' &&
  globalThis.__HSW_BUNDLES.en.overview.dismissWatchdog === 'Dismiss alert' &&
  globalThis.__HSW_BUNDLES.en.graph.otherLane === 'General' &&
  globalThis.__HSW_BUNDLES.en.files.typeDiff === 'Changes' &&
  globalThis.__HSW_BUNDLES.ar.blackboard.title === globalThis.__HSW_BUNDLES.ar.blackboard.title
)

check('v12 Strip diff/edit/write payload keys prevents duplicate raw JSON Arguments below InlineDiffBlock',
  source.includes('stripDiffArgKeys') &&
  source.includes('old_string') &&
  source.includes('new_string') &&
  source.includes('Edits') &&
  source.includes('compactArgs: stripDiffArgKeys(parsedArgs)')
)

check('v17 Native 64/48/32 crisp pixel-art workstation avatar sizes rendered across TeamCard, MemberCard, LaneDetail, BoardCard & Graph',
  expandedOverview.includes('width:64px;height:64px') &&
  membersHtml.includes('width:64px;height:64px') &&
  v10MembersHtml.includes('width:48px;height:48px') &&
  drawerActive.includes('width:64px;height:64px') &&
  boardHtml.includes('width:32px;height:32px') &&
  graphHtml.includes('width:48px;height:48px') &&
  graphHtml.includes('width:32px;height:32px') &&
  mentionsHtml.includes('width:32px;height:32px')
)

const v12State = {
  ...v11State,
  claims: [
    { item: 'packages/desktop/plugin.js', holder: 'rt-v11-coder', holder_label: 'v11-coder', lease_gen: 1, expires_in: 300 }
  ],
  files: {
    counts: { all: 3, images: 1, diffs: 1, checks: 1 },
    locks: [{ item: 'packages/desktop/plugin.js', holder_session: 'rt-v11-coder', holder_label: 'v11-coder' }],
    all: [
      { id: 901, artifact_id: 901, sha256: 'sha_v12_shot', name: '1280x800.png', type: 'screenshot', mime: 'image/png', bytes: 8192, producer_label: 'designer', producer_session: 'rt-v11-doc', scope_id: 'ws-design', scope_label: 'Pixel Mascot Studio', board_seq: 440 },
      { id: 902, artifact_id: 902, sha256: 'sha_v12_shot', name: '1280x800', type: 'image', mime: 'image/png', bytes: 8192, producer_label: 'designer', producer_session: 'rt-v11-doc', scope_id: 'ws-design', scope_label: 'Pixel Mascot Studio', board_seq: 441 },
      { id: 903, artifact_id: 903, name: 'patch.diff', type: 'delta', mime: 'text/x-diff', bytes: 1024, producer_label: 'v11-coder', producer_session: 'rt-v11-coder', scope_id: 'ws-auth', scope_label: 'Auth Guard', board_seq: 442 },
      { id: 904, artifact_id: 904, name: 'pytest.log', type: 'evidence', mime: 'text/plain', bytes: 512, producer_label: 'verifier', scope_id: 'ws-auth', scope_label: 'Auth Guard', board_seq: 443 }
    ]
  },
  blackboard: {
    open_decisions: [
      { seq: 501, kind: 'watchdog_pause', is_watchdog: true, sender_label: 'watchdog', summary: '[Watchdog Pause] Automated stall guard active' }
    ],
    resolved_decisions: [
      { seq: 480, sender_label: 'architect', resolved: true, summary: 'Adopt v12 WAL CAS leases' }
    ],
    facts: [
      { id: 'fact-1', key: 'pytest_cmd', value: 'pytest packages/plugin/tests -q', kind: 'cmd', verified: true, seq: 482, author: 'verifier' }
    ],
    checks: [
      { id: 'chk-1', name: 'desktop_surface', summary: '0 findings verified', sender_label: 'verifier', verified: true, seq: 485 }
    ]
  },
  graph: {
    ...makeState('').graph,
    timeline: {
      total_posts: 3,
      start_ts: 1796600000,
      end_ts: 1796600060,
      span_seconds: 60,
      critical_path_steps: [10],
      lanes: [
        {
          id: 'rt-v11-coder',
          session: 'rt-v11-coder',
          label: 'v11-coder',
          role_profile: 'coder',
          avatar_role: 'coder',
          state: 'working',
          spans: [{ id: 'sp-10', step_id: 10, start_ts: 1796600000, end_ts: 1796600045, state: 'working', label: 'Core ADE UI', critical: true }],
          handoffs: [{ seq: 442, ts: 1796600040, to_label: 'verifier', summary: 'Ready for review' }]
        },
        {
          id: 'rt-v11-doc',
          session: 'rt-v11-doc',
          label: 'v11-doc',
          role_profile: 'documenter',
          avatar_role: 'documenter',
          state: 'waiting',
          spans: [{ id: 'sp-11', step_id: 11, start_ts: 1796600010, end_ts: 1796600030, state: 'waiting', label: 'Docs', critical: false }],
          handoffs: []
        }
      ],
      events: [
        { seq: 442, ts: 1796600040, from_id: 'rt-v11-coder', from_label: 'v11-coder', to_id: 'rt-v11-doc', to_label: 'v11-doc', kind: 'steer', summary: 'Ready for review' }
      ]
    }
  }
}

const origConsoleError = console.error
const ssrReactErrors = []
console.error = (...args) => { ssrReactErrors.push(args.map(String).join(' ')) }
try {
  queryHandler = ({ queryKey }) => {
    if (queryKey[1] === 'telemetry') return { data: hiPrecTeleK, isError: false }
    if (queryKey[1] === 'lane') return { data: v11LaneTranscript, isError: false }
    return { data: v12State, isError: false }
  }
  globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'files' }, scopeId: {}, openSteps: {} }
  var v12FilesHtml = renderToStaticMarkup(h(surface, { ctx }))
  globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: {}, openSteps: {} }
  var v12OverviewHtml = renderToStaticMarkup(h(surface, { ctx }))
  globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'board' }, scopeId: {}, openSteps: {} }
  var v12BoardHtml = renderToStaticMarkup(h(surface, { ctx }))
  var v12TimelineHtml = renderToStaticMarkup(h(GraphTab, {
    state: v12State, initialMode: 'timeline', initialWidth: 960, onSelectMember: () => {}, onOpenBoardSeq: () => {}, onSelectWorkstream: () => {}, t: tFn
  }))
} finally {
  console.error = origConsoleError
}

check('v12 Files tab renders lock banner, filter tabs, deduped Media gallery, FileChips & clickable @producer/#seq',
  v12FilesHtml.includes('hsw-files') &&
  v12FilesHtml.includes('hsw-locks-strip') &&
  v12FilesHtml.includes('desktop/plugin.js') &&
  v12FilesHtml.includes('hsw-files-gallery') &&
  (v12FilesHtml.match(/hsw-file-thumb-card/g) || []).length === 1 &&
  v12FilesHtml.includes('Diffs &amp; Files') &&
  v12FilesHtml.includes('patch.diff') &&
  v12FilesHtml.includes('pytest.log') &&
  v12FilesHtml.includes('@v11-coder') &&
  v12FilesHtml.includes('#442'),
  `filesLen=${v12FilesHtml.length} thumbs=${(v12FilesHtml.match(/hsw-file-thumb-card/g) || []).length}`
)

check('v12 Blackboard Panel renders on Overview with Open/Resolved/Facts/Checks tabs, Watchdog clean alert & Board pill',
  v12OverviewHtml.includes('hsw-bb-card') &&
  v12OverviewHtml.includes('Blackboard') &&
  v12OverviewHtml.includes('Facts &amp; Contracts') &&
  v12OverviewHtml.includes('Dismiss alert') &&
  v12OverviewHtml.includes('Open in Board') &&
  !v12OverviewHtml.includes('[Watchdog Pause]') &&
  v12BoardHtml.includes('hsw-bb-board-pill') &&
  v12BoardHtml.includes('Open decisions')
)

check('v12 Timeline Waterfall mode inside Graph renders swimlanes, Critical path toggle, critical bar & handoff #seq dot',
  v12TimelineHtml.includes('hsw-timeline-stage') &&
  v12TimelineHtml.includes('Critical path') &&
  v12TimelineHtml.includes('hsw-tl-axis') &&
  v12TimelineHtml.includes('hsw-tl-row') &&
  v12TimelineHtml.includes('hsw-tl-bar is-working is-critical') &&
  v12TimelineHtml.includes('Core ADE UI') &&
  v12TimelineHtml.includes('hsw-tl-dot') &&
  v12TimelineHtml.includes('#442')
)

check('v12 SSR renders zero React warnings or duplicate-key console errors across 26 mascot roles & all 5 views',
  ssrReactErrors.length === 0,
  ssrReactErrors.slice(0, 3).join(' | ')
)

// 14. v15.0.0 Flagship Contracts (11 states, 3 cozy Standby vignettes + veil, MissionPhaseHud, real badges only, Notes tab, disabled 0-count pills, ?viewer= propagation, zero #hex / forbidden strings)
const v15AllStatesOk = MASCOT_STATES.length === 11 && MASCOT_STATES.every(st => {
  const html = renderToStaticMarkup(h(RoleAvatar, { role: 'designer', size: 46, state: 'active', activityKind: st, animated: true }))
  return html.includes(`data-ms-state="${st}"`) && !/#[0-9a-fA-F]{3,8}\b/.test(html)
})
const v15IdleHtmls = IDLE_VARIANTS.map(iv => ({
  iv,
  html: renderToStaticMarkup(h(RoleAvatar, { role: 'researcher', size: 46, state: 'waiting', activityKind: 'standby', idleVariant: iv, animated: true }))
}))
const v15StudioHtml = renderToStaticMarkup(h(RoleAvatar, { role: 'architect', size: 512, state: 'waiting', activityKind: 'standby', idleVariant: 'music', animated: true }))
check('v15 Mascot renders all 11 canonical states, alive Standby vignettes (coffee/phone/music), studio LOD=512 (0 curves) & zero #hex',
  v15AllStatesOk &&
  IDLE_VARIANTS.join(',') === 'coffee,phone,music' &&
  v15IdleHtmls.every(x => x.html.includes(`data-av-idle="${x.iv}"`) && x.html.includes('data-av-live="1"')) &&
  v15StudioHtml.includes('viewBox="0 0 64 64"') &&
  v15StudioHtml.includes('shape-rendering="crispEdges"') &&
  !/<path[^>]*\sd="[^"]*[CcQqSsTtAa]/.test(v15StudioHtml) &&
  v15StudioHtml.includes('data-ms-lod="studio"') &&
  v15StudioHtml.includes('data-ms-layer="music-headphones"') &&
  v15StudioHtml.includes('data-ms-layer="fx-notes"') &&
  v15StudioHtml.includes('data-px-layer="fx-music"') &&
  !/#[0-9a-fA-F]{3,8}\b/.test(v15StudioHtml)
)

const v15StandbyMember = {
  session: 'rt-v15-standby',
  scope_id: 'local-abc',
  name: 'standby-dev',
  role: 'coder',
  role_profile: 'coder',
  avatar_role: 'coder',
  state: 'waiting',
  display_state: 'standby',
  activity_kind: 'standby',
  parked: true,
  waiting_on_workers: [],
  live_stream: null,
  live_activity: null,
  badges: [],
  telemetry: { tool_calls: 0, tokens: 0 }
}
const v15ActiveMember = {
  session: 'rt-v15-active',
  scope_id: 'local-abc',
  name: 'active-qa',
  role: 'verifier',
  role_profile: 'verifier',
  avatar_role: 'verifier',
  state: 'active',
  display_state: 'working',
  activity_kind: 'reviewing',
  parked: false,
  waiting_on_workers: [],
  live_stream: null,
  live_activity: null,
  badges: [{ id: 'bug_hunter', label: 'Bug Hunter', tone: 'amber', proof: '1 issue(s) flagged' }],
  telemetry: { tool_calls: 12, tokens: 1200 }
}
const v15ZeroState = {
  ...v12State,
  overview: {
    ...v12State.overview,
    mission_phase: { current: 'verify', velocity_ppm: 4.5, checks_passed: 2, checks_total: 3, reopened: true },
    swarm_badges: [{ id: 'verified_ship', label: 'Verified Ship', tone: 'emerald', proof: '2 check(s) passed' }],
    team_preview: [v15StandbyMember, v15ActiveMember]
  },
  members: [v15StandbyMember, v15ActiveMember],
  files: {
    locks: [],
    items: [
      { id: 951, name: 'handoff-summary.md', kind: 'note', category: 'note', friendly_kind: 'Report', producer_label: 'active-qa', producer_session: 'rt-v15-active', preview: 'Final verification summary', body: 'All checks verified cleanly.' }
    ],
    images: [],
    diffs: [],
    notes: [
      { id: 951, name: 'handoff-summary.md', kind: 'note', category: 'note', friendly_kind: 'Report', producer_label: 'active-qa', producer_session: 'rt-v15-active', preview: 'Final verification summary', body: 'All checks verified cleanly.' }
    ],
    checks: []
  }
}
const v15EmptyBadgesState = {
  ...v15ZeroState,
  overview: { ...v15ZeroState.overview, swarm_badges: [], team_preview: [{ ...v15StandbyMember, badges: [] }] },
  members: [{ ...v15StandbyMember, badges: [] }]
}
const prevQh15 = queryHandler
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: hiPrecTeleK, isError: false }
  if (queryKey[1] === 'lane') return { data: v11LaneTranscript, isError: false }
  return { data: v15ZeroState, isError: false }
}
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: {}, openSteps: {} }
const v15OverviewHtml = renderToStaticMarkup(h(surface, { ctx }))
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'members' }, scopeId: {}, openSteps: {} }
const v15MembersHtml = renderToStaticMarkup(h(surface, { ctx }))
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'files' }, scopeId: {}, openSteps: {} }
const v15FilesHtml = renderToStaticMarkup(h(surface, { ctx }))
queryHandler = ({ queryKey }) => (queryKey[1] === 'telemetry' ? { data: hiPrecTeleK, isError: false } : { data: v15EmptyBadgesState, isError: false })
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: {}, openSteps: {} }
const v15NoBadgesHtml = renderToStaticMarkup(h(surface, { ctx }))
queryHandler = prevQh15

const forbiddenWordRe15 = new RegExp('\\b' + 'gi' + 'rl\\b|-' + 'gi' + 'rl\\b', 'i')
check('v15 MissionPhaseHud, standby .hsw-standby-veil (0x $0), SQLite badges (empty when zero) & ?viewer= propagation',
  v15OverviewHtml.includes('hsw-mission-hud') &&
  v15OverviewHtml.includes('data-mission-phase="verify"') &&
  v15OverviewHtml.includes('Verified Ship') &&
  (v15OverviewHtml.match(/hsw-standby-veil/g) || []).length === 1 &&
  (v15MembersHtml.match(/hsw-standby-veil/g) || []).length === 1 &&
  !v15OverviewHtml.includes('$0') &&
  !v15MembersHtml.includes('$0') &&
  v15MembersHtml.includes('Bug Hunter') &&
  !v15NoBadgesHtml.includes('hsw-badge-chip') &&
  source.includes('const qsViewer = effViewer ?') &&
  source.includes('/attachment?sha256=${encodeURIComponent(sha)}${qsViewer}') &&
  source.includes('/artifact?id=${encodeURIComponent(artId)}${qsViewer}'),
  JSON.stringify({
    hud: v15OverviewHtml.includes('hsw-mission-hud'),
    verify: v15OverviewHtml.includes('data-mission-phase="verify"'),
    ship: v15OverviewHtml.includes('Verified Ship'),
    ovVeil: (v15OverviewHtml.match(/hsw-standby-veil/g) || []).length,
    memVeil: (v15MembersHtml.match(/hsw-standby-veil/g) || []).length,
    noOvDollar0: !v15OverviewHtml.includes('$0'),
    noMemDollar0: !v15MembersHtml.includes('$0'),
    bugHunter: v15MembersHtml.includes('Bug Hunter'),
    noFakeBadges: !v15NoBadgesHtml.includes('hsw-badge-chip')
  })
)

check('v15 Files tab exposes Notes category pill & disables 0-count filter pills without layout shift',
  v15FilesHtml.includes('Notes') &&
  v15FilesHtml.includes('handoff-summary.md') &&
  v15FilesHtml.includes('Report') &&
  /<button[^>]*\bdisabled=""[^>]*\baria-disabled="true"[^>]*\bclass="hsw-filter-pill is-disabled"/.test(v15FilesHtml) &&
  css.includes('.hsw-triage-pill:disabled,.hsw-triage-pill.is-disabled{opacity:.44;cursor:default;filter:saturate(.4)}') &&
  !forbiddenWordRe15.test(source),
  JSON.stringify({
    notes: v15FilesHtml.includes('Notes'),
    md: v15FilesHtml.includes('handoff-summary.md'),
    rep: v15FilesHtml.includes('Report'),
    disBtn: /<button[^>]*is-disabled[^>]*>/.exec(v15FilesHtml)?.[0] || '',
    cssDis: css.includes('.hsw-triage-pill:disabled,.hsw-triage-pill.is-disabled')
  })
)

const v15MonitoringCoord = {
  session: 'rt-v15-coord-mon',
  scope_id: 'local-abc',
  name: 'coordinator',
  role: 'coordinator',
  role_profile: 'coordinator',
  avatar_role: 'coordinator',
  state: 'waiting',
  display_state: 'waiting',
  activity_kind: 'waiting_tool',
  parked: true,
  waiting_on_workers: [{ session: 'rt-v15-active', name: 'active-qa' }],
  live_stream: null,
  live_activity: null,
  badges: [],
  telemetry: { tool_calls: 6, tokens: 800 }
}
const v15MonitorState = {
  ...v15ZeroState,
  overview: { ...v15ZeroState.overview, team_preview: [v15MonitoringCoord, v15ActiveMember, v15StandbyMember] },
  members: [v15MonitoringCoord, v15ActiveMember, v15StandbyMember]
}
const prevQh15Mon = queryHandler
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: hiPrecTeleK, isError: false }
  if (queryKey[1] === 'lane') return { data: v11LaneTranscript, isError: false }
  return { data: v15MonitorState, isError: false }
}
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'members' }, height: {}, scopeId: {}, openSteps: {} }
const v15MonMembersHtml = renderToStaticMarkup(h(surface, { ctx }))
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, height: { 'stored-this-chat': 210 }, scopeId: {}, openSteps: {} }
const v15MinHeightHtml = renderToStaticMarkup(h(surface, { ctx }))
queryHandler = prevQh15Mon
check('v15 parked @coordinator Monitoring pill (is-warn, never Standby) & MIN_H=300 clamping',
  globalThis.__HSW_BUNDLES?.en?.mascot?.state?.waiting_tool === 'Monitoring' &&
  v15MonMembersHtml.includes('hsw-member-state is-warn') &&
  v15MonMembersHtml.includes('<span>Monitoring</span>') &&
  v15MonMembersHtml.includes('Monitoring 1 active') &&
  (v15MonMembersHtml.match(/hsw-standby-veil/g) || []).length === 1 &&
  /style="height:300px"/.test(v15MinHeightHtml) &&
  css.includes('.hsw-panel{position:relative;display:flex;flex-direction:column;min-height:300px'),
  JSON.stringify({
    monLabel: globalThis.__HSW_BUNDLES?.en?.mascot?.state?.waiting_tool,
    warnState: v15MonMembersHtml.includes('hsw-member-state is-warn'),
    hasMonitoring: v15MonMembersHtml.includes('<span>Monitoring</span>'),
    veils: (v15MonMembersHtml.match(/hsw-standby-veil/g) || []).length,
    panelStyle: /class="hsw-panel"[^>]*style="[^"]+"/.exec(v15MinHeightHtml)?.[0] || ''
  })
)

const v17DenseMembers = Array.from({ length: 28 }, (_, i) => ({
  session: `rt-v17-m-${i}`,
  scope_id: 'local-abc',
  name: i === 0 ? 'lead-core' : `worker-${i}`,
  role: i === 0 ? 'lead' : 'coder',
  role_profile: i === 0 ? 'lead' : 'coder',
  avatar_role: i === 0 ? 'lead' : 'coder',
  pod_label: i < 14 ? 'Core Pod' : 'UI Pod',
  is_lead: i === 0,
  state: i < 4 ? 'active' : 'waiting',
  display_state: i < 4 ? 'working' : 'standby',
  activity_kind: i < 4 ? 'writing' : 'standby',
  parked: i >= 4,
  waiting_on_workers: [],
  live_stream: null,
  live_activity: null,
  badges: [],
  telemetry: { tool_calls: i + 1, tokens: 500 }
}))
const v17MatrixState = {
  ...v15ZeroState,
  members: v17DenseMembers,
  overview: { ...v15ZeroState.overview, team_preview: v17DenseMembers.slice(0, 6) }
}
const prevQh17 = queryHandler
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: hiPrecTeleK, isError: false }
  if (queryKey[1] === 'lane') return { data: v11LaneTranscript, isError: false }
  return { data: v17MatrixState, isError: false }
}
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'members' }, height: {}, scopeId: {}, openSteps: {} }
const v17MatrixHtml = renderToStaticMarkup(h(surface, { ctx }))
queryHandler = prevQh17
const canonicalPluginYamlVer =
  (readFileSync(join(HERE, '..', '..', 'plugin.yaml'), 'utf8').match(/^version:\s*["']?([^"'\r\n#]+)["']?/m) || [])[1]?.trim() ||
  '25.0.0'
check('v17 Adaptive Mission Control Grid (28 members -> Pods + 32px Matrix, density toggle, per-pane modal keys, dynamic version)',
  v17MatrixHtml.includes('data-density-toggle="1"') &&
  v17MatrixHtml.includes('Core Pod') &&
  v17MatrixHtml.includes('UI Pod') &&
  v17MatrixHtml.includes('width:32px;height:32px') &&
  source.includes('getLightboxFor') &&
  source.includes('getMascotInspectorFor') &&
  source.includes('MASCOT_DWELL_MS') &&
  source.includes('resolvePluginVersion(') &&
  source.includes(`PLUGIN_VERSION_FALLBACK = '${canonicalPluginYamlVer}'`) &&
  !source.includes('21.0.0')
)

const orphanState = {
  ...v15ZeroState,
  members: [
    {
      ...v15ActiveMember,
      session: 'rt-v22-orphan',
      name: 'orphan-worker',
      state: 'active',
      display_state: 'working',
      orphaned: true,
      orphan_reason: 'dead_owner_pid',
      runtime_liveness: { live: false, orphaned: true, orphan_reason: 'dead_owner_pid' }
    }
  ]
}
const prevQh22 = queryHandler
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: hiPrecTeleK, isError: false }
  if (queryKey[1] === 'lane') return { data: v11LaneTranscript, isError: false }
  return { data: orphanState, isError: false }
}
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'members' }, height: {}, scopeId: {}, openSteps: {} }
const v22OrphanHtml = renderToStaticMarkup(h(surface, { ctx }))
queryHandler = prevQh22
check('v22 Uncapped $liveStreams, SSE stream.close() + gateway base URL, replaySnap.steps & calm orphan recovery',
  source.includes('getLiveStreamCap') &&
  source.includes('STREAM_BASE_CAP = 256') &&
  source.includes('isSettledStreamEntry') &&
  !source.includes('STREAM_MAX_SESSIONS = 96') &&
  source.includes('closeStreamOnly()') &&
  source.includes('resolveGatewayHttpBase') &&
  source.includes('replaySnap.steps') &&
  v22OrphanHtml.includes('hsw-orphan-pill') &&
  v22OrphanHtml.includes('hsw-recover-btn') &&
  v22OrphanHtml.includes('Interrupted') &&
  v22OrphanHtml.includes('Recover')
)

// ── v25 approval card: the human sees the command, not just a 10-char hash ──
const approvalState = {
  ...makeState('local-abc', { needsYou: true }),
  pending_approvals: [
    {
      id: 7,
      scope_id: 'local-abc',
      epoch_num: 2,
      actor_session: 'rt-this-chat',
      tool_name: 'terminal',
      args_sha256: 'a'.repeat(64),
      tier: 3,
      reason: 'Tier-3 git push',
      status: 'pending',
      created_ts: 1,
      args_json: '{"command":"git push origin feat/api-residuals"}',
      args_preview: {
        tool: 'terminal',
        command: 'git push origin feat/api-residuals && echo "<script>alert(1)</script>"',
        branch: 'feat/api-residuals',
        files: ['packages/plugin/dashboard/auth.py'],
        summary: 'terminal: git push origin feat/api-residuals → feat/api-residuals (1 file)',
        truncated: false
      }
    }
  ]
}
const prevQhApproval = queryHandler
queryHandler = () => ({ data: approvalState, isError: false })
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: {}, openSteps: {} }
const approvalHtml = renderToStaticMarkup(h(surface, { ctx }))
queryHandler = prevQhApproval
check(
  'v25 approval card shows command, branch, files & readable summary (not only a hash)',
  approvalHtml.includes('data-approval-id="7"') &&
    approvalHtml.includes('data-approval-command') &&
    approvalHtml.includes('hsw-tool-pre') &&
    approvalHtml.includes('feat/api-residuals') &&
    approvalHtml.includes('data-approval-branch') &&
    approvalHtml.includes('data-approval-file') &&
    approvalHtml.includes('packages/plugin/dashboard/auth.py') &&
    approvalHtml.includes('data-approval-summary')
)
check(
  'v25 approval card escapes untrusted command text (text children only)',
  !approvalHtml.includes('<script>') &&
    !approvalHtml.includes('<img') &&
    approvalHtml.includes('&lt;script&gt;')
)

// ── v25 UI-06 / UI-07 / UI-03 regression guards ─────────────────────────────
// UI-06: older transcript pages now obey the same 1200-item ceiling as live merges.
const { mergeTranscriptData } = mod
let olderLane = { ok: true, items: [], head: 0, oldest_id: 0, has_more_older: true }
for (let page = 0; page < 20; page++) {
  const base = 3000 - page * 100
  const items = Array.from({ length: 100 }, (_, i) => ({
    id: base - i,
    role: 'assistant',
    content: `older page ${page} item ${i}`
  }))
  olderLane = mergeTranscriptData(olderLane, { ok: true, items, has_more_older: true }, '', { isOlderPage: true })
}
check(
  'UI-06 20 older pages of 100 items stay at the 1200-item hard cap (newest side trimmed)',
  olderLane.items.length === 1200 && olderLane.items[0].id === 1001 && olderLane.items[1199].id === 2200,
  `len=${olderLane.items.length} first=${olderLane.items[0] && olderLane.items[0].id} last=${olderLane.items[1199] && olderLane.items[1199].id}`
)
check(
  'UI-06 trimming older pages never rewinds the lane head',
  olderLane.head === 3000,
  String(olderLane.head)
)
let liveLane = { ok: true, items: [], head: 0 }
for (let page = 0; page < 15; page++) {
  liveLane = mergeTranscriptData(liveLane, {
    ok: true,
    items: Array.from({ length: 100 }, (_, i) => ({ id: page * 100 + i + 1, role: 'assistant', content: 'live' }))
  }, '', { isIncremental: true })
}
check(
  'UI-06 live merges keep the newest 1200 items (tail preserved, head at latest id)',
  liveLane.items.length === 1200 && liveLane.items[1199].id === 1500,
  `len=${liveLane.items.length} last=${liveLane.items[1199] && liveLane.items[1199].id}`
)

// UI-06: the member grid mounts a bounded window instead of one card per member.
const bigRosterState = makeState('all')
bigRosterState.members = Array.from({ length: 200 }, (_, i) => ({
  ...makeState('all').members[0],
  session: `bulk-${i}`,
  name: `bulk-${i}`,
  role: `bulk-${i}`,
  scope_id: '',
  scope_label: '',
  pod_label: 'Bulk Pod',
  display_state: 'working',
  state: 'working',
  triage_tier: 'active',
  is_lead: i === 0,
  last_seen_s: i
}))
const prevBulkHandler = queryHandler
queryHandler = () => ({ data: bigRosterState, isError: false })
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'members' }, scopeId: {}, openSteps: {} }
const bigRosterHtml = renderToStaticMarkup(h(surface, { ctx }))
const bigRosterCards = (bigRosterHtml.match(/hsw-member-card/g) || []).length
const bigRosterMatrix = (bigRosterHtml.match(/hsw-matrix-cell/g) || []).length
check(
  'UI-06 200-member roster mounts a bounded 10-card / 36-matrix window with an explicit Show more control',
  bigRosterCards <= 10 &&
    bigRosterMatrix <= 36 &&
    bigRosterMatrix > 0 &&
    bigRosterHtml.includes('data-window-more="1"') &&
    bigRosterHtml.includes('of 200 members') &&
    /Show \d+ more/.test(bigRosterHtml),
  `cards=${bigRosterCards} cells=${bigRosterMatrix} more=${bigRosterHtml.includes('data-window-more="1"')}`
)

// UI-07: a zero-member room explains itself instead of rendering a blank pane.
const emptyRosterState = makeState('all')
emptyRosterState.members = []
queryHandler = () => ({ data: emptyRosterState, isError: false })
const emptyRosterHtml = renderToStaticMarkup(h(surface, { ctx }))
check(
  'UI-07 zero-member room renders the members.empty blank state (EN)',
  emptyRosterHtml.includes('data-members-empty="1"') &&
    emptyRosterHtml.includes('No teammates in this room yet') &&
    emptyRosterHtml.includes('@coordinator spawns a teammate')
)

// UI-07: API contract skew is announced, and read-only tabs keep rendering.
const skewedState = {
  ok: true,
  v: 99,
  viewer: { session: 'rt-this-chat' },
  status: {},
  counts: {},
  members: [{ session: 'a', name: 'a' }]
}
queryHandler = () => ({ data: skewedState, isError: false })
globalThis.__HSW_ATOM.current = { expanded: { 'stored-this-chat': true }, tab: { 'stored-this-chat': 'overview' }, scopeId: {}, openSteps: {} }
const skewedHtml = renderToStaticMarkup(h(surface, { ctx }))
check(
  'UI-07 a v:99 gateway renders a version-mismatch banner naming both versions (no blank render)',
  skewedHtml.includes('data-version-skew="99"') &&
    skewedHtml.includes('data-version-expected="3"') &&
    skewedHtml.includes('hsw-version-banner') &&
    skewedHtml.includes('gateway API v99, this cockpit expects v3') &&
    skewedHtml.includes('Restart the Hermes gateway') &&
    skewedHtml.includes('hsw-band') &&
    skewedHtml.length > 200,
  `bytes=${skewedHtml.length}`
)

const v3State = makeState('all')
queryHandler = () => ({ data: v3State, isError: false })
const v3Html = renderToStaticMarkup(h(surface, { ctx }))
check(
  'UI-07 a matching v:3 payload renders no version banner',
  !v3Html.includes('hsw-version-banner') && !v3Html.includes('data-version-skew')
)

const pluginSkewState = Object.assign({}, v3State, { plugin_version: '23.9.9' })
queryHandler = () => ({ data: pluginSkewState, isError: false })
const pluginSkewHtml = renderToStaticMarkup(h(surface, { ctx }))
check(
  'UI-07 a stale gateway plugin version renders the plugin-skew banner',
  pluginSkewHtml.includes('hsw-version-banner') &&
    pluginSkewHtml.includes(`plugin 23.9.9, cockpit ${canonicalPluginYamlVer}`) &&
    pluginSkewHtml.includes('hsw-panel'),
  `bytes=${pluginSkewHtml.length}`
)

const skeletalV3State = { ok: true, v: 3, viewer: { session: 'rt-this-chat' } }
queryHandler = () => ({ data: skeletalV3State, isError: false })
const skeletalV3Html = renderToStaticMarkup(h(surface, { ctx }))
check(
  'UI-07 a v:3-announced skeletal payload gets the partial-contract notice',
  skeletalV3Html.includes('hsw-version-banner') &&
    skeletalV3Html.includes('The background service sent an incomplete update')
)

// UI-03: first-load failure and in-flight load are visible, and a no-room session stays silent.
queryHandler = () => ({ data: undefined, isError: true, isLoading: false, error: new Error('gateway unreachable') })
const firstLoadErrorHtml = renderToStaticMarkup(h(surface, { ctx }))
check(
  'UI-03 first-load /state failure renders a visible error chip with the server text and Retry',
  firstLoadErrorHtml.includes('data-hsw-standby="error"') &&
    firstLoadErrorHtml.includes('Swarm state unavailable') &&
    firstLoadErrorHtml.includes('gateway unreachable') &&
    firstLoadErrorHtml.includes('data-band-retry="1"') &&
    firstLoadErrorHtml.includes('Retry') &&
    firstLoadErrorHtml.length > 100,
  `bytes=${firstLoadErrorHtml.length}`
)

queryHandler = () => ({ data: undefined, isLoading: true, isError: false })
const firstLoadPendingHtml = renderToStaticMarkup(h(surface, { ctx }))
check(
  'UI-03 in-flight first load renders a connecting chip instead of 0 bytes',
  firstLoadPendingHtml.includes('data-hsw-standby="loading"') &&
    firstLoadPendingHtml.includes('Connecting to swarm') &&
    firstLoadPendingHtml.includes('data-transport'),
  `bytes=${firstLoadPendingHtml.length}`
)

queryHandler = () => ({ data: { ok: false, error: 'no swarm room in this session yet' }, isError: false })
const noRoomHtml = renderToStaticMarkup(h(surface, { ctx }))
check('UI-03 a resolved no-room session still renders nothing at all', noRoomHtml === '', JSON.stringify(noRoomHtml).slice(0, 120))

queryHandler = prevBulkHandler

// ── v25.2 Wave 2.1: Past Swarms (history tab, inspect, pin/unpin, Fork/Continue) ──────────────
const pastRows = [
  {
    swarm_id: 'sw-old-1',
    root_swarm_id: 'sw-old-1',
    goal: 'ship the parser fix',
    repo_label: 'hermes-swarm-native',
    state: 'closed',
    verified: true,
    steps_done: 4,
    steps_total: 5,
    cost_usd: 1.25,
    pinned: true,
    mine: false,
    available: true,
    created_at: '2026-12-01T10:00:00Z',
    closed_at: '2026-12-01T12:00:00Z'
  },
  {
    swarm_id: 'sw-old-2',
    root_swarm_id: 'sw-old-2',
    goal: 'docs sweep',
    repo_label: 'other-repo',
    state: 'closed',
    verified: false,
    steps_done: 0,
    steps_total: 2,
    cost_usd: 0,
    pinned: false,
    mine: true,
    available: false,
    created_at: '2026-11-20T08:00:00Z',
    closed_at: '2026-11-20T09:00:00Z'
  }
]

const pastDetail = {
  ok: true,
  v: 3,
  target_swarm_id: 'sw-old-1',
  swarm: pastRows[0],
  goal: 'ship the parser fix',
  state: 'closed',
  verified: true,
  available: true,
  summary: 'Parser rewritten; 4 of 5 tasks verified.',
  verdicts: [{ artifact_id: 9, step_id: 3, judge: 'judge0001', verdict: 'pass' }],
  artifacts: [{ artifact_id: 10, name: 'src/parser.py.diff', type: 'diff' }],
  steps: { done: 4, failed: 0 },
  scopes: [],
  git_base_sha: 'abc123def4567890',
  git_landed_sha: 'def456abc1237890',
  integrate_branch: 'swarm/past-1'
}

const prevPastHandler = queryHandler
globalThis.__HSW_ATOM.current = {
  expanded: { 'stored-this-chat': true },
  tab: { 'stored-this-chat': 'past' },
  scopeId: {},
  openSteps: {},
  pastSwarm: {}
}
recordedRestCalls.length = 0
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  if (queryKey[1] === 'past') return { data: { ok: true, v: 3, repo: 'current', count: pastRows.length, swarms: pastRows }, isError: false }
  if (queryKey[1] === 'past-detail') return { data: pastDetail, isError: false }
  return { data: makeState('all'), isError: false }
}
const pastListHtml = renderToStaticMarkup(h(surface, { ctx }))
check(
  'v25.2 Past tab renders owner history with repo scope, pins, meta and inspect',
  pastListHtml.includes('hsw-panel') &&
    pastListHtml.includes('Past') &&
    pastListHtml.includes('hsw-past') &&
    pastListHtml.includes('ship the parser fix') &&
    pastListHtml.includes('docs sweep') &&
    pastListHtml.includes('This repo') &&
    pastListHtml.includes('All repos') &&
    pastListHtml.includes('★') &&
    pastListHtml.includes('Inspect') &&
    pastListHtml.includes('History archived (details trimmed)'),
  `bytes=${pastListHtml.length}`
)
check(
  'v25.2 Past tab reads GET /swarms for this repo with the stored session',
  recordedRestCalls.some(
    p => p.includes('/swarms?') && p.includes('viewer=rt-this-chat') && p.includes('repo=current') && p.includes('stored_session=stored-this-chat')
  ),
  recordedRestCalls.filter(p => p.includes('/swarms')).join(', ')
)

// The persisted selection reopens the inspect pane; detail carries verdicts, diffs and SHAs.
globalThis.__HSW_ATOM.current = {
  expanded: { 'stored-this-chat': true },
  tab: { 'stored-this-chat': 'past' },
  scopeId: {},
  openSteps: {},
  pastSwarm: { 'stored-this-chat': 'sw-old-1' }
}
recordedRestCalls.length = 0
const pastDetailHtml = renderToStaticMarkup(h(surface, { ctx }))
check(
  'v25.2 archived inspect renders summary, verdicts, diffs, landing SHAs and Fork/Continue',
  pastDetailHtml.includes('hsw-past-detail') &&
    pastDetailHtml.includes('Parser rewritten; 4 of 5 tasks verified.') &&
    pastDetailHtml.includes('Independent verdicts (1)') &&
    pastDetailHtml.includes('src/parser.py.diff') &&
    pastDetailHtml.includes('abc123def456') &&
    pastDetailHtml.includes('Fork / Continue') &&
    pastDetailHtml.includes('hsw-past-pin is-on'),
  `bytes=${pastDetailHtml.length}`
)
check(
  'v25.2 archived inspect reads GET /swarms/detail for exactly that swarm',
  recordedRestCalls.some(p => p.includes('/swarms/detail?') && p.includes('swarm_id=sw-old-1')),
  recordedRestCalls.filter(p => p.includes('/swarms')).join(', ')
)

// Owner-only refusal renders the fence copy, never rows.
globalThis.__HSW_ATOM.current = {
  expanded: { 'stored-this-chat': true },
  tab: { 'stored-this-chat': 'past' },
  scopeId: {},
  openSteps: {},
  pastSwarm: {}
}
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  if (queryKey[1] === 'past') return { data: { ok: false, refused: true, error: 'history is owner-only', swarms: [] }, isError: false }
  return { data: makeState('all'), isError: false }
}
const pastRefusedHtml = renderToStaticMarkup(h(surface, { ctx }))
check(
  'v25.2 a worker/refused history read renders the owner-only fence and no rows',
  pastRefusedHtml.includes('History is owner-only') &&
    pastRefusedHtml.includes('A swarm worker cannot read archived boards') &&
    !pastRefusedHtml.includes('ship the parser fix'),
  `bytes=${pastRefusedHtml.length}`
)

// The launcher keeps history reachable from a chat with no open swarm (surface stays silent).
composerSession = { sessionId: 'rt-fresh-chat', storedSessionId: 'stored-fresh-chat' }
const pastAction = registered.find(c => c.id === 'swarm-past')
check(
  'v25.2 a composer-actions Past entry opens the history drawer with no swarm room',
  Boolean(pastAction) &&
    pastAction.area === 'composer.actions' &&
    (() => {
      const html = renderToStaticMarkup(h(pastAction.render, { ctx }))
      return html.includes('hsw-past-action') && html.includes('hsw-past-open') && html.includes('Past')
    })()
)
check(
  'v25.2 pin/unpin posts to /swarms/pin and Fork/Continue posts to /fork with the archived id',
  source.includes("ctx.rest('/swarms/pin'") &&
    source.includes("method: 'POST'") &&
    source.includes('pinned: !!next') &&
    source.includes("ctx.rest('/fork'") &&
    source.includes('scope_id: swarmId') &&
    source.includes('override_goal') &&
    !/hive_scope\s*\(\s*\{[^}]*action:\s*['"]history/.test(source)
)

queryHandler = prevPastHandler
composerSession = { sessionId: 'rt-this-chat', storedSessionId: 'stored-this-chat' }

// ── v26.0 Wave 3.1: panel density follows the seat profile's ui.surface ──────
// A P3 pocket swarm records ``ui_surface: 'status'`` on the scope at launch; the composer
// band then renders the compact three-avatar pill + live diff summary + Expand mission
// control, while cockpit-and-above keeps the full band and the five-tab panel.
const surfaceState = (surface, extra = {}) => {
  const base = makeState('all')
  return {
    ...base,
    active_scope: {
      ...base.active_scope,
      loop_spec: {
        ...(base.active_scope.loop_spec || {}),
        profile: surface === 'status' ? 'P3' : 'P12',
        ui_surface: surface
      }
    },
    files: {
      items: [],
      locks: [],
      counts: { all: 4, images: 0, notes: 0, diffs: 3, checks: 1 }
    },
    ...extra
  }
}

globalThis.__HSW_ATOM.current = { expanded: {}, tab: {}, scopeId: {}, openSteps: {} }
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  return { data: surfaceState('status'), isError: false }
}
const pocketCollapsed = renderToStaticMarkup(h(surface, { ctx }))
check(
  'v26.0 a status-surface swarm renders the compact pill instead of the full band',
  pocketCollapsed.includes('hsw-status-pill') &&
    pocketCollapsed.includes('data-hsw-density="status"') &&
    !pocketCollapsed.includes('class="hsw-band"'),
  pocketCollapsed.slice(0, 200)
)
check(
  'v26.0 the pill shows at most three avatars plus an overflow count',
  pocketCollapsed.includes('data-avatar-count="3"') && pocketCollapsed.includes('hsw-status-avatar'),
  pocketCollapsed.slice(0, 300)
)
check(
  'v26.0 the pill carries a live diff/check summary',
  pocketCollapsed.includes('data-diff-summary="3/1/1"') && /3 diffs · 1 check/.test(pocketCollapsed),
  pocketCollapsed.slice(0, 400)
)
check(
  'v26.0 the pill offers an Expand mission control toggle (a real button, not a nested one)',
  pocketCollapsed.includes('Expand mission control') &&
    pocketCollapsed.includes('data-hsw-expand="mission-control"') &&
    /<button[^>]*hsw-status-expand/.test(pocketCollapsed) &&
    !/<button[^>]*>[^<]*<button/.test(pocketCollapsed)
)

globalThis.__HSW_ATOM.current = {
  expanded: { 'stored-this-chat': true },
  tab: { 'stored-this-chat': 'overview' },
  scopeId: {},
  openSteps: {}
}
const pocketExpanded = renderToStaticMarkup(h(surface, { ctx }))
check(
  'v26.0 expanding a status swarm opens the full five-tab mission control',
  pocketExpanded.includes('class="hsw-panel"') &&
    pocketExpanded.includes('data-hsw-density="cockpit"') &&
    ['Overview', 'Board', 'Members', 'Files', 'Graph', 'Past'].every(x => pocketExpanded.includes(x))
)

queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  return { data: surfaceState('cockpit'), isError: false }
}
const cockpitCollapsed = renderToStaticMarkup(h(surface, { ctx }))
check(
  'v26.0 a cockpit-surface swarm keeps the full band and no pill',
  cockpitCollapsed.includes('class="hsw-band"') &&
    !cockpitCollapsed.includes('hsw-status-pill') &&
    cockpitCollapsed.includes('data-hsw-surface="cockpit"')
)

queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  return { data: makeState('all'), isError: false }
}
const defaultSurface = renderToStaticMarkup(h(surface, { ctx }))
check(
  'v26.0 an older gateway with no surface hint keeps the cockpit (no regression)',
  defaultSurface.includes('class="hsw-band"') &&
    !defaultSurface.includes('hsw-status-pill') &&
    defaultSurface.includes('data-hsw-density="cockpit"')
)

globalThis.__HSW_ATOM.current = {
  expanded: { 'stored-this-chat': true },
  tab: { 'stored-this-chat': 'overview' },
  scopeId: {},
  openSteps: {},
  pastSwarm: {}
}

// ── v31 Phase C/D: DiagnosticsBanner, consolidated Board2 CSS, AttentionZoneReceipt & Outbox ──
const diagState = makeState('all')
diagState.status = {
  ...(diagState.status || {}),
  closed: false,
  waiting_reason: { code: 'awaiting_human_decision', label: 'Waiting for your decision', detail: { open_decisions: 1 } },
  config_warnings: { yaml: 'parse_error', internal_warnings: 1, message: 'config.yaml is not valid YAML' }
}
diagState.git_landed_sha = 'abc123def4567890'
diagState.active_scope = { ...(diagState.active_scope || {}), git_landed_sha: 'abc123def4567890' }
diagState.attention_zones = {
  red: [{ id: 'r1', kind: 'security', title: 'auth.py', detail: 'Check token check' }],
  yellow: [{ id: 'y1', kind: 'docs', title: 'README.md', why: 'Updated usage' }],
  green: [{ id: 'g1', kind: 'test', title: 'tests/test_a.py' }],
  counts: { red: 1, yellow: 1, green: 1, total: 3 },
  parked_followups: [],
  momentum_chips: []
}
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  return { data: diagState, isError: false }
}
const diagHtml = renderToStaticMarkup(h(surface, { ctx }))
check(
  'v31 DiagnosticsBanner renders OBS-05 waiting_reason and SILENT-01 config_warnings in Overview chrome',
  diagHtml.includes('data-hsw-diagnostics="1"') &&
    diagHtml.includes('data-hsw-waiting-reason="awaiting_human_decision"') &&
    diagHtml.includes('Waiting for your decision') &&
    diagHtml.includes('data-hsw-config-warning="parse_error"') &&
    diagHtml.includes('config.yaml is not valid YAML')
)
check(
  'v31 ReversibilityStrip renders Undo merge and collapsed AttentionZoneReceipt summary pills by default',
  diagHtml.includes('data-rev-action="undo"') &&
    diagHtml.includes('data-attention-zones="1"') &&
    diagHtml.includes('1 Needs review') &&
    diagHtml.includes('1 Worth checking') &&
    diagHtml.includes('1 Auto-verified')
)
diagState.awaiting_approval = true
const diagApprovalHtml = renderToStaticMarkup(h(surface, { ctx }))
check(
  'v31 AttentionZoneReceipt expands Red Zone & approval chips only when awaiting_approval is true',
  diagApprovalHtml.includes('data-attention-zone="red"') &&
    diagApprovalHtml.includes('data-hsw-momentum-chip="approve_all"')
)
delete diagState.awaiting_approval

globalThis.__HSW_ATOM.current = {
  expanded: { 'stored-this-chat': true },
  tab: { 'stored-this-chat': 'board' },
  scopeId: {},
  openSteps: {},
  pastSwarm: {}
}
const boardDiagHtml = renderToStaticMarkup(h(surface, { ctx }))
check(
  'v31 Board2 CSS folded into 12-styles.js (no inline <style id="hsw-board2-style">)',
  !boardDiagHtml.includes('id="hsw-board2-style"') && !boardDiagHtml.includes('data-hsw-board2')
)

// ── Pillar 5: Multi-Placement SSR & Live Switching checks ────────────────────
const cmdSidecar = registered.find(c => c.data && c.data.id === 'hermes-swarm.placement.sidecar')
const cmdChat = registered.find(c => c.data && c.data.id === 'hermes-swarm.placement.chat')
const cmdCycle = registered.find(c => c.data && c.data.id === 'hermes-swarm.placement.cycle')
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  return { data: makeState('all'), isError: false }
}
globalThis.__HSW_ATOM.current = { expanded: {}, tab: {}, scopeId: {}, openSteps: {}, pastSwarm: {} }
composerSession = { sessionId: 'rt-1', storedSessionId: 'stored-1' }

// 1. Live switch composer -> sidecar
const opensBeforeSidecar = recordedWorkspaceOpens.length
cmdSidecar.data.run()
const activeSidecar = recordedWorkspaceOpens[recordedWorkspaceOpens.length - 1]
check('Pillar 5: switching to sidecar opens Portal tool-panel pane',
  recordedWorkspaceOpens.length === opensBeforeSidecar + 1 &&
  activeSidecar.opts.surface === 'tool-panel' &&
  activeSidecar.closed === false
)
const sidecarHtml = renderToStaticMarkup(h(activeSidecar.opts.render))
check('Pillar 5: sidecar renders full-height cockpit following focused session',
  sidecarHtml.includes('data-hsw-placement="sidecar"') &&
  sidecarHtml.includes('data-hsw-layout-mode="sidecar"') &&
  sidecarHtml.includes('class="hsw-panel"')
)
const composerWhileSidecarOpen = renderToStaticMarkup(h(surface, { ctx }))
check('Pillar 5: composer.top renders nothing while sidecar tab is open',
  composerWhileSidecarOpen === ''
)

// 2. User closes sidecar tab -> companion pill appears in composer.top
activeSidecar.opts.onClose()
const companionHtml = renderToStaticMarkup(h(surface, { ctx }))
check('Pillar 5: closing sidecar shows companion reopen pill in composer.top',
  companionHtml.includes('data-hsw-companion="sidecar"') &&
  companionHtml.includes('Open in Sidecar')
)

// 3. Live switch sidecar -> chat (CHAT_OVERLAY_AREA)
overlayContextState = { ...overlayContextState, sessionId: 'rt-1' }
cmdChat.data.run()
const chatHtml = renderToStaticMarkup(h(chatOverlayRender))
const composerWhileChat = renderToStaticMarkup(h(surface, { ctx }))
check('Pillar 5: chat placement renders floating overlay in CHAT_OVERLAY_AREA and clears composer.top',
  chatHtml.includes('data-hsw-placement="chat"') &&
  chatHtml.includes('hsw-chat-overlay-anchor') &&
  composerWhileChat === '',
  JSON.stringify({ chatHead: chatHtml.slice(0, 160), compHead: composerWhileChat.slice(0, 120) })
)

// 4. Cycle placement chat -> sidecar
cmdCycle.data.run()
check('Pillar 5: cycle command wraps chat -> sidecar and reopens sidecar',
  recordedWorkspaceOpens[recordedWorkspaceOpens.length - 1].closed === false
)

// 5. Classic shell fallback (no host.openWorkspace -> registers PANES_AREA right on scope.opened)
const classicRegistered = []
const classicListeners = []
const savedOpenWs = sdk.host.openWorkspace
delete sdk.host.openWorkspace
portalShellFlag = false
const classicCtx = {
  ...ctx,
  register: c => {
    classicRegistered.push(c)
    return () => {}
  },
  registerMany: cs => {
    classicRegistered.push(...cs)
    return () => {}
  },
  onEvent: (pattern, handler) => {
    classicListeners.push({ pattern, handler })
    return () => {}
  }
}
plugin.register(classicCtx)
const classicStar = classicListeners.find(e => e.pattern === '*')
// RACE-09: foreign or unlabelled scope.opened must NOT open the Sidecar on this focused session
if (classicStar) classicStar.handler({ type: 'plugin.hermes-swarm.scope.opened', payload: { scope_id: 'sw-foreign', session_id: 'foreign-999' } })
if (classicStar) classicStar.handler({ type: 'plugin.hermes-swarm.scope.opened', payload: { scope_id: 'sw-unlabelled' } })
const classicHijacked = classicRegistered.some(c => c.area === 'panes')
check('RACE-09: foreign and unlabelled scope.opened events do not hijack focused chat Sidecar',
  !classicHijacked
)
if (classicStar) classicStar.handler({ type: 'plugin.hermes-swarm.scope.opened', payload: { scope_id: 'sw-classic', session_id: 'rt-1' } })
sdk.host.openWorkspace = savedOpenWs
portalShellFlag = true
check('Pillar 5: Classic shell falls back to PANES_AREA (placement=right) when openWorkspace unavailable',
  classicRegistered.some(c => c.area === 'panes' && c.data && c.data.placement === 'right' && c.data.dock && c.data.dock.pane === 'workspace')
)

// RACE-01: split-screen SwarmChatOverlayInner never pairs pane-B sessionId with focused pane-A storedSessionId
{
  const raceRestPaths = []
  const raceRegs = []
  const raceCtx = {
    ...ctx,
    rest: p => {
      raceRestPaths.push(String(p || ''))
      return Promise.resolve({ ok: true })
    },
    register: c => {
      raceRegs.push(c)
      return () => {}
    },
    registerMany: cs => {
      raceRegs.push(...cs)
      return () => {}
    },
    onEvent: () => () => {}
  }
  plugin.register(raceCtx)
  const raceChatReg = raceRegs.find(c => c.area === 'chat.overlay')
  const raceCmdChat = raceRegs.find(c => c.area === 'palette' && c.data && c.data.id === 'hermes-swarm.placement.chat')
  const prevOverlay = overlayContextState
  overlayContextState = { ...overlayContextState, sessionId: 'pane-b', storedSessionId: '' }
  if (raceCmdChat) raceCmdChat.data.run()
  renderToStaticMarkup(h(raceChatReg.render))
  overlayContextState = prevOverlay
  const statePath = raceRestPaths.find(p => p.startsWith('/state?')) || ''
  check('RACE-01: split-screen SwarmChatOverlayInner does not send focused stored-1 for foreign pane-b',
    statePath.includes('viewer=pane-b') && !statePath.includes('stored_session=stored-1'),
    `statePath=${statePath}`
  )
}

// RACE-15: setPlacement('sidecar') calls openWorkspace once, and onLocaleChange disposer runs on dispose
{
  const disposers = []
  let localeDisposed = false
  const race15Regs = []
  const race15Ctx = {
    ...ctx,
    onDispose: fn => {
      if (typeof fn === 'function') disposers.push(fn)
    },
    i18n: {
      ...ctx.i18n,
      onLocaleChange: () => () => {
        localeDisposed = true
      }
    },
    register: c => {
      race15Regs.push(c)
      return () => {}
    },
    registerMany: cs => {
      race15Regs.push(...cs)
      return () => {}
    },
    onEvent: () => () => {}
  }
  plugin.register(race15Ctx)
  const race15Chat = race15Regs.find(c => c.area === 'palette' && c.data && c.data.id === 'hermes-swarm.placement.chat')
  const race15Sidecar = race15Regs.find(c => c.area === 'palette' && c.data && c.data.id === 'hermes-swarm.placement.sidecar')
  if (race15Chat) race15Chat.data.run()
  const opensBefore = recordedWorkspaceOpens.length
  if (race15Sidecar) race15Sidecar.data.run()
  const opensBeforeDispose = recordedWorkspaceOpens.length - opensBefore
  for (const fn of disposers) fn()
  if (race15Chat) race15Chat.data.run()
  const opensAfterBaseline = recordedWorkspaceOpens.length
  if (race15Sidecar) race15Sidecar.data.run()
  const opensAfterDispose = recordedWorkspaceOpens.length - opensAfterBaseline
  const ownControllerOpens = opensBeforeDispose - opensAfterDispose
  check('RACE-15: setPlacement(sidecar) invokes openWorkspace once and disposes onLocaleChange',
    ownControllerOpens === 1 && localeDisposed,
    `ownOpens=${ownControllerOpens}, before=${opensBeforeDispose}, after=${opensAfterDispose}, localeDisposed=${localeDisposed}`
  )
}

// 6. StatusBar right pill renders cleanly
const statusBarHtml = renderToStaticMarkup(h(statusBarRender))
check('Pillar 5: STATUSBAR_AREAS.right renders cleanly without throwing',
  typeof statusBarHtml === 'string'
)

// ── Iteration 1D Zero-Regression Invariant Matrix (INV-B3, D2, D3, E1, E2, E4, F1..F3, S18) ──

// INV-B3: fresh chat 200 no_room & legacy rejected 403 no-room render welcoming empty state;
// real foreign-room 403 forbidden and 500 boom keep showing error banner!
cmdSidecar.data.run()
const invSidecar = recordedWorkspaceOpens[recordedWorkspaceOpens.length - 1]
queryHandler = () => ({ data: { ok: false, error_code: 'no_room', error: 'no swarm room in this session yet' }, isError: false })
const empty200Html = renderToStaticMarkup(h(invSidecar.opts.render))
queryHandler = () => ({
  data: undefined,
  isError: true,
  error: new Error("Error invoking remote method 'hermes:api': Error: 403: {\"ok\":false,\"error\":\"no swarm room in this session yet\"}")
})
const empty403LegacyHtml = renderToStaticMarkup(h(invSidecar.opts.render))
queryHandler = () => ({
  data: undefined,
  isError: true,
  error: new Error('403: {"ok":false,"error":"forbidden"}')
})
const foreign403Html = renderToStaticMarkup(h(invSidecar.opts.render))
queryHandler = () => ({ data: undefined, isError: true, error: new Error('500: boom') })
const err500Html = renderToStaticMarkup(h(invSidecar.opts.render))
check('INV-B3: fresh chat 200 no_room & legacy 403 no-room render clean empty state; foreign 403 & 500 keep error banner',
  empty200Html.includes('data-hsw-sidecar-empty="true"') &&
  !empty200Html.includes('data-hsw-standby="error"') &&
  empty403LegacyHtml.includes('data-hsw-sidecar-empty="true"') &&
  !empty403LegacyHtml.includes('data-hsw-standby="error"') &&
  !empty403LegacyHtml.includes('hermes:api') &&
  foreign403Html.includes('data-hsw-standby="error"') &&
  err500Html.includes('data-hsw-standby="error"'),
  JSON.stringify({
    e200: empty200Html.includes('data-hsw-sidecar-empty'),
    e403: empty403LegacyHtml.includes('data-hsw-sidecar-empty'),
    f403: foreign403Html.includes('data-hsw-standby="error"'),
    e500: err500Html.includes('data-hsw-standby="error"')
  })
)

// Switch back to composer for full Overview/Members/Files/Graph invariant tests
cmdComposer.data.run()
globalThis.__HSW_ATOM.current = { expanded: { 'stored-1': true }, tab: { 'stored-1': 'overview' }, scopeId: {}, openSteps: {}, pastSwarm: {} }

// INV-D2: cancelled scope suppresses Approve & land / Request changes and strips raw shell dumps
const cancelledScopeState = makeState('all', { closed: true })
cancelledScopeState.status = { ...(cancelledScopeState.status || {}), run_status: 'cancelled', closed: true, closed_by: 'user_stop' }
cancelledScopeState.active_scope = {
  ...(cancelledScopeState.active_scope || {}),
  state: 'cancelled',
  closed_by: 'user_stop',
  loop_spec: { user_stopped: true, suspended: false }
}
cancelledScopeState.overview = { ...(cancelledScopeState.overview || {}), scope_cancelled: true }
cancelledScopeState.attention_zones = {
  red: [{ id: 'r1', kind: 'verdict_fail', title: 'verifier failed', detail: 'FAIL check' }],
  yellow: Array.from({ length: 10 }, (_, i) => ({
    id: `y${i}`,
    kind: 'warning',
    title: `member-${i}`,
    why: 'verified context before landing',
    detail: `cd "C:/Users/example/repo" && node verify_${i}.js`
  })),
  green: Array.from({ length: 8 }, (_, i) => ({ id: `g${i}`, kind: 'evidence', title: `structured-output-${i}` })),
  counts: { red: 1, yellow: 10, green: 8, total: 19 },
  parked_followups: [],
  momentum_chips: [{ id: 'approve_all', label: 'Approve & land' }, { id: 'request_changes', label: 'Request changes' }]
}
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  return { data: cancelledScopeState, isError: false }
}
const cancelledOvHtml = renderToStaticMarkup(h(surface, { ctx }))
check('INV-D2: cancelled scope suppresses Approve & land / Request changes and raw shell dumps',
  !cancelledOvHtml.includes('Approve &amp; land') &&
  !cancelledOvHtml.includes('Approve & land') &&
  !cancelledOvHtml.includes('Request changes') &&
  !cancelledOvHtml.includes('cd &quot;C:/Users/example/repo&quot;') &&
  !cancelledOvHtml.includes('cd "C:/Users/example/repo"')
)

// INV-D3: neutral ⊘ Cancelled in EN & AR (NEVER green ✓ Cancelled / ✓ تم الإلغاء)
check('INV-D3: cancelled strings use neutral ⊘ glyph in EN & AR (never green checkmark ✓)',
  globalThis.__HSW_BUNDLES.en.overview.cancelled === '⊘ Cancelled' &&
  globalThis.__HSW_BUNDLES.ar.overview.cancelled === '⊘ تم الإلغاء' &&
  !/✓\s*(Cancelled|تم الإلغاء)/.test(cancelledOvHtml) &&
  !/✓\s*(Cancelled|تم الإلغاء)/.test(JSON.stringify(globalThis.__HSW_BUNDLES))
)

// INV-E1: poisoned badges (zero_error, architect, deep_researcher) at 0/7 done must NOT render!
const poisonedBadgeState = makeState('all')
poisonedBadgeState.steps = Array.from({ length: 7 }, (_, i) => ({
  id: 200 + i, step_id: 200 + i, name: `step-${i}`, role_profile: 'coder', status: 'pending', state: 'pending'
}))
poisonedBadgeState.overview = {
  ...poisonedBadgeState.overview,
  summary_progress: { done: 0, total: 7, active: 1, review: 0, waiting: 0, blocked: 0, queued: 6 },
  swarm_badges: [
    { id: 'zero_error', label: 'Zero Error', tone: 'good' },
    { id: 'architect', label: 'Architect', tone: 'accent' }
  ],
  team_preview: poisonedBadgeState.overview.team_preview.map(tm => ({
    ...tm,
    tasks_done: 0,
    badges: [
      { id: 'zero_error', label: 'Zero Error', tone: 'good' },
      { id: 'architect', label: 'Architect', tone: 'accent' },
      { id: 'deep_researcher', label: 'Deep Researcher', tone: 'info' }
    ]
  }))
}
poisonedBadgeState.members = poisonedBadgeState.members.map(m => ({
  ...m,
  tasks_done: 0,
  badges: [
    { id: 'zero_error', label: 'Zero Error', tone: 'good' },
    { id: 'architect', label: 'Architect', tone: 'accent' },
    { id: 'deep_researcher', label: 'Deep Researcher', tone: 'info' }
  ]
}))
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') {
    return {
      data: {
        ...telemetryFixture,
        forensics: {
          ok: true,
          found: true,
          totals: { domain_tool_calls: 0, protocol_tool_calls: 4, orchestration_overhead_ratio: 1.0, total_tokens: 1200 },
          seats: []
        }
      },
      isError: false
    }
  }
  return { data: poisonedBadgeState, isError: false }
}
const poisonedOvHtml = renderToStaticMarkup(h(surface, { ctx }))
check('INV-E1: Zero Error / Architect / Deep Researcher badges stay hidden at 0/7 done on Overview',
  !poisonedOvHtml.includes('Zero Error') &&
  !poisonedOvHtml.includes('Architect') &&
  !poisonedOvHtml.includes('Deep Researcher')
)
// INV-E2: 100% overhead must stay hidden in Details summary when domain_tool_calls === 0
check('INV-E2: Details summary omits 100% overhead when domain_tool_calls === 0',
  !poisonedOvHtml.includes('100% overhead')
)

// INV-E4: PausedScopeCard honesty when active > 0 & suspended_by=watchdog vs active=0 & suspended_by=user
const watchdogPausedState = makeState('all', { paused: true })
watchdogPausedState.counts = { ...watchdogPausedState.counts, active: 2 }
watchdogPausedState.tree_counts = { ...watchdogPausedState.tree_counts, active: 2 }
watchdogPausedState.active_scope = {
  ...watchdogPausedState.active_scope,
  loop_spec: { suspended: true, suspended_by: 'watchdog', suspend_reason: 'paused_workspace_missing' }
}
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  return { data: watchdogPausedState, isError: false }
}
const wdPausedHtml = renderToStaticMarkup(h(surface, { ctx }))
check('INV-E4: PausedScopeCard never claims Work is frozen when active > 0 (watchdog pause)',
  wdPausedHtml.includes('data-paused-scope=') &&
  !wdPausedHtml.includes('Work is frozen') &&
  (wdPausedHtml.includes('Watchdog alert') || wdPausedHtml.includes('still running'))
)

// INV-F1..F3: 100-worker + 20-workstream mega-scale fixture pagination caps
const makeMegaScaleState = () => {
  const members = Array.from({ length: 100 }, (_, i) => {
    const isCoord = i === 0
    const status = isCoord ? 'active' : i <= 12 ? 'active' : i <= 20 ? 'blocked' : i <= 35 ? 'queued' : i <= 70 ? 'done' : i <= 75 ? 'cancelled' : 'waiting'
    return {
      session: `mega-m-${i}`,
      name: isCoord ? 'coordinator' : `worker-${String(i).padStart(3, '0')}`,
      role_profile: isCoord ? 'coordinator' : i > 75 ? 'verifier' : 'coder',
      state: status === 'done' || status === 'cancelled' ? 'retired' : status,
      display_state: status === 'done' ? 'retired' : status === 'cancelled' ? 'cancelled' : status,
      final_step_state: status,
      group: status === 'done' || status === 'cancelled' ? 'retired' : 'team',
      tasks_done: status === 'done' ? 1 : 0,
      tasks_total: 1,
      scope_id: 'local-abc'
    }
  })
  const workstreams = Array.from({ length: 20 }, (_, i) => ({
    id: `ws-mega-${i}`,
    title: `Workstream ${String(i + 1).padStart(2, '0')}`,
    state: i < 3 ? 'blocked' : i < 9 ? 'active' : i < 13 ? 'queued' : 'done',
    done: i >= 13 ? 2 : 0,
    total: 2,
    progress: i >= 13 ? 1 : 0.2,
    member_sessions: [`mega-m-${(i * 4) % 90 + 1}`],
    members: [members[(i * 4) % 90 + 1]],
    step_ids: [i + 1]
  }))
  const st = makeState('all')
  st.members = members
  st.counts = { active: 13, members: 100, steps: 100, messages: 500, claims: 12, artifacts: 200 }
  st.tree_counts = { scopes: 1, active: 13, members: 100, steps: 100, messages: 500, claims: 12, artifacts: 200 }
  st.overview = { ...st.overview, workstreams, team_preview: members.slice(0, 100) }
  st.graph = {
    ...st.graph,
    clusters: workstreams.map(ws => ({ id: ws.id, title: ws.title, state: ws.state, done: ws.done, total: ws.total, member_ids: ws.member_sessions, step_ids: ws.step_ids })),
    nodes: members.slice(0, 100).map(m => ({ id: m.session, session: m.session, label: m.name, role_profile: m.role_profile, state: m.state, cluster_id: 'ws-mega-0' }))
  }
  return st
}
const megaState = makeMegaScaleState()
queryHandler = ({ queryKey }) => {
  if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
  return { data: megaState, isError: false }
}
globalThis.__HSW_ATOM.current = { expanded: { 'stored-1': true }, tab: { 'stored-1': 'members' }, scopeId: {}, openSteps: {}, pastSwarm: {} }
const megaMembersHtml = renderToStaticMarkup(h(surface, { ctx }))
const megaClassTokens = [...megaMembersHtml.matchAll(/class="([^"]*)"/g)].map(m => m[1])
const megaMatrixCount = megaClassTokens.filter(c => /\bhsw-matrix-cell\b/.test(c)).length
const megaCardCount = megaClassTokens.filter(c => /\bhsw-member-card\b/.test(c) && !/\bhsw-matrix-cell\b/.test(c)).length
check('INV-F2: 100-worker Members tab stays bounded (1..10 cards or 1..36 matrix cells)',
  (megaCardCount >= 1 && megaCardCount <= 10) || (megaMatrixCount >= 1 && megaMatrixCount <= 36),
  `cards=${megaCardCount}, matrix=${megaMatrixCount}`
)
globalThis.__HSW_ATOM.current = { expanded: { 'stored-1': true }, tab: { 'stored-1': 'overview' }, scopeId: {}, openSteps: {}, pastSwarm: {} }
const megaOvHtml = renderToStaticMarkup(h(surface, { ctx }))
const megaOvClassTokens = [...megaOvHtml.matchAll(/class="([^"]*)"/g)].map(m => m[1])
const megaWsCards = megaOvClassTokens.filter(c => /\bhsw-ws-card\b/.test(c)).length
const megaTeamCards = megaOvClassTokens.filter(c => /\bhsw-team-card\b/.test(c)).length
const megaOvMatrix = megaOvClassTokens.filter(c => /\bhsw-matrix-cell\b/.test(c)).length
check('INV-F1: 100-worker + 20-WS Overview stays bounded (1..6 WS cards, 1..10 team cards or 1..36 matrix cells)',
  megaWsCards >= 1 && megaWsCards <= 6 &&
  ((megaTeamCards >= 1 && megaTeamCards <= 10) || (megaOvMatrix >= 1 && megaOvMatrix <= 36)) &&
  megaTeamCards <= 10 && megaOvMatrix <= 36,
  `ws=${megaWsCards}, team=${megaTeamCards}, matrix=${megaOvMatrix}`
)

// INV-S18 / EL-14 / MF-13: static CSS class coverage gate (comment-stripped + template-literal prefix aware)
const requiredClasses = ['.hsw-btn', '.hsw-btn-primary', '.hsw-btn-danger', '.hsw-attn-zones', '.hsw-attn-zone', '.hsw-attn-item', '.hsw-outbox']
const missingClasses = requiredClasses.filter(cls => !css.includes(cls))
check('INV-S18: required dark-theme .hsw-* classes exist in 12-styles.js (zero unstyled native buttons)',
  missingClasses.length === 0,
  `missing=${missingClasses.join(',')}`
)
{
  const srcDir = join(HERE, '..', 'src')
  const rawStyleText = readFileSync(join(srcDir, '12-styles.js'), 'utf8')
  const styleTextNoComments = rawStyleText.replace(/\/\*[\s\S]*?\*\//g, '')
  const definedCssClasses = new Set([...styleTextNoComments.matchAll(/\.(hsw-[a-z0-9_-]+)/g)].map(m => m[1]))
  const emittedCssClasses = new Map()
  const emittedPrefixes = new Map()
  const skipToken = tok => !tok || /^hsw-(arr-|panel-|adv$|quick$|board2-style)/.test(tok)
  const recordToken = (tok, file) => {
    if (skipToken(tok)) return
    if (tok.endsWith('-')) {
      if (!emittedPrefixes.has(tok)) emittedPrefixes.set(tok, file)
      return
    }
    if (!emittedCssClasses.has(tok)) emittedCssClasses.set(tok, file)
  }
  const stripJsComments = s => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:\\])\/\/[^\r\n]*/g, '$1')
  for (const file of readdirSync(srcDir).sort()) {
    if (!file.endsWith('.js') || file === '12-styles.js') continue
    const src = stripJsComments(readFileSync(join(srcDir, file), 'utf8'))
    for (const m of src.matchAll(/className\s*:\s*['"`]([^'"`]+)['"`]/g)) {
      const cleaned = m[1].replace(/\$\{[^}]*\}/g, ' ')
      for (const tok of cleaned.split(/\s+/)) {
        if (/^hsw-[a-z0-9_-]+$/.test(tok)) recordToken(tok, file)
      }
      for (const pm of m[1].matchAll(/\b(hsw-[a-z0-9_-]+-)\$\{/g)) {
        recordToken(pm[1], file)
      }
    }
    for (const m of src.matchAll(/\bcn\(([^)]*)\)/g)) {
      for (const sm of m[1].matchAll(/['"`]([^'"`]+)['"`]/g)) {
        const cleaned = sm[1].replace(/\$\{[^}]*\}/g, ' ')
        for (const tok of cleaned.split(/\s+/)) {
          if (/^hsw-[a-z0-9_-]+$/.test(tok)) recordToken(tok, file)
        }
        for (const pm of sm[1].matchAll(/\b(hsw-[a-z0-9_-]+-)\$\{/g)) {
          recordToken(pm[1], file)
        }
      }
    }
  }
  const definedList = [...definedCssClasses]
  const missingEmitted = [...emittedCssClasses.entries()]
    .filter(([tok]) => !definedCssClasses.has(tok))
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([tok, file]) => `${tok}(${file})`)
  const missingPrefixes = [...emittedPrefixes.entries()]
    .filter(([pfx]) => !definedList.some(cls => cls.startsWith(pfx)))
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([pfx, file]) => `${pfx}*(${file})`)
  const allMissing = [...missingEmitted, ...missingPrefixes]
  check('EL-14: zero unstyled emitted .hsw-* classes or template prefixes (comments stripped) vs 12-styles.js',
    allMissing.length === 0,
    `missing=${allMissing.length}: ${allMissing.slice(0, 12).join(', ')}${allMissing.length > 12 ? ', ...' : ''}`
  )
}

// A11Y-07: zero untranslated English labels or LTR arrows inside AR locale block
{
  const i18nSrc = readFileSync(join(HERE, '..', 'src', '13-i18n.js'), 'utf8')
  const arStart = i18nSrc.indexOf('const AR =')
  const arBlock = arStart >= 0 ? i18nSrc.slice(arStart) : ''
  const badArHits = []
  for (const [label, re] of [
    ['teammates', /['"`][^'"`]*\bteammates\b/],
    ['Primary', /['"`][^'"`]*\bPrimary\b/],
    ['arrow-right', /[→↗]/]
  ]) {
    if (re.test(arBlock)) badArHits.push(label)
  }
  const hasDetailsKey = /detailsTitle\s*:\s*'Details'/.test(i18nSrc) && /detailsTitle\s*:\s*'التفاصيل'/.test(arBlock)
  check('A11Y-07: AR locale has zero untranslated teammates/Primary, zero LTR arrows, and EN/AR detailsTitle',
    arBlock.length > 0 && badArHits.length === 0 && hasDetailsKey,
    `bad=${badArHits.join(',')}, hasDetailsKey=${hasDetailsKey}`
  )
}

// UX5-07: ban legacy dark-only rgba(42,30,10,...) and standalone rgb(11,11,12) outside token definitions (lines 1-64) in 12-styles.js
{
  const rawStyleLines = readFileSync(join(HERE, '..', 'src', '12-styles.js'), 'utf8').split(/\r?\n/)
  const bodyLines = rawStyleLines.slice(64)
  const darkLeaks = []
  bodyLines.forEach((line, idx) => {
    const clean = line.replace(/\/\*[\s\S]*?\*\//g, '')
    if (/rgba\(\s*42\s*,\s*30\s*,\s*10\s*,/.test(clean) || /(?<!#)\brgb\(\s*11\s*,\s*11\s*,\s*12\s*\)/.test(clean)) {
      darkLeaks.push(`${idx + 65}:${clean.trim().slice(0, 60)}`)
    }
  })
  check('UX5-07: zero dark rgba(42,30,10,...) or standalone rgb(11,11,12) outside lines 1-64 of 12-styles.js',
    darkLeaks.length === 0,
    `leaks=${darkLeaks.length}: ${darkLeaks.slice(0, 5).join(' | ')}`
  )
}

// Iter-3B P0 / MF-13: behavioral mount test for SwarmCompanionPill (open room vs empty room)
{
  queryHandler = () => ({ data: { ok: false, error: 'no swarm room in this session yet' }, isError: false })
  const savedComposer = composerSession
  composerSession = { sessionId: 'empty-chat-1', storedSessionId: 'empty-stored-1' }
  cmdSidecar.data.run()
  activeSidecar && activeSidecar.opts && activeSidecar.opts.onClose && activeSidecar.opts.onClose()
  const emptyPillHtml = renderToStaticMarkup(h(surface, { ctx }))
  composerSession = savedComposer
  check('Iter-3B P0: SwarmCompanionPill stays completely empty on no_room cold chat',
    emptyPillHtml === '',
    `html=${emptyPillHtml.slice(0, 80)}`
  )
}

// ── v0.32.0 Iter-7B: budget_summary (∞ Unlimited & freeze_100), Settings Limits & EN/AR parity ──
{
  // UI7-01: canonical budget_summary unlimited=true renders ∞ Unlimited (never fake 0%)
  const unlimState = makeState('all')
  unlimState.active_scope = {
    ...unlimState.active_scope,
    budget_summary: {
      unlimited: true,
      status: 'ok',
      limits: { max_tokens: 0, max_uncached_tokens: 0, max_cost_usd: 0, max_wall_seconds: 0, max_files_changed: 0 },
      usage: { tokens: 241000, uncached_tokens: 84000, cache_read_tokens: 157000, cost_usd: 0, cost_status: 'unknown', wall_seconds: 120, files_changed: 3 },
      pct_used: null,
      binding_limit: '',
      source: 'none',
      reserve_locked: false,
      freeze_reason: '',
      freeze_action: 'pause_workers'
    }
  }
  unlimState.status = { ...unlimState.status, budget_summary: unlimState.active_scope.budget_summary }
  queryHandler = ({ queryKey }) => {
    if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
    return { data: unlimState, isError: false }
  }
  cmdComposer.data.run()
  composerSession = { sessionId: 'rt-1', storedSessionId: 'stored-1' }
  globalThis.__HSW_ATOM.current = { expanded: { 'stored-1': true }, tab: { 'stored-1': 'overview' }, scopeId: {}, openSteps: {}, pastSwarm: {} }
  const unlimHtml = renderToStaticMarkup(h(surface, { ctx }))
  check('UI7-01: unlimited budget_summary renders ∞ Unlimited (never fake 0% cap)',
    unlimHtml.includes('∞') && /Unlimited/i.test(unlimHtml),
    `hasInfinity=${unlimHtml.includes('∞')}, hasUnlimited=${/Unlimited/i.test(unlimHtml)}`
  )

  // UI7-02: freeze_100 PausedScopeCard offers 2× Limit, Remove Limit (∞), Cancel Swarm, and Custom limit…
  const frozenState = makeState('all')
  frozenState.active_scope = {
    ...frozenState.active_scope,
    budget_summary: {
      unlimited: false,
      status: 'freeze_100',
      limits: { max_tokens: 500000, max_uncached_tokens: 0, max_cost_usd: 0, max_wall_seconds: 0, max_files_changed: 0 },
      usage: { tokens: 512000, uncached_tokens: 190000, cache_read_tokens: 322000, cost_usd: 0, cost_status: 'unknown', wall_seconds: 240, files_changed: 5 },
      pct_used: 100,
      binding_limit: 'max_tokens',
      source: 'explicit',
      reserve_locked: true,
      freeze_reason: 'max_tokens cap reached',
      freeze_action: 'pause_workers'
    }
  }
  frozenState.status = { ...frozenState.status, run_status: 'paused', budget_summary: frozenState.active_scope.budget_summary }
  queryHandler = ({ queryKey }) => {
    if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
    return { data: frozenState, isError: false }
  }
  const frozenHtml = renderToStaticMarkup(h(surface, { ctx }))
  check('UI7-02: freeze_100 PausedScopeCard renders 2× Limit, Remove Limit (∞), Cancel Swarm & Custom limit…',
    frozenHtml.includes('2×') &&
    frozenHtml.includes('Remove Limit') &&
    frozenHtml.includes('Cancel Swarm') &&
    frozenHtml.includes('Custom limit'),
    `len=${frozenHtml.length}`
  )

  // UI7-02: cancelled scope suppresses freeze_100 PausedScopeCard
  const cancelledFrozen = {
    ...frozenState,
    status: { ...frozenState.status, closed: true, run_status: 'cancelled', closed_by: 'cancelled' }
  }
  queryHandler = ({ queryKey }) => {
    if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
    return { data: cancelledFrozen, isError: false }
  }
  const cancelledHtml = renderToStaticMarkup(h(surface, { ctx }))
  check('UI7-02: cancelled scope suppresses freeze_100 PausedScopeCard actions',
    !cancelledHtml.includes('Remove Limit') && !cancelledHtml.includes('2× Limit'),
    `len=${cancelledHtml.length}`
  )

  // UI7-03 & UIS-05: 13b-settings.js exposes Limits & Autonomy controls wired to /plugin-config with error surfacing
  const settingsSrc = readFileSync(join(HERE, '..', 'src', '13b-settings.js'), 'utf8')
  const requiredLimitKeys = [
    'max_scope_tokens_default',
    'scope_max_uncached_tokens_default',
    'launch_tokens_per_seat',
    'budget_freeze_action',
    'proactive_suggestions',
    'preflight_cap_ms'
  ]
  const hasLimitKeys = requiredLimitKeys.every(k => settingsSrc.includes(`key: '${k}'`))
  const noSwallowedPlacementSave = !/saveSwarmSettingsValues\(\{ ui_placement: next \}\)\.catch\(\(\) => \{\}\)/.test(settingsSrc)
  const usesPluginConfig = settingsSrc.includes("'/plugin-config'")
  check('UI7-03/UIS-05: 13b-settings.js exposes 6 Limits & Autonomy controls via /plugin-config and surfaces save errors',
    hasLimitKeys && noSwallowedPlacementSave && usesPluginConfig,
    `hasLimitKeys=${hasLimitKeys}, noSwallow=${noSwallowedPlacementSave}, usesPluginConfig=${usesPluginConfig}`
  )

  // UI7-04/UIS-07: symmetric EN/AR parity for all v0.32.0 budget/settings/tasks/campaign keys
  const i18nSrc = readFileSync(join(HERE, '..', 'src', '13-i18n.js'), 'utf8')
  const arStart = i18nSrc.indexOf('const AR =')
  const enBlock = i18nSrc.slice(0, arStart)
  const arBlock = i18nSrc.slice(arStart)
  const v32Keys = [
    'unlimitedReadout',
    'capReadout',
    'costUnknown',
    'freezeTitle',
    'freezeReasonLine',
    'freezeHint',
    'raise2x',
    'removeLimit',
    'cancelSwarm',
    'confirmCancel',
    'customLimitToggle',
    'customLimitApply',
    'customLimitPlaceholder',
    'limitMaxTokens',
    'limitMaxUncached',
    'limitMaxCost',
    'confirmUndo',
    'actionFailed',
    'limitsTitle',
    'limitsHint',
    'limitsSave',
    'limitsReset',
    'limitsSource',
    'placementSaveFailed',
    'skipAction',
    'skipConfirm',
    'notifyBudgetFreeze',
    'notifyUserPause',
    'pausedBy'
  ]
  const missingEn = v32Keys.filter(k => !new RegExp(`\\b${k}\\s*:`).test(enBlock))
  const missingAr = v32Keys.filter(k => !new RegExp(`\\b${k}\\s*:`).test(arBlock))
  check('UI7-04/UIS-07: all v0.32.0 budget/limits/control i18n keys exist symmetrically in EN and AR',
    missingEn.length === 0 && missingAr.length === 0,
    `missingEn=${missingEn.join(',')}, missingAr=${missingAr.join(',')}`
  )
}

// ── v0.33.0 Iter-8B: 2-row WorkstreamCard, !canSteerPod, pause_summary, short duration, % cache ──
{
  const wsTermState = makeState('all')
  wsTermState.overview = {
    ...wsTermState.overview,
    workstreams: [
      { id: 'ws-act', title: 'Core Engine Runtime', state: 'active', done: 1, total: 2, progress: 0.5, member_sessions: ['s-coder'], members: wsTermState.members.slice(0, 1) },
      { id: 'ws-can', title: 'Audio Synthesis Pipeline', state: 'cancelled', done: 0, total: 2, progress: 0, member_sessions: ['s-coder'], members: wsTermState.members.slice(0, 1) },
      { id: 'ws-done', title: 'Core & Logic Verification', state: 'done', done: 1, total: 1, progress: 1, member_sessions: ['s-coder'], members: wsTermState.members.slice(0, 1) }
    ]
  }
  queryHandler = ({ queryKey }) => {
    if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
    return { data: wsTermState, isError: false }
  }
  globalThis.__HSW_ATOM.current = { expanded: { 'stored-1': true }, tab: { 'stored-1': 'overview' }, scopeId: {}, openSteps: {}, pastSwarm: {} }
  const wsTermHtml = renderToStaticMarkup(h(surface, { ctx }))
  const cardBlocks = wsTermHtml.split('class="hsw-card hsw-ws-card').slice(1)
  const actBlock = cardBlocks.find(b => b.includes('Core Engine Runtime')) || ''
  const canBlock = cardBlocks.find(b => b.includes('Audio Synthesis Pipeline')) || ''
  const doneBlock = cardBlocks.find(b => b.includes('Core &amp; Logic Verification')) || ''
  check('UX8-02: active pod exposes Pause/Whisper; Cancelled and Done pods hide them',
    Boolean(actBlock && canBlock && doneBlock) &&
      actBlock.includes('Pause Group') &&
      actBlock.includes('Whisper') &&
      !canBlock.includes('Pause Group') &&
      !canBlock.includes('Whisper') &&
      !doneBlock.includes('Pause Group') &&
      !doneBlock.includes('Whisper'),
    `act=${actBlock.includes('Pause Group')}, can=${canBlock.includes('Pause Group')}, done=${doneBlock.includes('Pause Group')}`
  )

  // UX8-03: pause_summary reason + stopped step visible in PausedScopeCard, header shows Paused (not Live)
  const psState = makeState('all')
  psState.status = {
    ...psState.status,
    run_status: 'paused',
    closed: false,
    pause_summary: {
      kind: 'paused_system',
      reason_code: 'probe_budget_exhausted',
      reason: 'Verifier probe cap hit on UI E2E',
      actor: 'watchdog',
      since_ts: Math.floor(Date.now() / 1000) - 1619,
      age_s: 1619,
      idle_seconds: 1619,
      primary_unlocked: true,
      stopped_steps: [{ step_id: 7, name: 'qa-verify', role: 'verifier', status: 'blocked', reason: 'probe budget exhausted' }]
    }
  }
  psState.loop_spec = { ...(psState.loop_spec || {}), suspended: true, suspend_reason: 'Verifier probe cap hit on UI E2E', suspended_by: 'watchdog' }
  queryHandler = ({ queryKey }) => {
    if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
    return { data: psState, isError: false }
  }
  const psHtml = renderToStaticMarkup(h(surface, { ctx }))
  check('UX8-03: pause_summary reason & stopped step render inside PausedScopeCard; header shows Paused (not Live)',
    psHtml.includes('Verifier probe cap hit on UI E2E') &&
      psHtml.includes('qa-verify') &&
      !/>\s*Live\s*</.test(psHtml),
    `hasReason=${psHtml.includes('Verifier probe cap hit on UI E2E')}, hasStep=${psHtml.includes('qa-verify')}, hasLive=${/>\s*Live\s*</.test(psHtml)}`
  )

  // 8B-G3 i18n parity check for all #577 keys + Show 1 more workstream singular grammar
  const i18nSrc8 = readFileSync(join(HERE, '..', 'src', '13-i18n.js'), 'utf8')
  const arStart8 = i18nSrc8.indexOf('const AR =')
  const enBlock8 = i18nSrc8.slice(0, arStart8)
  const arBlock8 = i18nSrc8.slice(arStart8)
  const v33Keys = [
    'updatedShort',
    'sAgo',
    'mAgo',
    'hAgo',
    'dAgo',
    'showMoreWs',
    'livePaused',
    'liveConnected',
    'livePausedTip',
    'stoppedStepsCount',
    'pausedIdleFor',
    'tasksRemaining',
    'wsCancelledCount',
    'cachePct'
  ]
  const mEn8 = v33Keys.filter(k => !new RegExp(`\\b${k}\\s*:`).test(enBlock8))
  const mAr8 = v33Keys.filter(k => !new RegExp(`\\b${k}\\s*:`).test(arBlock8))
  const singularOk = enBlock8.includes('Show 1 more workstream')
  check('8B-G3 i18n: all Iter-8 EN/AR keys symmetric with singular "Show 1 more workstream"',
    mEn8.length === 0 && mAr8.length === 0 && singularOk,
    `missingEn=${mEn8.join(',')}, missingAr=${mAr8.join(',')}, singular=${singularOk}`
  )

  // 8B-G3 Settings: 4 new 0=unlimited controls added
  const settingsSrc8 = readFileSync(join(HERE, '..', 'src', '13b-settings.js'), 'utf8')
  const newLimitKeys = ['max_step_turns', 'verifier_green_max_tool_calls', 'verifier_red_max_tool_calls', 'maker_hard_max_tool_calls']
  const hasNewLimitKeys = newLimitKeys.every(k => settingsSrc8.includes(`key: '${k}'`))
  check('8B-G3 Settings: Limits & Autonomy exposes max_step_turns + verifier green/red + maker hard caps (0 = unlimited)',
    hasNewLimitKeys,
    `missing=${newLimitKeys.filter(k => !settingsSrc8.includes(`key: '${k}'`)).join(',')}`
  )

  // v0.33.1 Lane 9-E: StatusBar % cache parity, MissionPhaseHud paused badge suppression & Bug Hunter gate
  const placementSrc9 = readFileSync(join(HERE, '..', 'src', '13a-placement.js'), 'utf8')
  check('9-E: SwarmStatusBarControl labels cachePct with statusBar.cachePct (never bare %)',
    placementSrc9.includes("t('statusBar.cachePct', entry.cachePct)") && !placementSrc9.includes('parts.push(`${entry.cachePct}%`)'),
    '13a-placement.js missing statusBar.cachePct'
  )
  const pausedBadgeState = makeState('all')
  pausedBadgeState.overview = {
    ...pausedBadgeState.overview,
    summary_progress: { done: 3, done_only: 3, total: 5 },
    swarm_badges: [
      { id: 'bug_hunter', label: 'Bug Hunter', tone: 'good' },
      { id: 'architect', label: 'Architect', tone: 'info' }
    ]
  }
  pausedBadgeState.status = {
    ...pausedBadgeState.status,
    run_status: 'paused',
    closed: false,
    pause_summary: {
      kind: 'paused_provider',
      reason_code: 'transient_interrupt',
      reason: 'Transient API drop',
      actor: 'system',
      since_ts: Math.floor(Date.now() / 1000) - 240,
      age_s: 18,
      idle_seconds: 18,
      primary_unlocked: true,
      stopped_steps: []
    }
  }
  pausedBadgeState.loop_spec = { ...(pausedBadgeState.loop_spec || {}), suspended: true, suspend_reason: 'Transient API drop', suspended_by: 'system' }
  queryHandler = ({ queryKey }) => {
    if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
    return { data: pausedBadgeState, isError: false }
  }
  const pbHtml = renderToStaticMarkup(h(surface, { ctx }))
  check('9-E: MissionPhaseHud suppresses Bug Hunter & Architect badges when paused/suspended (EL-06)',
    !pbHtml.includes('Bug Hunter') && !pbHtml.includes('Architect'),
    `bugHunter=${pbHtml.includes('Bug Hunter')}, architect=${pbHtml.includes('Architect')}`
  )
  const absorbSrc9 = readFileSync(join(HERE, '..', 'src', '05b-telemetry-absorb.js'), 'utf8')
  const revSrc9 = readFileSync(join(HERE, '..', 'src', '07f-reversibility.js'), 'utf8')
  check('9-E: PausedScopeCard uses live useLiveAgeSeconds anchored on last_progress_ts/since_ts (no frozen 18s)',
    absorbSrc9.includes('const useLiveAgeSeconds =') &&
      revSrc9.includes('useLiveAgeSeconds(pauseAnchorSec > 0 ? pauseAnchorSec * 1000 : 0, pauseFallbackSec)'),
    'missing shared useLiveAgeSeconds hook'
  )

  // v0.35.2: Closed-swarm UI persistence + Continue / Iterate (never vanish on completion; blank chat stays empty)
  const cockpitSessSrc = readFileSync(join(HERE, '..', 'src', '06b-cockpit-session.js'), 'utf8')
  const shippedSrc = readFileSync(join(HERE, '..', 'src', '07b-overview-workstreams.js'), 'utf8')
  check('v0.35.2: $swarmStatus & $statusBarSummary track hasRoom + closed so closed swarms stay accessible',
    cockpitSessSrc.includes('const hasRoom = Boolean(ok)') &&
      cockpitSessSrc.includes('const closed = Boolean(hasRoom && (data.status || {}).closed)') &&
      placementSrc9.includes('if (!entry || (!entry.open && !entry.hasRoom)) return null'),
    'missing hasRoom/closed persistence wiring'
  )
  const closedShippedState = makeState('all')
  closedShippedState.status = { ...closedShippedState.status, run_status: 'closed', closed: true, verified: true }
  closedShippedState.overview = {
    ...closedShippedState.overview,
    summary_progress: { done: 3, done_only: 3, total: 3 },
    run_cmd: 'node scripts/serve.mjs'
  }
  closedShippedState.completion_receipt = {
    ok: true,
    verified: true,
    summary: 'Shipped and verified.',
    how_to_run: 'node scripts/serve.mjs'
  }
  const prevComposer = sdk.host.composer
  const prevAtom = globalThis.__HSW_ATOM.current
  sdk.host.composer = { insertText: () => {}, focus: () => {} }
  globalThis.__HSW_ATOM.current = { expanded: { 'stored-1': true }, tab: { 'stored-1': 'overview' }, scopeId: {}, openSteps: {}, pastSwarm: {} }
  queryHandler = ({ queryKey }) => {
    if (queryKey[1] === 'telemetry') return { data: telemetryFixture, isError: false }
    return { data: closedShippedState, isError: false }
  }
  const closedShippedHtml = renderToStaticMarkup(h(surface, { ctx }))
  sdk.host.composer = prevComposer
  globalThis.__HSW_ATOM.current = prevAtom
  check('v0.35.2: Closed swarm Overview renders ShippedSummaryCard with How to run + Continue / Iterate CTA',
    closedShippedHtml.includes('data-hsw-continue-iterate="1"') &&
      closedShippedHtml.includes('node scripts/serve.mjs') &&
      shippedSrc.includes('data-hsw-continue-iterate'),
    `hasBtn=${closedShippedHtml.includes('data-hsw-continue-iterate="1"')}, hasCmd=${closedShippedHtml.includes('node scripts/serve.mjs')}, hasShipped=${closedShippedHtml.includes('data-hsw-shipped')}, hasOv=${closedShippedHtml.includes('hsw-overview')}, hasErr=${closedShippedHtml.includes('hsw-error-boundary')}, snip=${closedShippedHtml.slice(0, 220)}`
  )

  // v0.35.3 (EL-27): memberStepsCount never masks tool_calls behind api_call_count/calls
  const fmtSrc = readFileSync(join(HERE, '..', 'src', '02-formatters.js'), 'utf8')
  check('v0.35.3 (EL-27): memberStepsCount uses Math.max(steps, toolCalls, calls) so every read/write counts',
    fmtSrc.includes('return Math.max(steps, toolCalls, calls)'),
    '02-formatters.js memberStepsCount still masks tool_calls behind steps/calls'
  )
  const stepCountState = makeState('all')
  stepCountState.members[0] = {
    ...stepCountState.members[0],
    telemetry: { calls: 7, steps: 7, tool_calls: 23, tokens: 12000, cost_usd: 0.05 }
  }
  const stepTeleFixture = {
    ...telemetryFixture,
    by_session: {
      ...(telemetryFixture.by_session || {}),
      [stepCountState.members[0].session]: { calls: 7, steps: 7, tool_calls: 23, proc: 12000, pure: 4000, cached: 8000, out: 500 }
    }
  }
  const prevAtomSteps = globalThis.__HSW_ATOM.current
  globalThis.__HSW_ATOM.current = { expanded: { 'stored-1': true }, tab: { 'stored-1': 'members' }, scopeId: {}, openSteps: {}, pastSwarm: {} }
  queryHandler = ({ queryKey }) => {
    if (queryKey[1] === 'telemetry') return { data: stepTeleFixture, isError: false }
    return { data: stepCountState, isError: false }
  }
  const membersStepsHtml = renderToStaticMarkup(h(surface, { ctx }))
  globalThis.__HSW_ATOM.current = prevAtomSteps
  check('v0.35.3 (EL-27): Members tab displays 23 steps when agent has 7 LLM turns and 23 tool calls',
    membersStepsHtml.includes('23 steps') && !membersStepsHtml.includes('7 steps'),
    `has23=${membersStepsHtml.includes('23 steps')}, has7=${membersStepsHtml.includes('7 steps')}`
  )
}

console.log(failures === 0 ? '\nALL CHECKS PASSED' : `\n${failures} CHECK(S) FAILED`)
process.exit(failures === 0 ? 0 : 1)

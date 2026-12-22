// Focused contract tests for v27 Wave 4C (cockpit perfection):
//   UX-07 root-level notification observation keyed on (root_swarm_id, transition, seq)
//   UX-08 dynamic dir=rtl on the cockpit container
//   UX-10 Settings page: 5 quick controls + schema-driven Advanced Engine Settings
//   OBS-02 monotonic rev / board_head_seq patch ordering
//   OBS-03 responsive breakpoints (<720 / <480) for IDE splits and mobile
//   OBS-06 diff hunk windowing + binary/rename cards
//   OBS-10 React ErrorBoundary around cockpit, tabs, drawers and canvases
//   SIMP-07 IIFE module closures in build.mjs
//
// Runs the REAL bundled plugin.js in Node with the plugin SDK stubbed, so every assertion below is
// made against the shipped artifact. Generated harness files live in the OS temp dir — this test
// leaves nothing behind in the repository.
//
// Run: node desktop-src/tests/wave4c.test.mjs

import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const REPO = join(HERE, '..', '..')
const DESKTOP = join(HERE, '..')
const DESKTOP_OUT = join(REPO, 'desktop')
const SRC = join(DESKTOP, 'src')
const HERMES_HOME =
  process.env.HERMES_HOME ||
  (process.platform === 'win32' && process.env.LOCALAPPDATA ? join(process.env.LOCALAPPDATA, 'hermes') : join(homedir(), '.hermes'))
const APP =
  process.env.HERMES_DESKTOP_NODE_MODULES ||
  join(HERMES_HOME, 'hermes-agent', 'apps', 'desktop', 'node_modules')

if (!existsSync(APP)) {
  console.error(`desktop node_modules not found: ${APP}`)
  console.error("set HERMES_DESKTOP_NODE_MODULES to the app's node_modules directory")
  process.exit(2)
}

const react = await import(pathToFileURL(join(APP, 'react/index.js')).href)
const jsxRuntime = await import(pathToFileURL(join(APP, 'react/jsx-runtime.js')).href)
const { renderToStaticMarkup } = await import(pathToFileURL(join(APP, 'react-dom/server.node.js')).href)
const h = react.createElement

// ── the stub SDK (only what the bundle imports) ─────────────────────────────
const stub = {
  atom: initial => {
    const a = {
      current: initial,
      get() {
        return this.current
      },
      listen() {
        return () => {}
      },
      set(v) {
        this.current = v
      }
    }
    globalThis.__W4C_LAST_ATOM = a
    return a
  },
  useValue: a => a.get(),
  usePluginI18n: () => (key, ...args) => {
    const bundles = globalThis.__W4C_BUNDLES || {}
    const walk = src => key.split('.').reduce((cur, part) => (cur && typeof cur === 'object' ? cur[part] : undefined), src)
    const value = walk(bundles.en) ?? walk(bundles.ar)
    if (typeof value === 'function') return String(value(...args))
    if (typeof value === 'string') return value
    return key
  },
  useComposerSession: () => ({ sessionId: 'rt-viewer', storedSessionId: 'stored-viewer' }),
  useQuery: () => ({ data: globalThis.__W4C_STATE, isError: false }),
  cn: (...parts) => parts.filter(Boolean).join(' '),
  host: { state: { focusedStoredSessionId: { get: () => 'stored-viewer' }, focusedSessionId: { get: () => 'rt-viewer' } } },
  PALETTE_AREA: 'palette',
  KEYBINDS_AREA: 'keybinds',
  StatusDot: p => h('span', { className: 'dot', ...p }),
  PanelList: ({ children }) => h('div', null, children),
  PanelListRow: ({ title }) => h('div', null, title),
  PanelEmpty: ({ title }) => h('div', { className: 'empty' }, title),
  SearchField: () => h('input', { className: 'search' }),
  MessageTextContent: p => h('div', null, String((p && p.text) || '')),
  GlyphSpinner: () => h('span', { className: 'spinner' }),
  DisclosureCaret: () => h('span', { className: 'caret' }),
  CopyButton: () => h('button', { type: 'button' }, 'Copy'),
  QueryClient: class {
    constructor() {
      this._map = new Map()
    }
    getQueryData() {
      return undefined
    }
    setQueryData() {}
    invalidateQueries() {}
  }
}
globalThis.__W4C = { react, sdk: stub }

const stubPath = join(tmpdir(), `hsw-wave4c-sdk-stub-${process.pid}.mjs`)
writeFileSync(
  stubPath,
  [
    'const s = globalThis.__W4C.sdk',
    'export const atom = s.atom',
    'export const useValue = s.useValue',
    'export const usePluginI18n = s.usePluginI18n',
    'export const useComposerSession = s.useComposerSession',
    'export const useQuery = s.useQuery',
    'export const cn = s.cn',
    'export const host = s.host',
    'export const PALETTE_AREA = s.PALETTE_AREA',
    'export const KEYBINDS_AREA = s.KEYBINDS_AREA',
    'export const StatusDot = p => s.StatusDot(p)',
    'export const PanelList = p => s.PanelList(p)',
    'export const PanelListRow = p => s.PanelListRow(p)',
    'export const PanelEmpty = p => s.PanelEmpty(p)',
    'export const SearchField = p => s.SearchField(p)',
    'export const MessageTextContent = p => s.MessageTextContent(p)',
    'export const GlyphSpinner = p => s.GlyphSpinner(p)',
    'export const DisclosureCaret = p => s.DisclosureCaret(p)',
    'export const CopyButton = p => s.CopyButton(p)',
    'export const QueryClient = s.QueryClient'
  ].join('\n')
)

const source = readFileSync(join(DESKTOP_OUT, 'plugin.js'), 'utf8')
const testPath = join(tmpdir(), `hsw-wave4c-plugin-${process.pid}.mjs`)
writeFileSync(
  testPath,
  source
    .replace("from '@hermes/plugin-sdk'", `from '${pathToFileURL(stubPath).href}'`)
    .replace("from 'react'", `from '${pathToFileURL(join(APP, 'react/index.js')).href}'`)
    .replace("from 'react/jsx-runtime'", `from '${pathToFileURL(join(APP, 'react/jsx-runtime.js')).href}'`)
)

const mod = await import(`${pathToFileURL(testPath).href}?t=${Date.now()}`)
const {
  mergeStatePatch,
  compareStatePatchOrder,
  isRtlLocale,
  resolveTextDir,
  rootNotificationKey,
  deriveRootSwarmTransitions,
  observeRootSwarmState,
  flushRootSwarmNotifications,
  resetRootSwarmNotifications,
  splitUnifiedDiff,
  windowDiffHunks,
  isBinaryArtifact,
  artifactRenameInfo,
  SwarmSectionFallback,
  SwarmSection,
  SWARM_QUICK_SETTING_KEYS,
  SWARM_QUICK_SETTING_FALLBACK,
  resolveSwarmSettingsFields,
  coerceSwarmSettingValue,
  SwarmSettingsPage
} = mod

let failures = 0
const check = (name, ok, detail = '') => {
  if (!ok) {
    failures++
    console.log(`FAIL  ${name}${detail ? ' — ' + detail : ''}`)
  } else console.log(`ok    ${name}`)
}

// ── SIMP-07: one IIFE per module ─────────────────────────────────────────────
const moduleCount = readdirSync(SRC).filter(f => f.endsWith('.js') || f.endsWith('.mjs')).length
const wrappers = [...source.matchAll(/const __HSW_MODULE_\d\d = \(\(\) => \{/g)]
check('SIMP-07 every src module is compiled into its own IIFE closure', wrappers.length === moduleCount, `${wrappers.length}/${moduleCount}`)
check(
  'SIMP-07 imports hoist to the prologue and exports re-flatten at the tail',
  source.startsWith('import * as SdkNs') &&
    /export \{ [^}]*mergeStatePatch/.test(source) &&
    /export default __HSW_DEFAULT_EXPORT__\s*$/.test(source.trim())
)
check('SIMP-07 no module leaks a top-level `export const` into the bundle body', !/^export const /m.test(source))

// ── OBS-02: monotonic patch ordering ────────────────────────────────────────
const prevState = { ok: true, root_swarm: { id: 'sw-1' }, status: { closed: false }, board_head_seq: 30, rev: '30', counts: { active: 1 } }
const staleSeq = { rev: '29', data: { board_head_seq: 29, counts: { active: 9 } } }
const staleRev = { rev: '12', data: { counts: { active: 9 } } }
const freshSeq = { rev: '31', data: { board_head_seq: 31, counts: { active: 2 } } }
check('OBS-02 an older board_head_seq patch is classified stale', compareStatePatchOrder(prevState, staleSeq) === 'stale')
check('OBS-02 a stale patch is dropped without rewinding state', mergeStatePatch(prevState, staleSeq) === prevState)
check('OBS-02 an older numeric rev is dropped when the patch carries no sequence', mergeStatePatch(prevState, staleRev) === prevState)
const merged = mergeStatePatch(prevState, freshSeq)
check('OBS-02 a newer patch applies and keeps the sequence monotonic', merged && merged.counts.active === 2 && merged.board_head_seq === 31)
check(
  'OBS-02 a slice-only patch (no sequence) still applies',
  (() => {
    const out = mergeStatePatch(prevState, { rev: '30', data: { members: [{ session: 'a', name: 'a' }] } })
    return Boolean(out && Array.isArray(out.members) && out.members.length === 1)
  })()
)

// ── UX-07: root-level notifications keyed (root, transition, seq) ───────────
resetRootSwarmNotifications()
const emitted = []
const hooks = { emitNotify: e => emitted.push(e), emitPet: text => emitted.push({ pet: text }), t: (key, ...args) => `${key}:${args.join(',')}` }
const swarmState = (id, over = {}) => ({
  board_head_seq: 10,
  ok: true,
  root_swarm: { id, title: `Swarm ${id}` },
  status: { closed: false },
  awaiting: { needs_you: false },
  overview: { summary_progress: { done: 1, total: 3 } },
  ui_prefs: { notify_on_complete: true },
  ...over
})
const firstA = observeRootSwarmState(swarmState('sw-a'), hooks)
const needsA = observeRootSwarmState(swarmState('sw-a', { awaiting: { needs_you: true }, board_head_seq: 11 }), hooks)
const needsADup = observeRootSwarmState(swarmState('sw-a', { awaiting: { needs_you: true }, board_head_seq: 11 }), hooks)
observeRootSwarmState(swarmState('sw-b'), hooks) // the second swarm is already known to the observer
const needsB = observeRootSwarmState(swarmState('sw-b', { awaiting: { needs_you: true }, board_head_seq: 5 }), hooks)
check('UX-07 a first sighting of a swarm never notifies', firstA.length === 0)
check('UX-07 a needs_you transition notifies exactly once', needsA.length === 1 && needsA[0].transition === 'needs_you')
check('UX-07 re-observing the same (root, transition, seq) is deduped', needsADup.length === 0)
check('UX-07 a second live swarm notifies independently of the first', needsB.length === 1 && needsB[0].root === 'sw-b')
check(
  'UX-07 the notification key is exactly (root_swarm_id, transition, seq)',
  rootNotificationKey('sw-a', 'needs_you', 11) === 'sw-a|needs_you|11'
)
const closedA = observeRootSwarmState(swarmState('sw-a', { board_head_seq: 12, status: { closed: true } }), hooks)
check('UX-07 a swarm closing after pending needs_you still reports completion', closedA.length === 1 && closedA[0].transition === 'closed')
check('UX-07 flush is idempotent once a transition was emitted', flushRootSwarmNotifications(hooks).length === 0)
const freshC = observeRootSwarmState(swarmState('sw-c', { awaiting: { needs_you: true }, board_head_seq: 7 }), hooks)
const flushed = flushRootSwarmNotifications(hooks)
check(
  'UX-07 a transition observed while the panel is collapsed is flushed later, exactly once',
  freshC.length === 0 && flushed.length === 1 && flushed[0].root === 'sw-c' && flushRootSwarmNotifications(hooks).length === 0
)
check(
  'UX-07 transitions derive from one root only (no cross-swarm bleed)',
  deriveRootSwarmTransitions({ closed: false, needsYou: false, campState: '', epoch: 0, budgetSt: '' }, { closed: true, needsYou: true, campState: '', epoch: 0, budgetSt: '' }).length === 1
)
resetRootSwarmNotifications()

// ── UX-08: dir=rtl on the cockpit container ────────────────────────────────
const stateFixture = () => ({
  active_scope: { scope_id: 'scope-root', state: 'open', loop_spec: { profile: 'P5' }, label: 'Primary' },
  artifacts: [],
  awaiting: { human_escalations: [], internal_escalations: [], needs_you: false, resolved_decisions: [] },
  campaign: null,
  counts: { active: 1, members: 3, steps: 2, messages: 4, claims: 1, artifacts: 0 },
  files: { all: [], items: [], counts: { all: 0, images: 0, notes: 0, diffs: 0, checks: 0 }, diffs: [], images: [], locks: [], notes: [] },
  members: [
    { display_state: 'working', name: 'backend', role_profile: 'coder', scope_id: 'scope-root', session: 'rt-a', state: 'active' }
  ],
  messages: [],
  ok: true,
  overview: {
    claims_summary: { active: [], deliverables: [], raw_evidence_count: 0 },
    goal: 'Ship the cockpit',
    goal_title: 'Ship the cockpit',
    needs_you: false,
    summary_progress: { active: 1, blocked: 0, done: 1, queued: 0, review: 0, total: 3, waiting: 0 },
    team_preview: [],
    workstreams: []
  },
  root_swarm: { id: 'sw-root', owner: 'rt-viewer', short: 'sw-root' },
  scopes_tree: [{ active_count: 1, depth: 0, label: 'Primary', member_count: 1, scope_id: 'scope-root' }],
  status: { closed: false, run_status: 'running' },
  swarm: { id: 'sw-root', short: 'sw-root' },
  tree_counts: { active: 1, artifacts: 0, claims: 1, members: 3, messages: 4, scopes: 1, steps: 2 },
  ui_prefs: { notify_on_complete: true },
  v: 3,
  viewer: { is_primary: true, session: 'rt-viewer', unread: 0 }
})

const makeCtx = (locale, opts = {}) => {
  const registered = []
  const ctx = {
    i18n: {
      locale,
      onLocaleChange: () => () => {},
      register: bundles => {
        globalThis.__W4C_BUNDLES = bundles
      },
      t: key => key
    },
    onDispose: () => {},
    onEvent: () => () => {},
    register: c => {
      registered.push(c)
      return () => {}
    },
    registerMany: cs => {
      registered.push(...cs)
      return () => {}
    },
    rest: async () => ({ ok: false }),
    socket: () => () => {},
    storage: {
      get: (key, fallback) =>
        key === 'ui.v3'
          ? { expanded: { 'stored-viewer': true }, scopeId: {}, tab: { 'stored-viewer': opts.tab || 'overview' } }
          : key === 'hsw:uiPlacement'
            ? 'composer'
            : fallback,
      set: () => {}
    }
  }
  return { ctx, registered }
}

globalThis.__W4C_STATE = stateFixture()
// First verify default 'sidecar' placement renders the companion pill in composer.top when sidecar isn't mounted.
const sidecarDefaultCtx = {
  ...makeCtx('en').ctx,
  storage: {
    get: (key, fallback) =>
      key === 'ui.v3'
        ? { expanded: { 'stored-viewer': true }, scopeId: {}, tab: { 'stored-viewer': 'overview' } }
        : fallback,
    set: () => {}
  }
}
const sidecarDefaultReg = []
sidecarDefaultCtx.register = c => { sidecarDefaultReg.push(c); return () => {} }
sidecarDefaultCtx.registerMany = cs => { sidecarDefaultReg.push(...cs); return () => {} }
mod.default.register(sidecarDefaultCtx)
const sidecarDefaultRender = renderToStaticMarkup(h(sidecarDefaultReg.find(c => c.area === 'composer.top').render, { ctx: sidecarDefaultCtx }))
check(
  'INV-B4 default sidecar placement does not auto-open empty pane on cold chat (renders companion pill for active room)',
  !sidecarDefaultReg.some(c => c.area === 'panes') && sidecarDefaultRender.includes('data-hsw-companion="sidecar"'),
  JSON.stringify({ panes: sidecarDefaultReg.filter(c => c.area === 'panes').length, top: sidecarDefaultRender.slice(0, 80) })
)

const arRun = makeCtx('ar')
mod.default.register(arRun.ctx)
const arRender = renderToStaticMarkup(h(arRun.registered.find(c => c.area === 'composer.top').render, { ctx: arRun.ctx }))
const enRun = makeCtx('en')
mod.default.register(enRun.ctx)
const enRender = renderToStaticMarkup(h(enRun.registered.find(c => c.area === 'composer.top').render, { ctx: enRun.ctx }))
check('UX-08 an Arabic locale renders dir="rtl" on the cockpit container', /class="hsw-root"[^>]*dir="rtl"/.test(arRender), arRender.slice(0, 160))
check('UX-08 an English locale renders dir="ltr"', /class="hsw-root"[^>]*dir="ltr"/.test(enRender))
check('UX-08 the direction is exposed as data-hsw-dir for styles/tests', arRender.includes('data-hsw-dir="rtl"') && enRender.includes('data-hsw-dir="ltr"'))
check('UX-08 isRtlLocale covers Arabic/Persian/Hebrew and rejects Latin locales', isRtlLocale('ar-SA') && isRtlLocale('fa') && isRtlLocale('he') && !isRtlLocale('en') && !isRtlLocale('de'))
check('UX-08 resolveTextDir normalises locales and explicit dirs', resolveTextDir('ar') === 'rtl' && resolveTextDir('rtl') === 'rtl' && resolveTextDir('en') === 'ltr')
check(
  'UX-08 RTL + responsive + card styles shipped',
  /\[dir="rtl"\] \.hsw-panel/.test(source) &&
    source.includes('@media (max-width: 720px)') &&
    source.includes('@media (max-width: 480px)') &&
    source.includes('.hsw-error-card') &&
    source.includes('.hsw-binary-card') &&
    source.includes('.hsw-settings-row')
)

// ── OBS-10: error boundaries around every region ────────────────────────────
check(
  'OBS-10 the cockpit surface, each tab, drawers and canvases are wrapped',
  arRender.includes('data-hsw-section="cockpit"') &&
    arRender.includes('data-hsw-tab="overview"') &&
    source.includes("id: `tab:${tab}`") &&
    source.includes("'drawer:palette'") &&
    source.includes("'drawer:past'") &&
    source.includes("'drawer:lightbox'") &&
    source.includes("'drawer:studio'") &&
    source.includes("'canvas:graph'")
)
const boundaryCopy = { 'resilience.reloadSection': 'Reload Section', 'resilience.sectionFailed': 'This section could not render.' }
const fallbackHtml = renderToStaticMarkup(
  h(SwarmSectionFallback, { error: new Error('bad payload'), id: 'tab:board', t: k => boundaryCopy[k] || k })
)
check(
  'OBS-10 the recovery card is a real alert with a Reload Section control',
  fallbackHtml.includes('role="alert"') &&
    fallbackHtml.includes('data-hsw-section-error="tab:board"') &&
    fallbackHtml.includes('data-hsw-reload-section="tab:board"') &&
    fallbackHtml.includes('Reload Section') &&
    fallbackHtml.includes('bad payload')
)
const happyHtml = renderToStaticMarkup(h(SwarmSection, { id: 'tab:board', t: k => k, children: h('div', { className: 'fine' }, 'board') }))
check('OBS-10 the boundary is transparent when nothing throws', happyHtml === '<div class="fine">board</div>' && !happyHtml.includes('hsw-error-card'))
check('OBS-10 a boundary resets when its section key changes (tab/swarm switch)', /componentDidUpdate[\s\S]{0,240}resetKey/.test(source))

// ── UX-10: settings page ───────────────────────────────────────────────────
check('UX-10 exactly four quick controls are declared (USD cost cap hidden), in launch order', SWARM_QUICK_SETTING_KEYS.length === 4)
const quickKeys = ['activation_mode', 'profile', 'max_concurrent_children', 'notify_on_complete']
check('UX-10 the quick keys are the four specified engine switches', quickKeys.every(k => SWARM_QUICK_SETTING_KEYS.includes(k)) && SWARM_QUICK_SETTING_KEYS.length === quickKeys.length)

// Parity against the manifest: the bundled offline mirror must never drift from plugin.yaml.
const yaml = readFileSync(join(REPO, 'plugin.yaml'), 'utf8')
const schemaStart = yaml.indexOf('config_schema:')
const schemaEnd = yaml.indexOf('\nui:', schemaStart)
const schemaBlock = yaml.slice(schemaStart, schemaEnd > 0 ? schemaEnd : yaml.length)
/** Minimal line-based reader for `config_schema` (keys are indented two spaces, props four). */
const parseYamlSchema = block => {
  const fields = new Map()
  let cur = null
  let inChoices = false
  for (const line of block.split(/\r?\n/)) {
    const keyMatch = line.match(/^ {2}([a-z_][a-z0-9_]*):\s*$/)
    if (keyMatch) {
      cur = { choices: [], key: keyMatch[1] }
      fields.set(cur.key, cur)
      inChoices = false
      continue
    }
    if (!cur) continue
    if (inChoices) {
      const items = line.replace(/^\s+/, '').replace(/]$/, '').split(',').map(s => s.trim().replace(/^"|"$/g, '')).filter(Boolean)
      cur.choices.push(...items)
      if (/]\s*$/.test(line)) inChoices = false
      continue
    }
    const prop = line.match(/^ {4}([a-z_]+):\s*(.*)$/)
    if (!prop) continue
    const [, name, rawValue] = prop
    const clean = rawValue.trim().replace(/^"(.*)"$/g, '$1').trim()
    if (name === 'choices') {
      if (rawValue.trim().startsWith('[')) {
        const inline = rawValue.trim().replace(/^\[/, '').replace(/\]$/, '')
        cur.choices.push(...inline.split(',').map(s => s.trim().replace(/^"|"$/g, '')).filter(Boolean))
        if (!rawValue.trim().endsWith(']')) inChoices = true
      } else {
        inChoices = true
      }
      continue
    }
    cur[name] = clean
  }
  for (const field of fields.values()) {
    if (field.default !== undefined) {
      const raw = String(field.default)
      field.value = raw === 'true' ? true : raw === 'false' ? false : raw !== '' && !Number.isNaN(Number(raw)) ? Number(raw) : raw
    }
  }
  return fields
}
const yamlFields = parseYamlSchema(schemaBlock)
const yamlKeys = [...yamlFields.keys()]
const yamlField = key => yamlFields.get(key) || null
const parity = quickKeys.map(key => {
  const manifest = yamlField(key)
  const mirror = SWARM_QUICK_SETTING_FALLBACK[key]
  if (!manifest || !mirror) return { key, ok: false, why: 'missing' }
  const typeOk = (manifest.type === 'integer' ? 'number' : manifest.type) === (mirror.type === 'enum' ? 'string' : mirror.type)
  const choicesOk = JSON.stringify(manifest.choices) === JSON.stringify(mirror.choices || [])
  const defaultOk = String(manifest.value) === String(mirror.default)
  const copyOk = manifest.label === mirror.label && manifest.description === mirror.description
  return { key, ok: typeOk && choicesOk && defaultOk && copyOk, why: `${typeOk}/${choicesOk}/${defaultOk}/${copyOk}` }
})
check('UX-10 the offline quick-settings mirror matches plugin.yaml (type/choices/default/label/description)', parity.every(p => p.ok), JSON.stringify(parity.filter(p => !p.ok)))

const fullSchema = yamlKeys.map(key => {
  const manifest = yamlField(key) || {}
  const mirror = SWARM_QUICK_SETTING_FALLBACK[key]
  return {
    choices: manifest.choices,
    default: manifest.value,
    description: manifest.description,
    key,
    label: manifest.label,
    type: manifest.type,
    value: manifest.value !== undefined ? manifest.value : mirror && mirror.default
  }
})
const groups = resolveSwarmSettingsFields(fullSchema)
const hiddenUsdKeys = ['max_cost_usd_default', 'confirm_above_usd']
check(
  'UX-10 the quick group renders 4 controls and hides deprecated USD cost-cap keys from Settings',
  groups.quick.length === 4 &&
    groups.advanced.length === yamlKeys.length - 4 - hiddenUsdKeys.length &&
    hiddenUsdKeys.every(k => !groups.quick.some(f => f.key === k) && !groups.advanced.some(f => f.key === k)),
  `${groups.quick.length}/${groups.advanced.length}`
)
check('UX-10 the four quick controls keep launch order', groups.quick.map(f => f.key).join(',') === quickKeys.join(','))
check('UX-10 no advanced key is also a quick key', groups.advanced.every(f => !quickKeys.includes(f.key)))
check(
  'UX-10 enum/number/boolean values coerce and validate',
  coerceSwarmSettingValue({ choices: ['a', 'b'], key: 'k', type: 'enum' }, 'a').value === 'a' &&
    coerceSwarmSettingValue({ choices: ['a', 'b'], key: 'k', type: 'enum' }, 'z').ok === false &&
    coerceSwarmSettingValue({ key: 'n', min: 0, type: 'number' }, '12').value === 12 &&
    coerceSwarmSettingValue({ key: 'n', type: 'number' }, 'abc').ok === false &&
    coerceSwarmSettingValue({ key: 'n', min: 2, type: 'number' }, '1').ok === false &&
    coerceSwarmSettingValue({ key: 'b', type: 'boolean' }, 'true').value === true &&
    coerceSwarmSettingValue({ key: 'b', type: 'boolean' }, 'false').value === false
)
const settingsCtx = { i18n: { t: k => k }, storage: { get: (k, d) => d, set: () => {} } }
const settingsHtml = renderToStaticMarkup(h(SwarmSettingsPage, { ctx: settingsCtx }))
check(
  'UX-10 the settings page renders all five quick controls plus collapsed Team & Quality and Expert tiers',
  settingsHtml.includes('data-hsw-settings="root"') &&
    quickKeys.every(k => settingsHtml.includes(`id="hsw-quick-${k}`) && settingsHtml.includes(`data-hsw-setting="${k}"`)) &&
    /<details[^>]*data-hsw-settings-tier="team-quality"[^>]*>/.test(settingsHtml) &&
    !/<details[^>]*data-hsw-settings-tier="team-quality"[^>]*\bopen\b/.test(settingsHtml) &&
    /<details[^>]*data-hsw-settings-tier="expert"[^>]*>/.test(settingsHtml) &&
    !/<details[^>]*data-hsw-settings-tier="expert"[^>]*\bopen\b/.test(settingsHtml)
)
check(
  'UI7-03 the settings page renders all ten Limits & Autonomy controls with 0 = unlimited labels',
  settingsHtml.includes('data-hsw-settings-limits="root"') &&
    [
      'max_scope_tokens_default',
      'scope_max_uncached_tokens_default',
      'launch_tokens_per_seat',
      'budget_freeze_action',
      'proactive_suggestions',
      'preflight_cap_ms',
      'max_step_turns',
      'verifier_green_max_tool_calls',
      'verifier_red_max_tool_calls',
      'maker_hard_max_tool_calls'
    ].every(
      k => settingsHtml.includes(`id="hsw-limit-${k}`) && settingsHtml.includes(`data-hsw-setting="${k}"`)
    ) &&
    settingsHtml.includes('0 = unlimited')
)
check(
  'UX-10 the page never renders a native <select> and offers Save/Reset controls',
  !/<select/i.test(settingsHtml) && settingsHtml.includes('data-hsw-settings-save="clean"') && settingsHtml.includes('Reset')
)
check(
  'UX-10 an unreachable gateway shows a loading/offline notice instead of a blank page',
  /data-hsw-settings-notice="(pending|offline)"[^>]*>[^<]+</.test(settingsHtml)
)
check('UX-10 the page is registered through ctx.registerSettingsPage with a real component', source.includes('jsx(SwarmSettingsPage, { ctx })'))

// ── OBS-06: diff windowing + binary/rename cards ───────────────────────────
const smallDiff = ['diff --git a/x.txt b/x.txt', '--- a/x.txt', '+++ b/x.txt', '@@ -1,2 +1,2 @@', '-old', '+new', ' ctx'].join('\n')
const smallWindow = windowDiffHunks(smallDiff)
check('OBS-06 an ordinary diff is not windowed (renders byte-identically to before)', smallWindow.windowed === false && smallWindow.hunks.length === 1)
const bigLines = ['diff --git a/big.ts b/big.ts', '--- a/big.ts', '+++ b/big.ts']
for (let i = 0; i < 6; i++) {
  bigLines.push(`@@ -${i * 10},20 +${i * 10},20 @@`)
  for (let j = 0; j < 80; j++) bigLines.push(`+line ${i}-${j}`)
}
const bigWindow = windowDiffHunks(bigLines.join('\n'))
check(
  'OBS-06 a pathological diff is windowed to 3 hunks with hidden counts',
  bigWindow.windowed === true && bigWindow.hunks.length === 3 && bigWindow.hiddenHunks === 3 && bigWindow.hiddenLines > 0,
  JSON.stringify({ hiddenHunks: bigWindow.hiddenHunks, hiddenLines: bigWindow.hiddenLines, hunks: bigWindow.hunks.length })
)
check('OBS-06 windowing preserves the diff preamble (file headers)', bigWindow.meta.length === 3 && bigWindow.meta[0].startsWith('diff --git'))
check('OBS-06 splitUnifiedDiff separates preamble from hunks', splitUnifiedDiff(bigLines.join('\n')).hunks.length === 6)
check(
  'OBS-06 binary artifacts are classified without touching text/diffs',
  isBinaryArtifact({ name: 'shot.png' }) === false &&
    isBinaryArtifact({ name: 'release.zip' }) === true &&
    isBinaryArtifact({ name: 'spec.pdf' }) === true &&
    isBinaryArtifact({ is_binary: true, name: 'blob' }) === true &&
    isBinaryArtifact({ name: 'src/app.py' }) === false &&
    isBinaryArtifact({ kind: 'diff', name: 'x.diff' }) === false
)
check(
  'OBS-06 renames expose both paths, plain files do not',
  (() => {
    const r = artifactRenameInfo({ meta: { similarity: 94 }, name: 'src/new.ts', old_path: 'src/old.ts' })
    return r && r.from === 'src/old.ts' && r.to === 'src/new.ts' && artifactRenameInfo({ name: 'src/keep.ts' }) === null
  })()
)
check(
  'OBS-06 the Files tab renders binary and rename cards with their own markup',
  source.includes("'hsw-binary-card'") && source.includes("'hsw-rename-card'") && source.includes('data-hsw-binary') && source.includes('data-hsw-rename')
)

console.log(failures === 0 ? '\nALL WAVE 4C CHECKS PASSED' : `\n${failures} WAVE 4C CHECK(S) FAILED`)
process.exit(failures === 0 ? 0 : 1)

#!/usr/bin/env node
/**
 * SDK-purity, Mascot/WAAPI/Gamification & SSR contract harness for hermes-swarm desktop/plugin.js.
 *
 * Verifies:
 *   1. Bundle size < 500 KB raw (reports exact raw + gzip + brotli bytes) and imports ONLY
 *      `@hermes/plugin-sdk` and `react`.
 *   2. Zero forbidden constructs (`eval`, `new Function`, `localStorage`, `EventSource`,
 *      `SdkNs.revealPath`, `SdkNs.$portalShell`, `window.hermesDesktop`, `<script>`, `#hex`, etc.).
 *   3. Clean registration with stubbed `ctx` (uses `ctx.storage`, never auto-opens Sidecar).
 *   4. SSR render of idle state (renders empty in composer band).
 *   5. SSR render of all 4 Track M6 badges + Circuit-Breaker alert banners (402, 429, merge conflict).
 *   6. Mascot 64x64 crispEdges SVG render across states (`thinking`, `writing`, `celebrating`,
 *      `error`/`402`/`429`/`conflict`), GPU-only WAAPI choreography, and `prefers-reduced-motion` guard.
 *   7. Gamification mechanics: `+N steps` & `+N tok` delta pop-ups, XP/level/rank progression,
 *      streaks, achievement badges, wave completion celebration, and `"Full" | "Compact" | "Minimal"`
 *      persistence via `ctx.storage`.
 *   8. Bounded initial pagination (40 workers -> 12 initial rows) AND 36-worker Pyramid stress test
 *      (4 Leads + 32 Leaf Workers) with <= 12 live animated mascots for 60 FPS ergonomics.
 *   9. Writes temporary rewritten modules strictly under `os.tmpdir()` and cleans up in `finally`.
 *
 * Run: node desktop-src/surface.test.mjs
 */
import assert from 'node:assert/strict'
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { brotliCompressSync, gzipSync } from 'node:zlib'

const HERE = dirname(fileURLToPath(import.meta.url))
const BUNDLE_PATH = process.argv[2] || join(HERE, '..', 'desktop', 'plugin.js')
const HERMES_HOME =
  process.env.HERMES_HOME ||
  (process.platform === 'win32' && process.env.LOCALAPPDATA
    ? join(process.env.LOCALAPPDATA, 'hermes')
    : join(homedir(), '.hermes'))
const APP_NODE_MODULES =
  process.env.HERMES_DESKTOP_NODE_MODULES ||
  join(HERMES_HOME, 'hermes-agent', 'apps', 'desktop', 'node_modules')

if (!existsSync(BUNDLE_PATH)) {
  console.error(`[surface.test.mjs] Bundle not found: ${BUNDLE_PATH}`)
  process.exit(2)
}
if (!existsSync(APP_NODE_MODULES)) {
  console.error(`[surface.test.mjs] React node_modules not found: ${APP_NODE_MODULES}`)
  console.error('Set HERMES_DESKTOP_NODE_MODULES to a directory containing react and react-dom.')
  process.exit(2)
}

const bundleRaw = readFileSync(BUNDLE_PATH, 'utf8')
const bundleBuf = Buffer.from(bundleRaw, 'utf8')
const bundleBytes = bundleBuf.length
const gzipBytes = gzipSync(bundleBuf).length
const brotliBytes = brotliCompressSync(bundleBuf).length

// ── 1. Static bundle size (< 500 KB), import allowlist & forbidden-pattern audit ──
assert.ok(bundleBytes < 500 * 1024, `Expected bundle < 500 KB, got ${bundleBytes} bytes`)

const importSpecs = [...bundleRaw.matchAll(/^import\s+.+\s+from\s+['"]([^'"]+)['"]/gm)].map(m => m[1])
assert.ok(importSpecs.length >= 2, `Expected @hermes/plugin-sdk and react imports, found: ${importSpecs.join(', ')}`)
for (const spec of importSpecs) {
  assert.ok(
    spec === '@hermes/plugin-sdk' || spec === 'react',
    `Forbidden bundle import specifier: ${spec}`
  )
}

const stripComments = src =>
  src.replace(
    /("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`)|\/\*[\s\S]*?\*\/|(?<![:\w])\/\/[^\n]*/g,
    (m, str) => str || '\n'.repeat((m.match(/\n/g) || []).length)
  )
const stripped = stripComments(bundleRaw)

const FORBIDDEN_PATTERNS = [
  ['eval(', /(?<![\w$.])eval\(/],
  ['new Function(', /\bnew\s+Function\(/],
  ['dynamic import()', /\bimport\s*\(/],
  ['localStorage', /\blocalStorage\b/],
  ['EventSource', /\bEventSource\b/],
  ['SdkNs.revealPath', /\bSdkNs\.revealPath\b/],
  ['SdkNs.openPath', /\bSdkNs\.openPath\b/],
  ['SdkNs.$portalShell', /\bSdkNs\.\$portalShell\b/],
  ['hermesDesktop', /\bhermesDesktop\b/],
  ['<script>', /createElement\(\s*['"]script['"]\s*\)|<script\b/i],
  ['--ui-bg-input', /--ui-bg-input/],
  ['native <select>', /\bcreateElement\(\s*['"]select['"]|<select[\s>]/i],
  ['app DOM selector', /\[data-(?:slot|tour|sidebar|testid|tree-|pane-host|titlebar-cluster)/],
  ['#hex literal', /#[0-9a-fA-F]{3,8}\b/]
]
for (const [label, re] of FORBIDDEN_PATTERNS) {
  assert.ok(!re.test(stripped), `Bundle contains forbidden pattern: ${label}`)
}

// Verify Dark/Light themes, reduced-motion guard, and zero-overflow high-scale CSS tokens
assert.ok(bundleRaw.includes('color-scheme:dark'), 'Missing dark theme CSS tokens')
assert.ok(bundleRaw.includes('color-scheme:light'), 'Missing light theme CSS tokens')
assert.ok(bundleRaw.includes('[data-hermes-mode="light"]'), 'Light-mode selector must include [data-hermes-mode="light"]')
assert.ok(bundleRaw.includes(':root:not(.dark)'), 'Light-mode selector must include :root:not(.dark)')
assert.ok(!bundleRaw.includes('[data-theme="light"]'), 'Must not rely on nonexistent [data-theme="light"] selector')
assert.ok(!/\.theme-light\b/.test(bundleRaw), 'Must not rely on nonexistent .theme-light selector')
assert.ok(!/\.hsw-dot\{[^}]*background\s*:/.test(bundleRaw), 'Must not declare unlayered .hsw-dot { background: ... } override')
assert.ok(!/\.hsw-studio-dialog\{[^}]*overflow\s*:\s*hidden/.test(bundleRaw), 'DialogContent class .hsw-studio-dialog must not set unlayered overflow:hidden')
assert.ok(!/\.hsw-studio-dialog\{[^}]*max-height\s*:\s*(?:8[6-9]|9\d|100)vh/.test(bundleRaw), 'DialogContent class .hsw-studio-dialog must not exceed 85vh max-height')
assert.ok(bundleRaw.includes('prefers-reduced-motion: reduce'), 'Missing CSS prefers-reduced-motion media query')
assert.ok(bundleRaw.includes('overflow-x:hidden'), 'Missing horizontal overflow protection for large rosters')
assert.ok(bundleRaw.includes('content-visibility:auto'), 'Missing content-visibility optimization for 36-worker grid')

// ── 2. Load React & rewritten bundle inside os.tmpdir() ─────────────────────
const react = await import(pathToFileURL(join(APP_NODE_MODULES, 'react', 'index.js')).href)
const { renderToStaticMarkup } = await import(
  pathToFileURL(join(APP_NODE_MODULES, 'react-dom', 'server.node.js')).href
)
const h = react.createElement

let activeQueryData = { no_room: true }
let hostLocale = 'en'
const i18nBundles = {}
const resolveI18n = (locale, key, args = []) => {
  const lookup = bundle =>
    String(key || '')
      .split('.')
      .reduce((acc, part) => (acc && typeof acc === 'object' ? acc[part] : undefined), bundle)
  const val = lookup(i18nBundles[locale]) ?? lookup(i18nBundles.en)
  if (typeof val === 'function') return String(val(...args))
  if (typeof val === 'string') return val
  return key
}
const workspaceOpens = []
const lruInstances = []
let lastConfirmDialogProps = null
let lastDisclosureCaretProps = null
let lastSegmentedControlProps = null
let lastCopyButtonProps = null

class StubLruCache {
  constructor(max) {
    this.max = max
    this.entries = new Map()
    lruInstances.push(this)
  }
  get size() {
    return this.entries.size
  }
  get(key) {
    const val = this.entries.get(key)
    if (val === undefined) return undefined
    this.entries.delete(key)
    this.entries.set(key, val)
    return val
  }
  has(key) {
    return this.entries.has(key)
  }
  set(key, val) {
    if (this.entries.has(key)) this.entries.delete(key)
    else if (this.entries.size >= this.max) {
      const oldest = this.entries.keys().next().value
      if (oldest !== undefined) this.entries.delete(oldest)
    }
    this.entries.set(key, val)
  }
  delete(key) {
    return this.entries.delete(key)
  }
  keys() {
    return this.entries.keys()
  }
}

const stubErrorPageText = error => {
  const raw = error instanceof Error ? error.message : typeof error === 'string' ? error : ''
  const msg = raw.replace(/^Error invoking remote method '[^']+': Error: /, '')
  const status = /^(\d{3}):\s*/.exec(msg)
  const body = status ? msg.slice(status[0].length) : msg
  if (!/^\s*<(?:!doctype\s+html|html|head|body|title)[\s>]/i.test(body)) return null
  return status ? `The server returned an error page (HTTP ${Number(status[1])}).` : 'The server returned an error page.'
}

const sdkStub = {
  atom: initial => {
    let cur = initial
    const listeners = new Set()
    return {
      get: () => cur,
      set: next => {
        cur = next
        for (const fn of listeners) fn(cur)
      },
      listen: fn => {
        listeners.add(fn)
        return () => listeners.delete(fn)
      }
    }
  },
  useValue: store => store.get(),
  useI18n: () => ({ locale: hostLocale }),
  usePluginI18n: () => (key, ...args) => resolveI18n(hostLocale, key, args),
  useComposerSession: () => ({ sessionId: 'sess-1', storedSessionId: 'stored-1' }),
  useQuery: opts => {
    if (!opts.enabled) return { data: undefined, isError: false, isLoading: false }
    return { data: activeQueryData, isError: false, isLoading: false, refetch: () => {} }
  },
  cn: (...parts) => parts.filter(Boolean).join(' '),
  compactNumber: n => (n >= 1000 ? `${(n / 1000).toFixed(1).replace(/\.0$/, '')}k` : String(n)),
  queryClient: { invalidateQueries: () => {} },
  host: {
    state: {
      focusedStoredSessionId: { get: () => 'stored-1' },
      focusedSessionId: { get: () => 'sess-1' }
    },
    openWorkspace: (id, opts) => {
      workspaceOpens.push({ id, opts })
      return () => {}
    }
  },
  PALETTE_AREA: 'palette',
  KEYBINDS_AREA: 'keybinds',
  STATUSBAR_AREAS: { left: 'statusBar.left', right: 'statusBar.right' },
  COMPOSER_AREAS: { top: 'composer.top' },
  KANBAN_CARD_AREAS: { badges: 'kanban.card.badges' },
  PANES_AREA: 'panes',
  StatusDot: ({ tone, className }) => {
    const allowed = new Set(['good', 'muted', 'warn', 'bad'])
    if (!allowed.has(tone)) {
      throw new Error(`Invalid StatusDot tone "${tone}" (allowed: good|muted|warn|bad)`)
    }
    return h('span', { className: `dot-${tone} ${className || ''}`.trim(), 'data-tone': tone })
  },
  PanelEmpty: ({ title, description }) => h('div', { className: 'sdk-empty' }, title, description),
  LruCache: StubLruCache,
  errorPageText: stubErrorPageText,
  DisclosureCaret: ({ open, instant, className, ...props }) => {
    lastDisclosureCaretProps = { open, instant, className }
    return h('span', {
      ...props,
      className: `sdk-disclosure-caret ${className || ''}`.trim(),
      'data-sdk-disclosure-caret': open ? 'open' : 'closed',
      'data-sdk-caret-instant': instant ? '1' : '0'
    })
  },
  SegmentedControl: ({ options, value, onChange, sizing = 'equal', disabled = false, className }) => {
    lastSegmentedControlProps = { options, value, onChange, sizing, disabled }
    return h(
      'div',
      {
        className: `sdk-segmented ${className || ''}`.trim(),
        'data-sdk-segmented-control': sizing,
        'data-sdk-segmented-value': value
      },
      (options || []).map(opt =>
        h(
          'button',
          {
            key: opt.id,
            type: 'button',
            disabled,
            'aria-pressed': value === opt.id,
            onClick: () => onChange && onChange(opt.id)
          },
          opt.label
        )
      )
    )
  },
  Dialog: ({ open, children }) =>
    open ? h('div', { 'data-sdk-dialog': 'open', role: 'dialog', 'aria-modal': 'true' }, children) : null,
  DialogContent: ({ className, bodyClassName, children, fitContent, showCloseButton, dir, ...props }) =>
    h(
      'div',
      { 'data-sdk-dialog-portal': '1' },
      h(
        'div',
        {
          ...props,
          dir,
          className: `sdk-dialog-content ${className || ''}`.trim(),
          'data-sdk-dialog-content': fitContent ? 'fit' : 'default',
          'data-sdk-dialog-close-btn': showCloseButton === false ? '0' : '1'
        },
        h('div', { className: `sdk-dialog-body ${bodyClassName || ''}`.trim(), 'data-sdk-dialog-body': '1' }, children)
      )
    ),
  DialogHeader: ({ className, children, ...props }) =>
    h('div', { ...props, className: `sdk-dialog-header ${className || ''}`.trim(), 'data-sdk-dialog-header': '1' }, children),
  DialogTitle: ({ className, children, ...props }) =>
    h('h2', { ...props, className: `sdk-dialog-title ${className || ''}`.trim(), 'data-sdk-dialog-title': '1' }, children),
  ConfirmDialog: props => {
    lastConfirmDialogProps = props
    if (!props || !props.open) return null
    return h(
      'div',
      {
        'data-sdk-confirm-dialog': props.destructive ? 'destructive' : 'default',
        role: 'alertdialog'
      },
      h('h2', null, props.title),
      props.description ? h('p', null, props.description) : null,
      h('button', { type: 'button', onClick: props.onClose }, props.cancelLabel || 'Cancel'),
      h('button', { type: 'button', onClick: props.onConfirm }, props.confirmLabel || 'Confirm')
    )
  },
  LogView: ({ className, children, ...props }) =>
    h(
      'div',
      {
        ...props,
        className: `sdk-log-view ${className || ''}`.trim(),
        'data-sdk-log-view': '1',
        'data-selectable-text': 'true'
      },
      children
    ),
  CopyButton: props => {
    lastCopyButtonProps = props
    return h(
      'button',
      {
        type: 'button',
        'data-sdk-copy-button': props.appearance || 'button',
        'data-sdk-copy-size': props.buttonSize || 'default',
        'aria-label': 'Copy'
      },
      props.children || 'Copy'
    )
  },
  ErrorState: ({ title, description, icon, className, children }) =>
    h(
      'div',
      { className: `sdk-error-state ${className || ''}`.trim(), 'data-sdk-error-state': '1' },
      icon || h('span', { 'data-sdk-error-icon': '1' }, '!'),
      h('h2', null, title),
      description ? h('p', null, description) : null,
      children ? h('div', { className: 'sdk-error-actions' }, children) : null
    )
}

globalThis.__HSW_V1_TEST__ = { sdk: sdkStub, react }

const tempDir = mkdtempSync(join(tmpdir(), 'hermes-swarm-surface-'))
try {
  const stubFile = join(tempDir, 'sdk-stub.mjs')
  const reactShimFile = join(tempDir, 'react-shim.mjs')
  const pluginUnderTestFile = join(tempDir, 'plugin-under-test.mjs')

  writeFileSync(
    stubFile,
    Object.keys(sdkStub)
      .map(k => `export const ${k} = globalThis.__HSW_V1_TEST__.sdk.${k}`)
      .join('\n') + '\n',
    'utf8'
  )

  const reactNamed = [
    'Component',
    'createContext',
    'createElement',
    'memo',
    'useCallback',
    'useContext',
    'useEffect',
    'useMemo',
    'useRef',
    'useState',
    'useSyncExternalStore'
  ]
  writeFileSync(
    reactShimFile,
    reactNamed
      .map(k =>
        k === 'useState'
          ? `export const useState = (...args) => (globalThis.__HSW_V1_TEST__.useStateOverride ? globalThis.__HSW_V1_TEST__.useStateOverride(...args) : globalThis.__HSW_V1_TEST__.react.useState(...args))`
          : `export const ${k} = globalThis.__HSW_V1_TEST__.react.${k}`
      )
      .join('\n') + '\nexport default globalThis.__HSW_V1_TEST__.react\n',
    'utf8'
  )

  const rewritten = bundleRaw
    .replaceAll("'@hermes/plugin-sdk'", JSON.stringify(pathToFileURL(stubFile).href))
    .replaceAll('"@hermes/plugin-sdk"', JSON.stringify(pathToFileURL(stubFile).href))
    .replaceAll("'react'", JSON.stringify(pathToFileURL(reactShimFile).href))
    .replaceAll('"react"', JSON.stringify(pathToFileURL(reactShimFile).href))
  writeFileSync(pluginUnderTestFile, rewritten, 'utf8')

  const mod = await import(pathToFileURL(pluginUnderTestFile).href)
  const plugin = mod.default
  assert.equal(plugin.id, 'hermes-swarm')
  assert.equal(typeof plugin.register, 'function')

  // ── 3. Registration contract check ────────────────────────────────────────
  const registered = []
  const settingsPages = []
  const storageMap = new Map()
  const disposers = []
  const makeCtx = () => ({
    register: item => {
      registered.push(item)
      return () => {}
    },
    registerMany: items => {
      registered.push(...items)
      return () => {}
    },
    registerSettingsPage: page => {
      settingsPages.push(page)
      return () => {}
    },
    onDispose: fn => disposers.push(fn),
    onEvent: () => () => {},
    rest: async () => activeQueryData,
    i18n: {
      register: bundles => {
        Object.assign(i18nBundles, bundles || {})
        return () => {}
      },
      t: (key, ...args) => resolveI18n(hostLocale, key, args)
    },
    storage: {
      get: (k, fb) => (storageMap.has(k) ? storageMap.get(k) : fb),
      set: (k, v) => storageMap.set(k, v),
      remove: k => storageMap.delete(k)
    }
  })

  const ctx = makeCtx()
  plugin.register(ctx)
  const areas = new Set(registered.map(r => r.area))
  assert.ok(areas.has('composer.top'), 'Missing composer.top registration')
  assert.ok(areas.has('statusBar.right'), 'Missing statusBar.right registration')
  assert.ok(areas.has('palette'), 'Missing palette registration')
  assert.ok(areas.has('keybinds'), 'Missing keybinds registration')
  assert.ok(!areas.has('kanban.card.badges'), 'Dead kanban.card.badges registration must be removed')
  const frozenCard = Object.freeze({ id: 'c1', status: 'todo', tenant: 't1', assignee: 'a1' })
  for (const reg of registered.filter(r => r.area === 'kanban.card.badges')) {
    const res = reg.data && reg.data.decorate ? reg.data.decorate(frozenCard) : null
    assert.ok(res === null || (typeof res === 'object' && res.label))
  }
  assert.equal(settingsPages.length, 1, 'Expected 1 settings page registration')
  assert.equal(workspaceOpens.length, 0, 'Must NOT auto-open sidecar on cold registration')

  const composerSurface = registered.find(r => r.area === 'composer.top')
  const statusBarSurface = registered.find(r => r.area === 'statusBar.right')

  // ── 4. Idle / no-room state & /state?session_id=<id> transport contract ───
  const requestedPaths = []
  const transportCtx = {
    rest: async path => {
      requestedPaths.push(path)
      return {
        ok: true,
        api_version: 1,
        plugin_version: '1.0.0',
        run: null,
        scaling: { active_workers: 0, max_concurrent_children: 10, mode: 'flat', tier_count: 1, leads: 0, workers_per_lead: 0, source: 'hermes_default' },
        workspace: { mode: 'non_git_workspace', configured_mode: 'auto', root: '', is_git_repo: false, conflicts: [], scope_healthy: true },
        workers: [],
        telemetry: { cache_hit_pct: 0.0, yield_tokens_saved: 0, prompt_tokens: 0, cached_tokens: 0, completion_tokens: 0, total_cost_usd: 0.0, prefix_sha256: '', prefix_invariant: true },
        circuit_breaker: { tripped: false, category: '', reason: '', retry_after_s: 0.0, adaptive_concurrency: 10 }
      }
    }
  }
  const emptyApiState = await mod.fetchSwarmState(transportCtx, 'idle-chat 42')
  assert.equal(requestedPaths[0], '/state?session_id=idle-chat%2042')
  assert.equal(mod.normalizeSwarmState(emptyApiState).hasRun, false)

  activeQueryData = emptyApiState
  assert.equal(renderToStaticMarkup(composerSurface.render()), '', 'Composer band must render nothing on idle state')
  activeQueryData = { no_room: true }
  assert.equal(renderToStaticMarkup(composerSurface.render()), '', 'Composer band must render nothing on no_room')

  // ── 5. SSR render: Flat + Git Worktree + advanced-delegation & standalone ─
  const flatState = {
    run: { id: 'run-flat-01', goal: 'Build parser module', status: 'running', completed_packets: 2, total_packets: 4 },
    scaling: { active_workers: 4, max_concurrent_children: 10, mode: 'flat' },
    workspace: { mode: 'git_worktree', conflicts: 0, scope_healthy: true },
    workers: [
      { id: 'worker-1', role: 'builder', status: 'running', route: 'fast', model: 'claude-sonnet-4-5', provider: 'anthropic', tokens_saved: 14200, steps: 5 },
      { id: 'worker-2', role: 'reviewer', status: 'completed', route: null, model: 'gpt-5', provider: 'openai', tokens_saved: 8400, steps: 3 }
    ],
    telemetry: { cache_hit_pct: 94.5, yield_tokens_saved: 48600, cached_tokens: 18000 },
    circuit_breaker: { tripped: false, category: null, reason: null, retry_after_s: null }
  }
  activeQueryData = flatState

  const bandHtml = renderToStaticMarkup(composerSurface.render())
  assert.ok(bandHtml.includes('4 / 10 workers'), 'Missing Concurrency badge')
  assert.ok(bandHtml.includes('Flat'), 'Missing Flat topology badge')
  assert.ok(bandHtml.includes('Git Worktree'), 'Missing Git Worktree badge')
  assert.ok(bandHtml.includes('Healthy'), 'Missing Healthy workspace indicator')
  assert.ok(bandHtml.includes('Cache 94.5%'), 'Missing Cache hit indicator')
  assert.ok(bandHtml.includes('Yield saved 48.6k tok'), 'Missing Yield tokens saved indicator')
  assert.ok(bandHtml.includes('viewBox="0 0 64 64"'), 'Composer band missing 64x64 pixel-art mascot in Full mode')

  const cockpitHtml = renderToStaticMarkup(
    h(mod.SwarmCockpitPanel, { ctx, sessionKey: 'stored-1', state: mod.normalizeSwarmState(flatState) })
  )
  assert.ok(cockpitHtml.includes('data-hsw-badge="scaling-topology"'))
  assert.ok(cockpitHtml.includes('data-hsw-badge="workspace-mode"'))
  assert.ok(cockpitHtml.includes('data-hsw-badge="worker-route"'))
  assert.ok(cockpitHtml.includes('data-hsw-badge="cache-efficiency"'))
  assert.ok(cockpitHtml.includes('fast'))
  assert.ok(cockpitHtml.includes('claude-sonnet-4-5'))
  assert.ok(cockpitHtml.includes('anthropic'))
  assert.ok(cockpitHtml.includes('Default'))
  assert.ok(cockpitHtml.includes('gpt-5'))
  assert.ok(!cockpitHtml.includes('data-hsw-badge="circuit-breaker"'))

  const sbHtml = renderToStaticMarkup(statusBarSurface.render())
  assert.ok(sbHtml.includes('Hermes Swarm 4/10'))

  // ── 6. Real dashboard/plugin_api.py JSON shape & 402/429/conflict breakers ─
  const livePluginApiState = {
    ok: true,
    api_version: 1,
    plugin_version: '1.0.0',
    run: {
      run_id: 'run-live-402',
      session_id: 'stored-1',
      goal: 'Synthesize corpus',
      status: 'paused',
      packet_count: 24,
      completed_packets: 12,
      failed_packets: 1
    },
    scaling: { active_workers: 16, max_concurrent_children: 24, mode: 'pyramid', tier_count: 3, leads: 4, workers_per_lead: 4 },
    workspace: {
      mode: 'non_git_workspace',
      conflicts: [{ worker_id: 'w1', files: ['notes/summary.md'] }, { worker_id: 'w2', files: ['notes/summary.md'] }],
      scope_healthy: false
    },
    workers: [
      { id: 'lead-1', packet_id: 'pkt-1', role: 'lead', status: 'paused', route: 'deep', backend: 'model_map', model: 'deepseek-reasoner', provider: 'deepseek', fallback_activated: true, refused: false, tokens_saved: 31000 },
      { id: 'worker-2', packet_id: 'pkt-2', role: 'researcher', status: 'refused', route: 'restricted', backend: 'profile_routes', model: 'gpt-5', provider: 'openai', fallback_activated: false, refused: true, tokens_saved: 1500 },
      { id: 'worker-3', packet_id: 'pkt-3', role: 'reviewer', status: 'dispatched', route: { label: 'nested-route', backend: 'model_map', fallback_activated: true, refused: false }, model: 'claude-sonnet-4-5', provider: 'anthropic', tokens_saved: 4000 }
    ],
    telemetry: { cache_hit_pct: 88, yield_tokens_saved: 120000, prompt_tokens: 100000, cached_tokens: 88000 },
    circuit_breaker: { tripped: true, category: 'billing_or_auth', reason: 'HTTP 402: Insufficient quota on provider account.', retry_after_s: 0.0 }
  }
  const normalizedLive = mod.normalizeSwarmState(livePluginApiState)
  assert.equal(normalizedLive.hasRun, true)
  assert.equal(normalizedLive.run.id, 'run-live-402')
  assert.equal(normalizedLive.run.totalPackets, 24)
  assert.equal(normalizedLive.workspace.conflicts, 2)

  const pyrHtml = renderToStaticMarkup(
    h(mod.SwarmCockpitPanel, { ctx, sessionKey: 'stored-1', state: normalizedLive })
  )
  assert.ok(pyrHtml.includes('12/24'))
  assert.ok(pyrHtml.includes('16 / 24 workers'))
  assert.ok(pyrHtml.includes('Pyramid'))
  assert.ok(pyrHtml.includes('Non-Git Workspace'))
  assert.ok(pyrHtml.includes('2 conflicts'))
  assert.ok(pyrHtml.includes('Fallback'))
  assert.ok(pyrHtml.includes('Refused'))
  assert.ok(pyrHtml.includes('role="alert"'))
  assert.ok(pyrHtml.includes('Billing / Quota Halt (402)'))
  assert.ok(pyrHtml.includes('data-hsw-action="reset_breaker"'))
  assert.ok(pyrHtml.includes('data-hsw-action="stop"'))
  assert.ok(!pyrHtml.includes('data-hsw-action="resume"'))
  assert.ok(pyrHtml.includes('data-ms-reaction="402"'), 'Mascot must react with 402 state on billing_or_auth halt')

  const okControlRes = await mod.sendSwarmControl(
    { rest: async () => ({ ok: true, run: { run_id: 'run-live-402', status: 'paused' } }) },
    'reset_breaker',
    'run-live-402',
    'stored-1'
  )
  assert.equal(okControlRes.ok, true)

  const conflictThrownRes = await mod.sendSwarmControl(
    {
      rest: async () => {
        const err = new Error('Conflict')
        err.status = 409
        err.detail = 'Cannot resume while billing/auth circuit breaker is OPEN; reset_breaker first.'
        throw err
      }
    },
    'resume',
    'run-live-402',
    'stored-1'
  )
  assert.equal(conflictThrownRes.ok, false)
  assert.equal(conflictThrownRes.status, 409)

  const rateLimitHtml = renderToStaticMarkup(
    h(mod.CircuitBreakerBanner, {
      circuitBreaker: { tripped: true, category: 'transient_capacity', reason: 'Upstream rate limit hit.', retryAfterS: 30 },
      onControl: () => {},
      t: (k, ...a) =>
        k === 'breaker.rateLimit'
          ? 'Rate Limit Backoff (429)'
          : k === 'breaker.retryIn'
            ? `Retry in ${a[0]}s`
            : k === 'panel.resume'
              ? 'Resume'
              : k === 'panel.stop'
                ? 'Stop'
                : k
    })
  )
  assert.ok(rateLimitHtml.includes('Rate Limit Backoff (429)'), 'Missing 429 rate-limit title')
  assert.ok(rateLimitHtml.includes('Retry in 30s'), 'Missing retry_after_s countdown')
  assert.ok(rateLimitHtml.includes('data-hsw-action="resume"'), 'Transient 429 breaker should offer Resume')

  const mergeConflictHtml = renderToStaticMarkup(
    h(mod.CircuitBreakerBanner, {
      circuitBreaker: { tripped: true, category: 'merge_conflict', reason: 'Conflicting edits in src/engine.py.', retryAfterS: null },
      t: k => (k === 'breaker.conflict' ? 'Merge Conflict Halt' : k)
    })
  )
  assert.ok(mergeConflictHtml.includes('Merge Conflict Halt'), 'Missing merge conflict alert title')

  // ── 7. Mascot 64x64 crispEdges SVG render across all key states & reactions ─
  const mascotChecks = [
    { label: 'thinking', props: { role: 'architect', memberName: 'arch-1', activityKind: 'thinking' }, expectState: 'thinking', expectLayer: 'fx-sparkle' },
    { label: 'writing', props: { role: 'builder', memberName: 'worker-1', activityKind: 'writing' }, expectState: 'writing', expectLayer: 'key-sparks' },
    { label: 'celebrating', props: { role: 'coordinator', memberName: 'coord', activityKind: 'celebrating' }, expectState: 'celebrating', expectLayer: 'fx-check' },
    { label: 'error', props: { role: 'debugger', memberName: 'dbg-1', state: 'error' }, expectState: 'blocked', expectReaction: 'error', expectLayer: 'fx-alert' },
    { label: '402', props: { role: 'lead', memberName: 'lead-1', activityKind: '402' }, expectState: 'blocked', expectReaction: '402', expectLayer: 'fx-alert' },
    { label: '429', props: { role: 'researcher', memberName: 'res-1', activityKind: '429' }, expectState: 'blocked', expectReaction: '429', expectLayer: 'fx-alert' },
    { label: 'conflict', props: { role: 'reviewer', memberName: 'rev-1', reaction: 'conflict' }, expectState: 'blocked', expectReaction: 'conflict', expectLayer: 'fx-alert' }
  ]
  for (const mc of mascotChecks) {
    const html = renderToStaticMarkup(h(mod.RoleAvatar, { ...mc.props, size: 48, animated: true }))
    assert.ok(html.includes('viewBox="0 0 64 64"'), `${mc.label}: missing 64x64 viewBox`)
    assert.ok(html.includes('shape-rendering="crispEdges"'), `${mc.label}: missing crispEdges`)
    assert.ok(html.includes(`data-ms-state="${mc.expectState}"`), `${mc.label}: expected data-ms-state=${mc.expectState}`)
    assert.ok(html.includes(`data-ms-layer="${mc.expectLayer}"`), `${mc.label}: missing layer ${mc.expectLayer}`)
    if (mc.expectReaction) {
      assert.ok(html.includes(`data-ms-reaction="${mc.expectReaction}"`), `${mc.label}: missing data-ms-reaction=${mc.expectReaction}`)
    }
  }

  // Verify persona diversity across worker IDs
  const personas = new Set(['worker-01', 'worker-02', 'worker-03', 'worker-04', 'worker-05', 'worker-06', 'worker-07', 'worker-08'].map(id => mod.getMemberPersona('builder', id, id).variantId))
  assert.ok(personas.size >= 4, `Expected diverse coder personas across workers, got ${personas.size}`)

  // ── 8. GPU-Only WAAPI Choreography & prefers-reduced-motion guard ─────────
  const recordedFrames = []
  const makeStubSvg = () => {
    const layers = new Map()
    const mkNode = name => ({
      name,
      animate: (frames, opts) => {
        recordedFrames.push({ name, frames, opts })
        return { playState: 'running', pause() {}, play() {}, cancel() {} }
      }
    })
    return {
      querySelector: sel => {
        const m = sel.match(/data-ms-layer="([^"]+)"/)
        if (!m) return null
        if (!layers.has(m[1])) layers.set(m[1], mkNode(m[1]))
        return layers.get(m[1])
      }
    }
  }

  const prevWindow = globalThis.window
  try {
    // 8a. Reduced motion OFF -> WAAPI animates strictly GPU-composited transform & opacity only
    globalThis.window = { matchMedia: () => ({ matches: false }) }
    assert.equal(mod.prefersReducedMotion(), false)
    for (const st of ['thinking', 'writing', 'celebrating', 'blocked']) {
      recordedFrames.length = 0
      const anims = mod.attachPixelMascotWaapi(makeStubSvg(), { animState: st, seed: 'test-seed', size: 48 })
      assert.ok(anims.length > 0, `Expected WAAPI anims for state ${st}`)
      for (const rec of recordedFrames) {
        for (const frame of rec.frames) {
          for (const prop of Object.keys(frame)) {
            assert.ok(
              prop === 'transform' || prop === 'opacity' || prop === 'offset' || prop === 'easing',
              `Non-GPU property "${prop}" animated in WAAPI state ${st}`
            )
          }
        }
      }
    }

    // 8b. Reduced motion ON -> prefersReducedMotion() === true, 0 WAAPI anims, data-av-live="0"
    globalThis.window = { matchMedia: () => ({ matches: true }) }
    assert.equal(mod.prefersReducedMotion(), true)
    const rmAnims = mod.attachPixelMascotWaapi(makeStubSvg(), { animState: 'writing', seed: 'rm-seed', size: 48 })
    assert.equal(rmAnims.length, 0, 'prefers-reduced-motion must block all WAAPI animations')
    const rmHtml = renderToStaticMarkup(h(mod.RoleAvatar, { role: 'builder', memberName: 'w1', activityKind: 'writing', animated: true }))
    assert.ok(rmHtml.includes('data-av-live="0"'), 'Reduced-motion RoleAvatar must set data-av-live="0"')
    assert.ok(rmHtml.includes('data-av-reduced-motion="1"'), 'Reduced-motion RoleAvatar must flag data-av-reduced-motion="1"')
  } finally {
    if (prevWindow === undefined) delete globalThis.window
    else globalThis.window = prevWindow
  }

  // ── 9. Gamification: step/token pop-ups, XP/levels, streaks, achievements, wave celebration ─
  const waveSnap1 = mod.normalizeSwarmState({
    run: { id: 'run-gamify-1', goal: 'Ship feature', status: 'running', completed_packets: 2, total_packets: 6 },
    scaling: { active_workers: 4, max_concurrent_children: 10, mode: 'flat' },
    workspace: { mode: 'git_worktree', conflicts: 0, scope_healthy: true },
    workers: [
      { id: 'w1', role: 'builder', status: 'completed', steps: 4, tokens_saved: 12000 },
      { id: 'w2', role: 'reviewer', status: 'completed', steps: 3, tokens_saved: 8000 }
    ],
    telemetry: { cache_hit_pct: 85, yield_tokens_saved: 20000, cached_tokens: 10000 },
    circuit_breaker: { tripped: false }
  })
  const waveSnap2 = mod.normalizeSwarmState({
    run: { id: 'run-gamify-1', goal: 'Ship feature', status: 'completed', completed_packets: 6, total_packets: 6 },
    scaling: { active_workers: 0, max_concurrent_children: 10, mode: 'flat' },
    workspace: { mode: 'git_worktree', conflicts: 0, scope_healthy: true },
    workers: [
      { id: 'w1', role: 'builder', status: 'completed', steps: 7, tokens_saved: 18000 },
      { id: 'w2', role: 'reviewer', status: 'completed', steps: 5, tokens_saved: 14000 }
    ],
    telemetry: { cache_hit_pct: 91, yield_tokens_saved: 32000, cached_tokens: 18000 },
    circuit_breaker: { tripped: false }
  })

  const rawDeltas = mod.computeTelemetryDeltas(waveSnap1, waveSnap2)
  assert.equal(rawDeltas.stepsDelta, 5, 'Expected +5 steps delta')
  assert.equal(rawDeltas.tokensDelta, 12000, 'Expected +12k tok delta')
  assert.ok(rawDeltas.popups.some(p => p.text === '+5 steps'), 'Missing +5 steps popup text')
  assert.ok(rawDeltas.popups.some(p => p.text === '+12k tok'), 'Missing +12k tok popup text')

  const g1 = mod.applySwarmSnapshotToGamification(mod.createEmptyGamificationProfile(), waveSnap1)
  assert.equal(g1.changed, true)
  assert.ok(g1.deltas.xpDelta > 0, 'Expected XP awarded on packet progress')
  assert.ok(g1.nextProfile.unlockedBadges.includes('first_wave'), 'Expected first_wave badge')
  assert.ok(g1.nextProfile.unlockedBadges.includes('cache_master'), 'Expected cache_master badge')
  assert.ok(g1.nextProfile.unlockedBadges.includes('yield_saver'), 'Expected yield_saver badge')

  // Idempotency check: polling same snapshot again awards 0 XP and marks changed=false
  const g1Repeat = mod.applySwarmSnapshotToGamification(g1.nextProfile, waveSnap1)
  assert.equal(g1Repeat.changed, false, 'Repeated identical poll must be idempotent')
  assert.equal(g1Repeat.deltas.xpDelta, 0)

  // Wave completion awards bonus XP, levels up, builds streak >= 5, unlocks clean_sweep + conflict_resolver + streak_flame
  const g2 = mod.applySwarmSnapshotToGamification(g1.nextProfile, waveSnap2)
  assert.equal(g2.deltas.waveCompleted, true)
  assert.ok(g2.deltas.xpDelta >= 200, `Expected wave completion + packet XP >= 200, got ${g2.deltas.xpDelta}`)
  assert.equal(g2.nextProfile.currentStreak, 6)
  assert.ok(mod.getRankForXp(g2.nextProfile.totalXp).level >= 2, 'Expected level up to Lv.2+')
  assert.ok(g2.nextProfile.unlockedBadges.includes('clean_sweep'))
  assert.ok(g2.nextProfile.unlockedBadges.includes('conflict_resolver'))
  assert.ok(g2.nextProfile.unlockedBadges.includes('streak_flame'))

  // Persist gamification state via ctx.storage and render Wave Celebration + Delta Pop-ups
  mod.$gamification.set(g1.nextProfile)
  assert.equal(storageMap.get(mod.GAMIFICATION_STORAGE_KEY).totalXp, g1.nextProfile.totalXp, 'Gamification must persist via ctx.storage')
  const celebrateHtml = renderToStaticMarkup(
    h(mod.SwarmCockpitPanel, { ctx, sessionKey: 'stored-1', state: waveSnap2 })
  )
  assert.ok(celebrateHtml.includes('data-hsw-wave-celebration="1"'), 'Missing wave completion celebration banner')
  assert.ok(celebrateHtml.includes('Wave Complete!'), 'Missing Wave Complete! copy')
  assert.ok(celebrateHtml.includes('data-hsw-delta="steps"'), 'Missing steps delta pop-up in HUD')
  assert.ok(celebrateHtml.includes('+5 steps'), 'Missing +5 steps pop-up label')
  assert.ok(celebrateHtml.includes('data-hsw-delta="tokens"'), 'Missing tokens delta pop-up in HUD')
  assert.ok(celebrateHtml.includes('data-hsw-delta="xp"'), 'Missing XP delta pop-up in HUD')
  assert.ok(celebrateHtml.includes('role="progressbar"'), 'Missing XP progress bar')
  assert.ok(celebrateHtml.includes('data-ms-state="celebrating"'), 'Completed wave mascots must celebrate')

  // ── 10. Display Mode ("Full" | "Compact" | "Minimal") persistence via ctx.storage ─
  mod.setDisplayMode('Compact')
  assert.equal(storageMap.get(mod.UI_STORAGE_KEY).displayMode, 'Compact', 'Compact mode must persist via ctx.storage')
  const compactHtml = renderToStaticMarkup(
    h(mod.SwarmCockpitPanel, { ctx, sessionKey: 'stored-1', state: mod.normalizeSwarmState(flatState) })
  )
  assert.ok(compactHtml.includes('data-hsw-gamification="Compact"'), 'Compact HUD marker missing')
  assert.ok(compactHtml.includes('hsw-gamify-compact'), 'Compact HUD class missing')

  mod.setDisplayMode('Minimal')
  assert.equal(storageMap.get(mod.UI_STORAGE_KEY).displayMode, 'Minimal', 'Minimal mode must persist via ctx.storage')
  const minimalHtml = renderToStaticMarkup(
    h(mod.SwarmCockpitPanel, { ctx, sessionKey: 'stored-1', state: mod.normalizeSwarmState(flatState) })
  )
  assert.ok(!minimalHtml.includes('data-hsw-gamification='), 'Minimal mode must hide Gamification HUD')
  assert.ok(!minimalHtml.includes('viewBox="0 0 64 64"'), 'Minimal mode must hide mascot SVGs')
  assert.ok(minimalHtml.includes('data-hsw-badge="scaling-topology"'), 'Minimal mode must keep canonical badges')

  // Cold re-hydration check from ctx.storage (dispose active listeners first to simulate reload)
  mod.setDisplayMode('Compact')
  mod.$gamification.set(g2.nextProfile)
  for (const fn of disposers.splice(0, disposers.length)) fn()
  mod.$ui.set({ expanded: {}, showAllWorkers: {}, sidecarOpen: false, displayMode: 'Full' })
  mod.$gamification.set(mod.createEmptyGamificationProfile())
  const freshCtx = makeCtx()
  plugin.register(freshCtx)
  assert.equal(mod.$ui.get().displayMode, 'Compact', 'Cold register must restore displayMode from ctx.storage')
  assert.equal(mod.$gamification.get().totalXp, g2.nextProfile.totalXp, 'Cold register must restore XP from ctx.storage')
  mod.setDisplayMode('Full')

  // ── 11. Bounded pagination for large flat rosters (40 workers -> 12 initial rows) ─
  const largeState = {
    ...flatState,
    workers: Array.from({ length: 40 }, (_, i) => ({
      id: `worker-${String(i + 1).padStart(2, '0')}`,
      role: 'builder',
      status: i < 4 ? 'running' : 'completed',
      route: 'fast',
      model: 'claude-sonnet-4-5',
      provider: 'anthropic',
      tokens_saved: 1000
    }))
  }
  const largeHtml = renderToStaticMarkup(
    h(mod.SwarmCockpitPanel, { ctx, sessionKey: 'stored-1', state: mod.normalizeSwarmState(largeState) })
  )
  const renderedRows = (largeHtml.match(/data-hsw-worker-id=/g) || []).length
  assert.equal(renderedRows, 12, `Expected bounded initial roster of 12 rows, got ${renderedRows}`)
  assert.ok(largeHtml.includes('Show all (40)'), 'Expected pagination expansion button for 40 workers')

  // ── 12. 36-Worker Pyramid Stress Test (4 Leads + 32 Leaf Workers, <= 12 live animations) ─
  const pyramid36Raw = {
    run: { id: 'run-pyr-36', goal: 'Full-stack 36-worker pyramid build', status: 'running', completed_packets: 14, total_packets: 36 },
    scaling: { active_workers: 36, max_concurrent_children: 36, mode: 'pyramid', leads: 4, workers_per_lead: 8, tier_count: 2 },
    workspace: { mode: 'git_worktree', conflicts: 0, scope_healthy: true },
    workers: [
      ...Array.from({ length: 4 }, (_, i) => ({
        id: `lead-${i + 1}`,
        role: 'lead',
        tier: 'lead',
        status: 'running',
        route: 'deep',
        model: 'claude-opus-4-6',
        provider: 'anthropic',
        tokens_saved: 9500,
        steps: 6
      })),
      ...Array.from({ length: 32 }, (_, i) => ({
        id: `worker-${String(i + 1).padStart(2, '0')}`,
        role: i % 4 === 0 ? 'reviewer' : i % 4 === 1 ? 'researcher' : i % 4 === 2 ? 'debugger' : 'builder',
        tier: 'worker',
        pod: `lead-${(i % 4) + 1}`,
        status: i < 18 ? 'running' : 'completed',
        route: 'fast',
        model: 'claude-sonnet-4-5',
        provider: 'anthropic',
        tokens_saved: 2400,
        steps: 3
      }))
    ],
    telemetry: { cache_hit_pct: 92.4, yield_tokens_saved: 114800, cached_tokens: 96000 },
    circuit_breaker: { tripped: false }
  }
  const pyr36State = mod.normalizeSwarmState(pyramid36Raw)
  assert.equal(pyr36State.workers.length, 36)
  const animSet36 = mod.selectAnimatedWorkerIds(pyr36State.workers, 12)
  assert.equal(animSet36.size, 12, 'Animated worker spotlight must cap strictly at 12 for 36 workers')
  for (let i = 1; i <= 4; i++) {
    assert.ok(animSet36.has(`lead-${i}`), `Lead lead-${i} must be prioritized in animated spotlight`)
  }

  const pyr36Html = renderToStaticMarkup(
    h(mod.SwarmCockpitPanel, { ctx, sessionKey: 'pyr-36', state: pyr36State, forceShowAll: true })
  )
  assert.ok(pyr36Html.includes('data-hsw-pyramid-leads="4"'), 'Missing 4 Pyramid Leads section')
  assert.ok(pyr36Html.includes('data-hsw-pyramid-leaves="32"'), 'Missing 32 Pyramid Leaf Workers section')
  const rendered36 = (pyr36Html.match(/data-hsw-worker-id=/g) || []).length
  assert.equal(rendered36, 36, `Expected all 36 workers rendered when expanded, got ${rendered36}`)
  const throttledCount = (pyr36Html.match(/data-av-throttled="1"/g) || []).length
  assert.equal(throttledCount, 24, `Expected exactly 24 throttled static worker cards (36 - 12), got ${throttledCount}`)
  // Total live avatars: 1 Hero coordinator + 12 spotlight worker cards = 13 max (12 worker cards)
  const liveAvatarsTotal = (pyr36Html.match(/data-av-live="1"/g) || []).length
  assert.ok(liveAvatarsTotal <= 13, `Expected <= 13 live mascots (1 hero + 12 worker spotlight), got ${liveAvatarsTotal}`)
  assert.ok(pyr36Html.includes('12 animated · 24 static 60 FPS'), 'Missing 60 FPS spotlight throttle indicator')
  assert.ok(pyr36Html.includes('data-hsw-ach-id="pyramid_commander"'), '36-worker pyramid must unlock Pyramid Commander achievement')

  // ── 13. Settings page renders all 7 canonical settings + display mode control ─
  const settingsHtml = renderToStaticMarkup(settingsPages[0].render())
  for (const key of [
    'workspace_mode',
    'role_routes',
    'fallback_to_default_route',
    'max_swarm_depth',
    'max_total_packets_per_run',
    'packet_timeout_s',
    'max_stored_runs',
    'delegation.max_concurrent_children',
    'Mascot &amp; Gamification Display',
    'data-hsw-mode-opt="Full"',
    'data-hsw-mode-opt="Compact"',
    'data-hsw-mode-opt="Minimal"'
  ]) {
    assert.ok(settingsHtml.includes(key), `Settings page missing key/control: ${key}`)
  }

  // ── 14. Wave Gantt, History/Outbox Drawer, Undo button, Report trigger & Remote Scoped badge ─
  const ganttState = mod.normalizeSwarmState({
    ok: true,
    api_version: 1,
    plugin_version: mod.PLUGIN_VERSION_FALLBACK,
    run: {
      run_id: 'run-gantt-1',
      goal: 'Multi-wave DAG UI check',
      status: 'completed',
      total_packets: 3,
      completed_packets: 3,
      undo_status: 'available',
      outbox_pending_count: 1,
      outbox_approved_count: 1
    },
    outbox_pending: [
      { item_id: 'ob-1', worker_id: 'w1', action_type: 'deploy', summary: 'Restart app', payload: { env: 'staging' }, status: 'pending' }
    ],
    outbox_recent: [
      { item_id: 'ob-0', worker_id: 'w0', action_type: 'tag', summary: 'Tag release', status: 'approved' }
    ],
    scaling: { active_workers: 1, max_concurrent_children: 10, mode: 'flat', tier_count: 1, leads: 0, workers_per_lead: 0 },
    workspace: { mode: 'remote_scoped', is_git_repo: false, conflicts: [], scope_healthy: true },
    workers: [
      { id: 'w0', packet_id: 'p0', role: 'architect', status: 'integrated', wave: 0, started_at: 1000, finished_at: 1010, duration_ms: 10000 },
      { id: 'w1', packet_id: 'p1', role: 'coder', status: 'running', wave: 1, depends_on: ['w0'], started_at: 1010, finished_at: 0, duration_ms: 0 },
      { id: 'w2', packet_id: 'p2', role: 'verifier', status: 'queued', wave: 2, depends_on: ['w1'], started_at: 0, finished_at: 0, duration_ms: 0 }
    ],
    telemetry: { cache_hit_pct: 80, yield_tokens_saved: 500 },
    circuit_breaker: { tripped: false }
  })
  assert.equal(ganttState.workspace.isRemoteScoped, true)
  const v101Html = renderToStaticMarkup(
    h(mod.SwarmCockpitPanel, { ctx, sessionKey: 'gantt-sess', state: ganttState, forceShowAll: true })
  )
  assert.ok(v101Html.includes('data-hsw-wave-gantt="1"'), 'WaveGanttChart must render for multi-wave DAG')
  assert.ok(v101Html.includes('hsw-gantt-scroll'), 'WaveGanttChart must be wrapped in height-capped scroll container')
  assert.ok(v101Html.includes('data-hsw-action="undo"'), 'Undo button must render when undoStatus is available')
  assert.ok(v101Html.includes('data-hsw-inspect-report="w0"'), 'WorkerRow must expose Report button')
  assert.ok(v101Html.includes('data-hsw-outbox-pending="1"'), 'Action Outbox pending card must render')
  assert.ok(v101Html.includes('staging'), 'Action Outbox must display payload preview')
  assert.ok(v101Html.includes('Remote Scoped'), 'WorkspaceModeBadge must display Remote Scoped')
  const ganttMinimalHtml = renderToStaticMarkup(
    h(mod.WaveGanttChart, { workers: ganttState.workers, displayMode: 'Minimal' })
  )
  assert.equal(ganttMinimalHtml, '', 'WaveGanttChart must hide in Minimal displayMode')

  // ── 15. Bilingual EN/AR key parity, RTL rendering & SwarmErrorBoundary ──────
  const assertLocaleParity = (enObj, arObj, prefix = '') => {
    const enKeys = Object.keys(enObj).sort()
    const arKeys = Object.keys(arObj).sort()
    assert.deepEqual(arKeys, enKeys, `EN/AR key mismatch at '${prefix || 'root'}'`)
    for (const k of enKeys) {
      const ev = enObj[k]
      const av = arObj[k]
      const path = prefix ? `${prefix}.${k}` : k
      if (ev && typeof ev === 'object') {
        assert.equal(typeof av, 'object', `AR missing object at ${path}`)
        assertLocaleParity(ev, av, path)
      } else {
        assert.equal(typeof av, typeof ev, `EN/AR type mismatch at ${path}`)
        if (typeof ev === 'string') assert.ok(av.trim().length > 0, `Empty AR string at ${path}`)
      }
    }
  }
  assertLocaleParity(mod.EN, mod.AR)
  assert.ok(/[\u0600-\u06FF]/.test(mod.AR.panel.title), 'AR bundle must contain Arabic text')
  assert.equal(mod.isRtlLocale('ar'), true)
  assert.equal(mod.isRtlLocale('en'), false)

  hostLocale = 'ar'
  const rtlPanelHtml = renderToStaticMarkup(
    h(mod.SwarmCockpitPanel, { ctx, sessionKey: 'rtl-sess', state: ganttState, forceShowAll: true })
  )
  assert.ok(rtlPanelHtml.includes('dir="rtl"'), 'Cockpit panel must follow host ar locale with dir="rtl"')
  assert.ok(rtlPanelHtml.includes('تراجع'), 'Arabic Undo label must follow host ar locale')
  const rtlSettingsHtml = renderToStaticMarkup(h(mod.SwarmSettingsSummary))
  assert.ok(rtlSettingsHtml.includes('سرب هيرميس'), 'Settings must follow host ar locale')
  assert.ok(!rtlSettingsHtml.includes('data-hsw-locale-opt'), 'Settings must NOT render manual locale toggle')
  hostLocale = 'en'
  const ltrPanelHtml = renderToStaticMarkup(
    h(mod.SwarmCockpitPanel, { ctx, sessionKey: 'ltr-sess', state: ganttState, forceShowAll: true })
  )
  assert.ok(ltrPanelHtml.includes('dir="ltr"'), 'Cockpit panel must switch back to dir="ltr" when host locale is en')
  assert.ok(ltrPanelHtml.includes('Undo'), 'English Undo label must follow host en locale')

  const errState = mod.SwarmErrorBoundary.getDerivedStateFromError(new Error('Boom render'))
  assert.ok(errState && errState.error instanceof Error)
  const boundaryInst = new mod.SwarmErrorBoundary({ children: null })
  boundaryInst.state = errState
  const boundaryHtml = renderToStaticMarkup(boundaryInst.render())
  assert.ok(boundaryHtml.includes('data-hsw-error-boundary="1"'), 'ErrorBoundary must render fallback alert')
  assert.ok(boundaryHtml.includes('Boom render'), 'ErrorBoundary fallback must include error message')

  // ── 16. Native @hermes/plugin-sdk primitives adoption verification ──────────
  // 16a. LruCache (cap 256) used by 03b-mascot-renderer.js & evicts oldest past cap
  assert.ok(lruInstances.length >= 2, `Expected at least 2 LruCache instances (_charLayerCache, _wsLayerCache), got ${lruInstances.length}`)
  for (const inst of lruInstances) {
    assert.equal(inst.max, 256, `Expected LruCache cap 256, got ${inst.max}`)
  }
  const charCache = lruInstances[0]
  const evictStartSize = charCache.size
  const uniquePalBase = mod.getAvatarPalette('builder', 'worker-evict-0')
  const uniquePersona = mod.getMemberPersona('builder', 'worker-evict-0')
  for (let i = 0; i < 270; i++) {
    mod.buildCharacterLayers({
      persona: uniquePersona,
      pal: { ...uniquePalBase, outfit: `rgb(${Math.floor(i / 256)}, ${i % 256}, 17)` },
      animState: 'writing'
    })
  }
  assert.equal(charCache.size, 256, `LruCache must cap strictly at 256 after >256 inserts (started ${evictStartSize}, got ${charCache.size})`)
  const oldestEvictKey = `writing|-|${uniquePersona.variantId || uniquePersona.role}|rgb(0, 0, 17)|${uniquePalBase.accent}`
  assert.equal(charCache.has(oldestEvictKey), false, 'Oldest character layer entry must be evicted once cap 256 is exceeded')

  // 16b. errorPageText converts proxy HTML pages cleanly while preserving JSON/text errors
  assert.equal(
    mod.extractControlError('502: <!doctype html><html><head><title>Bad Gateway</title></head><body><h1>502</h1></body></html>'),
    'The server returned an error page (HTTP 502).'
  )
  assert.equal(
    mod.extractControlError(new Error('503: <html><body>Service Unavailable</body></html>')),
    'The server returned an error page (HTTP 503).'
  )
  assert.equal(
    mod.extractControlError({ status: 504, detail: '<!DOCTYPE html><html><body>Gateway Timeout</body></html>' }),
    'The server returned an error page (HTTP 504).'
  )
  assert.equal(
    mod.extractControlError({ status: 409, detail: 'Cannot resume while breaker open' }),
    'HTTP 409: Cannot resume while breaker open'
  )

  // 16c. DisclosureCaret inside SwarmComposerBand (closed & expanded)
  activeQueryData = flatState
  lastDisclosureCaretProps = null
  const bandCaretHtml = renderToStaticMarkup(composerSurface.render())
  assert.ok(bandCaretHtml.includes('data-sdk-disclosure-caret="closed"'), 'Composer band must use SdkNs.DisclosureCaret')
  assert.equal(lastDisclosureCaretProps && lastDisclosureCaretProps.open, false)
  assert.equal(typeof (lastDisclosureCaretProps && lastDisclosureCaretProps.instant), 'boolean')
  mod.$ui.set({ ...mod.$ui.get(), expanded: { 'stored-1': true } })
  const bandExpandedHtml = renderToStaticMarkup(composerSurface.render())
  assert.ok(bandExpandedHtml.includes('data-sdk-disclosure-caret="open"'), 'Expanded composer band must set DisclosureCaret open=true')
  mod.$ui.set({ ...mod.$ui.get(), expanded: {} })

  // 16d. SegmentedControl inside DisplayModeToggle
  lastSegmentedControlProps = null
  const toggleHtml = renderToStaticMarkup(
    h(mod.DisplayModeToggle, { mode: 'Compact', onChange: () => {}, t: k => k })
  )
  assert.ok(toggleHtml.includes('data-sdk-segmented-control="content"'), 'DisplayModeToggle must use SegmentedControl sizing="content"')
  assert.ok(toggleHtml.includes('data-sdk-segmented-value="Compact"'), 'SegmentedControl must receive active mode value')
  assert.ok(toggleHtml.includes('data-hsw-mode-opt="Full"'))
  assert.ok(toggleHtml.includes('data-hsw-mode-opt="Compact"'))
  assert.ok(toggleHtml.includes('data-hsw-mode-opt="Minimal"'))
  assert.equal(lastSegmentedControlProps && lastSegmentedControlProps.options.length, 3)

  // 16e. Dialog / DialogContent / DialogHeader / DialogTitle in MascotStudioModal
  const studioClosedHtml = renderToStaticMarkup(h(mod.MascotStudioModal, { t: (k, ...a) => resolveI18n('en', k, a) }))
  assert.equal(studioClosedHtml, '', 'MascotStudioModal must render nothing when closed')
  mod.openMascotStudio({ id: 'w-studio', name: 'worker-studio', role: 'builder', seed: 'studio-seed', animState: 'writing', reaction: '' })
  const studioOpenHtml = renderToStaticMarkup(h(mod.MascotStudioModal, { t: (k, ...a) => resolveI18n('en', k, a) }))
  mod.closeMascotStudio()
  assert.ok(studioOpenHtml.includes('data-sdk-dialog="open"'), 'MascotStudioModal must use SdkNs.Dialog')
  assert.ok(studioOpenHtml.includes('data-sdk-dialog-portal="1"'), 'MascotStudioModal must render inside DialogContent portal')
  assert.ok(studioOpenHtml.includes('data-sdk-dialog-content="fit"'), 'MascotStudioModal must use SdkNs.DialogContent fitContent')
  assert.ok(studioOpenHtml.includes('dir="ltr"'), 'MascotStudioModal must pass dir into DialogContent root')
  assert.ok(studioOpenHtml.includes('data-sdk-dialog-header="1"'), 'MascotStudioModal must use SdkNs.DialogHeader')
  assert.ok(studioOpenHtml.includes('data-sdk-dialog-title="1"'), 'MascotStudioModal must use SdkNs.DialogTitle')
  assert.ok(!/data-sdk-dialog-title="1"[^>]*hsw-mono|hsw-mono[^>]*data-sdk-dialog-title="1"/.test(studioOpenHtml), 'DialogTitle must not carry .hsw-mono (shrinks heading)')
  assert.ok(studioOpenHtml.includes('worker-studio'), 'MascotStudioModal must render worker title')
  hostLocale = 'ar'
  mod.openMascotStudio({ id: 'w-studio-ar', name: 'worker-studio', role: 'builder', seed: 'studio-seed', animState: 'writing', reaction: '' })
  const studioArHtml = renderToStaticMarkup(h(mod.MascotStudioModal, { t: (k, ...a) => resolveI18n('ar', k, a) }))
  mod.closeMascotStudio()
  hostLocale = 'en'
  assert.ok(studioArHtml.includes('dir="rtl"'), 'MascotStudioModal must pass dir="rtl" into DialogContent root in Arabic locale')

  // 16f. ConfirmDialog wired in SwarmCockpitPanel with localized EN/AR keys, destructive=true & throw-on-error
  lastConfirmDialogProps = null
  renderToStaticMarkup(h(mod.SwarmCockpitPanel, { ctx, sessionKey: 'confirm-check', state: ganttState }))
  assert.ok(lastConfirmDialogProps, 'SwarmCockpitPanel must mount SdkNs.ConfirmDialog')
  assert.equal(lastConfirmDialogProps.open, false)
  assert.equal(lastConfirmDialogProps.destructive, true)
  assert.equal(lastConfirmDialogProps.cancelLabel, 'Cancel')
  assert.ok(lastConfirmDialogProps.title && lastConfirmDialogProps.description && lastConfirmDialogProps.confirmLabel)
  assert.ok(mod.EN.panel.confirmStopTitle && mod.AR.panel.confirmStopTitle)
  assert.ok(mod.EN.panel.confirmUndoTitle && mod.AR.panel.confirmUndoTitle)

  // Interactive ConfirmDialog throw-on-error (409, 500) -> retry succeeds (200) -> copy persists on close
  let confirmMockMode = '409'
  const confirmCtx = {
    ...ctx,
    rest: async (path, opts) => {
      if (path === '/control' && opts && opts.method === 'POST') {
        if (confirmMockMode === '409') {
          const e = new Error('Conflict')
          e.status = 409
          e.detail = 'Undo blocked by drift'
          throw e
        }
        if (confirmMockMode === '500') {
          const e = new Error('Server Error')
          e.status = 500
          e.detail = 'Internal database error'
          throw e
        }
        return { ok: true, run: { run_id: 'run-gantt-1', status: 'paused', undo_status: 'undone' } }
      }
      return activeQueryData
    }
  }
  const hookSlots = []
  let hookIdx = 0
  const renderWithState = () => {
    hookIdx = 0
    return renderToStaticMarkup(h(mod.SwarmCockpitPanel, { ctx: confirmCtx, sessionKey: 'confirm-live', state: ganttState }))
  }
  globalThis.__HSW_V1_TEST__.useStateOverride = init => {
    const i = hookIdx++
    if (!(i in hookSlots)) hookSlots[i] = typeof init === 'function' ? init() : init
    return [hookSlots[i], next => { hookSlots[i] = typeof next === 'function' ? next(hookSlots[i]) : next }]
  }
  try {
    // Capture Undo button click -> locate confirmAction ('') and lastConfirmKind ('stop') slots cleanly
    renderWithState()
    const stopIdx = hookSlots.lastIndexOf('stop')
    assert.ok(stopIdx >= 1, `Expected lastConfirmKind='stop' hook slot, found slots: ${JSON.stringify(hookSlots)}`)
    const confirmIdx = stopIdx - 1
    hookSlots[confirmIdx] = 'undo'
    hookSlots[stopIdx] = 'undo'
    renderWithState()
    assert.equal(lastConfirmDialogProps.open, true, 'ConfirmDialog must open for undo')
    assert.equal(lastConfirmDialogProps.title, mod.EN.panel.confirmUndoTitle)

    // 409 error: onConfirm MUST reject, dialog stays open, and panel must NOT show duplicate .hsw-control-error
    confirmMockMode = '409'
    await assert.rejects(() => lastConfirmDialogProps.onConfirm(), /409: Undo blocked by drift/)
    const htmlAfter409 = renderWithState()
    assert.equal(lastConfirmDialogProps.open, true, 'ConfirmDialog must stay open on 409 error')
    assert.ok(!htmlAfter409.includes('class="hsw-control-error"'), 'Panel must not duplicate inline error while ConfirmDialog displays error')

    // 500 error: onConfirm MUST reject and dialog stays open
    confirmMockMode = '500'
    await assert.rejects(() => lastConfirmDialogProps.onConfirm(), /500: Internal database error/)
    const htmlAfter500 = renderWithState()
    assert.equal(lastConfirmDialogProps.open, true, 'ConfirmDialog must stay open on 500 error')
    assert.ok(!htmlAfter500.includes('class="hsw-control-error"'), 'Panel must not duplicate inline error on 500')

    // Retry after recovery (200 OK): onConfirm MUST resolve cleanly
    confirmMockMode = '200'
    await lastConfirmDialogProps.onConfirm()
    // Close dialog: Undo confirmation copy must persist cleanly during close transition
    lastConfirmDialogProps.onClose()
    renderWithState()
    assert.equal(lastConfirmDialogProps.open, false, 'ConfirmDialog must close on onClose()')
    assert.equal(lastConfirmDialogProps.title, mod.EN.panel.confirmUndoTitle, 'Undo confirmation title must persist on close')
    assert.equal(lastConfirmDialogProps.confirmLabel, mod.EN.panel.undo, 'Undo confirmation label must persist on close')
  } finally {
    delete globalThis.__HSW_V1_TEST__.useStateOverride
  }

  // 16g. LogView + CopyButton inside HistoryAndArtifactDrawer
  lastCopyButtonProps = null
  const artifactSample = { path: '.swarm/artifacts/run-gantt-1/report.md', content: 'line-1\nline-2\nOK' }
  const drawerHtml = renderToStaticMarkup(
    h(mod.HistoryAndArtifactDrawer, {
      ctx,
      sessionKey: 'gantt-sess',
      state: ganttState,
      onControl: () => {},
      busy: false,
      initialOpen: true,
      initialArtifact: artifactSample
    })
  )
  assert.ok(drawerHtml.includes('data-sdk-log-view="1"'), 'Artifact viewer must use SdkNs.LogView')
  assert.ok(drawerHtml.includes('data-sdk-copy-button="button"'), 'Artifact viewer must use SdkNs.CopyButton appearance="button"')
  assert.ok(drawerHtml.includes('data-sdk-copy-size="sm"'), 'CopyButton must use buttonSize="sm"')
  assert.ok(drawerHtml.includes('line-1'), 'LogView must display artifact content')
  assert.equal(lastCopyButtonProps && lastCopyButtonProps.text, 'line-1\nline-2\nOK')
  assert.equal(lastCopyButtonProps && lastCopyButtonProps.appearance, 'button')
  assert.equal(lastCopyButtonProps && lastCopyButtonProps.buttonSize, 'sm')

  // 16h. ErrorState inside SwarmErrorBoundary (EN & AR)
  assert.ok(boundaryHtml.includes('data-sdk-error-state="1"'), 'SwarmErrorBoundary must render SdkNs.ErrorState')
  assert.ok(boundaryHtml.includes('role="alert"'), 'SwarmErrorBoundary must preserve role="alert"')
  assert.ok(boundaryHtml.includes('dir="ltr"'), 'SwarmErrorBoundary must preserve dir attribute')
  assert.ok(boundaryHtml.includes('Cockpit panel crashed unexpectedly'), 'SwarmErrorBoundary must render localized title')
  assert.ok(boundaryHtml.includes('Retry'), 'SwarmErrorBoundary must render retry button child')

  for (const fn of disposers) fn()
  console.log(
    `surface.test.mjs: OK (bundle ${bundleBytes} B / ${(bundleBytes / 1024).toFixed(1)} KB < 500 KB, ` +
      `gzip ${gzipBytes} B, brotli ${brotliBytes} B, imports=[${importSpecs.join(', ')}], ` +
      `0 forbidden patterns, 8 native SDK primitives + Mascot 64x64 + WAAPI reduced-motion + Gamification + ctx.storage modes + 36-worker Pyramid stress verified)`
  )
} finally {
  rmSync(tempDir, { recursive: true, force: true })
  delete globalThis.__HSW_V1_TEST__
}

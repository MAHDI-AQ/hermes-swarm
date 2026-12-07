// Real headless Chromium verification harness for the hermes-swarm desktop plugin.
//
// Mounts the real `packages/desktop/plugin.js` with React 19, @tanstack/react-query,
// and Hermes Desktop's real `composer-surface` / `composer-fade` (`overflow: hidden`)
// container inside headless Chromium via Playwright, then proves:
//   1. Zero horizontal overflow (`scrollWidth <= clientWidth + 1` and child rects inside cards)
//      across 340px, 480px, 760px, 1200px for Band, Overview, Board, Members, LaneDetail & Graph.
//   2. Real `<AbsorbMetric>` live motion, zero clipping inside `composer-fade`, and repeat
//      color-flash -> resting-color reset across sequential WS `patch` increments.
//   3. Real Graph phase progression on the `Volt Cascade` unclustered-members scenario
//      (Coordinator + active workers -> synthesized cluster -> explicit workstream update).
//   4. Live member streaming (`reasoning.delta` 10KB, `tool.start`, `tool.complete`, `stream.settled`)
//      in `LaneDetail` with zero console/page errors.
//
// Run:
//   node packages/desktop/tests/browser_verify.mjs [optional_plugin_js_path] [--screenshots <dir>]

import { existsSync, mkdirSync, readdirSync, readFileSync } from 'node:fs'
import http from 'node:http'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const DEFAULT_PLUGIN = resolve(HERE, '..', 'plugin.js')

const args = process.argv.slice(2)
let pluginPath = DEFAULT_PLUGIN
let screenshotsDir = null
for (let i = 0; i < args.length; i++) {
  if (args[i] === '--screenshots' && args[i + 1]) {
    screenshotsDir = resolve(args[++i])
  } else if (!args[i].startsWith('-')) {
    pluginPath = resolve(args[i])
  }
}

if (!existsSync(pluginPath)) {
  console.error(`plugin.js not found: ${pluginPath}`)
  process.exit(2)
}

const HERMES_HOME =
  process.env.HERMES_HOME ||
  (process.platform === 'win32' && process.env.LOCALAPPDATA
    ? join(process.env.LOCALAPPDATA, 'hermes')
    : join(homedir(), '.hermes'))
const HERMES_AGENT = join(HERMES_HOME, 'hermes-agent')
const APP_NODE_MODULES = process.env.HERMES_DESKTOP_NODE_MODULES || join(HERMES_AGENT, 'apps', 'desktop', 'node_modules')
const PNPM_DIR = join(HERMES_AGENT, 'node_modules', '.pnpm')

function findFirstExisting(candidates) {
  for (const p of candidates) if (p && existsSync(p)) return p
  return null
}

function findPnpmPkg(prefix, subpath) {
  if (!existsSync(PNPM_DIR)) return null
  const dirs = readdirSync(PNPM_DIR).filter(d => d.startsWith(prefix))
  for (const d of dirs) {
    const full = join(PNPM_DIR, d, 'node_modules', subpath)
    if (existsSync(full)) return full
  }
  return null
}

const playwrightEntry = findFirstExisting([
  join(PNPM_DIR, 'node_modules', 'playwright', 'index.mjs'),
  join(PNPM_DIR, 'node_modules', 'playwright', 'index.js'),
  join(APP_NODE_MODULES, 'playwright', 'index.mjs'),
  findPnpmPkg('playwright@', join('playwright', 'index.mjs'))
])
const esbuildEntry = findFirstExisting([
  join(APP_NODE_MODULES, 'esbuild', 'lib', 'main.js'),
  findPnpmPkg('esbuild@', join('esbuild', 'lib', 'main.js'))
])

if (!playwrightEntry || !esbuildEntry) {
  console.error('Missing Playwright or esbuild in Hermes desktop installation:', {
    HERMES_AGENT,
    playwrightEntry,
    esbuildEntry
  })
  process.exit(2)
}

const { chromium } = await import(pathToFileURL(playwrightEntry).href)
const esbuildMod = await import(pathToFileURL(esbuildEntry).href)
const esbuild = esbuildMod.default || esbuildMod

function findChromiumExe() {
  const roots = [
    process.env.LOCALAPPDATA ? join(process.env.LOCALAPPDATA, 'ms-playwright') : '',
    join(homedir(), '.cache', 'ms-playwright')
  ].filter(Boolean)
  for (const root of roots) {
    if (!existsSync(root)) continue
    const dirs = readdirSync(root).sort().reverse()
    for (const d of dirs) {
      if (d.startsWith('chromium-')) {
        const exe =
          process.platform === 'win32'
            ? join(root, d, 'chrome-win64', 'chrome.exe')
            : join(root, d, 'chrome-linux', 'chrome')
        if (existsSync(exe)) return exe
      }
      if (d.startsWith('chromium_headless_shell-')) {
        const exe =
          process.platform === 'win32'
            ? join(root, d, 'chrome-headless-shell-win64', 'chrome-headless-shell.exe')
            : join(root, d, 'chrome-headless-shell-linux', 'chrome-headless-shell')
        if (existsSync(exe)) return exe
      }
    }
  }
  return findFirstExisting([
    'C:/Program Files/Google/Chrome/Application/chrome.exe',
    'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
    '/usr/bin/google-chrome',
    '/usr/bin/chromium'
  ])
}

// ── Build virtual browser harness wrapping the real plugin.js ────────────────

const SDK_SHIM_CODE = `
import React, { Component, createElement, useCallback, useEffect, useState } from 'react'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'

export const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false, staleTime: 0 } }
})
export { useQuery, QueryClientProvider }

export const PALETTE_AREA = 'palette'
export const KEYBINDS_AREA = 'keybinds'

export const cn = (...parts) => parts.filter(Boolean).join(' ')

export function atom(initial) {
  let current = initial
  const subs = new Set()
  return {
    get: () => current,
    set: next => {
      const val = typeof next === 'function' ? next(current) : next
      if (Object.is(val, current)) return
      current = val
      for (const fn of subs) fn(current)
    },
    listen: fn => {
      subs.add(fn)
      return () => subs.delete(fn)
    }
  }
}

export function useValue(a) {
  const [val, setVal] = useState(() => a.get())
  useEffect(() => {
    setVal(a.get())
    return a.listen(v => setVal(v))
  }, [a])
  return val
}

const i18nStore = { bundles: {}, locale: 'en' }
export function __setI18nBundles(bundles) {
  i18nStore.bundles = bundles || {}
}

export function usePluginI18n() {
  return useCallback((key, ...args) => {
    const walk = src => key.split('.').reduce((cur, part) => (cur && typeof cur === 'object' ? cur[part] : undefined), src)
    const val = walk(i18nStore.bundles[i18nStore.locale]) ?? walk(i18nStore.bundles.en)
    if (typeof val === 'function') return String(val(...args))
    if (typeof val === 'string') return val
    return key
  }, [])
}

const sessionAtom = atom({ sessionId: 's-viewer', storedSessionId: 's-viewer' })
export function useComposerSession() {
  return useValue(sessionAtom)
}

export const host = {
  composer: {
    insertText: () => {},
    focus: () => {},
    register: () => () => {}
  },
  openSession: sid => {
    window.__HSW_TEST && window.__HSW_TEST.openedSessions.push(sid)
  },
  theme: { subscribe: () => () => {} },
  state: {
    focusedStoredSessionId: { get: () => 's-viewer' },
    focusedSessionId: { get: () => 's-viewer' }
  }
}

export function StatusDot({ tone = 'muted', className = '', title, ...rest }) {
  return createElement('span', {
    className: cn('sdk-status-dot', 'is-' + tone, className),
    title,
    ...rest
  })
}

export function SearchField({ value = '', onChange, placeholder = '', containerClassName = '', ...rest }) {
  return createElement('div', { className: cn('sdk-search', containerClassName) },
    createElement('input', {
      type: 'search',
      value,
      placeholder,
      onChange: e => onChange && onChange(e.target.value),
      style: { width: '100%', minWidth: 0 },
      ...rest
    })
  )
}

export function PanelEmpty({ title, description }) {
  return createElement('div', { className: 'sdk-empty' },
    createElement('strong', null, title),
    description ? createElement('div', null, description) : null
  )
}

export function MessageTextContent({ text = '' }) {
  return createElement('div', {
    className: 'sdk-prose',
    style: { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', wordBreak: 'break-word' }
  }, text)
}

export function GlyphSpinner({ ariaLabel = 'Running', className = '' }) {
  return createElement('span', { className: cn('sdk-spinner', className), 'aria-label': ariaLabel, role: 'status' }, '⠋')
}

export function DisclosureCaret({ open = false, className = '' }) {
  return createElement('span', { className: cn('sdk-caret', className), 'aria-hidden': 'true' }, open ? '⌄' : '›')
}

export function CopyButton({ label = 'Copy', className = '' }) {
  return createElement('button', { type: 'button', className: cn('sdk-copy', className) }, label)
}

export function writeClipboardText(text) {
  if (typeof navigator !== 'undefined' && navigator.clipboard && navigator.clipboard.writeText) {
    return navigator.clipboard.writeText(String(text || ''))
  }
  return Promise.resolve()
}
`

const HARNESS_ENTRY_CODE = `
import React, { createElement, Fragment } from 'react'
import { createRoot } from 'react-dom/client'
import * as SdkNs from '@hermes/plugin-sdk'
import plugin from ${JSON.stringify(pluginPath)}

const surfaces = {}
const eventListeners = new Set()
let wsListener = null
const storageMap = new Map()

const testState = {
  stateData: null,
  telemetryData: { ok: true, totals: { tool_calls: 0, proc: 0, cost_usd: 0, cacheHitRate: 0 }, members: [] },
  transcriptByMember: {},
  openedSessions: []
}

const ctx = {
  storage: {
    get: (k, defVal) => (storageMap.has(k) ? storageMap.get(k) : defVal),
    set: (k, v) => storageMap.set(k, v)
  },
  i18n: {
    register: bundles => SdkNs.__setI18nBundles(bundles),
    t: k => k,
    onLocaleChange: () => {}
  },
  onDispose: () => {},
  registerMany: () => () => {},
  register: entry => {
    if (entry && entry.area) surfaces[entry.area] = entry.render
  },
  onEvent: (_pattern, fn) => {
    eventListeners.add(fn)
    return () => eventListeners.delete(fn)
  },
  socket: (_path, onMsg) => {
    wsListener = onMsg
    return () => {
      if (wsListener === onMsg) wsListener = null
    }
  },
  rest: async url => {
    if (url.startsWith('/state')) {
      return testState.stateData || { ok: false, error: 'none' }
    }
    if (url.startsWith('/telemetry')) {
      return testState.telemetryData
    }
    if (url.startsWith('/transcript')) {
      const m = url.match(/[?&]member=([^&]+)/)
      const sid = m ? decodeURIComponent(m[1]) : ''
      const row = testState.transcriptByMember[sid] || { ok: true, name: sid, items: [], head: 0 }
      return { ...row }
    }
    return { ok: true }
  }
}

plugin.register(ctx)

function RootApp() {
  const renderTop = surfaces['composer.top']
  return createElement(
    SdkNs.QueryClientProvider,
    { client: SdkNs.queryClient },
    renderTop ? createElement(renderTop) : createElement(Fragment)
  )
}

const root = createRoot(document.getElementById('mount-top'))

window.__HSW_TEST = {
  openedSessions: testState.openedSessions,
  mount(initialState, initialTelemetry, initialTranscripts = {}) {
    testState.stateData = initialState
    if (initialTelemetry) testState.telemetryData = initialTelemetry
    testState.transcriptByMember = initialTranscripts
    root.render(createElement(RootApp))
  },
  setScenario(nextState, nextTelemetry, nextTranscripts) {
    if (nextState !== undefined) {
      testState.stateData = nextState
      SdkNs.queryClient.setQueryData(['hermes-swarm', 'state', 's-viewer', 'all'], nextState)
    }
    if (nextTelemetry !== undefined) {
      testState.telemetryData = nextTelemetry
      SdkNs.queryClient.setQueryData(['hermes-swarm', 'telemetry', 's-viewer', 'all'], nextTelemetry)
    }
    if (nextTranscripts !== undefined) {
      testState.transcriptByMember = nextTranscripts
    }
  },
  pushWs(msg) {
    if (msg && msg.type === 'hello' && msg.state) {
      testState.stateData = msg.state
      if (msg.telemetry) testState.telemetryData = msg.telemetry
    }
    if (msg && msg.type === 'patch') {
      const payload = msg.data || msg.patch
      if (payload && testState.stateData) {
        testState.stateData = { ...testState.stateData, ...payload }
      }
      if (msg.telemetry) testState.telemetryData = msg.telemetry
    }
    if (wsListener) wsListener(msg)
  },
  emitEvent(type, payload) {
    const ev = { type, payload }
    for (const fn of eventListeners) fn(ev)
  },
  setWidth(px) {
    document.getElementById('composer-host').style.setProperty('--host-width', px + 'px')
  },
  setTranscript(sid, data) {
    testState.transcriptByMember[sid] = data
  }
}
`

const queryCoreEntry = findFirstExisting([
  join(APP_NODE_MODULES, '@tanstack', 'query-core', 'build', 'modern', 'index.js'),
  findPnpmPkg('@tanstack+query-core@', join('@tanstack', 'query-core', 'build', 'modern', 'index.js'))
])
const schedulerEntry = findFirstExisting([
  join(APP_NODE_MODULES, 'scheduler', 'index.js'),
  findPnpmPkg('scheduler@', join('scheduler', 'index.js'))
])

const buildRes = await esbuild.build({
  stdin: {
    contents: HARNESS_ENTRY_CODE,
    resolveDir: dirname(pluginPath),
    sourcefile: 'harness-entry.js',
    loader: 'js'
  },
  bundle: true,
  write: false,
  format: 'esm',
  platform: 'browser',
  target: ['chrome120'],
  preserveSymlinks: false,
  nodePaths: [
    APP_NODE_MODULES,
    join(PNPM_DIR, 'node_modules')
  ],
  plugins: [
    {
      name: 'hermes-sdk-and-app-deps',
      setup(b) {
        b.onResolve({ filter: /^@hermes\/plugin-sdk$/ }, () => ({
          path: 'sdk-shim',
          namespace: 'hsw-sdk'
        }))
        b.onLoad({ filter: /^sdk-shim$/, namespace: 'hsw-sdk' }, () => ({
          contents: SDK_SHIM_CODE,
          resolveDir: APP_NODE_MODULES,
          loader: 'js'
        }))
        b.onResolve({ filter: /^(react|react\/jsx-runtime|react-dom\/client|@tanstack\/react-query|@tanstack\/query-core|scheduler)$/ }, args => {
          if (args.path === 'react') return { path: join(APP_NODE_MODULES, 'react', 'index.js') }
          if (args.path === 'react/jsx-runtime') return { path: join(APP_NODE_MODULES, 'react', 'jsx-runtime.js') }
          if (args.path === 'react-dom/client') return { path: join(APP_NODE_MODULES, 'react-dom', 'client.js') }
          if (args.path === '@tanstack/react-query') {
            return { path: join(APP_NODE_MODULES, '@tanstack', 'react-query', 'build', 'modern', 'index.js') }
          }
          if (args.path === '@tanstack/query-core' && queryCoreEntry) return { path: queryCoreEntry }
          if (args.path === 'scheduler' && schedulerEntry) return { path: schedulerEntry }
          return undefined
        })
      }
    }
  ]
})

const bundleJs = buildRes.outputFiles[0].text

const HTML_PAGE = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>hermes-swarm browser verification</title>
<style>
  :root {
    --ui-bg-base: #0b0b0c;
    --ui-bg-chrome: rgb(18, 19, 23);
    --ui-bg-elevated: rgb(25, 27, 32);
    --ui-bg-card: rgb(22, 24, 29);
    --ui-bg-secondary: rgb(22, 23, 28);
    --ui-bg-tertiary: rgb(32, 34, 41);
    --ui-bg-quaternary: rgb(44, 47, 56);
    --ui-row-hover-background: rgba(255, 255, 255, 0.05);
    --ui-text-primary: rgb(242, 244, 248);
    --ui-text-secondary: rgb(196, 201, 212);
    --ui-text-tertiary: rgb(148, 154, 168);
    --ui-text-quaternary: rgb(105, 111, 125);
    --ui-stroke-primary: rgba(255, 255, 255, 0.22);
    --ui-stroke-secondary: rgba(255, 255, 255, 0.14);
    --ui-stroke-tertiary: rgba(255, 255, 255, 0.08);
    --ui-accent: rgb(120, 174, 255);
    --ui-green: rgb(31, 138, 101);
    --ui-cyan: rgb(76, 127, 140);
    --ui-yellow: #d9a441;
    --ui-red: rgb(207, 45, 86);
    --ui-blue: rgb(96, 165, 250);
    --ui-orange: rgb(219, 112, 75);
    --ui-purple: rgb(158, 148, 213);
    --dt-font-mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    color-scheme: dark;
  }
  *, *::before, *::after { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    background: #0b0b0c;
    color: var(--ui-text-primary);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
    font-size: 14px;
  }
  #composer-host {
    width: var(--host-width, 480px);
    max-width: 100%;
    margin: 24px auto;
  }
  /* Faithful replica of apps/desktop/src/app/chat/composer/index.tsx:1460,1489 */
  .composer-surface {
    position: relative;
    z-index: 4;
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto 1fr;
    overflow: hidden;
    border-radius: 14px;
    border: 1px solid rgba(255, 255, 255, 0.12);
    background: #111317;
  }
  .composer-fade {
    position: relative;
    z-index: 1;
    display: flex;
    min-height: 0;
    width: 100%;
    flex-direction: column;
    gap: 6px;
    overflow: hidden;
    border-radius: inherit;
    padding: 8px 10px;
  }
  .composer-input-mock {
    height: 40px;
    border-radius: 8px;
    border: 1px solid rgba(255, 255, 255, 0.08);
    background: rgba(11, 11, 12, 0.55);
    padding: 10px 12px;
    color: var(--ui-text-quaternary);
    font-size: 13px;
  }
  .sdk-status-dot {
    display: inline-block;
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--ui-text-quaternary);
    flex: none;
  }
  .sdk-status-dot.is-good { background: var(--ui-green); }
  .sdk-status-dot.is-warn { background: var(--ui-yellow); }
  .sdk-status-dot.is-bad { background: var(--ui-red); }
</style>
</head>
<body>
  <div id="composer-host">
    <div class="composer-surface" data-slot="composer-surface">
      <div class="composer-fade" data-slot="composer-fade">
        <div id="mount-top"></div>
        <div class="composer-input-mock">Message Hermes…</div>
      </div>
    </div>
  </div>
  <script type="module" src="/bundle.js"></script>
</body>
</html>`

const server = http.createServer((req, res) => {
  const url = (req.url || '/').split('?')[0]
  if (url === '/bundle.js') {
    res.writeHead(200, { 'content-type': 'application/javascript; charset=utf-8' })
    res.end(bundleJs)
    return
  }
  if (url.endsWith('/events')) {
    res.writeHead(200, {
      'content-type': 'text/event-stream; charset=utf-8',
      'cache-control': 'no-cache',
      connection: 'keep-alive'
    })
    res.write(': ok\n\n')
    return
  }
  res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' })
  res.end(HTML_PAGE)
})

await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen))
const port = server.address().port
const BASE_URL = `http://127.0.0.1:${port}/`

// ── Test Fixture Builders ────────────────────────────────────────────────────

const NOW_S = Math.floor(Date.now() / 1000)

function makeStressState() {
  return {
    ok: true,
    viewer: { session: 's-viewer', unread: 2 },
    root_swarm: { short: 'sw-volt', owner: 's-coord' },
    swarm: { short: 'sw-volt', owner: 's-coord' },
    status: { run_status: 'running', closed: false },
    active_scope: { scope_id: 'all', label: 'All Scopes (physics-collision-solver-engine)' },
    scopes_tree: [
      { scope_id: 'sc-root', label: 'Primary', depth: 0, active_count: 3, member_count: 5 },
      { scope_id: 'sc-phys', label: 'physics-collision-solver-engine', depth: 1, attempt: 2, max_attempts: 3, active_count: 2, member_count: 3 },
      { scope_id: 'sc-ui', label: 'desktop-surface-responsive-grid', depth: 1, attempt: 1, max_attempts: 2, active_count: 1, member_count: 2 }
    ],
    tree_counts: { active: 3, members: 5 },
    counts: { active: 3, members: 5, messages: 12 },
    board_head_seq: 12,
    slice_revs: { overview: 1, members: 1, board: 1, graph: 1, activity: 1 },
    awaiting: {
      needs_you: false,
      total: 1,
      escalations_resolved: [
        { seq: 11, audience: 'internal', sender_label: 'physics-solver', waiting_on_label: 'coordinator', summary: 'Verify narrowphase tolerance before merge', resolved: false }
      ]
    },
    overview: {
      goal_title: 'Volt Cascade — Real-Time Physics Engine & Responsive Cockpit',
      goal: 'Deliver sub-millisecond collision resolution with zero-overflow desktop telemetry.',
      tasks_summary: { done: 4, total: 9, skipped: 1 },
      locks: ['crates/physics-core/src/narrowphase/gjk_epa_solver.rs', 'packages/desktop/plugin.js'],
      workstreams: [
        {
          id: 'ws-phys',
          title: 'Narrowphase Collision & SIMD Solver — Extended Pipeline Verification Workstream',
          state: 'active',
          done: 2,
          total: 4,
          telemetry: { tool_calls: 1248, tokens: 64950000 },
          active_activity: { kind: 'tool', label: 'Running cargo check --workspace --all-targets in crates/physics-core', since_ts: NOW_S - 127 },
          members: [
            { session: 's-coord', name: 'coordinator', role: 'coordinator', state: 'working' },
            { session: 's-phy', name: 'physics-solver', role: 'coder', state: 'working', waiting_on_label: 'coordinator' }
          ]
        },
        {
          id: 'ws-ui',
          title: 'Desktop Cockpit Layout & Metrics',
          state: 'review',
          done: 2,
          total: 3,
          telemetry: { tool_calls: 315, tokens: 3682094 },
          members: [
            { session: 's-ui', name: 'desktop-ui-designer', role: 'coder', state: 'review' },
            { session: 's-qa', name: 'qa-regression-verifier', role: 'verifier', state: 'waiting' }
          ]
        }
      ],
      team_preview: [
        {
          session: 's-coord',
          name: 'coordinator',
          role: 'coordinator',
          state: 'working',
          last_seq: 12,
          telemetry: { tool_calls: 1248, tokens: 64950000 },
          live_activity: { kind: 'tool', label: 'Running cargo check --workspace --all-targets in crates/physics-core/src/solver.rs', since_ts: NOW_S - 127 },
          last_message_preview: 'Checking solver convergence across substeps'
        },
        {
          session: 's-phy',
          name: 'physics-solver',
          role: 'coder',
          state: 'working',
          waiting_on_label: 'coordinator',
          last_seq: 11,
          telemetry: { tool_calls: 842, tokens: 12400000 },
          live_activity: { kind: 'think', label: 'Auditing IEEE-754 denormal clamping in broadphase/bvh_tree.rs', since_ts: NOW_S - 45 }
        },
        {
          session: 's-ui',
          name: 'desktop-ui-designer',
          role: 'coder',
          state: 'review',
          last_seq: 10,
          telemetry: { tool_calls: 315, tokens: 3682094 },
          last_message_preview: 'Ready for visual verification'
        }
      ]
    },
    members: [
      {
        session: 's-coord',
        name: 'coordinator',
        role: 'coordinator',
        group: 'team',
        state: 'working',
        model: 'claude-opus-4-6-thinking-preview',
        tasks_done: 1,
        tasks_total: 4,
        wake_count: 3,
        last_seq: 12,
        unread: 3,
        scope_id: 'sc-phys',
        scope_label: 'physics-collision-solver-engine',
        active_claims: ['crates/physics-core/src/narrowphase/gjk_epa_solver.rs'],
        telemetry: { tool_calls: 1248, tokens: 64950000 },
        live_activity: { kind: 'tool', label: 'Running cargo check --workspace --all-targets in crates/physics-core/src/narrowphase/gjk_epa_solver.rs', since_ts: NOW_S - 127 },
        last_message_preview: 'Dispatching solver patch + verification gates'
      },
      {
        session: 's-phy',
        name: 'physics-solver',
        role: 'coder',
        group: 'team',
        state: 'working',
        model: 'deepseek-v4.1-flash-preview',
        tasks_done: 3,
        tasks_total: 5,
        wake_count: 2,
        waiting_on_label: 'coordinator',
        last_seq: 11,
        telemetry: { tool_calls: 842, tokens: 12400000 },
        live_activity: { kind: 'think', label: 'Verifying SIMD quaternion normalization across substeps in Integrator.ts', since_ts: NOW_S - 45 },
        last_message_preview: 'Posted GJK penetration fix #11'
      },
      {
        session: 's-ui',
        name: 'desktop-ui-designer',
        role: 'coder',
        group: 'team',
        state: 'review',
        model: 'gemini-3-pro-high',
        tasks_done: 2,
        tasks_total: 2,
        last_seq: 10,
        telemetry: { tool_calls: 315, tokens: 3682094 },
        objective: 'Zero-overflow container queries and responsive telemetry'
      },
      {
        session: 's-qa',
        name: 'qa-regression-verifier',
        role: 'verifier',
        group: 'team',
        state: 'waiting',
        model: 'gpt-5.3-codex-extra-high',
        last_seq: 9,
        telemetry: { tool_calls: 94, tokens: 890000 },
        objective: 'Stress-test multi-agent collision pipeline & memory bounds'
      },
      {
        session: 's-old',
        name: 'legacy-briefer',
        role: 'briefer',
        group: 'retired',
        status: 'departed',
        state: 'retired',
        last_seq: 2
      }
    ],
    messages: [
      {
        board_seq: 11,
        sender_session: 's-phy',
        sender: 'physics-solver',
        to_session: 's-coord',
        to_label: 'coordinator',
        kind: 'need_decision',
        body: '**Tolerance check** for `gjk_epa_solver.rs` #11:\n```rust\nlet epsilon = f32::EPSILON * 64.0; // very_long_non_breaking_identifier_token_for_scroll_containment_verification_across_narrow_viewports\n```\n- Ready for `@coordinator` sign-off.',
        ts: NOW_S - 40
      },
      {
        board_seq: 12,
        sender_session: 's-coord',
        sender: 'coordinator',
        to_session: 's-ui',
        to_label: 'desktop-ui-designer',
        kind: 'steer',
        woke_recipient: true,
        body: '@desktop-ui-designer Proceed with visual pass on `Volt Cascade` #11',
        ts: NOW_S - 10
      }
    ],
    graph: {
      clusters: [
        { id: 'ws-phys', title: 'Narrowphase Collision & SIMD Solver', state: 'active', done: 2, total: 4, member_ids: ['s-coord', 's-phy', 's-old'] },
        { id: 'ws-ui', title: 'Desktop Cockpit Layout & Metrics', state: 'review', done: 2, total: 3, member_ids: ['s-ui', 's-qa'] }
      ],
      nodes: [
        { id: 's-coord', session: 's-coord', label: 'coordinator', state: 'working', is_authority: true, cluster_id: 'ws-phys', wake_count: 3 },
        { id: 's-phy', session: 's-phy', label: 'physics-solver', state: 'working', cluster_id: 'ws-phys', wake_count: 2 },
        { id: 's-ui', session: 's-ui', label: 'desktop-ui-designer', state: 'review', cluster_id: 'ws-ui' },
        { id: 's-qa', session: 's-qa', label: 'qa-regression-verifier', state: 'waiting', cluster_id: 'ws-ui' },
        { id: 's-old', session: 's-old', label: 'legacy-briefer', state: 'retired', cluster_id: 'ws-phys' }
      ],
      edges: [
        { from: 's-phy', to: 's-coord', count: 3, kind: 'need_decision', last_seq: 11 },
        { from: 's-coord', to: 's-ui', count: 2, kind: 'steer', last_seq: 12 }
      ],
      events: [
        { seq: 11, ts: NOW_S - 40, from: 's-phy', to: 's-coord', kind: 'need_decision', summary: 'Tolerance check' },
        { seq: 12, ts: NOW_S - 10, from: 's-coord', to: 's-ui', kind: 'steer', summary: 'Proceed with visual pass' }
      ]
    }
  }
}

function makeStressTelemetry(toolCalls = 2499, proc = 81922094) {
  return {
    ok: true,
    totals: { tool_calls: toolCalls, proc, cost_usd: 1.84, cacheHitRate: 0.78 },
    members: [
      { session: 's-coord', telemetry: { tool_calls: 1248, proc: 64950000 } },
      { session: 's-phy', telemetry: { tool_calls: 842, proc: 12400000 } },
      { session: 's-ui', telemetry: { tool_calls: 315, proc: 3682094 } }
    ]
  }
}

function makeStressTranscripts() {
  return {
    's-coord': {
      ok: true,
      name: 'coordinator',
      head: 3,
      items: [
        { id: 1, role: 'user', text: 'Coordinate Volt Cascade narrowphase solver + cockpit polish.' },
        {
          id: 2,
          role: 'assistant',
          reasoning: 'Checking step dependencies and validating telemetry pipeline boundaries across workers.',
          tool_calls: [
            {
              id: 'tc-1',
              name: 'terminal',
              arguments: JSON.stringify({ command: 'cargo check --workspace --all-targets --manifest-path crates/physics-core/Cargo.toml' })
            }
          ],
          tool_call_labels: {
            'tc-1': [
              {
                name: 'terminal',
                emoji: '⌘',
                text: 'Running cargo check --workspace --all-targets --manifest-path crates/physics-core/Cargo.toml',
                preview: 'Finished dev profile in 12.4s'
              }
            ]
          }
        },
        { id: 3, role: 'tool', tool_call_id: 'tc-1', name: 'terminal', text: 'Finished dev [unoptimized + debuginfo] target(s) in 12.4s' }
      ]
    }
  }
}

// ── Launch Chromium & Execute All 4 Suites ───────────────────────────────────

let failed = 0
function assertCheck(name, ok, detail = '') {
  if (ok) {
    console.log(`ok   ${name}${detail ? ` (${detail})` : ''}`)
  } else {
    failed++
    console.error(`FAIL ${name}${detail ? ` — ${detail}` : ''}`)
  }
}

const executablePath = findChromiumExe()
const browser = await chromium.launch({
  headless: true,
  ...(executablePath ? { executablePath } : {})
})

try {
  const context = await browser.newContext({ viewport: { width: 1400, height: 960 }, deviceScaleFactor: 1 })
  const page = await context.newPage()

  const consoleErrors = []
  const pageErrors = []
  page.on('console', msg => {
    if (msg.type() === 'error') consoleErrors.push(msg.text())
  })
  page.on('pageerror', err => {
    pageErrors.push(String(err && err.stack ? err.stack : err))
  })

  await page.goto(BASE_URL, { waitUntil: 'domcontentloaded' })
  await page.waitForFunction(() => Boolean(window.__HSW_TEST))

  if (screenshotsDir) mkdirSync(screenshotsDir, { recursive: true })

  // Mount initial stress state & deliver WS hello
  const initState = makeStressState()
  const initTele = makeStressTelemetry()
  const initTx = makeStressTranscripts()
  await page.evaluate(
    ({ st, tel, tx }) => {
      window.__HSW_TEST.mount(st, tel, tx)
      window.__HSW_TEST.pushWs({ type: 'hello', state: st, telemetry: tel })
    },
    { st: initState, tel: initTele, tx: initTx }
  )
  await page.waitForSelector('.hsw-band')

  // Helper: check overflow across rendered selectors inside #mount-top
  async function measureOverflow(selectors) {
    return page.evaluate(sels => {
      const issues = []
      const hostEl = document.querySelector('#mount-top')
      const hostRect = hostEl ? hostEl.getBoundingClientRect() : null
      for (const sel of sels) {
        const els = document.querySelectorAll(sel)
        els.forEach((el, idx) => {
          const rect = el.getBoundingClientRect()
          if (rect.width <= 0 || rect.height <= 0) return
          const cs = getComputedStyle(el)
          // Allow intentional horizontal scrollers (breadcrumbs, code pre) unless parent leaks
          const isHScroller = sel === '.hsw-md-pre' || sel === '.hsw-breadcrumbs'
          if (!isHScroller && el.scrollWidth > el.clientWidth + 1.5 && cs.overflowX !== 'auto' && cs.overflowX !== 'scroll') {
            issues.push(`${sel}[${idx}] scrollWidth=${Math.round(el.scrollWidth)} > clientWidth=${Math.round(el.clientWidth)}`)
          }
          if (hostRect && rect.right > hostRect.right + 1.5) {
            issues.push(`${sel}[${idx}] rect.right=${Math.round(rect.right)} > host.right=${Math.round(hostRect.right)}`)
          }
          // Check visible leaf text/status/badge children against card boundary
          if (['.hsw-ws-card', '.hsw-team-card', '.hsw-member-card', '.hsw-drawer-head', '.hsw-foot', '.hsw-band'].includes(sel)) {
            const kids = el.querySelectorAll('span, button, div, strong')
            kids.forEach(kid => {
              if (kid.classList.contains('hsw-absorb-chip')) return
              const kr = kid.getBoundingClientRect()
              if (kr.width <= 0 || kr.height <= 0) return
              if (kr.right > rect.right + 1.5) {
                issues.push(`${sel}[${idx}] child .${(kid.className || '').toString().trim()} right=${Math.round(kr.right)} > parent.right=${Math.round(rect.right)}`)
              }
            })
          }
        })
      }
      return issues
    }, selectors)
  }

  // ── SUITE 1: Zero Horizontal Overflow across 340px, 480px, 760px, 1200px ──
  const WIDTHS = [340, 480, 760, 1200]
  const OVERFLOW_SELECTORS = [
    '.hsw-root',
    '.hsw-band',
    '.hsw-panel',
    '.hsw-head',
    '.hsw-tabs',
    '.hsw-breadcrumbs',
    '.hsw-ws-card',
    '.hsw-team-card',
    '.hsw-member-card',
    '.hsw-member-meta',
    '.hsw-activity-pill',
    '.hsw-lock-pill',
    '.hsw-board-card',
    '.hsw-md-pre',
    '.hsw-drawer',
    '.hsw-drawer-head',
    '.hsw-tool-card',
    '.hsw-graph',
    '.hsw-graph-bar',
    '.hsw-scrubber-track',
    '.hsw-scrubber-thumb-pos',
    '.hsw-event-callout',
    '.hsw-foot'
  ]

  for (const w of WIDTHS) {
    await page.evaluate(px => window.__HSW_TEST.setWidth(px), w)
    await page.waitForTimeout(80)

    // Ensure collapsed first -> measure Band
    const isExpanded = await page.locator('.hsw-panel').count()
    if (isExpanded > 0) await page.click('.hsw-band')
    await page.waitForSelector('.hsw-panel', { state: 'detached' })
    let issues = await measureOverflow(['.hsw-root', '.hsw-band'])
    assertCheck(`Overflow [${w}px] Band`, issues.length === 0, issues.slice(0, 3).join('; '))

    // Expand -> Overview
    await page.click('.hsw-band')
    await page.waitForSelector('.hsw-panel')
    await page.getByRole('tab', { name: /Overview/i }).click()
    await page.waitForTimeout(80)
    issues = await measureOverflow(OVERFLOW_SELECTORS)
    assertCheck(`Overflow [${w}px] Overview`, issues.length === 0, issues.slice(0, 3).join('; '))
    if (screenshotsDir && (w === 340 || w === 1200)) {
      await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, `${w === 1200 ? '1024' : w}_overview.png`) })
    }

    // Board
    await page.getByRole('tab', { name: /Board/i }).click()
    await page.waitForSelector('.hsw-board-card')
    await page.waitForTimeout(60)
    issues = await measureOverflow(OVERFLOW_SELECTORS)
    assertCheck(`Overflow [${w}px] Board`, issues.length === 0, issues.slice(0, 3).join('; '))

    // Members (+ LaneDetail drilldown when narrow, split when wide)
    await page.getByRole('tab', { name: /Members/i }).click()
    await page.waitForSelector('.hsw-member-card')
    await page.waitForTimeout(90)
    issues = await measureOverflow(OVERFLOW_SELECTORS)
    assertCheck(`Overflow [${w}px] Members`, issues.length === 0, issues.slice(0, 3).join('; '))
    if (screenshotsDir && (w === 340 || w === 1200)) {
      await page.locator('#composer-host').screenshot({
        path: join(screenshotsDir, w === 1200 ? '1024_split_members.png' : '340_members.png')
      })
    }

    // Click coordinator to verify LaneDetail (and back button when < 820px)
    await page.locator('.hsw-member-card').first().click()
    await page.waitForSelector('.hsw-drawer-head')
    await page.waitForTimeout(80)
    issues = await measureOverflow(OVERFLOW_SELECTORS)
    assertCheck(`Overflow [${w}px] LaneDetail`, issues.length === 0, issues.slice(0, 3).join('; '))
    if (w < 820) {
      const backBtn = page.locator('.hsw-back-btn')
      if ((await backBtn.count()) > 0) await backBtn.click()
    }

    // Graph (Hive + Mentions)
    await page.getByRole('tab', { name: /Graph/i }).click()
    await page.waitForSelector('.hsw-graph')
    await page.waitForTimeout(90)
    issues = await measureOverflow(OVERFLOW_SELECTORS)
    assertCheck(`Overflow [${w}px] Graph Clusters`, issues.length === 0, issues.slice(0, 3).join('; '))
    if (screenshotsDir && w === 480) {
      await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, '480_graph.png') })
    }
    await page.getByRole('button', { name: /Message flow/i }).click()
    await page.waitForTimeout(80)
    issues = await measureOverflow(OVERFLOW_SELECTORS)
    assertCheck(`Overflow [${w}px] Graph Message flow`, issues.length === 0, issues.slice(0, 3).join('; '))
    await page.getByRole('button', { name: /Clusters/i }).click()
  }

  // ── SUITE 2: Real <AbsorbMetric> Live Motion, Zero Clipping & Repeat Re-Flash ──
  await page.evaluate(() => window.__HSW_TEST.setWidth(760))
  await page.getByRole('tab', { name: /Overview/i }).click()
  await page.waitForSelector('.hsw-foot')
  await page.waitForTimeout(80)

  async function sampleAbsorbBurst(targetSelector, patchFn) {
    const restColor = await page.evaluate(sel => {
      const val = document.querySelector(`${sel} .hsw-absorb-val`)
      return val ? getComputedStyle(val).color : ''
    }, targetSelector)

    const samplingPromise = page.evaluate(sel => {
      return new Promise(resolveSampling => {
        const root = document.querySelector(sel)
        const val = root ? root.querySelector('.hsw-absorb-val') : null
        const fade = document.querySelector('.composer-fade')
        const samples = []
        const t0 = performance.now()
        let timer = null
        function step() {
          const chips = root ? [...root.querySelectorAll('.hsw-absorb-chip')] : []
          const chipRects = chips.map(c => {
            const r = c.getBoundingClientRect()
            const cs = getComputedStyle(c)
            return {
              top: r.top,
              bottom: r.bottom,
              animName: cs.animationName,
              playState: cs.animationPlayState
            }
          })
          const valCs = val ? getComputedStyle(val) : null
          const valRect = val ? val.getBoundingClientRect() : null
          const fadeRect = fade ? fade.getBoundingClientRect() : null
          samples.push({
            t: Math.round(performance.now() - t0),
            chipCount: chips.length,
            chipRects,
            valTop: valRect ? valRect.top : null,
            valColor: valCs ? valCs.color : '',
            hasImpClass: root ? /is-imp-/.test(root.className) : false,
            fadeTop: fadeRect ? fadeRect.top : null,
            fadeBottom: fadeRect ? fadeRect.bottom : null
          })
          if (performance.now() - t0 < 1250) {
            timer = setTimeout(step, 35)
          } else {
            resolveSampling(samples)
          }
        }
        step()
      })
    }, targetSelector)

    await patchFn()
    const samples = await samplingPromise
    return { restColor, samples }
  }

  // Locate Footer Tokens AbsorbMetric cleanly via title attribute
  const tokSelector = '.hsw-foot [title*="tokens" i]'
  const tokTitleOk = await page.evaluate(sel => Boolean(document.querySelector(sel)), tokSelector)
  assertCheck('AbsorbMetric target selector resolves Footer tokens', tokTitleOk)

  // Patch #1
  const burst1 = await sampleAbsorbBurst(tokSelector, () =>
    page.evaluate(
      ({ st, tel }) => window.__HSW_TEST.pushWs({ type: 'patch', rev: 2, slice_revs: st.slice_revs, data: st, telemetry: tel }),
      {
        st: {
          ...initState,
          slice_revs: { ...initState.slice_revs, overview: 2, activity: 2 },
          counts: { active: 4, members: 5, messages: 13 },
          tree_counts: { active: 4, members: 5 },
          board_head_seq: 13
        },
        tel: makeStressTelemetry(2502, 81964094)
      }
    )
  )
  const spawned1 = burst1.samples.filter(s => s.chipCount > 0)
  const animOk1 = spawned1.some(s => s.chipRects.some(c => c.animName !== 'none' && c.playState === 'running'))
  const aboveAnchor1 = spawned1.some(s => s.chipRects.some(c => s.valTop !== null && c.top < s.valTop))
  const minChipTop1 = spawned1.length ? Math.min(...spawned1.flatMap(s => s.chipRects.map(c => c.top))) : 0
  const maxChipTop1 = spawned1.length ? Math.max(...spawned1.flatMap(s => s.chipRects.map(c => c.top))) : 0
  const flashed1 = burst1.samples.some(s => s.hasImpClass || (s.valColor && s.valColor !== burst1.restColor))
  const settled1 = burst1.samples[burst1.samples.length - 1]
  const resetAfter1 = Boolean(settled1 && !settled1.hasImpClass && settled1.valColor === burst1.restColor)

  assertCheck('AbsorbMetric Patch #1 spawns running delta chip', spawned1.length > 0 && animOk1, `frames=${spawned1.length}`)
  assertCheck('AbsorbMetric Patch #1 dives downward from above anchor', aboveAnchor1 && maxChipTop1 > minChipTop1 + 2, `top=${minChipTop1.toFixed(1)}->${maxChipTop1.toFixed(1)}`)
  assertCheck('AbsorbMetric Patch #1 flashes impact color then resets to resting color', flashed1 && resetAfter1, `rest=${burst1.restColor}, settled=${settled1 && settled1.valColor}, impEnd=${settled1 && settled1.hasImpClass}`)

  // Patch #2 (verify repeat flash!)
  const burst2 = await sampleAbsorbBurst(tokSelector, () =>
    page.evaluate(
      ({ st, tel }) => window.__HSW_TEST.pushWs({ type: 'patch', rev: 3, slice_revs: st.slice_revs, data: st, telemetry: tel }),
      {
        st: {
          ...initState,
          slice_revs: { ...initState.slice_revs, overview: 3, activity: 3 },
          counts: { active: 4, members: 5, messages: 14 },
          tree_counts: { active: 4, members: 5 },
          board_head_seq: 14
        },
        tel: makeStressTelemetry(2505, 81999094)
      }
    )
  )
  const spawned2 = burst2.samples.filter(s => s.chipCount > 0)
  const flashed2 = burst2.samples.some(s => s.hasImpClass || (s.valColor && s.valColor !== burst2.restColor))
  const settled2 = burst2.samples[burst2.samples.length - 1]
  const resetAfter2 = Boolean(settled2 && !settled2.hasImpClass && settled2.valColor === burst2.restColor)
  assertCheck('AbsorbMetric Patch #2 spawns chip & re-flashes again', spawned2.length > 0 && flashed2 && resetAfter2, `frames=${spawned2.length}`)

  // Collapsed Band inside composer-fade (`overflow: hidden`) zero-clipping check
  await page.click('.hsw-band')
  await page.waitForSelector('.hsw-panel', { state: 'detached' })
  const bandSelector = '.hsw-band .hsw-pill.hsw-absorb'
  const burstBand = await sampleAbsorbBurst(bandSelector, () =>
    page.evaluate(st => window.__HSW_TEST.pushWs({ type: 'patch', rev: 4, slice_revs: st.slice_revs, data: st }), {
      ...initState,
      board_head_seq: 15,
      live_rev: 4,
      slice_revs: { ...initState.slice_revs, overview: 4, activity: 4 },
      counts: { active: 4, members: 5, messages: 15 },
      tree_counts: { active: 4, members: 5 },
      viewer: { session: 's-viewer', unread: 5 }
    })
  )
  const bandSpawned = burstBand.samples.filter(s => s.chipCount > 0)
  const bandUnclipped =
    bandSpawned.length > 0 &&
    bandSpawned.every(s =>
      s.chipRects.every(c => (s.fadeTop === null || c.top >= s.fadeTop - 1) && (s.fadeBottom === null || c.bottom <= s.fadeBottom + 1))
    )
  assertCheck('AbsorbMetric collapsed Band chips stay unclipped inside composer-fade', bandUnclipped, `frames=${bandSpawned.length}`)

  // ── SUITE 3: Real Volt Cascade Graph Progression (Unclustered Members -> Explicit Clusters) ──
  await page.click('.hsw-band')
  await page.waitForSelector('.hsw-panel')
  await page.getByRole('tab', { name: /Graph/i }).click()

  const voltUnclusteredState = {
    ...initState,
    board_head_seq: 20,
    rev: 'r20',
    live_rev: 20,
    slice_revs: { overview: 20, members: 20, board: 20, graph: 20, activity: 20 },
    overview: { ...initState.overview, workstreams: [] },
    graph: {
      clusters: [],
      nodes: [
        { id: 's-coord', session: 's-coord', label: 'coordinator', state: 'working', is_authority: true, cluster_id: 'coordinator' },
        { id: 's-phy', session: 's-phy', label: 'physics-solver', state: 'working', cluster_id: 'other' },
        { id: 's-ui', session: 's-ui', label: 'desktop-ui-designer', state: 'working', cluster_id: 'other' },
        { id: 's-qa', session: 's-qa', label: 'qa-regression-verifier', state: 'waiting', cluster_id: 'other' },
        { id: 's-old', session: 's-old', label: 'legacy-briefer', state: 'retired', cluster_id: 'other' }
      ],
      edges: [{ from: 's-coord', to: 's-phy', count: 1, kind: 'steer', last_seq: 1 }],
      timeline: {
        events: [{ seq: 1, ts: NOW_S - 5, from: 's-coord', to: 's-phy', kind: 'steer', summary: 'Start physics solver' }]
      }
    }
  }
  await page.evaluate(st => window.__HSW_TEST.setScenario(st), voltUnclusteredState)
  await page.waitForTimeout(140)

  const hiveInitial = await page.evaluate(() => ({
    hexCount: document.querySelectorAll('.hsw-hex-group').length,
    memberNodes: document.querySelectorAll('.hsw-hex-member').length,
    compactCells: document.querySelectorAll('.hsw-hive-cell').length,
    text: document.querySelector('.hsw-graph')?.textContent || ''
  }))
  assertCheck(
    'Graph Hive renders unclustered active workers alongside Coordinator (never lone Coordinator)',
    hiveInitial.hexCount >= 2 && hiveInitial.memberNodes >= 3 && !hiveInitial.text.includes('Physics Engine'),
    `hex=${hiveInitial.hexCount}, members=${hiveInitial.memberNodes}`
  )

  const voltClusteredState = {
    ...voltUnclusteredState,
    board_head_seq: 21,
    rev: 'r21',
    live_rev: 21,
    slice_revs: { overview: 21, members: 21, board: 21, graph: 21, activity: 21 },
    graph: {
      clusters: [
        { id: 'ws-phys', title: 'Physics Engine', state: 'active', done: 1, total: 2, member_ids: ['s-coord', 's-phy'] },
        { id: 'ws-ui', title: 'UI Polish', state: 'active', done: 1, total: 2, member_ids: ['s-ui', 's-qa'] }
      ],
      nodes: [
        { id: 's-coord', session: 's-coord', label: 'coordinator', state: 'working', is_authority: true, cluster_id: 'ws-phys' },
        { id: 's-phy', session: 's-phy', label: 'physics-solver', state: 'working', cluster_id: 'ws-phys' },
        { id: 's-ui', session: 's-ui', label: 'desktop-ui-designer', state: 'working', cluster_id: 'ws-ui' },
        { id: 's-qa', session: 's-qa', label: 'qa-regression-verifier', state: 'waiting', cluster_id: 'ws-ui' }
      ],
      edges: [
        { from: 's-coord', to: 's-phy', count: 1, kind: 'steer', last_seq: 1 },
        { from: 's-coord', to: 's-ui', count: 1, kind: 'steer', last_seq: 2 }
      ],
      timeline: {
        events: [
          ...voltUnclusteredState.graph.timeline.events,
          { seq: 2, ts: NOW_S, from: 's-coord', to: 's-ui', kind: 'steer', summary: 'Polish desktop layout' }
        ]
      }
    }
  }
  await page.evaluate(st => window.__HSW_TEST.pushWs({ type: 'patch', rev: st.rev, live_rev: st.live_rev, slice_revs: st.slice_revs, data: st }), voltClusteredState)
  await page.waitForTimeout(140)
  const graphText = await page.evaluate(() => document.querySelector('.hsw-graph')?.textContent || '')
  assertCheck(
    'Graph progresses live to updated Physics Engine & UI Polish clusters',
    graphText.includes('Physics Engine') && graphText.includes('UI Polish')
  )

  // ── SUITE 4: Real Live Member Streaming (`reasoning.delta`, `tool.*`, `stream.settled`) ──
  await page.getByRole('tab', { name: /Members/i }).click()
  await page.waitForSelector('.hsw-member-card')
  await page.locator('.hsw-member-card').first().click()
  await page.waitForSelector('.hsw-drawer-head')

  const longThinking = 'Analyzing broadphase AABB tree splits and GPU buffer alignment.\n'.repeat(180) // >10KB
  await page.evaluate(
    ({ think, ts }) => {
      window.__HSW_TEST.emitEvent('plugin.hermes-swarm.reasoning.delta', {
        session_id: 's-coord',
        delta: think,
        stream_gen: 2,
        seq: 1,
        ts
      })
      window.__HSW_TEST.emitEvent('plugin.hermes-swarm.tool.start', {
        session_id: 's-coord',
        tool_call_id: 'tc-live-1',
        tool_name: 'terminal',
        label: 'Running pytest packages/plugin/tests/ -q',
        stream_gen: 2,
        seq: 2,
        ts: ts + 0.05
      })
    },
    { think: longThinking, ts: Date.now() / 1000 }
  )
  await page.waitForTimeout(120)

  const liveStreamUi = await page.evaluate(() => {
    const txt = document.querySelector('.hsw-drawer')?.innerText || ''
    return {
      hasThinking: Boolean(document.querySelector('.hsw-thinking-block')),
      hasRunningTool: Boolean(document.querySelector('.hsw-tool-card.is-running')),
      hasToolLabel: txt.includes('Running pytest') || txt.includes('terminal')
    }
  })
  assertCheck(
    'LaneDetail renders 10KB live thinking + active tool card smoothly',
    liveStreamUi.hasThinking && liveStreamUi.hasRunningTool && liveStreamUi.hasToolLabel,
    JSON.stringify(liveStreamUi)
  )

  await page.evaluate(ts => {
    window.__HSW_TEST.emitEvent('plugin.hermes-swarm.tool.complete', {
      session_id: 's-coord',
      tool_call_id: 'tc-live-1',
      tool_name: 'terminal',
      exit_code: 0,
      stream_gen: 2,
      seq: 3,
      ts
    })
    window.__HSW_TEST.emitEvent('plugin.hermes-swarm.stream.delta', {
      session_id: 's-coord',
      delta: 'All narrowphase solver assertions passed.',
      stream_gen: 2,
      seq: 4,
      ts: ts + 0.05
    })
    window.__HSW_TEST.emitEvent('plugin.hermes-swarm.stream.settled', {
      session_id: 's-coord',
      stream_gen: 2,
      settled_ts: ts + 0.1,
      ts: ts + 0.1
    })
  }, Date.now() / 1000)
  await page.waitForTimeout(120)
  const settledText = await page.locator('.hsw-drawer').innerText()
  assertCheck(
    'LaneDetail preserves settled stream text without blank blink',
    settledText.includes('All narrowphase solver assertions passed.')
  )

  assertCheck('Zero console errors during Chromium verification', consoleErrors.length === 0, consoleErrors.join(' | '))
  assertCheck('Zero uncaught page errors during Chromium verification', pageErrors.length === 0, pageErrors.join(' | '))
} finally {
  await browser.close()
  server.close()
}

if (failed > 0) {
  console.error(`\nBROWSER_VERIFY_FAILED (${failed} check(s) failed)`)
  process.exit(1)
}
console.log('\nALL BROWSER VERIFICATION CHECKS PASSED')

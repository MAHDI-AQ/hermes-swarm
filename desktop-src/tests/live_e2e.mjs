// Real live-gateway end-to-end Playwright verification for packages/desktop/plugin.js.
//
// Mounts the REAL compiled packages/desktop/plugin.js inside headless Chromium
// (with --mute-audio and guaranteed Windows process-tree cleanup) and points
// ctx.rest and ctx.socket('/ws') DIRECTLY at a live uvicorn server mounting
// packages/plugin/dashboard/plugin_api.py — ZERO stubbed API responses!
//
// Usage:
//   node packages/desktop/tests/live_e2e.mjs BASE_URL SESSION_ID SCOPE_ID

import { spawnSync } from 'node:child_process'
import { existsSync, readdirSync } from 'node:fs'
import http from 'node:http'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const DEFAULT_PLUGIN = resolve(HERE, '..', '..', 'desktop', 'plugin.js')

const [rawBaseUrl, rawSessionId, rawScopeId] = process.argv.slice(2)
if (!rawBaseUrl || !rawSessionId || !rawScopeId) {
  console.error('Usage: node packages/desktop/tests/live_e2e.mjs BASE_URL SESSION_ID SCOPE_ID')
  process.exit(2)
}

const parsedBase = new URL(rawBaseUrl)
const GATEWAY_ORIGIN = parsedBase.origin
const API_BASE = rawBaseUrl.includes('/api/plugins/')
  ? rawBaseUrl.replace(/\/+$/, '')
  : `${GATEWAY_ORIGIN}/api/plugins/hermes-swarm`
const WS_API_BASE = API_BASE.replace(/^http:/i, 'ws:').replace(/^https:/i, 'wss:')
const SESSION_ID = String(rawSessionId).trim()
const SCOPE_ID = String(rawScopeId).trim()

if (!existsSync(DEFAULT_PLUGIN)) {
  console.error(`plugin.js not found: ${DEFAULT_PLUGIN}`)
  process.exit(2)
}

const HERMES_HOME =
  process.env.HERMES_HOME ||
  (process.platform === 'win32' && process.env.LOCALAPPDATA
    ? join(process.env.LOCALAPPDATA, 'hermes')
    : join(homedir(), '.hermes'))
const HERMES_AGENT = join(HERMES_HOME, 'hermes-agent')
const LOCAL_TEST_NODE_MODULES = join(HERE, 'node_modules')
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
  join(LOCAL_TEST_NODE_MODULES, 'playwright', 'index.mjs'),
  join(LOCAL_TEST_NODE_MODULES, 'playwright', 'index.js'),
  join(PNPM_DIR, 'node_modules', 'playwright', 'index.mjs'),
  join(PNPM_DIR, 'node_modules', 'playwright', 'index.js'),
  join(APP_NODE_MODULES, 'playwright', 'index.mjs'),
  findPnpmPkg('playwright@', join('playwright', 'index.mjs'))
])
const esbuildEntry = findFirstExisting([
  join(LOCAL_TEST_NODE_MODULES, 'esbuild', 'lib', 'main.js'),
  join(APP_NODE_MODULES, 'esbuild', 'lib', 'main.js'),
  findPnpmPkg('esbuild@', join('esbuild', 'lib', 'main.js'))
])

if (!playwrightEntry || !esbuildEntry) {
  console.error('Missing Playwright or esbuild in local test node_modules or Hermes desktop installation:', {
    LOCAL_TEST_NODE_MODULES,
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

function killBrowserTree(pid) {
  if (!pid || !Number.isInteger(pid) || pid <= 0) return
  if (process.platform === 'win32') {
    try {
      spawnSync('taskkill', ['/T', '/F', '/PID', String(pid)], { stdio: 'ignore', windowsHide: true })
    } catch {
      /* process already exited */
    }
  } else {
    try {
      process.kill(-pid, 'SIGKILL')
    } catch {
      try {
        process.kill(pid, 'SIGKILL')
      } catch {
        /* process already exited */
      }
    }
  }
}

async function closeBrowserSafely(browserInst, pid) {
  try {
    await Promise.race([
      browserInst.close(),
      new Promise(resolveTimeout => setTimeout(resolveTimeout, 5000))
    ])
  } catch {
    /* fall through to tree kill */
  } finally {
    killBrowserTree(pid)
  }
}

// ── Build Live Browser Harness (ZERO stubbed API responses) ──────────────────

const SDK_SHIM_CODE = `
import React, { createElement, useCallback, useEffect, useState } from 'react'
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
export function __translate(key, ...args) {
  const walk = src => key.split('.').reduce((cur, part) => (cur && typeof cur === 'object' ? cur[part] : undefined), src)
  const val = walk(i18nStore.bundles[i18nStore.locale]) ?? walk(i18nStore.bundles.en)
  if (typeof val === 'function') return String(val(...args))
  if (typeof val === 'string') return val
  return key
}
export function usePluginI18n() {
  return useCallback((key, ...args) => __translate(key, ...args), [])
}

const SESSION = ${JSON.stringify(SESSION_ID)}
const sessionAtom = atom({ sessionId: SESSION, storedSessionId: SESSION })
export function useComposerSession() {
  return useValue(sessionAtom)
}

export const host = {
  gatewayUrl: ${JSON.stringify(GATEWAY_ORIGIN)},
  composer: {
    insertText: () => {},
    focus: () => {},
    register: () => () => {}
  },
  openSession: sid => {
    window.__HSW_LIVE && window.__HSW_LIVE.openedSessions.push(sid)
  },
  theme: { subscribe: () => () => {} },
  state: {
    focusedStoredSessionId: { get: () => SESSION },
    focusedSessionId: { get: () => SESSION }
  }
}

export function StatusDot({ tone = 'muted', className = '', title, ...rest }) {
  return createElement('span', { className: cn('sdk-status-dot', 'is-' + tone, className), title, ...rest })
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
export function writeClipboardText() {
  return Promise.resolve()
}
`

const HARNESS_ENTRY_CODE = `
import React, { createElement, Fragment } from 'react'
import { createRoot } from 'react-dom/client'
import * as SdkNs from '@hermes/plugin-sdk'
import plugin from ${JSON.stringify(DEFAULT_PLUGIN)}

const API_BASE = ${JSON.stringify(API_BASE)}
const WS_API_BASE = ${JSON.stringify(WS_API_BASE)}
const GATEWAY_ORIGIN = ${JSON.stringify(GATEWAY_ORIGIN)}
const qp = new URLSearchParams(window.location.search)
const transportMode = qp.get('mode') || 'ws'

const surfaces = {}
const storageMap = new Map()
const liveState = {
  mode: transportMode,
  wsFrames: [],
  wsUrls: [],
  restLog: [],
  sseUrls: [],
  sseEvents: [],
  openedSessions: [],
  activeSocket: null
}

// Wrap native EventSource transparently to observe real SSE connections without stubbing
if (typeof window.EventSource === 'function' && !window.__HSW_ES_WRAPPED) {
  const NativeES = window.EventSource
  class ObservingEventSource extends NativeES {
    constructor(url, init) {
      super(url, init)
      liveState.sseUrls.push(String(url))
      this.addEventListener('state', ev => {
        try {
          liveState.sseEvents.push({ type: 'state', data: JSON.parse(ev.data) })
        } catch {
          liveState.sseEvents.push({ type: 'state', raw: ev.data })
        }
      })
      this.addEventListener('message', ev => {
        liveState.sseEvents.push({ type: 'message', raw: ev.data })
      })
    }
  }
  window.EventSource = ObservingEventSource
  window.__HSW_ES_WRAPPED = true
}

async function realRest(path, opts = {}) {
  const method = String((opts && opts.method) || 'GET').toUpperCase()
  const url = path.startsWith('http://') || path.startsWith('https://') ? path : API_BASE + path
  const headers = { ...(opts && opts.headers ? opts.headers : {}) }
  let body = opts ? opts.body : undefined
  if (body !== undefined && body !== null && typeof body !== 'string') {
    body = JSON.stringify(body)
    if (!headers['content-type'] && !headers['Content-Type']) {
      headers['content-type'] = 'application/json'
    }
  }
  const res = await fetch(url, { method, headers, body })
  const text = await res.text()
  let parsed = null
  try {
    parsed = text ? JSON.parse(text) : {}
  } catch {
    parsed = { ok: false, raw: text }
  }
  liveState.restLog.push({ path, method, status: res.status, ok: Boolean(parsed && parsed.ok !== false), data: parsed })
  return parsed
}

const ctx = {
  gatewayUrl: GATEWAY_ORIGIN,
  storage: {
    get: (k, defVal) => (storageMap.has(k) ? storageMap.get(k) : defVal),
    set: (k, v) => storageMap.set(k, v)
  },
  i18n: {
    register: bundles => SdkNs.__setI18nBundles(bundles),
    t: (k, ...args) => SdkNs.__translate(k, ...args),
    onLocaleChange: () => {}
  },
  onDispose: () => {},
  registerMany: () => () => {},
  register: entry => {
    if (entry && entry.area) surfaces[entry.area] = entry.render
  },
  onEvent: () => () => {},
  socket: (path, onMsg) => {
    if (transportMode === 'sse') {
      // Simulate WS unavailable so plugin.js exercises its REAL EventSource SSE fallback
      const t = setTimeout(() => {
        onMsg({ type: 'error', error: 'ws_disabled_for_sse_fallback' })
      }, 10)
      return () => clearTimeout(t)
    }
    const wsUrl = path.startsWith('ws://') || path.startsWith('wss://') ? path : WS_API_BASE + path
    liveState.wsUrls.push(wsUrl)
    const ws = new WebSocket(wsUrl)
    liveState.activeSocket = ws
    let disposed = false
    ws.onmessage = ev => {
      if (disposed) return
      try {
        const msg = JSON.parse(ev.data)
        liveState.wsFrames.push(msg)
        onMsg(msg)
      } catch {
        /* ignore non-JSON */
      }
    }
    ws.onerror = () => {
      if (!disposed) onMsg({ type: 'error', error: 'ws_error' })
    }
    ws.onclose = () => {
      if (!disposed) onMsg({ type: 'close' })
    }
    return () => {
      disposed = true
      if (liveState.activeSocket === ws) liveState.activeSocket = null
      try {
        ws.close()
      } catch {
        /* already closed */
      }
    }
  },
  rest: realRest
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
root.render(createElement(RootApp))

window.__HSW_LIVE = {
  state: liveState,
  rest: realRest,
  sendWs(obj) {
    if (!liveState.activeSocket || liveState.activeSocket.readyState !== WebSocket.OPEN) {
      return false
    }
    liveState.activeSocket.send(JSON.stringify(obj))
    return true
  }
}
`

const reactEntry = findFirstExisting([
  join(LOCAL_TEST_NODE_MODULES, 'react', 'index.js'),
  join(APP_NODE_MODULES, 'react', 'index.js')
])
const reactJsxEntry = findFirstExisting([
  join(LOCAL_TEST_NODE_MODULES, 'react', 'jsx-runtime.js'),
  join(APP_NODE_MODULES, 'react', 'jsx-runtime.js')
])
const reactDomClientEntry = findFirstExisting([
  join(LOCAL_TEST_NODE_MODULES, 'react-dom', 'client.js'),
  join(APP_NODE_MODULES, 'react-dom', 'client.js')
])
const reactQueryEntry = findFirstExisting([
  join(LOCAL_TEST_NODE_MODULES, '@tanstack', 'react-query', 'build', 'modern', 'index.js'),
  join(APP_NODE_MODULES, '@tanstack', 'react-query', 'build', 'modern', 'index.js')
])
const queryCoreEntry = findFirstExisting([
  join(LOCAL_TEST_NODE_MODULES, '@tanstack', 'query-core', 'build', 'modern', 'index.js'),
  join(APP_NODE_MODULES, '@tanstack', 'query-core', 'build', 'modern', 'index.js'),
  findPnpmPkg('@tanstack+query-core@', join('@tanstack', 'query-core', 'build', 'modern', 'index.js'))
])
const schedulerEntry = findFirstExisting([
  join(LOCAL_TEST_NODE_MODULES, 'scheduler', 'index.js'),
  join(APP_NODE_MODULES, 'scheduler', 'index.js'),
  findPnpmPkg('scheduler@', join('scheduler', 'index.js'))
])
const PRIMARY_NODE_MODULES = existsSync(LOCAL_TEST_NODE_MODULES) ? LOCAL_TEST_NODE_MODULES : APP_NODE_MODULES

const buildRes = await esbuild.build({
  stdin: {
    contents: HARNESS_ENTRY_CODE,
    resolveDir: dirname(DEFAULT_PLUGIN),
    sourcefile: 'live-e2e-entry.js',
    loader: 'js'
  },
  bundle: true,
  write: false,
  format: 'esm',
  platform: 'browser',
  target: ['chrome120'],
  preserveSymlinks: false,
  nodePaths: [LOCAL_TEST_NODE_MODULES, APP_NODE_MODULES, join(PNPM_DIR, 'node_modules')].filter(Boolean),
  plugins: [
    {
      name: 'hermes-sdk-live-e2e',
      setup(b) {
        b.onResolve({ filter: /^@hermes\/plugin-sdk$/ }, () => ({ path: 'sdk-shim', namespace: 'hsw-sdk' }))
        b.onLoad({ filter: /^sdk-shim$/, namespace: 'hsw-sdk' }, () => ({
          contents: SDK_SHIM_CODE,
          resolveDir: PRIMARY_NODE_MODULES,
          loader: 'js'
        }))
        b.onResolve(
          { filter: /^(react|react\/jsx-runtime|react-dom\/client|@tanstack\/react-query|@tanstack\/query-core|scheduler)$/ },
          args => {
            if (args.path === 'react' && reactEntry) return { path: reactEntry }
            if (args.path === 'react/jsx-runtime' && reactJsxEntry) return { path: reactJsxEntry }
            if (args.path === 'react-dom/client' && reactDomClientEntry) return { path: reactDomClientEntry }
            if (args.path === '@tanstack/react-query' && reactQueryEntry) return { path: reactQueryEntry }
            if (args.path === '@tanstack/query-core' && queryCoreEntry) return { path: queryCoreEntry }
            if (args.path === 'scheduler' && schedulerEntry) return { path: schedulerEntry }
            return undefined
          }
        )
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
<title>hermes-swarm live E2E</title>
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
    --ui-yellow: #d9a441;
    --ui-red: rgb(207, 45, 86);
    --dt-font-mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    color-scheme: dark;
  }
  *, *::before, *::after { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; background: #0b0b0c; color: var(--ui-text-primary); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; font-size: 14px; }
  #composer-host { width: 1080px; max-width: 100%; margin: 24px auto; }
  .composer-surface { display: grid; grid-template-columns: minmax(0, 1fr); border-radius: 14px; border: 1px solid rgba(255,255,255,0.12); background: #111317; overflow: hidden; }
  .composer-fade { display: flex; flex-direction: column; gap: 6px; padding: 8px 10px; overflow: hidden; }
</style>
</head>
<body>
  <div id="composer-host">
    <div class="composer-surface">
      <div class="composer-fade">
        <div id="mount-top"></div>
      </div>
    </div>
  </div>
  <script type="module" src="/bundle.js"></script>
</body>
</html>`

const staticServer = http.createServer((req, res) => {
  const pathOnly = (req.url || '/').split('?')[0]
  if (pathOnly === '/bundle.js') {
    res.writeHead(200, { 'content-type': 'application/javascript; charset=utf-8' })
    res.end(bundleJs)
    return
  }
  res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' })
  res.end(HTML_PAGE)
})

await new Promise(resolveListen => staticServer.listen(0, '127.0.0.1', resolveListen))
const harnessPort = staticServer.address().port
const HARNESS_URL = `http://127.0.0.1:${harnessPort}/`

async function triggerBackendStep(stepPath, body = {}) {
  const res = await fetch(`${GATEWAY_ORIGIN}${stepPath}`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body)
  })
  const data = await res.json()
  if (!res.ok || data.ok === false) {
    throw new Error(`Backend trigger ${stepPath} failed (${res.status}): ${JSON.stringify(data)}`)
  }
  return data
}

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
  args: ['--mute-audio'],
  ...(executablePath ? { executablePath } : {})
})
const browserPid = typeof browser.process === 'function' ? browser.process()?.pid ?? null : null

try {
  const context = await browser.newContext({
    viewport: { width: 1280, height: 900 },
    deviceScaleFactor: 1,
    reducedMotion: 'reduce'
  })
  const page = await context.newPage()

  const consoleErrors = []
  const pageErrors = []
  page.on('console', msg => {
    if (msg.type() === 'error') consoleErrors.push(msg.text())
  })
  page.on('pageerror', err => {
    pageErrors.push(String(err && err.stack ? err.stack : err))
  })

  // 1. Mount real plugin.js BEFORE opening swarm room -> expect live WS `ready` (ok: false)
  await page.goto(HARNESS_URL, { waitUntil: 'domcontentloaded' })
  await page.waitForFunction(() => Boolean(window.__HSW_LIVE))
  await page.waitForFunction(
    () => window.__HSW_LIVE.state.wsFrames.some(f => f && f.type === 'ready' && f.ok === false),
    null,
    { timeout: 10000 }
  )
  const readySeen = await page.evaluate(() =>
    window.__HSW_LIVE.state.wsFrames.some(f => f && f.type === 'ready' && f.ok === false)
  )
  assertCheck('Live WS receives initial ready (ok:false) before room open', readySeen)

  // 2. Open real room via hive_scope(open) + roster + steps + artifact + audit + state.db -> live WS `hello`
  const openRes = await triggerBackendStep('/__e2e/open_room', {
    session_id: SESSION_ID,
    scope_id: SCOPE_ID
  })
  await page.waitForFunction(
    () => window.__HSW_LIVE.state.wsFrames.some(f => f && f.type === 'hello' && f.state && f.state.ok === true),
    null,
    { timeout: 10000 }
  )
  await page.waitForSelector('.hsw-band', { timeout: 10000 })
  const helloSummary = await page.evaluate(() => {
    const h = window.__HSW_LIVE.state.wsFrames.find(f => f && f.type === 'hello' && f.state && f.state.ok)
    return {
      hasHello: Boolean(h),
      rootId: h?.state?.root_swarm?.id || '',
      members: (h?.state?.members || []).length,
      bandText: (document.querySelector('.hsw-band')?.innerText || '').trim()
    }
  })
  assertCheck(
    'Live WS transitions ready -> hello on real hive_scope(open) and mounts plugin.js Band',
    helloSummary.hasHello && helloSummary.rootId === SCOPE_ID && helloSummary.members >= 2 && helloSummary.bandText.length > 0,
    JSON.stringify(helloSummary)
  )

  // Expand cockpit panel
  await page.click('.hsw-band')
  await page.waitForSelector('.hsw-panel', { timeout: 10000 })

  // 3. Drive real hive_post + hive_submit -> verify live WS `patch` arrives & Board updates
  const patchCountBefore = await page.evaluate(
    () => window.__HSW_LIVE.state.wsFrames.filter(f => f && f.type === 'patch').length
  )
  const postRes = await triggerBackendStep('/__e2e/post_and_submit', {
    session_id: SESSION_ID,
    scope_id: SCOPE_ID
  })
  await page.waitForFunction(
    prev => window.__HSW_LIVE.state.wsFrames.filter(f => f && f.type === 'patch').length > prev,
    patchCountBefore,
    { timeout: 10000 }
  )
  await page.locator('.hsw-tab', { hasText: /^Board/i }).click()
  await page.waitForSelector('.hsw-board-card', { timeout: 10000 })
  await page.waitForFunction(
    marker => (document.querySelector('.hsw-board')?.innerText || document.body.innerText || '').includes(marker),
    postRes.post_marker,
    { timeout: 10000 }
  )
  assertCheck(
    'Live WS delivers patch on real hive_post + hive_submit and Board renders update',
    true,
    `marker=${postRes.post_marker}`
  )

  // 4. Members -> open @coder LaneDetail -> verify real GET /transcript + live WS `lane_delta` streaming
  await page.locator('.hsw-tab', { hasText: /^Members/i }).click()
  await page.waitForSelector('.hsw-member-card', { timeout: 10000 })
  await page.locator('.hsw-member-card', { hasText: '@coder' }).first().click()
  await page.waitForSelector('.hsw-drawer-head', { timeout: 10000 })
  await page.waitForFunction(
    marker => (document.querySelector('.hsw-drawer')?.innerText || '').includes(marker),
    openRes.transcript_marker,
    { timeout: 10000 }
  )
  const txRestOk = await page.evaluate(() =>
    window.__HSW_LIVE.state.restLog.some(r => r.path.startsWith('/transcript') && r.status === 200 && r.ok)
  )
  assertCheck(
    'Live GET /transcript loads real seeded state.db conversation into LaneDetail',
    txRestOk,
    `marker=${openRes.transcript_marker}`
  )

  // Subscribe WS to @coder lane & stream real LIVE_MEMBER_STREAM token + tool deltas
  const subscribed = await page.evaluate(sid => window.__HSW_LIVE.sendWs({ type: 'subscribe', watched_session: sid }), openRes.coder_session)
  const streamRes = await triggerBackendStep('/__e2e/stream_delta', {
    session_id: SESSION_ID,
    scope_id: SCOPE_ID,
    coder_session: openRes.coder_session
  })
  await page.waitForFunction(
    ({ thinkMarker, draftMarker }) =>
      window.__HSW_LIVE.state.wsFrames.some(
        f =>
          f &&
          f.type === 'lane_delta' &&
          f.live_stream &&
          String(f.live_stream.thinking_text || '').includes(thinkMarker) &&
          String(f.live_stream.assistant_draft || '').includes(draftMarker)
      ),
    { thinkMarker: streamRes.thinking_marker, draftMarker: streamRes.draft_marker },
    { timeout: 10000 }
  )
  assertCheck(
    'Live WS pushes real lane_delta with LIVE_MEMBER_STREAM thinking + assistant token deltas',
    subscribed === true,
    `coder=${openRes.coder_session}`
  )

  // 5. Real POST /say round-trip via LaneDetail UI composer -> verified persisted in Board & /state
  const sayText = 'LIVE_E2E_SAY_ROUNDTRIP_DIRECTIVE'
  const sayInput = page.locator('.hsw-drawer input[type="text"], .hsw-drawer textarea').first()
  let saySentViaUi = false
  if ((await sayInput.count()) > 0 && (await sayInput.isVisible())) {
    await sayInput.fill(sayText)
    await sayInput.press('Enter')
    try {
      await page.waitForFunction(
        () => window.__HSW_LIVE.state.restLog.some(r => r.path.startsWith('/say') && r.status === 200 && r.ok),
        null,
        { timeout: 5000 }
      )
      saySentViaUi = true
    } catch {
      saySentViaUi = false
    }
  }
  if (!saySentViaUi) {
    const directSay = await page.evaluate(
      ({ viewer, scopeId, to, body }) =>
        window.__HSW_LIVE.rest('/say', {
          method: 'POST',
          body: { viewer, scope_id: scopeId, to, kind: 'steer', body, wake: false }
        }),
      { viewer: SESSION_ID, scopeId: SCOPE_ID, to: openRes.coder_session, body: sayText }
    )
    assertCheck('Live POST /say round-trip succeeds', Boolean(directSay && directSay.ok && directSay.seq > 0), JSON.stringify(directSay))
  } else {
    const sayEntry = await page.evaluate(() =>
      window.__HSW_LIVE.state.restLog.find(r => r.path.startsWith('/say') && r.status === 200 && r.ok)
    )
    assertCheck('Live POST /say round-trip via LaneDetail UI succeeds', Boolean(sayEntry?.data?.ok && sayEntry?.data?.seq > 0), JSON.stringify(sayEntry?.data))
  }
  const stateAfterSay = await page.evaluate(
    ({ viewer, scopeId }) =>
      window.__HSW_LIVE.rest(`/state?viewer=${encodeURIComponent(viewer)}&scope_id=${encodeURIComponent(scopeId)}`),
    { viewer: SESSION_ID, scopeId: SCOPE_ID }
  )
  const sayPersisted = (stateAfterSay?.messages || []).some(m => String(m.body || '').includes(sayText))
  assertCheck('Live POST /say message persists in real SQLite /state', sayPersisted)

  // 6. Real GET /audit/verify, GET /artifact, GET /flamegraph, GET /replay, POST /fork
  await page.locator('.hsw-tab', { hasText: /^Overview/i }).click()
  await page.waitForTimeout(80)
  const auditPill = page.locator('.hsw-audit-pill').first()
  if ((await auditPill.count()) > 0 && (await auditPill.isVisible())) {
    await auditPill.click()
    await page.waitForFunction(
      () => window.__HSW_LIVE.state.restLog.some(r => r.path.startsWith('/audit/verify') && r.status === 200),
      null,
      { timeout: 6000 }
    )
  }
  const auditRes = await page.evaluate(
    ({ viewer, scopeId }) =>
      window.__HSW_LIVE.rest(`/audit/verify?viewer=${encodeURIComponent(viewer)}&scope_id=${encodeURIComponent(scopeId)}`),
    { viewer: SESSION_ID, scopeId: SCOPE_ID }
  )
  assertCheck(
    'Live GET /audit/verify confirms intact SHA-256 audit chain',
    Boolean(auditRes?.ok && auditRes.verified === true && Number(auditRes.entries) >= 1),
    JSON.stringify(auditRes)
  )

  await page.locator('.hsw-tab', { hasText: /^Files/i }).click()
  await page.waitForSelector('.hsw-files', { timeout: 8000 })
  const artifactRes = await page.evaluate(
    ({ viewer, artId }) =>
      window.__HSW_LIVE.rest(`/artifact?id=${encodeURIComponent(artId)}&viewer=${encodeURIComponent(viewer)}`),
    { viewer: SESSION_ID, artId: openRes.artifact_id }
  )
  assertCheck(
    'Live GET /artifact returns real artifact body from SQLite',
    Boolean(artifactRes?.ok && String(artifactRes.text || '').includes(openRes.artifact_marker)),
    `id=${openRes.artifact_id}, bytes=${artifactRes?.bytes}`
  )

  const replayRes = await page.evaluate(
    ({ viewer, scopeId }) =>
      window.__HSW_LIVE.rest(`/replay?viewer=${encodeURIComponent(viewer)}&swarm=${encodeURIComponent(scopeId)}&scope_id=${encodeURIComponent(scopeId)}&seq=100`),
    { viewer: SESSION_ID, scopeId: SCOPE_ID }
  )
  assertCheck(
    'Live GET /replay returns real time-travel snapshot',
    Boolean(replayRes?.ok && Array.isArray(replayRes.messages) && replayRes.messages.length >= 1),
    `messages=${(replayRes?.messages || []).length}`
  )

  const forkRes = await page.evaluate(
    ({ viewer, scopeId }) =>
      window.__HSW_LIVE.rest('/fork', {
        method: 'POST',
        body: { viewer, swarm: scopeId, scope_id: scopeId, at_seq: 1, steer_note: 'Live E2E counterfactual fork' }
      }),
    { viewer: SESSION_ID, scopeId: SCOPE_ID }
  )
  const forkedId = forkRes?.forked_scope_id || forkRes?.scope_id || ''
  assertCheck(
    'Live POST /fork creates real counterfactual child scope',
    Boolean(forkRes?.ok && forkedId && forkedId !== SCOPE_ID),
    `forked=${forkedId}`
  )

  await page.locator('.hsw-tab', { hasText: /^Graph/i }).click()
  await page.waitForSelector('.hsw-graph', { timeout: 8000 })
  const flameRes = await page.evaluate(
    ({ viewer, scopeId }) =>
      window.__HSW_LIVE.rest(`/flamegraph?viewer=${encodeURIComponent(viewer)}&swarm=${encodeURIComponent(scopeId)}&scope_id=${encodeURIComponent(scopeId)}`),
    { viewer: SESSION_ID, scopeId: SCOPE_ID }
  )
  assertCheck(
    'Live GET /flamegraph returns critical-path spans and sub-spans',
    Boolean(flameRes?.ok && Array.isArray(flameRes.spans) && flameRes.spans.some(s => s.is_critical_path)),
    `spans=${(flameRes?.spans || []).length}`
  )

  // 7. Real SSE /events fallback when WS is unavailable
  const ssePage = await context.newPage()
  ssePage.on('console', msg => {
    if (msg.type() === 'error') consoleErrors.push(`[sse] ${msg.text()}`)
  })
  ssePage.on('pageerror', err => {
    pageErrors.push(`[sse] ${String(err && err.stack ? err.stack : err)}`)
  })
  await ssePage.goto(`${HARNESS_URL}?mode=sse`, { waitUntil: 'domcontentloaded' })
  await ssePage.waitForFunction(
    () =>
      Boolean(window.__HSW_LIVE) &&
      window.__HSW_LIVE.state.sseUrls.some(u => u.includes('/api/plugins/hermes-swarm/events')) &&
      window.__HSW_LIVE.state.sseEvents.some(e => e.type === 'state' && e.data),
    null,
    { timeout: 10000 }
  )
  await ssePage.waitForSelector('.hsw-band', { timeout: 10000 })
  const sseCheck = await ssePage.evaluate(() => ({
    urls: window.__HSW_LIVE.state.sseUrls,
    eventsCount: window.__HSW_LIVE.state.sseEvents.length,
    bandMounted: Boolean(document.querySelector('.hsw-band'))
  }))
  assertCheck(
    'Real EventSource SSE /events fallback connects, receives state event & renders Band',
    sseCheck.urls.some(u => u.includes('/api/plugins/hermes-swarm/events')) && sseCheck.eventsCount >= 1 && sseCheck.bandMounted,
    JSON.stringify(sseCheck)
  )
  await ssePage.close()

  assertCheck('Zero console errors during live E2E browser run', consoleErrors.length === 0, consoleErrors.join(' | '))
  assertCheck('Zero uncaught page errors during live E2E browser run', pageErrors.length === 0, pageErrors.join(' | '))
} finally {
  await closeBrowserSafely(browser, browserPid)
  staticServer.close()
}

if (failed > 0) {
  console.error(`\nLIVE_E2E_FAILED (${failed} check(s) failed)`)
  process.exit(1)
}
console.log('\nALL LIVE E2E CHECKS PASSED')

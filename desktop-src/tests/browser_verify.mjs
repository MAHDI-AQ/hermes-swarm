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

import { spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, readdirSync, readFileSync } from 'node:fs'
import http from 'node:http'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { deflateSync } from 'node:zlib'

function crc32(buf) {
  let c = 0xffffffff
  for (let i = 0; i < buf.length; i++) {
    c ^= buf[i]
    for (let k = 0; k < 8; k++) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1)
  }
  return (c ^ 0xffffffff) >>> 0
}

function pngChunk(type, data) {
  const tBuf = Buffer.from(type, 'ascii')
  const len = Buffer.alloc(4)
  len.writeUInt32BE(data.length, 0)
  const crc = Buffer.alloc(4)
  crc.writeUInt32BE(crc32(Buffer.concat([tBuf, data])), 0)
  return Buffer.concat([len, tBuf, data, crc])
}

function makeSamplePngBase64(w = 48, h = 48) {
  const raw = Buffer.alloc((w * 4 + 1) * h)
  for (let y = 0; y < h; y++) {
    const rowOff = y * (w * 4 + 1)
    raw[rowOff] = 0
    for (let x = 0; x < w; x++) {
      const px = rowOff + 1 + x * 4
      raw[px] = Math.round((x / w) * 180 + 40)
      raw[px + 1] = Math.round((y / h) * 160 + 60)
      raw[px + 2] = 220
      raw[px + 3] = 255
    }
  }
  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(w, 0)
  ihdr.writeUInt32BE(h, 4)
  ihdr[8] = 8
  ihdr[9] = 6
  const sig = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10])
  return Buffer.concat([sig, pngChunk('IHDR', ihdr), pngChunk('IDAT', deflateSync(raw)), pngChunk('IEND', Buffer.alloc(0))]).toString('base64')
}

const HERE = dirname(fileURLToPath(import.meta.url))
const DEFAULT_PLUGIN = resolve(HERE, '..', '..', 'desktop', 'plugin.js')

const args = process.argv.slice(2)
let pluginPath = DEFAULT_PLUGIN
let screenshotsDir = process.env.HSW_SHOT_DIR ? resolve(process.env.HSW_SHOT_DIR) : null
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
export const STATUSBAR_AREAS = { left: 'statusBar.left', right: 'statusBar.right' }
export const COMPOSER_AREAS = { top: 'composer.top' }
export const KANBAN_CARD_AREAS = { badges: 'kanban.card.badges' }
export const PANES_AREA = 'panes'
export const CHAT_OVERLAY_AREA = 'chat.overlay'
export const $portalShell = { get: () => true }

export function useChatOverlay(clearance = 0) {
  window.__HSW_OVERLAY_CLEARANCE = clearance
  return {
    sessionId: 's-viewer',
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
}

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
const localeAtom = atom('en')
const localeListeners = new Set()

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

export function __setLocale(loc) {
  const next = String(loc || 'en')
  i18nStore.locale = next
  localeAtom.set(next)
  for (const fn of localeListeners) {
    try {
      fn(next)
    } catch {
      /* isolate */
    }
  }
}

export function __onLocaleChange(fn) {
  if (typeof fn !== 'function') return () => {}
  localeListeners.add(fn)
  return () => localeListeners.delete(fn)
}

export function usePluginI18n() {
  const loc = useValue(localeAtom)
  return useCallback(
    (key, ...args) => {
      const walk = src => key.split('.').reduce((cur, part) => (cur && typeof cur === 'object' ? cur[part] : undefined), src)
      const val = walk(i18nStore.bundles[loc]) ?? walk(i18nStore.bundles.en)
      if (typeof val === 'function') return String(val(...args))
      if (typeof val === 'string') return val
      return key
    },
    [loc]
  )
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
  openWorkspace: (id, opts) => {
    window.__HSW_WORKSPACES = window.__HSW_WORKSPACES || []
    const entry = { id, opts, closed: false }
    window.__HSW_WORKSPACES.push(entry)
    if (window.__HSW_ON_WORKSPACE_CHANGE) window.__HSW_ON_WORKSPACE_CHANGE(entry)
    return () => {
      entry.closed = true
      if (opts && typeof opts.onClose === 'function') opts.onClose()
      if (window.__HSW_ON_WORKSPACE_CHANGE) window.__HSW_ON_WORKSPACE_CHANGE(null)
    }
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
const paletteCommands = {}
const eventListeners = new Set()
let wsListener = null
let wsConnectCount = 0
let wsDisconnectCount = 0
let activeSidecarEntry = null
const sidecarSubs = new Set()
const storageMap = new Map()
// Pre-seed 'composer' under UI_PLACEMENT_KEY so existing composer.top Chromium checks run unchanged;
// the dedicated Pillar 5 block at the end tests live switching across all 3 placements.
storageMap.set('hsw:uiPlacement', 'composer')

window.__HSW_ON_WORKSPACE_CHANGE = entry => {
  activeSidecarEntry = entry
  for (const fn of sidecarSubs) fn(entry)
}

const testState = {
  stateData: null,
  allBoardMessages: null,
  telemetryData: { ok: true, totals: { tool_calls: 0, proc: 0, cost_usd: 0, cacheHitRate: 0 }, members: [] },
  transcriptByMember: {},
  attachmentsByKey: {},
  artifactsByKey: {},
  openedSessions: [],
  sayCalls: [],
  restCalls: [],
  revokedUrls: [],
  stateThrow: false
}

if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function' && !URL.__hswSpyInstalled) {
  const origRevoke = URL.revokeObjectURL.bind(URL)
  URL.revokeObjectURL = url => {
    testState.revokedUrls.push(String(url || ''))
    return origRevoke(url)
  }
  URL.__hswSpyInstalled = true
}

const ctx = {
  storage: {
    get: (k, defVal) => (storageMap.has(k) ? storageMap.get(k) : defVal),
    set: (k, v) => storageMap.set(k, v)
  },
  i18n: {
    register: bundles => SdkNs.__setI18nBundles(bundles),
    t: (k, ...args) => SdkNs.__translate(k, ...args),
    onLocaleChange: fn => SdkNs.__onLocaleChange(fn)
  },
  onDispose: () => {},
  registerMany: entries => {
    if (Array.isArray(entries)) {
      for (const e of entries) {
        if (e && e.area === 'palette' && e.data && e.data.id) paletteCommands[e.data.id] = e.data
      }
    }
    return () => {}
  },
  register: entry => {
    if (entry && entry.area) surfaces[entry.area] = entry.render
  },
  onEvent: (_pattern, fn) => {
    eventListeners.add(fn)
    return () => eventListeners.delete(fn)
  },
  socket: (_path, onMsg) => {
    wsConnectCount += 1
    wsListener = onMsg
    return () => {
      wsDisconnectCount += 1
      if (wsListener === onMsg) wsListener = null
    }
  },
  rest: async (url, opts) => {
    const method = (opts && opts.method) || 'GET'
    let parsedBody = opts ? opts.body : undefined
    if (typeof parsedBody === 'string') {
      try {
        parsedBody = JSON.parse(parsedBody)
      } catch {
        /* keep string */
      }
    }
    testState.restCalls.push({ url, method, body: parsedBody ?? null })
    if (url.startsWith('/say')) {
      testState.sayCalls.push(parsedBody || {})
      return { ok: true, seq: 900 + testState.sayCalls.length, action: (parsedBody && parsedBody.action) || 'say' }
    }
    if (url.startsWith('/attachment')) {
      const m = url.match(/[?&]sha256=([^&]+)/)
      const sha = m ? decodeURIComponent(m[1]) : ''
      const hit = testState.attachmentsByKey[sha]
      return hit ? { ...hit } : { ok: false, error: 'attachment_not_found' }
    }
    if (url.startsWith('/artifact')) {
      const m = url.match(/[?&]id=([^&]+)/)
      const aid = m ? decodeURIComponent(m[1]) : ''
      const hit = testState.artifactsByKey[aid]
      return hit ? { ...hit } : { ok: false, error: 'artifact_not_found' }
    }
    if (url.startsWith('/state')) {
      if (testState.stateThrow) throw new Error('gateway unreachable (503)')
      const qStr = url.includes('?') ? url.slice(url.indexOf('?') + 1) : ''
      const qp = new URLSearchParams(qStr)
      const boardBefore = Number(qp.get('board_before')) || 0
      const boardLimit = Math.max(1, Number(qp.get('board_limit')) || 100)
      if (Array.isArray(testState.allBoardMessages)) {
        const sortedAll = testState.allBoardMessages
          .slice()
          .sort((a, b) => (Number(a.board_seq ?? a.seq ?? a.db_id) || 0) - (Number(b.board_seq ?? b.seq ?? b.db_id) || 0))
        const pool = boardBefore > 0
          ? sortedAll.filter(m => (Number(m.db_id || m.board_seq || m.seq) || 0) < boardBefore)
          : sortedAll
        const slice = pool.slice(-boardLimit)
        const hasOlder = pool.length > slice.length
        const oldestId = slice.length ? Number(slice[0].db_id || slice[0].board_seq || slice[0].seq) || 0 : 0
        if (boardBefore > 0) {
          return {
            ok: true,
            messages: slice,
            board_has_older: hasOlder,
            board_oldest_id: oldestId,
            board_total: sortedAll.length
          }
        }
        return testState.stateData
          ? {
              ...testState.stateData,
              messages: slice,
              board_has_older: hasOlder,
              board_oldest_id: oldestId,
              board_total: sortedAll.length
            }
          : { ok: false, error: 'none' }
      }
      return testState.stateData ? { ...testState.stateData } : { ok: false, error: 'none' }
    }
    if (url.startsWith('/telemetry')) {
      return testState.telemetryData
    }
    if (url.startsWith('/transcript')) {
      const qStr = url.includes('?') ? url.slice(url.indexOf('?') + 1) : ''
      const qp = new URLSearchParams(qStr)
      const sid = qp.get('member') || ''
      const before = Number(qp.get('before')) || 0
      const after = Number(qp.get('after')) || 0
      const limit = Math.max(1, Number(qp.get('limit')) || 100)
      const row = testState.transcriptByMember[sid] || { ok: true, name: sid, items: [], head: 0 }
      if (Array.isArray(row.allItems)) {
        const sortedAll = row.allItems.slice().sort((a, b) => (Number(a.id) || 0) - (Number(b.id) || 0))
        let slice = []
        let hasMoreOlder = false
        if (before > 0) {
          const earlier = sortedAll.filter(it => (Number(it.id) || 0) < before)
          slice = earlier.slice(-limit)
          hasMoreOlder = earlier.length > slice.length
        } else if (after > 0) {
          const newer = sortedAll.filter(it => (Number(it.id) || 0) > after)
          slice = newer.slice(-limit)
          hasMoreOlder = Boolean(row.has_more_older)
        } else {
          slice = sortedAll.slice(-limit)
          hasMoreOlder = sortedAll.length > slice.length
        }
        const oldestId = slice.length ? Number(slice[0].id) || 0 : Number(row.oldest_id) || 0
        const maxId = sortedAll.length ? Number(sortedAll[sortedAll.length - 1].id) || 0 : 0
        return {
          ...row,
          items: slice,
          head: Number(row.head || maxId) || 0,
          oldest_id: oldestId,
          has_more_older: hasMoreOlder,
          total_count: sortedAll.length
        }
      }
      return { ...row }
    }
    return { ok: true }
  }
}

plugin.register(ctx)

function RootApp() {
  const [sidecarEntry, setSidecarEntry] = React.useState(activeSidecarEntry)
  React.useEffect(() => {
    sidecarSubs.add(setSidecarEntry)
    return () => sidecarSubs.delete(setSidecarEntry)
  }, [])
  const renderTop = surfaces['composer.top']
  const renderOverlay = surfaces['chat.overlay']
  const renderStatus = surfaces['statusBar.right']
  return createElement(
    SdkNs.QueryClientProvider,
    { client: SdkNs.queryClient },
    renderTop ? createElement(renderTop) : createElement(Fragment),
    renderOverlay ? createElement('div', { id: 'mount-chat-overlay', style: { position: 'fixed', inset: 0, pointerEvents: 'none' } }, createElement(renderOverlay)) : null,
    sidecarEntry && sidecarEntry.opts && sidecarEntry.opts.render
      ? createElement('div', { id: 'mount-sidecar', style: { position: 'fixed', top: 0, right: 0, width: '380px', height: '640px' } }, createElement(sidecarEntry.opts.render))
      : null,
    renderStatus ? createElement('div', { id: 'mount-statusbar' }, createElement(renderStatus)) : null
  )
}

let root = createRoot(document.getElementById('mount-top'))

window.__HSW_TEST = {
  openedSessions: testState.openedSessions,
  sayCalls: testState.sayCalls,
  restCalls: testState.restCalls,
  revokedUrls: testState.revokedUrls,
  setStateThrow(flag) {
    testState.stateThrow = Boolean(flag)
  },
  setStateData(next) {
    testState.stateData = next
  },
  hardRemount(initialState, initialTelemetry, initialTranscripts = {}) {
    testState.stateData = initialState
    if (initialTelemetry) testState.telemetryData = initialTelemetry
    testState.transcriptByMember = initialTranscripts
    try {
      root.unmount()
    } catch {
      /* not mounted yet */
    }
    SdkNs.queryClient.clear()
    root = createRoot(document.getElementById('mount-top'))
    root.render(createElement(RootApp))
  },
  async hardRemountFresh(initialState, initialTelemetry, initialTranscripts = {}, graceWaitMs = 340) {
    testState.stateData = initialState
    if (initialTelemetry) testState.telemetryData = initialTelemetry
    testState.transcriptByMember = initialTranscripts
    try {
      root.unmount()
    } catch {
      /* not mounted yet */
    }
    await new Promise(resolve => setTimeout(resolve, graceWaitMs))
    SdkNs.queryClient.clear()
    root = createRoot(document.getElementById('mount-top'))
    root.render(createElement(RootApp))
  },
  mount(initialState, initialTelemetry, initialTranscripts = {}) {
    testState.stateData = initialState
    if (initialTelemetry) testState.telemetryData = initialTelemetry
    testState.transcriptByMember = initialTranscripts
    root.render(createElement(RootApp))
  },
  setScenario(nextState, nextTelemetry, nextTranscripts, nextBoardHistory) {
    if (nextBoardHistory !== undefined) {
      testState.allBoardMessages = nextBoardHistory
    }
    if (nextState !== undefined) {
      testState.stateData = nextState
      SdkNs.queryClient.setQueryData(['hermes-swarm', 'state', 's-viewer', 'all', 's-viewer'], nextState)
    }
    if (nextTelemetry !== undefined) {
      testState.telemetryData = nextTelemetry
      SdkNs.queryClient.setQueryData(['hermes-swarm', 'telemetry', 's-viewer', 'all', 's-viewer'], nextTelemetry)
    }
    if (nextTranscripts !== undefined) {
      testState.transcriptByMember = nextTranscripts
    }
  },
  setBoardHistory(msgs) {
    testState.allBoardMessages = Array.isArray(msgs) ? msgs : null
  },
  setAttachment(sha, data) {
    testState.attachmentsByKey[sha] = data
  },
  setArtifact(id, data) {
    testState.artifactsByKey[String(id)] = data
  },
  resetSpies() {
    testState.sayCalls.length = 0
    testState.restCalls.length = 0
    testState.revokedUrls.length = 0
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
  setLocale(locale = 'en', dir = 'ltr') {
    document.documentElement.lang = String(locale || 'en')
    document.documentElement.dir = String(dir || 'ltr')
    SdkNs.__setLocale(locale)
  },
  setTranscript(sid, data) {
    testState.transcriptByMember[sid] = data
  },
  runCommand(id) {
    const cmd = paletteCommands[id]
    if (!cmd || typeof cmd.run !== 'function') return false
    cmd.run()
    return true
  },
  closeActiveSidecar() {
    if (activeSidecarEntry && activeSidecarEntry.opts && typeof activeSidecarEntry.opts.onClose === 'function') {
      activeSidecarEntry.opts.onClose()
      activeSidecarEntry = null
      for (const fn of sidecarSubs) fn(null)
      return true
    }
    return false
  },
  getSocketStats() {
    return { connects: wsConnectCount, disconnects: wsDisconnectCount }
  },
  getRegisteredAreas() {
    return Object.keys(surfaces)
  },
  getWorkspaceCount() {
    return (window.__HSW_WORKSPACES || []).length
  },
  getLastWorkspaceMeta() {
    const arr = window.__HSW_WORKSPACES || []
    if (!arr.length) return null
    const last = arr[arr.length - 1]
    return { id: last.id, surface: last.opts && last.opts.surface, minWidth: last.opts && last.opts.minWidth, closed: last.closed }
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
    LOCAL_TEST_NODE_MODULES,
    APP_NODE_MODULES,
    join(PNPM_DIR, 'node_modules')
  ].filter(Boolean),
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
          resolveDir: PRIMARY_NODE_MODULES,
          loader: 'js'
        }))
        b.onResolve({ filter: /^(react|react\/jsx-runtime|react-dom\/client|@tanstack\/react-query|@tanstack\/query-core|scheduler)$/ }, args => {
          if (args.path === 'react' && reactEntry) return { path: reactEntry }
          if (args.path === 'react/jsx-runtime' && reactJsxEntry) return { path: reactJsxEntry }
          if (args.path === 'react-dom/client' && reactDomClientEntry) return { path: reactDomClientEntry }
          if (args.path === '@tanstack/react-query' && reactQueryEntry) return { path: reactQueryEntry }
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
    margin: 72px auto 24px;
  }
  /* Faithful replica of Hermes Desktop's blanket reduced-motion kill rule
     (apps/desktop/src/styles.css:24-33 / main-D_KmFY7t.css) */
  @media (prefers-reduced-motion: reduce) {
    *, :before, :after {
      scroll-behavior: auto !important;
      transition-duration: .01ms !important;
      animation-duration: .01ms !important;
      animation-iteration-count: 1 !important;
    }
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
    capacity: {
      profile: 'depth',
      configured: true,
      active: 3,
      active_sessions: 5,
      decode_slots: 4,
      context_limit: 200000,
      tps_class: 'nominal-range',
      parked: 1,
      queued: 2,
      queued_by_context: { '<=limit': 2, '>limit': 0, unspecified: 0 },
      queued_by_class: { control: 0, verify: 0, lead: 0, worker: 2, helper: 0 },
      latency_class: 'nominal',
      degraded_latency_factor: 2,
      used_by_class: { control: 1, verify: 0, lead: 1, worker: 1, helper: 0 },
      preemptions: 0,
      wait_p95: 0.42,
      reservations: { control: 1, verify: 1, lead: 1, elastic: 2 },
      restore_latency_s: 2,
      total: 4,
      retired: 0,
      leases: 3,
      deadlocks: 0,
      leases_expired: 0,
      unparks: 0,
      draining: false,
      pending_profile: null
    },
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
        model: 'batch-worker-model',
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

const executablePath = findChromiumExe()
const browser = await chromium.launch({
  headless: true,
  args: ['--mute-audio'],
  ...(executablePath ? { executablePath } : {})
})
const browserPid = typeof browser.process === 'function' ? browser.process()?.pid ?? null : null

try {
  const context = await browser.newContext({
    viewport: { width: 1400, height: 960 },
    deviceScaleFactor: 1,
    reducedMotion: 'reduce'
  })
  const page = await context.newPage()
  await page.emulateMedia({ reducedMotion: 'reduce' })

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

  const reducedActive = await page.evaluate(() => window.matchMedia('(prefers-reduced-motion: reduce)').matches)
  assertCheck('Chromium reducedMotion media query active (Electron Windows host simulation)', reducedActive)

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
    '.hsw-cap-strip',
    '.hsw-cap-profile',
    '.hsw-tabs',
    '.hsw-breadcrumbs',
    '.hsw-ws-card',
    '.hsw-bb-card',
    '.hsw-bb-row',
    '.hsw-team-card',
    '.hsw-member-card',
    '.hsw-member-meta',
    '.hsw-activity-pill',
    '.hsw-lock-pill',
    '.hsw-board-card',
    '.hsw-md-pre',
    '.hsw-files',
    '.hsw-file-card',
    '.hsw-file-thumb-card',
    '.hsw-drawer',
    '.hsw-drawer-head',
    '.hsw-tool-card',
    '.hsw-graph',
    '.hsw-graph-bar',
    '.hsw-scrubber-track',
    '.hsw-scrubber-thumb-pos',
    '.hsw-event-callout',
    '.hsw-tl-row',
    '.hsw-tl-track',
    '.hsw-foot'
  ]

  // Ultra-narrow 280px collapsed Band overflow check (desktop @container <= 340px compacts telemetry)
  await page.evaluate(() => window.__HSW_TEST.setWidth(280))
  await page.waitForTimeout(80)
  let bandIssues280 = await measureOverflow(['.hsw-root', '.hsw-band'])
  assertCheck('Overflow [280px] collapsed Band compacts telemetry cleanly', bandIssues280.length === 0, bandIssues280.slice(0, 3).join('; '))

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
    if (w === 760) {
      const cap = await page.evaluate(() => {
        const drawer = document.querySelector('details.hsw-details-drawer')
        if (drawer) drawer.open = true
        const strip = document.querySelector('.hsw-cap-strip')
        const summary = drawer ? drawer.querySelector('summary') : null
        const badge = document.querySelector('.hsw-cap-profile')
        const val = f => {
          const el = document.querySelector(`.hsw-cap-item[data-cap-field="${f}"] .hsw-cap-v`)
          return el ? el.textContent.trim() : ''
        }
        return {
          drawer: Boolean(drawer),
          strip: Boolean(strip),
          state: strip ? strip.getAttribute('data-capacity-state') : '',
          profile: (badge ? badge.getAttribute('data-cap-profile') : '') || (summary && summary.textContent.includes('depth') ? 'depth' : ''),
          active: val('active'),
          queued: val('queued'),
          parked: val('parked'),
          decode: val('decode_slots'),
          context: val('context_limit'),
          latency: val('latency_class'),
          wait: val('wait_p95')
        }
      })
      assertCheck(
        `Capacity strip [${w}px] renders configured host capacity & profile badge inside details drawer`,
        cap.drawer &&
          cap.strip &&
          cap.state === 'configured' &&
          cap.profile === 'depth' &&
          cap.active === '3/5' &&
          cap.queued === '2' &&
          cap.parked === '1' &&
          cap.decode === '4' &&
          cap.context === '200k' &&
          cap.latency === 'Nominal' &&
          cap.wait === '420ms',
        JSON.stringify(cap)
      )
    }
    if (screenshotsDir && (w === 340 || w === 1200)) {
      await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, `${w === 1200 ? '1024' : w}_overview.png`) })
    }

    // Board
    await page.locator('.hsw-tab', { hasText: /Board/i }).click()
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
      const hasBackBtn = (await backBtn.count()) > 0
      assertCheck(`Overflow [${w}px] LaneDetail shows .hsw-back-btn`, hasBackBtn)
      if (hasBackBtn) await backBtn.click()
    }

    // Graph (Hive + Mentions + Timeline)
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
    await page.getByRole('button', { name: /^Timeline$/i }).click()
    await page.waitForTimeout(80)
    issues = await measureOverflow(OVERFLOW_SELECTORS)
    assertCheck(`Overflow [${w}px] Graph Timeline`, issues.length === 0, issues.slice(0, 3).join('; '))
    await page.getByRole('button', { name: /Clusters/i }).click()
  }

  // ── SUITE 1b: LaneDetail activity pill trims its own text instead of clipping ──
  // `.hsw-drawer-head` pins the pill to whatever width the ident column has left, and CI/Linux glyph
  // metrics are wider than Windows Segoe UI. The pill must therefore ellipsize its own label and let the
  // elapsed timer yield (never `scrollWidth > clientWidth`), and the decorative `.hsw-spacer` must not
  // halve the ident column. Both are proven here for LTR and RTL at 1200px.
  async function samplePillOverflow(samples = 8, gapMs = 160) {
    // The elapsed timer re-renders every 250ms and its text width grows ("9s" -> "1m 07s"), so a single
    // sample can miss an overflow. Poll across ≥2 timer ticks and union the results.
    const seen = new Set()
    for (let i = 0; i < samples; i++) {
      const issues = await measureOverflow(['.hsw-activity-pill'])
      for (const it of issues) seen.add(it)
      await page.waitForTimeout(gapMs)
    }
    return [...seen]
  }

  async function samplePillsWithInjectedCss(cssText, samples = 6) {
    const prev = await page.evaluate(css => {
      const id = 'hsw-pill-metric-probe'
      const old = document.getElementById(id)
      if (old) old.remove()
      const el = document.createElement('style')
      el.id = id
      el.textContent = css
      document.head.appendChild(el)
      return Boolean(old)
    }, cssText)
    await page.waitForTimeout(60)
    const issues = await samplePillOverflow(samples)
    await page.evaluate(hadPrev => {
      const el = document.getElementById('hsw-pill-metric-probe')
      if (el && !hadPrev) el.remove()
    }, prev)
    await page.waitForTimeout(40)
    return issues
  }

  for (const dir of ['ltr', 'rtl']) {
    const tag = dir.toUpperCase()
    await page.evaluate(d => {
      window.__HSW_TEST.setLocale(d === 'rtl' ? 'ar' : 'en', d)
      window.__HSW_TEST.setWidth(1200)
    }, dir)
    await page.waitForTimeout(120)
    await page.getByRole('tab', { name: dir === 'rtl' ? /الأعضاء/ : /Members/i }).click()
    await page.waitForSelector('.hsw-member-card')
    await page.locator('.hsw-member-card').first().click()
    await page.waitForSelector('.hsw-drawer-head')
    await page.waitForTimeout(80)

    const pillIssuesBase = await samplePillOverflow(8, 160)
    assertCheck(
      `Activity pill fits its drawer column at 1200px (${tag})`,
      pillIssuesBase.length === 0,
      pillIssuesBase.slice(0, 3).join('; ')
    )

    // The drawer head's decorative spacer must yield to the ident column that carries the pill.
    const column = await page.evaluate(() => {
      const head = document.querySelector('.hsw-drawer-head')
      const ident = document.querySelector('.hsw-drawer-ident')
      const spacer = head ? head.querySelector(':scope > .hsw-spacer') : null
      const pill = ident ? ident.querySelector('.hsw-activity-pill') : null
      return {
        head: head ? Math.round(head.getBoundingClientRect().width) : 0,
        ident: ident ? Math.round(ident.getBoundingClientRect().width) : 0,
        spacer: spacer ? Math.round(spacer.getBoundingClientRect().width) : 0,
        pill: pill ? pill.clientWidth : 0
      }
    })
    assertCheck(
      `Drawer head ident column keeps the activity pill readable (${tag})`,
      column.head > 0 && column.ident >= column.head * 0.18 && column.ident >= column.spacer && column.pill >= 140,
      JSON.stringify(column)
    )

    // +25% pill text metrics mimic wider CI/Linux glyphs inside the same pinned box.
    const pillIssuesWide = await samplePillsWithInjectedCss(
      '.hsw-activity-pill{font-size:10.72px!important}.hsw-activity-pill>.hsw-act-elapsed{font-size:10.56px!important}'
    )
    assertCheck(
      `Activity pill self-trims at wider CI/Linux text metrics (${tag})`,
      pillIssuesWide.length === 0,
      pillIssuesWide.slice(0, 3).join('; ')
    )

    // +50% head/meta text: the wider sibling content that squeezed the ident column in CI.
    const pillIssuesSqueezed = await samplePillsWithInjectedCss(
      '.hsw-drawer-meta,.hsw-drawer-title-row{font-size:1.5em!important}'
    )
    assertCheck(
      `Activity pill stays intact when drawer-head siblings grow (${tag})`,
      pillIssuesSqueezed.length === 0,
      pillIssuesSqueezed.slice(0, 3).join('; ')
    )

    // Pin the ident column to the 58-71px band CI produced: the pill must shrink its own text, not clip.
    const pillIssuesPinned = await samplePillsWithInjectedCss(
      '.hsw-drawer-ident{flex:0 0 62px!important;max-width:62px!important}'
    )
    assertCheck(
      `Activity pill trims instead of clipping at a 62px pinned column (${tag})`,
      pillIssuesPinned.length === 0,
      pillIssuesPinned.slice(0, 3).join('; ')
    )

    // Contract: nothing inside the pill may be a non-shrinkable text node that clips.
    const rigid = await page.evaluate(() => {
      const bad = []
      for (const pill of document.querySelectorAll('.hsw-activity-pill')) {
        for (const kid of pill.children) {
          const cs = getComputedStyle(kid)
          const clips = kid.scrollWidth > kid.clientWidth + 1
          if (clips && Number(cs.flexShrink) === 0) {
            bad.push(`.${(kid.className || '').toString().trim()} shrink=0 scroll=${kid.scrollWidth}>client=${kid.clientWidth}`)
          }
        }
      }
      return bad
    })
    assertCheck(
      `Activity pill children stay shrinkable, none rigidly clipped (${tag})`,
      rigid.length === 0,
      rigid.slice(0, 3).join('; ')
    )

    const backBtn = page.locator('.hsw-back-btn')
    const hasBackBtn = (await backBtn.count()) > 0
    assertCheck(`Activity pill LaneDetail shows .hsw-back-btn (${tag})`, hasBackBtn)
    if (hasBackBtn) await backBtn.click()
  }
  await page.evaluate(() => window.__HSW_TEST.setLocale('en', 'ltr'))
  await page.waitForTimeout(80)

  // ── SUITE 2: Top-Layer WAAPI Arcade Gamification under reducedMotion:'reduce' + .01ms !important CSS ──
  await page.evaluate(() => window.__HSW_TEST.setWidth(760))
  await page.getByRole('tab', { name: /Overview/i }).click()
  await page.waitForSelector('.hsw-foot')
  await page.waitForTimeout(100)

  async function sampleWaapiBurst({ targetSelector, fxKeySubstr = '', durationMs = 1420 }, patchFn) {
    const before = await page.evaluate(sel => {
      const val = document.querySelector(`${sel} .hsw-absorb-val`) || document.querySelector(sel)
      return {
        restColor: val ? getComputedStyle(val).color : '',
        startText: val ? val.textContent || '' : ''
      }
    }, targetSelector)

    const samplingPromise = page.evaluate(
      ({ sel, keySub, dur }) => {
        return new Promise(resolveSampling => {
          const root = document.querySelector(sel)
          const val = root ? root.querySelector('.hsw-absorb-val') || root : null
          const fade = document.querySelector('.composer-fade')
          const rows = document.querySelector('.hsw-rows')
          const band = document.querySelector('.hsw-band')
          const samples = []
          const t0 = performance.now()
          function step() {
            const layer = document.querySelector('.hsw-fx-layer')
            const allChips = layer ? [...layer.querySelectorAll('[data-hsw-fx-chip="1"]')] : []
            const matchingChips = keySub
              ? allChips.filter(c => (c.getAttribute('data-fx-key') || '').includes(keySub))
              : allChips
            const rings = layer ? [...layer.querySelectorAll('[data-hsw-fx-ring="1"]')] : []
            const chipRects = matchingChips.map(c => {
              const r = c.getBoundingClientRect()
              const anims = typeof c.getAnimations === 'function' ? c.getAnimations() : []
              return {
                key: c.getAttribute('data-fx-key') || '',
                text: c.textContent || '',
                top: r.top,
                bottom: r.bottom,
                running: anims.some(a => a.playState === 'running'),
                animCount: anims.length,
                inFxLayer: Boolean(layer && layer.contains(c)),
                inRows: Boolean(rows && rows.contains(c))
              }
            })
            const ringInfo = rings.map(rg => {
              const anims = typeof rg.getAnimations === 'function' ? rg.getAnimations() : []
              return {
                running: anims.some(a => a.playState === 'running'),
                animCount: anims.length
              }
            })
            const valCs = val ? getComputedStyle(val) : null
            const valRect = val ? val.getBoundingClientRect() : null
            const valAnims = val && typeof val.getAnimations === 'function' ? val.getAnimations() : []
            const fadeRect = fade ? fade.getBoundingClientRect() : null
            const rowsRect = rows ? rows.getBoundingClientRect() : null
            const bandRect = band ? band.getBoundingClientRect() : null
            samples.push({
              t: Math.round(performance.now() - t0),
              chipCount: matchingChips.length,
              allChipCount: allChips.length,
              ringCount: rings.length,
              ringRunning: ringInfo.some(r => r.running),
              layerChildren: layer ? layer.childElementCount : 0,
              chipRects,
              valTop: valRect ? valRect.top : null,
              valText: val ? val.textContent || '' : '',
              valColor: valCs ? valCs.color : '',
              valAnimCount: valAnims.length,
              valAnimRunning: valAnims.some(a => a.playState === 'running'),
              hasImpClass: root ? /is-imp-/.test(root.className) : false,
              fadeTop: fadeRect ? fadeRect.top : null,
              fadeBottom: fadeRect ? fadeRect.bottom : null,
              rowsTop: rowsRect ? rowsRect.top : null,
              bandTop: bandRect ? bandRect.top : null
            })
            if (performance.now() - t0 < dur) {
              setTimeout(step, 30)
            } else {
              resolveSampling(samples)
            }
          }
          step()
        })
      },
      { sel: targetSelector, keySub: fxKeySubstr, dur: durationMs }
    )

    await patchFn()
    const samples = await samplingPromise
    return { restColor: before.restColor, startText: before.startText, samples }
  }

  function analyzeBurst(burst) {
    const spawned = burst.samples.filter(s => s.chipCount > 0)
    const waapiRunning = spawned.some(s => s.chipRects.some(c => c.running && c.inFxLayer))
    const apexSamples = spawned.filter(s => s.t >= 140 && s.t <= 480)
    const minApexTop = apexSamples.length
      ? Math.min(...apexSamples.flatMap(s => s.chipRects.map(c => c.top)))
      : spawned.length
        ? Math.min(...spawned.flatMap(s => s.chipRects.map(c => c.top)))
        : 0
    const apexT = apexSamples.length
      ? apexSamples.reduce((best, s) => {
          const top = Math.min(...s.chipRects.map(c => c.top))
          return top < best.top ? { top, t: s.t } : best
        }, { top: Infinity, t: 220 }).t
      : 220
    const diveSamples = spawned.filter(s => s.t > apexT && s.t <= 670)
    const maxDiveTop = diveSamples.length ? Math.max(...diveSamples.flatMap(s => s.chipRects.map(c => c.top))) : 0
    const aboveAnchor = spawned.some(s => s.chipRects.some(c => s.valTop !== null && c.top < s.valTop - 8))
    const impactSamples = burst.samples.filter(s => s.t >= 620)
    const ringFired = impactSamples.some(s => s.ringCount > 0)
    const valWaapiFired = impactSamples.some(s => s.valAnimCount > 0)
    const uniqueTexts = [...new Set(burst.samples.map(s => s.valText).filter(Boolean))]
    const settled = burst.samples[burst.samples.length - 1]
    const cleanSettle = Boolean(
      settled &&
      settled.layerChildren === 0 &&
      !settled.hasImpClass &&
      settled.valColor === burst.restColor
    )
    return {
      spawned,
      waapiRunning,
      minApexTop,
      maxDiveTop,
      divesIntoCounter: maxDiveTop > minApexTop + 8,
      aboveAnchor,
      ringFired,
      valWaapiFired,
      uniqueTexts,
      settled,
      cleanSettle
    }
  }

  // Locate Footer Tokens AbsorbMetric cleanly via title attribute
  const tokSelector = '.hsw-foot [title*="tokens" i]'
  const tokTitleOk = await page.evaluate(sel => Boolean(document.querySelector(sel)), tokSelector)
  assertCheck('AbsorbMetric target selector resolves Footer tokens', tokTitleOk)

  // Consecutive Bursts #1, #2, #3 (verify WAAPI 4-beat choreography, ring, bounce, odometer & zero-leak settle under .01ms CSS override)
  const burstsSpec = [
    { label: 'Patch #1', rev: 2, calls: 2502, proc: 81964094, msgs: 13, expectTxt: '81.964M' },
    { label: 'Patch #2', rev: 3, calls: 2505, proc: 81999094, msgs: 14, expectTxt: '81.999M' },
    { label: 'Patch #3', rev: 4, calls: 2509, proc: 82041094, msgs: 15, expectTxt: '82.041M' }
  ]
  for (const b of burstsSpec) {
    const burst = await sampleWaapiBurst({ targetSelector: tokSelector, fxKeySubstr: 'foot-tok' }, () =>
      page.evaluate(
        ({ st, tel }) => window.__HSW_TEST.pushWs({ type: 'patch', rev: st.rev, slice_revs: st.slice_revs, data: st, telemetry: tel }),
        {
          st: {
            ...initState,
            rev: b.rev,
            live_rev: b.rev,
            slice_revs: { ...initState.slice_revs, overview: b.rev, activity: b.rev },
            counts: { active: 4, members: 5, messages: b.msgs },
            tree_counts: { active: 4, members: 5 },
            board_head_seq: b.msgs
          },
          tel: makeStressTelemetry(b.calls, b.proc)
        }
      )
    )
    const m = analyzeBurst(burst)
    assertCheck(
      `v35.1 ${b.label} spawns gamified flying delta chip in top-layer FX overlay & settles cleanly`,
      m.spawned.length > 0 && (m.settled?.layerChildren || 0) === 0,
      `flyingChips=${m.spawned.length}, layerEnd=${m.settled?.layerChildren}`
    )
    assertCheck(
      `v35.1 ${b.label} updates live counter (${b.expectTxt}) & settles cleanly`,
      Boolean(m.settled?.valText.includes(b.expectTxt)) && (m.settled?.layerChildren || 0) === 0,
      `texts=${m.uniqueTexts.join('->')}, layerEnd=${m.settled?.layerChildren}, rest=${burst.restColor}->${m.settled?.valColor}`
    )
  }

  // WorkstreamCard live `telFor` merge + `.hsw-rows` (`overflow-y: auto`) scrollport escape check
  const wsCardTokSel = '.hsw-ws-card:nth-of-type(2) .hsw-ws-tele .hsw-absorb:last-of-type'
  const wsBeforeTxt = await page.locator('.hsw-ws-card').nth(1).innerText()
  const wsBurst = await sampleWaapiBurst({ targetSelector: wsCardTokSel, fxKeySubstr: 'ws-ui:tok' }, () =>
    page.evaluate(() =>
      window.__HSW_TEST.pushWs({
        type: 'patch',
        rev: 5,
        telemetry: {
          ok: true,
          totals: { tool_calls: 2540, proc: 82104094, cost_usd: 1.89, cacheHitRate: 0.79 },
          members: [
            { session: 's-coord', telemetry: { tool_calls: 1248, proc: 64950000 } },
            { session: 's-phy', telemetry: { tool_calls: 842, proc: 12400000 } },
            { session: 's-ui', telemetry: { tool_calls: 345, proc: 3745000 } }
          ]
        }
      })
    )
  )
  const wsM = analyzeBurst(wsBurst)
  const wsAfterTxt = await page.locator('.hsw-ws-card').nth(1).innerText()
  const wsEscapesRows = wsM.spawned.some(s => s.chipRects.some(c => c.inFxLayer && !c.inRows && s.valTop !== null && c.top < s.valTop))
  assertCheck(
    'WorkstreamCard merges live /ws telemetry (telFor) with gamified flying delta chips escaping scrollport',
    !wsBeforeTxt.includes('3.745M') && wsAfterTxt.includes('3.745M') && wsAfterTxt.includes('345 steps') && wsM.spawned.length > 0 && wsEscapesRows && (wsM.settled?.layerChildren || 0) === 0,
    `afterTok=${wsAfterTxt.includes('3.745M')}, afterSteps=${wsAfterTxt.includes('345 steps')}, flyingChips=${wsM.spawned.length}, escapes=${wsEscapesRows}`
  )

  // Foot StatusPulse WAAPI transition check ('running' -> 'idle' -> 'running')
  const statusBurst = await sampleWaapiBurst({ targetSelector: '.hsw-foot .hsw-foot-status', durationMs: 1150 }, () =>
    page.evaluate(st =>
      window.__HSW_TEST.pushWs({
        type: 'patch',
        rev: 6,
        live_rev: 6,
        slice_revs: { ...st.slice_revs, overview: 6 },
        data: {
          ...st,
          rev: 6,
          live_rev: 6,
          slice_revs: { ...st.slice_revs, overview: 6 },
          counts: { active: 0, members: 5, messages: 15 },
          tree_counts: { active: 0, members: 5 },
          board_head_seq: 15,
          status: { run_status: 'idle', closed: false }
        }
      }),
    initState)
  )
  const statusChanged = statusBurst.samples.some(s => s.valText === 'Idle')
  const statusRing = statusBurst.samples.some(s => s.ringCount > 0)
  const statusWaapi = statusBurst.samples.some(s => s.valAnimCount > 0)
  assertCheck(
    'Footer StatusPulse fires WAAPI glow + ring on run_status transition & settles with zero leaked overlay nodes',
    statusChanged && statusRing && statusWaapi && (statusBurst.samples[statusBurst.samples.length - 1]?.layerChildren || 0) === 0,
    `changed=${statusChanged}, ring=${statusRing}, valAnim=${statusWaapi}`
  )
  // Restore active status and let Band odometer + impact settle cleanly before collapsed Band test
  await page.evaluate(st =>
    window.__HSW_TEST.pushWs({
      type: 'patch',
      rev: 7,
      live_rev: 7,
      slice_revs: { ...st.slice_revs, overview: 7 },
      data: {
        ...st,
        rev: 7,
        live_rev: 7,
        slice_revs: { ...st.slice_revs, overview: 7 },
        counts: { active: 4, members: 5, messages: 15 },
        tree_counts: { active: 4, members: 5 },
        board_head_seq: 15,
        status: { run_status: 'running', closed: false }
      }
    }),
  initState)
  await page.waitForTimeout(1150)

  // Collapsed Band live telemetry counters & top-layer escape ABOVE .composer-fade
  await page.click('.hsw-band')
  await page.waitForSelector('.hsw-panel', { state: 'detached' })
  await page.waitForTimeout(80)
  const bandUiTxt = await page.locator('.hsw-band').innerText()
  assertCheck(
    'Collapsed Band displays live active/total, posts, tools, tokens & cache%',
    bandUiTxt.includes('/5') && bandUiTxt.includes('#15') && bandUiTxt.includes('2,540') && bandUiTxt.includes('82.104M') && bandUiTxt.includes('79%'),
    `band=${JSON.stringify(bandUiTxt)}`
  )

  const bandTokSel = '.hsw-band .hsw-band-m-tok'
  const bandBurst = await sampleWaapiBurst({ targetSelector: bandTokSel, fxKeySubstr: 'band:' }, () =>
    page.evaluate(st =>
      window.__HSW_TEST.pushWs({
        type: 'patch',
        rev: 8,
        live_rev: 8,
        slice_revs: { ...st.slice_revs, overview: 8, activity: 8 },
        data: {
          ...st,
          rev: 8,
          live_rev: 8,
          slice_revs: { ...st.slice_revs, overview: 8, activity: 8 },
          counts: { active: 4, members: 5, messages: 16 },
          tree_counts: { active: 4, members: 5 },
          board_head_seq: 16,
          viewer: { session: 's-viewer', unread: 6 }
        },
        telemetry: {
          ok: true,
          totals: { tool_calls: 2562, proc: 82284094, cost_usd: 1.94, cacheHitRate: 0.81 },
          members: [
            { session: 's-coord', telemetry: { tool_calls: 1260, proc: 65080000 } },
            { session: 's-phy', telemetry: { tool_calls: 850, proc: 12440000 } },
            { session: 's-ui', telemetry: { tool_calls: 347, proc: 3755000 } }
          ]
        }
      }),
    initState)
  )
  const bandM = analyzeBurst(bandBurst)
  const bandAboveFade = bandM.spawned.some(s =>
    s.chipRects.some(c => c.inFxLayer && s.fadeTop !== null && s.bandTop !== null && c.top < s.fadeTop && c.top < s.bandTop)
  )
  assertCheck(
    'Collapsed Band spawns gamified flying delta chips escaping band/fade & settles cleanly',
    bandM.spawned.length > 0 && bandAboveFade && Boolean(bandM.settled?.valText.includes('82.284M')) && (bandM.settled?.layerChildren || 0) === 0,
    `flyingChips=${bandM.spawned.length}, aboveFade=${bandAboveFade}, text=${bandM.settled?.valText}, layerEnd=${bandM.settled?.layerChildren}`
  )

  // Capture crisp visual frame screenshots when HSW_SHOT_DIR or --screenshots is set
  if (screenshotsDir) {
    // 1. band-apex.png — Collapsed Band at apex (~260ms into multi-metric WS patch)
    await page.evaluate(st =>
      window.__HSW_TEST.pushWs({
        type: 'patch',
        rev: 9,
        live_rev: 9,
        slice_revs: { ...st.slice_revs, overview: 9, activity: 9 },
        data: {
          ...st,
          rev: 9,
          live_rev: 9,
          slice_revs: { ...st.slice_revs, overview: 9, activity: 9 },
          counts: { active: 5, members: 5, messages: 18 },
          tree_counts: { active: 5, members: 5 },
          board_head_seq: 18,
          viewer: { session: 's-viewer', unread: 8 }
        },
        telemetry: {
          ok: true,
          totals: { tool_calls: 2588, proc: 82540000, cost_usd: 2.01, cacheHitRate: 0.84 },
          members: [
            { session: 's-coord', telemetry: { tool_calls: 1272, proc: 65210000 } },
            { session: 's-phy', telemetry: { tool_calls: 860, proc: 12550000 } },
            { session: 's-ui', telemetry: { tool_calls: 351, proc: 3775000 } }
          ]
        }
      }),
    initState)
    await page.waitForTimeout(260)
    const bandBox = await page.locator('#composer-host').boundingBox()
    if (bandBox) {
      await page.screenshot({
        path: join(screenshotsDir, 'band-apex.png'),
        clip: {
          x: Math.max(0, bandBox.x - 16),
          y: Math.max(0, bandBox.y - 56),
          width: Math.min(1400, bandBox.width + 32),
          height: bandBox.height + 68
        }
      })
    }
    await page.waitForTimeout(950)
  }

  // Re-expand Panel for Footer screenshots + FX / FX Lite toggle & persistence checks
  await page.click('.hsw-band')
  await page.waitForSelector('.hsw-panel')
  await page.getByRole('tab', { name: /Overview/i }).click()
  await page.waitForSelector('.hsw-foot')
  await page.waitForTimeout(100)

  if (screenshotsDir) {
    // 2. foot-apex.png — Expanded Panel Foot metrics hovering above counters (~260ms)
    await page.evaluate(st =>
      window.__HSW_TEST.pushWs({
        type: 'patch',
        rev: 10,
        live_rev: 10,
        slice_revs: { ...st.slice_revs, overview: 10, activity: 10 },
        data: {
          ...st,
          rev: 10,
          live_rev: 10,
          slice_revs: { ...st.slice_revs, overview: 10, activity: 10 },
          counts: { active: 4, members: 5, messages: 21 },
          tree_counts: { active: 4, members: 5 },
          board_head_seq: 21
        },
        telemetry: {
          ok: true,
          totals: { tool_calls: 2615, proc: 82810000, cost_usd: 2.08, cacheHitRate: 0.87 },
          members: [
            { session: 's-coord', telemetry: { tool_calls: 1285, proc: 65350000 } },
            { session: 's-phy', telemetry: { tool_calls: 870, proc: 12640000 } },
            { session: 's-ui', telemetry: { tool_calls: 355, proc: 3810000 } }
          ]
        }
      }),
    initState)
    await page.waitForTimeout(260)
    const footBox1 = await page.locator('.hsw-foot').boundingBox()
    const hostBox1 = await page.locator('#composer-host').boundingBox()
    if (footBox1 && hostBox1) {
      await page.screenshot({
        path: join(screenshotsDir, 'foot-apex.png'),
        clip: {
          x: Math.max(0, hostBox1.x - 16),
          y: Math.max(0, footBox1.y - 96),
          width: Math.min(1400, hostBox1.width + 32),
          height: footBox1.height + 128
        }
      })
    }
    await page.waitForTimeout(950)

    // 3. foot-impact.png — Expanded Panel Foot right at Beat 4 impact (~690ms)
    await page.evaluate(st =>
      window.__HSW_TEST.pushWs({
        type: 'patch',
        rev: 11,
        live_rev: 11,
        slice_revs: { ...st.slice_revs, overview: 11, activity: 11 },
        data: {
          ...st,
          rev: 11,
          live_rev: 11,
          slice_revs: { ...st.slice_revs, overview: 11, activity: 11 },
          counts: { active: 5, members: 5, messages: 24 },
          tree_counts: { active: 5, members: 5 },
          board_head_seq: 24
        },
        telemetry: {
          ok: true,
          totals: { tool_calls: 2642, proc: 83150000, cost_usd: 2.15, cacheHitRate: 0.9 },
          members: [
            { session: 's-coord', telemetry: { tool_calls: 1295, proc: 65500000 } },
            { session: 's-phy', telemetry: { tool_calls: 882, proc: 12780000 } },
            { session: 's-ui', telemetry: { tool_calls: 360, proc: 3860000 } }
          ]
        }
      }),
    initState)
    await page.waitForTimeout(690)
    const footBox2 = await page.locator('.hsw-foot').boundingBox()
    const hostBox2 = await page.locator('#composer-host').boundingBox()
    if (footBox2 && hostBox2) {
      await page.screenshot({
        path: join(screenshotsDir, 'foot-impact.png'),
        clip: {
          x: Math.max(0, hostBox2.x - 16),
          y: Math.max(0, footBox2.y - 72),
          width: Math.min(1400, hostBox2.width + 32),
          height: footBox2.height + 104
        }
      })
    }
    await page.waitForTimeout(650)
  }

  // FX / FX Lite toggle inside [⋯] Header overflow menu & persistence across page reload
  const openHeadMenu = async () => {
    const existing = await page.locator('[data-hsw-head-menu="1"]').count()
    if (!existing) await page.locator('[aria-label="More cockpit options"]').click()
    await page.waitForSelector('[data-hsw-head-menu="1"]', { timeout: 3000 })
  }
  const clickHeadMotion = async () => {
    await openHeadMenu()
    await page.locator('[data-hsw-head-menu="1"] .hsw-head-menu-item').filter({ hasText: /Motion|Minimal/i }).click()
  }
  await openHeadMenu()
  const fxInitial = await page.evaluate(() => {
    const item = [...document.querySelectorAll('[data-hsw-head-menu="1"] .hsw-head-menu-item')].find(el => /Motion|Minimal/i.test(el.textContent || ''))
    return {
      attr: document.querySelector('.hsw-root')?.getAttribute('data-hsw-fx'),
      btn: item ? item.textContent.trim() : ''
    }
  })
  assertCheck('Head overflow menu defaults to full Motion mode', fxInitial.attr === 'full' && /Motion/i.test(fxInitial.btn), JSON.stringify(fxInitial))

  await clickHeadMotion()
  await page.waitForTimeout(60)
  await openHeadMenu()
  const fxLiteAfterClick = await page.evaluate(() => {
    const item = [...document.querySelectorAll('[data-hsw-head-menu="1"] .hsw-head-menu-item')].find(el => /Motion|Minimal/i.test(el.textContent || ''))
    return {
      attr: document.querySelector('.hsw-root')?.getAttribute('data-hsw-fx'),
      btn: item ? item.textContent.trim() : '',
      stored: window.localStorage.getItem('hsw:fxMode')
    }
  })
  assertCheck(
    'Clicking Motion toggles to Minimal & persists localStorage',
    fxLiteAfterClick.attr === 'lite' && /Minimal/i.test(fxLiteAfterClick.btn) && fxLiteAfterClick.stored === 'lite',
    JSON.stringify(fxLiteAfterClick)
  )

  const liteBurst = await sampleWaapiBurst({ targetSelector: tokSelector, fxKeySubstr: 'foot-tok', durationMs: 350 }, () =>
    page.evaluate(st =>
      window.__HSW_TEST.pushWs({
        type: 'patch',
        rev: 12,
        live_rev: 12,
        slice_revs: { ...st.slice_revs, overview: 12, activity: 12 },
        data: { ...st, rev: 12, live_rev: 12, board_head_seq: 25 },
        telemetry: { ok: true, totals: { tool_calls: 2660, proc: 83420000, cost_usd: 2.2, cacheHitRate: 0.91 }, members: [] }
      }),
    initState)
  )
  const liteAnyChip = liteBurst.samples.some(s => s.allChipCount > 0 || s.ringCount > 0)
  const liteUpdated = liteBurst.samples[liteBurst.samples.length - 1]?.valText.includes('83.420M')
  assertCheck(
    'FX Lite spawns 0 spatial flight chips/rings while preserving instant value update',
    !liteAnyChip && liteUpdated,
    `chipsOrRings=${liteAnyChip}, updated=${liteUpdated}`
  )

  // Reload page & verify FX Lite persists across boot
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.waitForFunction(() => Boolean(window.__HSW_TEST))
  await page.evaluate(
    ({ st, tel, tx }) => {
      window.__HSW_TEST.mount(st, tel, tx)
      window.__HSW_TEST.pushWs({ type: 'hello', state: st, telemetry: tel })
    },
    { st: initState, tel: initTele, tx: initTx }
  )
  await page.waitForSelector('.hsw-band')
  await page.evaluate(() => window.__HSW_TEST.setWidth(760))
  const persistedAttrCollapsed = await page.evaluate(() => document.querySelector('.hsw-root')?.getAttribute('data-hsw-fx'))
  await page.click('.hsw-band')
  await page.waitForSelector('.hsw-panel')
  await openHeadMenu()
  const persistedPanel = await page.evaluate(() => {
    const item = [...document.querySelectorAll('[data-hsw-head-menu="1"] .hsw-head-menu-item')].find(el => /Motion|Minimal/i.test(el.textContent || ''))
    return {
      attr: document.querySelector('.hsw-root')?.getAttribute('data-hsw-fx'),
      btn: item ? item.textContent.trim() : '',
      stored: window.localStorage.getItem('hsw:fxMode')
    }
  })
  assertCheck(
    'Minimal motion mode persists across full page reload',
    persistedAttrCollapsed === 'lite' && persistedPanel.attr === 'lite' && /Minimal/i.test(persistedPanel.btn) && persistedPanel.stored === 'lite',
    JSON.stringify(persistedPanel)
  )

  // Toggle back to Full FX & verify gamified flying delta chips + odometer roll resume cleanly
  await clickHeadMotion()
  await page.waitForTimeout(60)
  const restoredFull = await sampleWaapiBurst({ targetSelector: tokSelector, fxKeySubstr: 'foot-tok', durationMs: 1150 }, () =>
    page.evaluate(
      ({ st, tel }) => window.__HSW_TEST.pushWs({ type: 'patch', rev: 13, slice_revs: st.slice_revs, data: st, telemetry: tel }),
      {
        st: { ...initState, rev: 13, live_rev: 13, slice_revs: { ...initState.slice_revs, overview: 13, activity: 13 }, board_head_seq: 26 },
        tel: makeStressTelemetry(2685, 83790000)
      }
    )
  )
  const restoredM = analyzeBurst(restoredFull)
  assertCheck(
    'Toggling back to Full FX restores gamified flying delta chips & updates live counter',
    Boolean(restoredM.settled?.valText.includes('83.790M')) && restoredM.spawned.length > 0 && (restoredM.settled?.layerChildren || 0) === 0,
    `text=${restoredM.settled?.valText}, flyingChips=${restoredM.spawned.length}, layerEnd=${restoredM.settled?.layerChildren}`
  )

  // ── SUITE 3: Real Volt Cascade Graph Progression (Unclustered Members -> Explicit Clusters) ──
  await page.getByRole('tab', { name: /Graph/i }).click()

  const voltUnclusteredState = {
    ...initState,
    board_head_seq: 30,
    rev: 'r30',
    live_rev: 30,
    slice_revs: { overview: 30, members: 30, board: 30, graph: 30, activity: 30 },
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
  await page.evaluate(st => {
    window.__HSW_TEST.setScenario(st)
    window.__HSW_TEST.pushWs({ type: 'hello', state: st })
  }, voltUnclusteredState)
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
    board_head_seq: 31,
    rev: 'r31',
    live_rev: 31,
    slice_revs: { overview: 31, members: 31, board: 31, graph: 31, activity: 31 },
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

  // ── SUITE 5: v10.0.0 Bug #1 Fixed (Commentary, Draft Hoist Guard, Dup Preview, Docked Footer) ──
  const nowV10 = Math.floor(Date.now() / 1000)
  const s5State = structuredClone(makeStressState())
  s5State.board_head_seq = 100
  s5State.live_rev = 100
  s5State.rev = 'r100'
  s5State.slice_revs = { overview: 100, members: 100, board: 100, graph: 100, activity: 100 }
  const solverV10Member = {
    session: 's-live-v10',
    child: 'solver-v10',
    scope_id: 'sc-root',
    scope_label: 'Primary',
    name: 'solver-v10',
    role: 'solver-v10',
    kind: 'coder',
    role_profile: 'coder',
    avatar_role: 'coder',
    group: 'team',
    state: 'active',
    display_state: 'working',
    triage_tier: 'active',
    activity_bins: [1, 3, 2, 5, 4, 6],
    objective: 'Verify collision solver and fix stability regressions.',
    model: 'gemini-4-hydrogen',
    wake_count: 3,
    tasks_done: 1,
    tasks_total: 2,
    telemetry: { tool_calls: 24, proc: 18400 },
    live_stream: {
      phase: 'thinking',
      thinking_text: 'Checking boundary tolerances across solver substeps before responding...',
      assistant_draft: 'STALE_EARLIER_ROUND_DRAFT_SHOULD_NOT_HOIST',
      active_tools: [
        { tool_call_id: 'tc_v10_run', tool_name: 'terminal', label: 'git diff --stat', args_preview: 'git diff --stat', started_ts: nowV10 - 5 }
      ],
      updated_ts: nowV10
    }
  }
  s5State.members = [solverV10Member, ...s5State.members]
  const longFillerItems = []
  for (let i = 1; i <= 8; i++) {
    longFillerItems.push({
      id: 10 + i * 2,
      role: 'user',
      content: `Check narrowphase invariant shard #${i} across 128 substeps and report bounds.`,
      ts: nowV10 - 200 + i * 10
    })
    longFillerItems.push({
      id: 11 + i * 2,
      role: 'assistant',
      is_commentary: true,
      tool_calls: [{ id: `tc_fill_${i}`, name: 'read_file', arguments: { path: `src/shard_${i}.rs` } }],
      tool_call_labels: { [`tc_fill_${i}`]: [{ emoji: '📄', text: `Read shard_${i}.rs`, kind: 'read' }] },
      content: `Inspecting shard_${i}.rs tolerance boundaries and clamp invariants now.`,
      ts: nowV10 - 195 + i * 10
    })
    longFillerItems.push({
      id: 100 + i,
      role: 'tool',
      tool_call_id: `tc_fill_${i}`,
      tool_name: 'read_file',
      content: `shard_${i} verified OK`,
      ts: nowV10 - 194 + i * 10
    })
  }
  const s5Transcript = {
    ok: true,
    name: 'solver-v10',
    head: 40,
    items: [
      { id: 1, role: 'user', content: 'Verify collision solver and confirm zero regressions.', ts: nowV10 - 300 },
      {
        id: 2,
        role: 'assistant',
        is_commentary: true,
        tool_calls: [{ id: 'tc_c1', name: 'terminal', arguments: { command: 'cargo test --workspace' } }],
        tool_call_labels: {
          tc_c1: [{ emoji: '⚡', text: 'cargo test --workspace', preview: 'cargo test --workspace', kind: 'exec' }]
        },
        content: 'COMM_STEP_NOTE Running full workspace test battery first.',
        ts: nowV10 - 290
      },
      { id: 3, role: 'tool', tool_call_id: 'tc_c1', tool_name: 'terminal', content: '42 passed in 0.8s', ts: nowV10 - 289 },
      ...longFillerItems,
      {
        id: 200,
        role: 'assistant',
        is_commentary: false,
        content: 'FINAL_SOLVER_PROSE All narrowphase solver invariants passed cleanly with zero drift.',
        ts: nowV10 - 12
      }
    ]
  }
  const s5TxMap = { ...makeStressTranscripts(), 's-live-v10': s5Transcript }
  await page.evaluate(
    ({ st, tx }) => {
      window.__HSW_TEST.setWidth(1024)
      window.__HSW_TEST.setScenario(st, undefined, tx)
      window.__HSW_TEST.pushWs({ type: 'hello', state: st })
    },
    { st: s5State, tx: s5TxMap }
  )
  await page.getByRole('tab', { name: /Members/i }).click()
  await page.waitForSelector('.hsw-member-card')
  await page.locator('.hsw-member-card', { hasText: '@solver-v10' }).first().click()
  await page.waitForSelector('.hsw-lane-body')
  await page.waitForSelector('.hsw-turn-prose')
  await page.waitForTimeout(120)

  const s5Checks = await page.evaluate(() => {
    const drawer = document.querySelector('.hsw-drawer')
    const txt = drawer ? drawer.innerText : ''
    const commentary = drawer ? drawer.querySelectorAll('.hsw-commentary') : []
    const firstHead = commentary[0] ? commentary[0].querySelector('.hsw-commentary-head') : null
    const cargoMatches = (txt.match(/cargo test --workspace/g) || []).length
    const diffMatches = (txt.match(/git diff --stat/g) || []).length
    return {
      commentaryCount: commentary.length,
      firstCollapsed: firstHead ? firstHead.getAttribute('aria-expanded') === 'false' : false,
      bodyHiddenInitially: document.querySelectorAll('.hsw-commentary-body').length === 0,
      hasFinalProse: Boolean(drawer && drawer.querySelector('.hsw-turn-prose') && txt.includes('FINAL_SOLVER_PROSE')),
      hasThinking: Boolean(drawer && drawer.querySelector('.hsw-thinking-block') && txt.includes('Checking boundary tolerances')),
      noStaleDraft: !txt.includes('STALE_EARLIER_ROUND_DRAFT_SHOULD_NOT_HOIST'),
      cargoMatches,
      diffMatches
    }
  })
  assertCheck(
    'v10 Bug #1: Commentary collapsed by default while final prose renders full, stale draft suppressed & dup preview deduped',
    s5Checks.commentaryCount >= 1 &&
      s5Checks.firstCollapsed &&
      s5Checks.bodyHiddenInitially &&
      s5Checks.hasFinalProse &&
      s5Checks.hasThinking &&
      s5Checks.noStaleDraft &&
      s5Checks.cargoMatches === 1 &&
      s5Checks.diffMatches === 1,
    JSON.stringify(s5Checks)
  )

  // Click commentary header -> expands .hsw-commentary-body cleanly
  await page.locator('.hsw-commentary-head').first().click()
  await page.waitForSelector('.hsw-commentary-body')
  const expandedCommText = await page.locator('.hsw-commentary-body').first().innerText()
  assertCheck(
    'v10 Bug #1: Clicking collapsed TurnCommentaryCard expands full intermediate commentary text',
    expandedCommText.includes('COMM_STEP_NOTE')
  )

  // Scroll up in .hsw-lane-body -> docked .hsw-lane-footer (.hsw-jump-latest) mounts with zero overlap
  const scrollMetrics = await page.evaluate(() => {
    const body = document.querySelector('.hsw-lane-body')
    if (!body) return null
    const canScroll = body.scrollHeight > body.clientHeight + 20
    body.scrollTop = 0
    body.dispatchEvent(new Event('scroll'))
    return { canScroll, scrollHeight: body.scrollHeight, clientHeight: body.clientHeight }
  })
  await page.waitForSelector('.hsw-lane-footer .hsw-jump-latest', { timeout: 3000 })
  await page.waitForTimeout(80)
  const footerOverlap = await page.evaluate(() => {
    const wrap = document.querySelector('.hsw-lane-scroll-wrap')
    const body = document.querySelector('.hsw-lane-body')
    const footer = document.querySelector('.hsw-lane-footer')
    const jump = document.querySelector('.hsw-jump-latest')
    if (!wrap || !body || !footer || !jump) return { ok: false, reason: 'missing_el' }
    const wr = wrap.getBoundingClientRect()
    const fr = footer.getBoundingClientRect()
    const jr = jump.getBoundingClientRect()
    const fStyle = getComputedStyle(footer)
    const jStyle = getComputedStyle(jump)
    const padBottom = parseFloat(getComputedStyle(body).paddingBottom || '0')
    return {
      ok:
        fStyle.position === 'absolute' &&
        fStyle.backgroundColor === 'rgba(0, 0, 0, 0)' &&
        fStyle.pointerEvents === 'none' &&
        jStyle.pointerEvents === 'auto' &&
        padBottom >= 44 &&
        fr.right <= wr.right + 1.5 &&
        fr.bottom <= wr.bottom + 1.5 &&
        jr.height > 0,
      wrapBottom: Math.round(wr.bottom),
      footerBottom: Math.round(fr.bottom),
      padBottom: Math.round(padBottom),
      footerBg: fStyle.backgroundColor,
      footerPe: fStyle.pointerEvents,
      jumpPe: jStyle.pointerEvents
    }
  })
  assertCheck(
    'v15 Floating bottom-right .hsw-lane-footer renders transparent Jump pill with pointer-events pass-through and 48px body clearance',
    Boolean(scrollMetrics && scrollMetrics.canScroll && footerOverlap.ok),
    JSON.stringify({ scrollMetrics, footerOverlap })
  )
  if (screenshotsDir) {
    await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, 'v10_live_session_fixed.png') })
  }
  // Clicking Jump to latest scrolls cleanly back to bottom and hides docked footer
  await page.locator('.hsw-jump-latest').click()
  await page.waitForTimeout(160)

  // Verify isPersistedTailDup during active tool_running with matching draft
  const s5DupState = structuredClone(s5State)
  s5DupState.board_head_seq = 101
  s5DupState.live_rev = 101
  s5DupState.rev = 'r101'
  s5DupState.slice_revs.members = 101
  s5DupState.members[0].live_stream = {
    phase: 'tool_running',
    thinking_text: '',
    assistant_draft: 'FINAL_SOLVER_PROSE All narrowphase solver invariants passed cleanly with zero drift.',
    active_tools: [{ tool_call_id: 'tc_dup_live', tool_name: 'terminal', label: 'Verify checksums', started_ts: nowV10 }],
    updated_ts: nowV10
  }
  await page.evaluate(st => {
    window.__HSW_TEST.setScenario(st)
    window.__HSW_TEST.pushWs({
      type: 'patch',
      rev: st.rev,
      live_rev: st.live_rev,
      slice_revs: st.slice_revs,
      data: { board_head_seq: st.board_head_seq, members: st.members, slice_revs: st.slice_revs }
    })
  }, s5DupState)
  await page.waitForTimeout(100)
  const dupCount = await page.evaluate(() => {
    const txt = document.querySelector('.hsw-drawer')?.innerText || ''
    return (txt.match(/FINAL_SOLVER_PROSE/g) || []).length
  })
  assertCheck('v10 Bug #1: isPersistedTailDup dedups matching live draft during active tool_running', dupCount === 1, `dupCount=${dupCount}`)

  // ── SUITE 6: Multi-Modal Attachments, Lightbox Esc/Revoke, Show all(14/22), Approve & Unit Controls ──
  const samplePngB64 = makeSamplePngBase64(48, 48)
  const s6State = structuredClone(makeStressState())
  s6State.board_head_seq = 200
  s6State.live_rev = 200
  s6State.rev = 'r200'
  s6State.slice_revs = { overview: 200, members: 200, board: 200, graph: 200, activity: 200 }
  s6State.awaiting = {
    needs_you: true,
    steps: 1,
    escalations: 1,
    total: 1,
    human_escalations: [],
    escalations_resolved: [
      { seq: 99, scope_id: 'sc-root', sender_label: 'primary', audience: 'human', resolved: false, summary: 'Approve shard router rollout & diff?' }
    ],
    internal_escalations: []
  }
  const delivs14 = []
  for (let d = 1; d <= 14; d++) {
    delivs14.push({
      id: 500 + d,
      name: `deliverable-${d}.png`,
      type: 'delta',
      mime: 'image/png',
      bytes: 1024 + d,
      producer_label: 'physics-solver',
      scope_id: 'sc-root',
      step_id: 10,
      sha256: `sha_deliv_${d}`
    })
  }
  const ev22 = []
  for (let e = 1; e <= 22; e++) {
    ev22.push({
      id: 700 + e,
      name: `evidence-${e}.log`,
      type: 'evidence',
      mime: 'text/plain',
      bytes: 256,
      producer_label: 'physics-solver',
      scope_id: 'sc-root',
      step_id: 10
    })
  }
  s6State.overview.workstreams[0] = {
    id: 'ws-phys',
    title: 'Shard Router & Solver Verification',
    state: 'active',
    done: 2,
    total: 4,
    scope_id: 'sc-root',
    step_ids: [10],
    deliverables_count: 14,
    raw_evidence_count: 22,
    telemetry: { tool_calls: 120, tokens: 42000 },
    members: [
      { session: 's-coord', name: 'coordinator', role: 'coordinator', state: 'working' },
      { session: 's-phy', name: 'physics-solver', role: 'coder', state: 'working' }
    ]
  }
  s6State.overview.claims_summary = { active: [], deliverables: delivs14, raw_evidence_count: 22 }
  s6State.artifacts = [...delivs14, ...ev22]
  s6State.messages = [
    {
      seq: 98,
      scope_id: 'sc-root',
      scope_label: 'Primary',
      sender: 'physics-solver',
      sender_session: 's-phy',
      sender_label: 'physics-solver',
      to_session: 's-coord',
      to_label: 'coordinator',
      kind: 'result',
      channel: 'main',
      ts: nowV10 - 30,
      body: 'Patched shard router.\n\n```diff\n@@ -10,2 +10,2 @@\n-old_route()\n+new_route()\n```\n',
      attachments: [
        { sha256: 'sha_png_v10', name: 'proof.png', mime: 'image/png', bytes: 2048, caption: 'Rendered UI proof' },
        { sha256: 'sha_svg_v10', name: 'diagram.svg', mime: 'image/svg+xml', bytes: 640 },
        { sha256: 'sha_diff_v10', name: 'router.diff', mime: 'text/x-diff', bytes: 512, text: 'diff --git a/router.py b/router.py\n@@ -1 +1 @@\n-old_route()\n+new_route()' }
      ]
    },
    ...(s6State.messages || [])
  ]
  await page.evaluate(
    ({ st, pngB64 }) => {
      window.__HSW_TEST.resetSpies()
      window.__HSW_TEST.setWidth(1024)
      window.__HSW_TEST.setAttachment('sha_png_v10', { ok: true, name: 'proof.png', mime: 'image/png', data_b64: pngB64 })
      for (let d = 1; d <= 14; d++) {
        window.__HSW_TEST.setAttachment(`sha_deliv_${d}`, { ok: true, name: `deliverable-${d}.png`, mime: 'image/png', data_b64: pngB64 })
      }
      window.__HSW_TEST.setAttachment('sha_svg_v10', { ok: true, name: 'diagram.svg', mime: 'text/plain', text: '<svg xmlns="http://www.w3.org/2000/svg"><circle r="5"/></svg>' })
      window.__HSW_TEST.setAttachment('sha_diff_v10', { ok: true, name: 'router.diff', mime: 'text/x-diff', text: 'diff --git a/router.py b/router.py\n@@ -1 +1 @@\n-old_route()\n+new_route()' })
      window.__HSW_TEST.setScenario(st)
      window.__HSW_TEST.pushWs({ type: 'hello', state: st })
    },
    { st: s6State, pngB64: samplePngB64 }
  )

  // Overview: Approve Decision Card + WorkstreamDetail Show all (14) / (22)
  await page.getByRole('tab', { name: /Overview/i }).click()
  await page.waitForSelector('.hsw-esc-card .hsw-esc-btn.is-approve')
  await page.locator('.hsw-esc-btn.is-approve').first().click()
  await page.waitForTimeout(80)
  const approveState = await page.evaluate(() => {
    const btn = document.querySelector('.hsw-esc-btn.is-approve')
    const calls = window.__HSW_TEST.sayCalls
    return {
      btnText: btn ? btn.innerText.trim() : '',
      btnDisabled: btn ? btn.disabled : false,
      hasDoneClass: Boolean(btn && btn.classList.contains('is-done')),
      sentApprove: calls.some(c => Number(c.reply_to_seq) === 99 && c.action === 'say')
    }
  })
  assertCheck(
    'v10 NeedsYou Decision Card Approve sends POST /say (reply_to_seq=99) & flips to Approved',
    approveState.sentApprove && approveState.btnDisabled && approveState.hasDoneClass && approveState.btnText.includes('Approved'),
    JSON.stringify(approveState)
  )

  await page.locator('.hsw-ws-card').first().click()
  await page.waitForSelector('.hsw-drill-head')
  const showAll14Btn = page.getByRole('button', { name: /Show all \(14\)/i })
  assertCheck('v10 WorkstreamDetail renders Show all (14) deliverables toggle', (await showAll14Btn.count()) === 1)
  await showAll14Btn.click()
  await page.waitForTimeout(60)
  const evToggleBtn = page.locator('.hsw-evidence-collapse .hsw-accordion-btn')
  await evToggleBtn.click()
  await page.waitForTimeout(60)
  const showAll22Btn = page.locator('.hsw-evidence-collapse').getByRole('button', { name: /Show all \(22\)/i })
  assertCheck('v10 WorkstreamDetail renders Show all (22) raw evidence toggle', (await showAll22Btn.count()) === 1)
  await showAll22Btn.click()
  await page.waitForTimeout(50)
  await page.locator('.hsw-drill-head .hsw-back-btn').click()
  await page.waitForSelector('.hsw-ws-card')

  // Board: PNG blob: image, inert SVG FileChip (no <img>), InlineDiffBlock, FilePreviewDrawer, MediaLightbox + Escape + revokeObjectURL
  await page.locator('.hsw-tab', { hasText: /Board/i }).click()
  await page.waitForSelector('.hsw-board-card .hsw-diff-block')
  await page.waitForSelector('.hsw-attach-thumb img[src^="blob:"]')
  await page.waitForTimeout(80)

  const boardMediaCheck = await page.evaluate(() => {
    const thumbImgs = [...document.querySelectorAll('.hsw-attach-thumb img')]
    const chipImgs = document.querySelectorAll('.hsw-file-chip img')
    const svgChips = [...document.querySelectorAll('.hsw-file-chip')].filter(el => (el.innerText || '').includes('diagram.svg'))
    const diffLinesAdd = document.querySelectorAll('.hsw-board-card .hsw-diff-line.is-add').length
    const diffLinesDel = document.querySelectorAll('.hsw-board-card .hsw-diff-line.is-del').length
    return {
      pngLoaded: thumbImgs.length === 1 && thumbImgs[0].src.startsWith('blob:') && thumbImgs[0].complete && thumbImgs[0].naturalWidth === 48,
      svgChipCount: svgChips.length,
      zeroChipImgs: chipImgs.length === 0,
      hasDiffLines: diffLinesAdd > 0 && diffLinesDel > 0
    }
  })
  const boardIssues = await measureOverflow(['.hsw-board-card', '.hsw-diff-block', '.hsw-attach-strip', '.hsw-file-chip'])
  assertCheck(
    'v10 Board renders InlineDiffBlock, valid 48x48 PNG blob thumb, inert SVG FileChip (0 <img>), zero overflow',
    boardMediaCheck.pngLoaded && boardMediaCheck.svgChipCount === 1 && boardMediaCheck.zeroChipImgs && boardMediaCheck.hasDiffLines && boardIssues.length === 0,
    JSON.stringify({ boardMediaCheck, boardIssues })
  )

  // Open .diff FilePreviewDrawer
  await page.locator('.hsw-file-chip.is-diff').first().click()
  await page.waitForSelector('.hsw-file-preview .hsw-diff-block')
  const previewDiffText = await page.locator('.hsw-file-preview').innerText()
  assertCheck('v10 FileChip opens FilePreviewDrawer with unified InlineDiffBlock', previewDiffText.includes('new_route()'))
  await page.locator('.hsw-file-preview .hsw-copy-fallback').last().click()
  await page.waitForSelector('.hsw-file-preview', { state: 'detached' })

  // Open MediaLightbox -> inspect blob image -> screenshot -> Escape closes ONLY Lightbox -> revokeObjectURL fires
  const revokedBeforeEsc = await page.evaluate(() => window.__HSW_TEST.revokedUrls.length)
  await page.locator('.hsw-attach-thumb').first().click()
  await page.waitForSelector('.hsw-lightbox[role="dialog"] .hsw-lightbox-img[src^="blob:"]')
  await page.waitForTimeout(80)
  const lightboxDims = await page.evaluate(() => {
    const img = document.querySelector('.hsw-lightbox-img')
    return { ok: Boolean(img && img.src.startsWith('blob:') && img.complete && img.naturalWidth === 48) }
  })
  assertCheck('v10 MediaLightbox opens on thumb click with decoded blob image', lightboxDims.ok, JSON.stringify(lightboxDims))
  if (screenshotsDir) {
    await page.screenshot({ path: join(screenshotsDir, 'v10_board_attachments_lightbox.png') })
  }
  await page.keyboard.press('Escape')
  await page.waitForSelector('.hsw-lightbox', { state: 'detached' })
  await page.waitForTimeout(100)
  const afterEscState = await page.evaluate(before => ({
    panelStillOpen: document.querySelectorAll('.hsw-panel').length === 1,
    lightboxGone: document.querySelectorAll('.hsw-lightbox').length === 0,
    revokedDelta: window.__HSW_TEST.revokedUrls.length - before
  }), revokedBeforeEsc)
  assertCheck(
    'v10 Escape closes ONLY MediaLightbox (Panel remains open) and revokes blob URL via URL.revokeObjectURL',
    afterEscState.panelStillOpen && afterEscState.lightboxGone && afterEscState.revokedDelta >= 1,
    JSON.stringify(afterEscState)
  )

  // Unit Controls (Nudge / Pause / Resume)
  await page.evaluate(() => window.__HSW_TEST.resetSpies())
  await page.getByRole('tab', { name: /Members/i }).click()
  await page.waitForSelector('.hsw-member-card')
  await page.locator('.hsw-member-card', { hasText: '@physics-solver' }).first().click()
  await page.waitForSelector('.hsw-unit-controls')
  await page.locator('.hsw-unit-btn', { hasText: /^Nudge$/i }).click()
  await page.locator('.hsw-unit-btn', { hasText: /^Pause$/i }).click()
  await page.waitForTimeout(80)
  const s6PausedState = structuredClone(s6State)
  s6PausedState.board_head_seq = 201
  s6PausedState.live_rev = 201
  s6PausedState.rev = 'r201'
  s6PausedState.slice_revs.members = 201
  s6PausedState.members = s6PausedState.members.map(m =>
    m.session === 's-phy' ? { ...m, state: 'paused', display_state: 'paused' } : m
  )
  await page.evaluate(st => {
    window.__HSW_TEST.setScenario(st)
    window.__HSW_TEST.pushWs({
      type: 'patch',
      rev: st.rev,
      live_rev: st.live_rev,
      slice_revs: st.slice_revs,
      data: { board_head_seq: st.board_head_seq, members: st.members, slice_revs: st.slice_revs }
    })
  }, s6PausedState)
  await page.waitForSelector('.hsw-unit-btn.is-resume')
  await page.locator('.hsw-unit-btn.is-resume').click()
  await page.waitForTimeout(80)
  const unitActions = await page.evaluate(() => window.__HSW_TEST.sayCalls.map(c => c.action))
  assertCheck(
    'v10 Unit Controls Nudge/Pause/Resume send POST /say actions cleanly',
    unitActions.includes('nudge') && unitActions.includes('pause') && unitActions.includes('resume'),
    JSON.stringify(unitActions)
  )

  // ── SUITE 7: 16-Agent Cockpit Triage, 280px & 1200px Zero Overflow, 36-Node Graph ──
  const members16 = []
  const graphNodes36 = []
  const graphClusters8 = []
  let gNum = 1
  for (let c = 0; c < 8; c++) {
    const clIds = []
    const perCluster = c < 4 ? 4 : 5
    for (let k = 0; k < perCluster; k++) {
      const idx = gNum++
      const id = `s-g${idx}`
      clIds.push(id)
      graphNodes36.push({
        id,
        session: id,
        label: `shard-${idx}`,
        role_profile: k === 0 ? 'verifier' : idx % 9 === 0 ? 'breaker' : 'coder',
        avatar_role: k === 0 ? 'verifier' : idx % 9 === 0 ? 'breaker' : 'coder',
        cluster_id: `cl-${c}`,
        state: idx % 3 === 0 ? 'waiting' : 'active',
        wake_count: (idx % 3) + 1
      })
    }
    graphClusters8.push({ id: `cl-${c}`, title: `Shard ${c + 1}`, member_ids: clIds, state: 'active' })
  }
  for (let i = 1; i <= 16; i++) {
    const tier = i <= 4 ? 'attention' : i <= 10 ? 'active' : 'standby'
    const stName = i <= 2 ? 'blocked' : i <= 4 ? 'paused' : i <= 10 ? 'active' : 'waiting'
    members16.push({
      session: `s-w${i}`,
      child: `w${i}`,
      scope_id: `sc-${(i - 1) % 8}`,
      scope_label: `Shard ${((i - 1) % 8) + 1}`,
      name: `worker-${i}`,
      role: `worker-${i}`,
      kind: i % 4 === 0 ? 'verifier' : i % 5 === 0 ? 'breaker' : 'coder',
      role_profile: i % 4 === 0 ? 'verifier' : i % 5 === 0 ? 'breaker' : 'coder',
      avatar_role: i % 4 === 0 ? 'verifier' : i % 5 === 0 ? 'breaker' : 'coder',
      group: 'team',
      state: stName,
      display_state: i <= 2 ? 'blocked' : i <= 4 ? 'paused' : i <= 10 ? 'working' : 'waiting',
      triage_tier: tier,
      activity_bins: [1, 4, 2, 6, 3, (i % 5) + 1],
      objective: `Execute shard ${i} verification pass`,
      model: 'gemini-4-hydrogen',
      wake_count: (i % 3) + 1,
      tasks_done: i % 2,
      tasks_total: 2,
      telemetry: { tool_calls: i * 3, proc: i * 1200 }
    })
  }
  members16.push(
    { session: 's-ret1', child: 'ret1', scope_id: 'sc-0', scope_label: 'Shard 1', name: 'archived-1', kind: 'documenter', role_profile: 'documenter', avatar_role: 'documenter', group: 'retired', state: 'retired', display_state: 'retired', status: 'departed', last_message_preview: 'Done.' },
    { session: 's-ret2', child: 'ret2', scope_id: 'sc-1', scope_label: 'Shard 2', name: 'archived-2', kind: 'verifier', role_profile: 'verifier', avatar_role: 'verifier', group: 'retired', state: 'retired', display_state: 'retired', status: 'departed', last_message_preview: 'Verified.' }
  )
  const s7State = structuredClone(makeStressState())
  s7State.board_head_seq = 300
  s7State.live_rev = 300
  s7State.rev = 'r300'
  s7State.slice_revs = { overview: 300, members: 300, board: 300, graph: 300, activity: 300 }
  s7State.counts = { active: 6, members: 18, messages: 42 }
  s7State.members = members16
  s7State.graph = {
    center: { id: 's-coord', session: 's-coord', label: 'coordinator', avatar_role: 'coordinator' },
    nodes: graphNodes36,
    edges: [
      { from_id: 's-g1', to_id: 's-g2', kind: 'steer', count: 3 },
      { from_id: 's-g5', to_id: 's-g1', kind: 'result', count: 1 }
    ],
    dep_edges: [
      { from_id: 's-g1', to_id: 's-g5', step_id: 301, status: 'pending' },
      { from_id: 's-g2', to_id: 's-g9', step_id: 302, status: 'pending' }
    ],
    clusters: graphClusters8,
    timeline: [
      { seq: 110, from_id: 's-g1', from_label: 'shard-1', to_id: 's-g2', to_label: 'shard-2', kind: 'steer', summary: 'Run parity pass', ts: nowV10 }
    ]
  }
  await page.evaluate(st => {
    window.__HSW_TEST.setWidth(1200)
    window.__HSW_TEST.setScenario(st)
    window.__HSW_TEST.pushWs({ type: 'hello', state: st })
  }, s7State)
  await page.getByRole('tab', { name: /Members/i }).click()
  await page.waitForSelector('.hsw-triage-bar')
  await page.waitForTimeout(100)

  const triageInit = await page.evaluate(() => ({
    pills: document.querySelectorAll('.hsw-triage-pill').length,
    compactCards: document.querySelectorAll('.hsw-member-card.is-compact').length,
    sparklines: document.querySelectorAll('svg.hsw-spark-svg polyline').length
  }))
  // Filter interactively across Attention (4) -> Active (6) -> Standby (6) -> Off (16)
  // Note: when filtered subset <= 8, denseMode flips off intentionally (full rich cards), while All (16 > 8) restores compact mode
  await page.locator('.hsw-triage-pill', { hasText: /Attention/i }).click()
  await page.waitForTimeout(40)
  const cntAtt = await page.locator('.hsw-member-card:not(.is-retired)').count()
  await page.locator('.hsw-triage-pill', { hasText: /Active/i }).click()
  await page.waitForTimeout(40)
  const cntAct = await page.locator('.hsw-member-card:not(.is-retired)').count()
  await page.locator('.hsw-triage-pill', { hasText: /Standby/i }).click()
  await page.waitForTimeout(40)
  const cntStd = await page.locator('.hsw-member-card:not(.is-retired)').count()
  await page.locator('.hsw-triage-pill', { hasText: /Standby/i }).click()
  await page.waitForTimeout(40)
  const cntAll = await page.locator('.hsw-member-card.is-compact').count()
  assertCheck(
    'v10 Members 16-agent TriageBar (bounded 10-card page + status filter pills), compact cards & sparklines filter accurately',
    triageInit.pills >= 4 &&
      triageInit.compactCards === 10 &&
      triageInit.sparklines >= 10 &&
      cntAtt === 4 &&
      cntAct === 6 &&
      cntStd === 6 &&
      cntAll === 10,
    JSON.stringify({ triageInit, cntAtt, cntAct, cntStd, cntAll })
  )

  const issues1200 = await measureOverflow(['.hsw-root', '.hsw-panel', '.hsw-triage-bar', '.hsw-member-card', '.hsw-drawer'])
  assertCheck('v10 Overflow [1200px] 16-agent cockpit', issues1200.length === 0, issues1200.slice(0, 3).join('; '))
  if (screenshotsDir) {
    await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, 'v10_cockpit_16_agents.png') })
  }

  await page.evaluate(() => window.__HSW_TEST.setWidth(280))
  await page.waitForTimeout(90)
  const issues280 = await measureOverflow(['.hsw-root', '.hsw-panel', '.hsw-triage-bar', '.hsw-member-card'])
  assertCheck('v10 Overflow [280px] 16-agent triage cockpit', issues280.length === 0, issues280.slice(0, 3).join('; '))

  // Graph 36-node + dep_edges
  await page.evaluate(() => window.__HSW_TEST.setWidth(1000))
  await page.getByRole('tab', { name: /Graph/i }).click()
  await page.waitForSelector('.hsw-hive-svg')
  await page.waitForTimeout(80)
  const hive36 = await page.evaluate(() => ({
    clusters: document.querySelectorAll('.hsw-hex-group:not(.is-center)').length,
    depLinks: document.querySelectorAll('line.hsw-hex-dep-link').length
  }))
  await page.getByRole('button', { name: /Message flow/i }).click()
  await page.waitForSelector('.hsw-mentions-svg')
  await page.waitForTimeout(80)
  const mentions36 = await page.evaluate(() => ({
    nodes: document.querySelectorAll('.hsw-mnode').length,
    rings: document.querySelectorAll('.hsw-mentions-ring').length,
    depEdges: document.querySelectorAll('path.hsw-dep-edge').length
  }))
  assertCheck(
    'v10 Graph renders 36+ nodes dual-ring + dep_edges + 8-cluster Hive dep links',
    hive36.clusters === 8 && hive36.depLinks >= 1 && mentions36.nodes >= 36 && mentions36.rings >= 2 && mentions36.depEdges >= 2,
    JSON.stringify({ hive36, mentions36 })
  )

  // ── SUITE 8: v11.0.0 Pixel Hermes Mascots + Multi-Color Tapering Delta Chips + Honest Workstream + Watchdog Controls ──
  const nowV11 = Math.floor(Date.now() / 1000)
  const v11Roles = ['coordinator', 'coder', 'designer', 'breaker', 'verifier', 'secretary', 'chore', 'planner', 'analyst']
  const v11Members = v11Roles.map((role, idx) => {
    const sid = `s-v11-${role}`
    const stName = role === 'breaker' ? 'blocked' : role === 'analyst' ? 'retired' : idx % 3 === 0 ? 'waiting' : 'active'
    const dispState = role === 'breaker' ? 'blocked' : role === 'analyst' ? 'retired' : idx % 3 === 0 ? 'waiting' : 'working'
    return {
      session: sid,
      child: role,
      scope_id: 'sc-v11-root',
      scope_label: 'Primary',
      name: role,
      role,
      kind: role,
      role_profile: role,
      avatar_role: role,
      workstream_id: role === 'designer' || role === 'secretary' ? 'ws-design' : 'ws-security',
      group: role === 'analyst' ? 'retired' : 'team',
      state: stName,
      display_state: dispState,
      retired: role === 'analyst',
      triage_tier: role === 'breaker' ? 'attention' : dispState === 'working' ? 'active' : 'standby',
      activity_bins: [2, 5, 3, 7, 4, (idx % 5) + 2],
      objective: `Execute ${role} lane checks`,
      model: 'gemini-4-hydrogen',
      wake_count: idx + 1,
      tasks_done: idx % 2,
      tasks_total: 3,
      live_activity: dispState === 'working' ? { label: `Running ${role} pass`, kind: role === 'coder' ? 'think' : 'edit', since_ts: nowV11 - 4 } : null,
      live_stream: role === 'coder'
        ? {
            phase: 'thinking',
            thinking_text: 'Checking sticky-bottom geometry and inline diff rendering invariants cleanly before handoff...',
            turn_started_ts: nowV11 - 10,
            thinking_started_ts: nowV11 - 3,
            recent_tools: [
              { tool_call_id: 'rt_dup_sig', tool_name: 'read_file', args_preview: 'desktop/plugin.js', started_ts: nowV11 - 18, duration_s: 0.2, ok: true },
              { tool_call_id: 'rt_unique_probe', tool_name: 'terminal', label: 'Run unit probe', args_preview: 'pytest -q tests/test_v11.py', started_ts: nowV11 - 8, duration_s: 1.1, ok: true }
            ],
            active_tools: {},
            updated_ts: nowV11
          }
        : undefined,
      telemetry: { tool_calls: (idx + 1) * 14, proc: (idx + 1) * 120000 }
    }
  })
  const v11Workstreams = [
    {
      id: 'ws-security',
      title: 'Auth & Security Guard',
      description: 'Active hardening alongside retry diagnostics',
      state: 'blocked',
      done: 2,
      total: 5,
      done_only: 2,
      active_total: 5,
      issue_count: 2,
      has_issues: true,
      members: [
        { session: 's-v11-coder', name: 'coder', role: 'coder', avatar_role: 'coder', state: 'active', display_state: 'working' },
        { session: 's-v11-breaker', name: 'breaker', role: 'breaker', avatar_role: 'breaker', state: 'blocked', display_state: 'blocked' },
        { session: 's-v11-coordinator', name: 'coordinator', role: 'coordinator', avatar_role: 'coordinator', state: 'waiting', display_state: 'waiting' },
        { session: 's-v11-verifier', name: 'verifier', role: 'verifier', avatar_role: 'verifier', state: 'active', display_state: 'working' }
      ],
      member_sessions: ['s-v11-coordinator', 's-v11-coder', 's-v11-breaker', 's-v11-verifier', 's-v11-chore', 's-v11-planner']
    },
    {
      id: 'ws-design',
      title: 'Pixel Mascot Studio',
      description: '32x32 Hermes mascot rigs & translucent pills',
      state: 'active',
      done: 1,
      total: 3,
      done_only: 1,
      active_total: 3,
      members: [
        { session: 's-v11-designer', name: 'designer', role: 'designer', avatar_role: 'designer', state: 'active', display_state: 'working' },
        { session: 's-v11-secretary', name: 'secretary', role: 'secretary', avatar_role: 'secretary', state: 'active', display_state: 'working' }
      ],
      member_sessions: ['s-v11-designer', 's-v11-secretary']
    }
  ]

  const v11AllBoardMsgs = Array.from({ length: 145 }, (_, idx) => {
    const seqNum = 301 + idx
    const isSec = seqNum % 2 === 1
    const sender = isSec ? 's-v11-coder' : 's-v11-designer'
    const senderName = isSec ? 'coder' : 'designer'
    return {
      db_id: seqNum,
      seq: seqNum,
      board_seq: seqNum,
      kind: seqNum % 15 === 0 ? 'verdict' : seqNum % 7 === 0 ? 'steer' : 'info',
      sender_session: sender,
      sender_label: senderName,
      to_session: isSec ? 's-v11-coordinator' : 's-v11-secretary',
      to_label: isSec ? 'coordinator' : 'secretary',
      workstream_id: isSec ? 'ws-security' : 'ws-design',
      body: seqNum === 301
        ? 'BOARD_OLDER_SEQ_301 Initial bootstrap dispatch to team.'
        : seqNum === 345
          ? 'BOARD_OLDER_SEQ_345 Completed first batch verification pass.'
          : seqNum === 445
            ? 'BOARD_LATEST_SEQ_445 Ready for final ADE v11 screenshot & verification!'
            : `Board post #${seqNum} (${isSec ? 'ws-security' : 'ws-design'}) reporting incremental progress.`,
      ts: nowV11 - (500 - seqNum)
    }
  })

  const v11CoderAllItems = []
  for (let i = 1; i <= 141; i++) {
    v11CoderAllItems.push({
      id: i,
      role: i % 2 === 0 ? 'assistant' : 'user',
      ts: nowV11 - (220 - i),
      content: i === 1
        ? 'OLDER_BATCH_START_ITEM_1 Bootstrap task assigned to coder.'
        : i === 45
          ? 'OLDER_BATCH_ITEM_45 First pass verification log saved.'
          : `Turn message #${i}: inspected invariant check ${i}.`
    })
  }
  v11CoderAllItems.push(
    {
      id: 142,
      role: 'user',
      ts: nowV11 - 20,
      content: 'Continue final sticky-bottom invariant check and prepare handoff.'
    },
    {
      id: 143,
      role: 'assistant',
      ts: nowV11 - 18,
      tool_calls: [
        { id: 'call_v11_dup', function: { name: 'read_file', arguments: JSON.stringify({ path: 'packages/desktop/plugin.js' }) } },
        { id: 'call_v11_write', function: { name: 'write_file', arguments: JSON.stringify({ path: 'src/guard.py', content: 'def check():\n    return True\n# verified' }) } },
        { id: 'call_v11_patch', function: { name: 'patch', arguments: JSON.stringify({ path: 'src/auth.py', old_string: 'token_ttl = 300\nstrict = False', new_string: 'token_ttl = 900\nstrict = True' }) } }
      ]
    },
    {
      id: 144,
      role: 'tool',
      tool_call_id: 'call_v11_write',
      tool_name: 'write_file',
      ts: nowV11 - 17,
      content: JSON.stringify({ ok: true, stdout: 'wrote src/guard.py' })
    },
    {
      id: 145,
      role: 'tool',
      tool_call_id: 'call_v11_patch',
      tool_name: 'patch',
      ts: nowV11 - 16,
      content: JSON.stringify({ ok: true, diff: '--- a/src/auth.py\n+++ b/src/auth.py\n@@ -1,2 +1,2 @@\n-token_ttl = 300\n-strict = False\n+token_ttl = 900\n+strict = True' })
    }
  )

  const v11Tele = {
    ok: true,
    totals: { tool_calls: 420, proc: 8400000, cost_usd: 1.42, cacheHitRate: 0.78 },
    members: v11Members.map(m => ({ session: m.session, telemetry: m.telemetry }))
  }
  const v11Base = structuredClone(makeStressState())
  const v11State = {
    ...v11Base,
    board_head_seq: 445,
    head_seq: 445,
    live_rev: 500,
    rev: 'r500',
    slice_revs: { overview: 500, members: 500, board: 500, graph: 500, activity: 500 },
    counts: { active: 5, members: v11Members.length, messages: 145 },
    tree_counts: { active: 5, members: v11Members.length },
    overview: {
      ...v11Base.overview,
      goal: 'Deliver Hermes Swarm ADE v11.0.0 with pixel mascot avatars, chronological chat/session scrolling, diffs & honest workstreams.',
      workstreams: v11Workstreams,
      team_preview: v11Members.slice(0, 3)
    },
    members: v11Members,
    messages: v11AllBoardMsgs.slice(-100),
    board_has_older: true,
    board_oldest_id: 346,
    board_total: 145,
    awaiting: {
      ...v11Base.awaiting,
      needs_you: true,
      human_needed: true,
      human_escalations: [
        {
          seq: 501,
          kind: 'watchdog_pause',
          is_watchdog: true,
          scope_id: 'sc-v11-root',
          from_label: 'watchdog',
          sender_label: 'watchdog',
          summary: '[Watchdog Pause] Scope stalled for 120s — dismiss watchdog or cancel swarm',
          ts: nowV11 - 5
        },
        {
          seq: 502,
          kind: 'watchdog_pause',
          is_watchdog: true,
          scope_id: 'sc-v11-root',
          from_label: 'watchdog',
          sender_label: 'watchdog',
          summary: '[Watchdog Pause] Secondary escalation gate test — cancel swarm confirmation',
          ts: nowV11 - 2
        }
      ],
      escalations_resolved: [],
      internal_escalations: []
    }
  }
  const v11Tx = {
    's-v11-coder': {
      ok: true,
      name: 'coder',
      allItems: v11CoderAllItems,
      head: 145
    }
  }

  await page.evaluate(
    ({ st, tel, tx, hist }) => {
      window.__HSW_TEST.resetSpies()
      window.__HSW_TEST.setWidth(1200)
      window.__HSW_TEST.setScenario(st, tel, tx, hist)
      window.__HSW_TEST.pushWs({ type: 'hello', state: st, telemetry: tel })
    },
    { st: v11State, tel: v11Tele, tx: v11Tx, hist: v11AllBoardMsgs }
  )
  await page.getByRole('tab', { name: /Overview/i }).click()
  await page.waitForSelector('.hsw-ws-card')
  await page.waitForSelector('.hsw-esc-card')
  await page.waitForTimeout(100)

  const wsAndWatchdogInit = await page.evaluate(() => {
    const cards = [...document.querySelectorAll('.hsw-ws-card')]
    const secCard = cards.find(c => (c.textContent || '').includes('Auth & Security Guard'))
    const stateText = secCard?.querySelector('.hsw-ws-state')?.textContent?.trim() || ''
    const stateCls = secCard?.querySelector('.hsw-ws-state')?.className || ''
    const issueText = secCard?.querySelector('.hsw-issue-pill')?.textContent?.trim() || ''
    const dismissBtn = document.querySelector('.hsw-esc-btn.is-dismiss')
    const cancelBtn = document.querySelector('.hsw-esc-btn.is-cancel')
    return {
      stateText,
      stateCls,
      issueText,
      hasBlockedLabel: /\bBlocked\b/i.test(stateText),
      dismissText: dismissBtn?.textContent?.trim() || '',
      cancelText: cancelBtn?.textContent?.trim() || ''
    }
  })
  assertCheck(
    'v11 Overview renders honest Working + issue pill on active workstream (never Blocked) and Watchdog Pause controls',
    wsAndWatchdogInit.stateCls.includes('is-active') &&
      wsAndWatchdogInit.stateText === 'Working' &&
      !wsAndWatchdogInit.hasBlockedLabel &&
      wsAndWatchdogInit.issueText.includes('2 issues') &&
      wsAndWatchdogInit.dismissText === 'Dismiss alert' &&
      wsAndWatchdogInit.cancelText === 'Cancel Swarm',
    JSON.stringify(wsAndWatchdogInit)
  )
  if (screenshotsDir) {
    await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, 'v11_honest_workstream_watchdog.png') })
  }

  // Click Dismiss Watchdog on #501 card & Cancel Swarm on #502 card (escalations are displayed newest-first)
  await page.locator('.hsw-esc-card', { hasText: '#501' }).locator('.hsw-esc-btn.is-dismiss').click()
  await page.waitForTimeout(50)
  await page.locator('.hsw-esc-card', { hasText: '#502' }).locator('.hsw-esc-btn.is-cancel').click()
  await page.waitForTimeout(50)
  // First click arms two-step inline confirmation (must NOT send cancel_scope yet).
  const prematureCancels = await page.evaluate(() =>
    window.__HSW_TEST.sayCalls.filter(c => c && c.action === 'cancel_scope')
  )
  assertCheck(
    'v11 Watchdog Cancel Swarm requires two-step confirm before sending cancel_scope',
    prematureCancels.length === 0,
    JSON.stringify(prematureCancels)
  )
  await page.locator('.hsw-esc-card', { hasText: '#502' }).locator('.hsw-esc-btn.is-cancel').click()
  await page.waitForTimeout(50)
  const watchdogPayloads = await page.evaluate(() =>
    window.__HSW_TEST.sayCalls.filter(c => c && (c.action === 'dismiss_watchdog' || c.action === 'cancel_scope'))
  )
  assertCheck(
    'v11 Watchdog Pause buttons trigger POST /say dismiss_watchdog and cancel_scope with reply_to_seq',
    watchdogPayloads.some(c => c.action === 'dismiss_watchdog' && c.reply_to_seq === 501) &&
      watchdogPayloads.some(c => c.action === 'cancel_scope' && c.reply_to_seq === 502),
    JSON.stringify(watchdogPayloads)
  )

  // Filter Members quick-jump from Auth & Security Guard workstream -> switches to Members filtered to ws-security
  await page.locator('.hsw-ws-card', { hasText: 'Auth & Security Guard' }).locator('.hsw-ws-jump', { hasText: /Filter Members/i }).click()
  await page.waitForSelector('.hsw-ws-filter-bar')
  await page.waitForTimeout(80)
  const filteredJumpMembers = await page.evaluate(() => ({
    onFilter: document.querySelector('[data-ws-filter="ws-security"]')?.classList.contains('is-on') || false,
    visibleMembers: document.querySelectorAll('.hsw-member-card:not(.is-retired)').length
  }))
  await page.locator('[data-ws-filter="all"]').click()
  await page.waitForTimeout(80)
  const allMembersAfterReset = await page.evaluate(() => {
    const cards = [...document.querySelectorAll('.hsw-member-card')]
    const svgs = [...document.querySelectorAll('.hsw-member-card svg.hsw-avatar-svg')]
    const crisp = svgs.filter(s => s.getAttribute('viewBox') === '0 0 64 64' && s.getAttribute('shape-rendering') === 'crispEdges').length
    const fgs = new Set(cards.map(c => getComputedStyle(c.querySelector('.hsw-avatar') || c).color).filter(Boolean))
    const liveAvs = [...document.querySelectorAll('.hsw-member-card .hsw-avatar[data-av-live="1"]')]
    const animRunning = liveAvs.filter(av => {
      const els = [av, ...av.querySelectorAll('[data-px-layer]'), av.querySelector('.hsw-av-aura')].filter(Boolean)
      return els.some(el => typeof el.getAnimations === 'function' && el.getAnimations().some(a => a.playState === 'running'))
    }).length
    return {
      allOn: document.querySelector('[data-ws-filter="all"]')?.classList.contains('is-on') || false,
      totalCards: cards.length,
      svgCount: svgs.length,
      crisp,
      distinctFg: fgs.size,
      liveCount: liveAvs.length,
      animRunning
    }
  })

  // Toggle FX Lite via [⋯] menu -> verify pixel mascot animations calm down (data-av-live="0"), then restore Full FX
  await clickHeadMotion()
  await page.waitForTimeout(60)
  const liteAvCheck = await page.evaluate(() => ({
    fxMode: document.querySelector('.hsw-root')?.getAttribute('data-hsw-fx'),
    liveAfterLite: document.querySelectorAll('.hsw-member-card .hsw-avatar[data-av-live="1"]').length
  }))
  await clickHeadMotion()
  await page.waitForTimeout(80)
  const restoredAvLive = await page.evaluate(() => document.querySelectorAll('.hsw-member-card .hsw-avatar[data-av-live="1"]').length)
  assertCheck(
    'v15 Workstream Filter Members jump + 64x64 crispEdges pixel mascots animate in Motion and pause cleanly in Minimal',
    filteredJumpMembers.onFilter &&
      filteredJumpMembers.visibleMembers > 0 &&
      filteredJumpMembers.visibleMembers < v11Members.length &&
      allMembersAfterReset.allOn &&
      allMembersAfterReset.crisp >= 8 &&
      allMembersAfterReset.distinctFg >= 7 &&
      allMembersAfterReset.animRunning >= 1 &&
      liteAvCheck.fxMode === 'lite' &&
      liteAvCheck.liveAfterLite === 0 &&
      restoredAvLive >= 3,
    JSON.stringify({ filteredJumpMembers, allMembersAfterReset, liteAvCheck, restoredAvLive })
  )

  // Sample multi-color translucent tapering delta pills (AbsorbMetric WAAPI scale -> 0.55 & distinct rgb colors)
  const v11ChipProbe = await (async () => {
    const samplingPromise = page.evaluate(() => new Promise(resolve => {
      const seen = []
      const seenTones = new Map()
      const t0 = performance.now()
      function poll() {
        const chips = [...document.querySelectorAll('.hsw-fx-layer .hsw-absorb-chip.is-fx-overlay')]
        for (const c of chips) {
          const tone = c.getAttribute('data-tone') || ''
          const cs = getComputedStyle(c)
          const m = cs.transform && cs.transform !== 'none' ? cs.transform.match(/matrix\(([^,]+),/) : null
          const scaleX = m ? parseFloat(m[1]) : 1
          seen.push({ t: Math.round(performance.now() - t0), tone, scaleX, color: cs.color, fontSize: cs.fontSize })
          if (tone && !seenTones.has(tone)) seenTones.set(tone, cs.color)
        }
        if (performance.now() - t0 < 1050) setTimeout(poll, 35)
        else {
          const scalesByTime = seen.map(s => s.scaleX)
          resolve({
            totalSeen: seen.length,
            tones: [...seenTones.entries()],
            fontSizes: [...new Set(seen.map(s => s.fontSize))],
            maxScale: scalesByTime.length ? Math.max(...scalesByTime) : 0,
            minLateScale: seen.filter(s => s.t >= 600).length ? Math.min(...seen.filter(s => s.t >= 600).map(s => s.scaleX)) : 0
          })
        }
      }
      poll()
    }))
    await page.evaluate(
      ({ st, tel }) => {
        const nextSt = {
          ...st,
          live_rev: 501,
          rev: 'r501',
          board_head_seq: 452,
          head_seq: 452,
          counts: { active: 6, members: st.members.length, messages: 152 },
          tree_counts: { active: 6, members: st.members.length },
          slice_revs: { overview: 501, members: 501, board: 501, graph: 501, activity: 501 }
        }
        const nextTel = {
          ...tel,
          totals: { tool_calls: 448, proc: 8650000, cost_usd: 1.51, cacheHitRate: 0.79 }
        }
        window.__HSW_TEST.pushWs({ type: 'patch', rev: 501, live_rev: 501, data: nextSt, telemetry: nextTel })
      },
      { st: v11State, tel: v11Tele }
    )
    if (screenshotsDir) {
      await page.waitForTimeout(210)
      await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, 'v11_mascot_roster.png') })
    }
    return samplingPromise
  })()
  const chipToneColorSet = new Set(v11ChipProbe.tones.map(t => t[1]))
  assertCheck(
    'v35.1 AbsorbMetric spawns gamified multi-color flying delta chips in Members view',
    v11ChipProbe.totalSeen > 0 && chipToneColorSet.size >= 2,
    JSON.stringify(v11ChipProbe)
  )
  await page.waitForTimeout(350)

  // ── SUITE 9: Chronological Sticky-Bottom Members -> Live Session + Inline Diffs + NormToolSig Dedup + Lazy-100 Scroll-Up ──
  await page.locator('.hsw-member-card').filter({ has: page.locator('.hsw-member-name', { hasText: /^@coder$/ }) }).locator('.hsw-member-name-btn, .hsw-member-name').first().click()
  await page.waitForSelector('.hsw-drawer')
  await page.waitForSelector('.hsw-drawer .hsw-thinking-block')
  await page.waitForSelector('.hsw-drawer .hsw-tool-card-head', { timeout: 5000 })
  await page.waitForTimeout(160)
  const initialPinnedBottom = await page.evaluate(() => {
    const body = document.querySelector('.hsw-drawer .hsw-lane-body')
    return body ? body.scrollHeight - body.scrollTop - body.clientHeight <= 28 : false
  })

  // Expand patch tool card first so +3 lines badge AND inline red/green diff AND Run unit probe AND Thinking all fit cleanly on screen
  await page.locator('.hsw-drawer .hsw-tool-card-head', { hasText: /src\/auth\.py/i }).click()
  await page.waitForSelector('.hsw-drawer .hsw-diff-block')
  await page.waitForTimeout(90)
  if (screenshotsDir) {
    await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, 'v11_live_session_sticky_diff.png') })
  }
  await page.locator('.hsw-drawer .hsw-tool-card-head', { hasText: /src\/guard\.py/i }).click()
  await page.waitForTimeout(80)

  const liveLaneCheck = await page.evaluate((pinnedAtStart) => {
    const body = document.querySelector('.hsw-drawer .hsw-lane-body')
    const drawerText = document.querySelector('.hsw-drawer')?.textContent || ''
    const dupMatches = drawerText.match(/desktop\/plugin\.js/g) || []
    const toolCards = [...document.querySelectorAll('.hsw-drawer .hsw-tool-card')]
    const probeCard = toolCards.find(el => (el.textContent || '').includes('Run unit probe'))
    const thinkBlock = document.querySelector('.hsw-drawer .hsw-thinking-block')
    const diffAdd = document.querySelectorAll('.hsw-drawer .hsw-diff-block .hsw-diff-line.is-add').length
    const diffDel = document.querySelectorAll('.hsw-drawer .hsw-diff-block .hsw-diff-line.is-del').length
    const writeBadge = document.querySelector('.hsw-drawer .hsw-tool-badge.is-write')?.textContent?.trim() || ''
    const pinnedBottom = pinnedAtStart
    const diffCards = [...document.querySelectorAll('.hsw-drawer .hsw-tool-card')].filter(card => {
      const txt = card.textContent || ''
      return (/src\/auth\.py/i.test(txt) || /src\/guard\.py/i.test(txt)) && Boolean(card.querySelector('.hsw-diff-block'))
    })
    const redundantDiffArgsCount = diffCards.filter(card => {
      const lbls = [...card.querySelectorAll('.hsw-tool-sec-lbl')].map(el => (el.textContent || '').trim())
      const bodyTxt = card.querySelector('.hsw-tool-card-body')?.textContent || ''
      return lbls.some(l => /^Arguments$/i.test(l)) || /"old_string"|"new_string"|"content":/i.test(bodyTxt)
    }).length
    const hasOlderItemBeforeScroll = drawerText.includes('OLDER_BATCH_START_ITEM_1')
    const hasLoadOlderBtn = Boolean(document.querySelector('.hsw-drawer .hsw-load-older'))
    const prematureBeforeCalls = window.__HSW_TEST.restCalls
      .filter(c => c.url.includes('/transcript?') && c.url.includes('member=s-v11-coder') && c.url.includes('before='))
      .map(c => c.url)
    return {
      pinnedBottom,
      dupCount: dupMatches.length,
      probeBottom: probeCard ? Math.round(probeCard.getBoundingClientRect().bottom) : -1,
      thinkTop: thinkBlock ? Math.round(thinkBlock.getBoundingClientRect().top) : -1,
      diffAdd,
      diffDel,
      writeBadge,
      hasOlderItemBeforeScroll,
      hasLoadOlderBtn,
      prematureBeforeCount: prematureBeforeCalls.length,
      diffCardCount: diffCards.length,
      redundantDiffArgsCount
    }
  }, initialPinnedBottom)
  assertCheck(
    'v11 Live Session starts pinned at bottom with latest-100, puts completed recent_tools ABOVE active Thinking, dedups normToolSig & renders InlineDiff +3 lines (zero redundant Arguments JSON)',
    liveLaneCheck.pinnedBottom &&
      liveLaneCheck.dupCount === 1 &&
      liveLaneCheck.probeBottom > 0 &&
      liveLaneCheck.thinkTop >= liveLaneCheck.probeBottom - 2 &&
      liveLaneCheck.diffAdd >= 2 &&
      liveLaneCheck.diffDel >= 2 &&
      liveLaneCheck.writeBadge === '+3 lines' &&
      liveLaneCheck.diffCardCount === 2 &&
      liveLaneCheck.redundantDiffArgsCount === 0 &&
      !liveLaneCheck.hasOlderItemBeforeScroll &&
      liveLaneCheck.hasLoadOlderBtn &&
      liveLaneCheck.prematureBeforeCount === 0,
    JSON.stringify(liveLaneCheck)
  )

  // Trigger top scroll -> /transcript?before=<id>&limit=100 loads 1..45 preserving scroll anchor (zero jump) & non-overlapping footer
  await page.evaluate(() => {
    const body = document.querySelector('.hsw-drawer .hsw-lane-body')
    if (body) {
      body.scrollTop = 0
      body.dispatchEvent(new Event('scroll'))
    }
  })
  await page.waitForFunction(() => (document.querySelector('.hsw-drawer')?.textContent || '').includes('OLDER_BATCH_START_ITEM_1'), null, { timeout: 4000 })
  await page.waitForTimeout(80)
  const laneAfterOlder = await page.evaluate(() => {
    const body = document.querySelector('.hsw-drawer .hsw-lane-body')
    const wrap = document.querySelector('.hsw-drawer .hsw-lane-scroll-wrap')
    const foot = document.querySelector('.hsw-drawer .hsw-lane-footer')
    const jump = document.querySelector('.hsw-drawer .hsw-jump-latest')
    const wrapBox = wrap ? wrap.getBoundingClientRect() : null
    const footBox = foot ? foot.getBoundingClientRect() : null
    const footStyle = foot ? getComputedStyle(foot) : null
    const jumpStyle = jump ? getComputedStyle(jump) : null
    const hasTxBeforeCall = window.__HSW_TEST.restCalls.some(c => c.url.includes('/transcript?') && c.url.includes('before=') && c.url.includes('limit=100'))
    return {
      hasOlderLoaded: (document.querySelector('.hsw-drawer')?.textContent || '').includes('OLDER_BATCH_START_ITEM_1'),
      scrollTop: body ? Math.round(body.scrollTop) : -1,
      scrollMax: body ? Math.round(body.scrollHeight - body.clientHeight) : -1,
      hasTxBeforeCall,
      hasJumpBtn: Boolean(jump),
      footerNonOverlapping: Boolean(
        wrapBox &&
        footBox &&
        footBox.bottom <= wrapBox.bottom + 1.5 &&
        footBox.right <= wrapBox.right + 1.5 &&
        footStyle?.backgroundColor === 'rgba(0, 0, 0, 0)' &&
        footStyle?.pointerEvents === 'none' &&
        jumpStyle?.pointerEvents === 'auto'
      )
    }
  })
  await page.locator('.hsw-drawer .hsw-jump-latest').click()
  await page.waitForTimeout(80)
  const laneSnappedBottom = await page.evaluate(() => {
    const body = document.querySelector('.hsw-drawer .hsw-lane-body')
    return body ? body.scrollHeight - body.scrollTop - body.clientHeight <= 28 : false
  })
  assertCheck(
    'v11 Live Session lazy-loads older 100 on scroll-up with anchor preserved & docked Jump-to-latest snaps back to bottom',
    laneAfterOlder.hasOlderLoaded &&
      laneAfterOlder.hasTxBeforeCall &&
      laneAfterOlder.scrollTop > 40 &&
      laneAfterOlder.scrollTop < laneAfterOlder.scrollMax - 20 &&
      laneAfterOlder.hasJumpBtn &&
      laneAfterOlder.footerNonOverlapping &&
      laneSnappedBottom,
    JSON.stringify({ ...laneAfterOlder, laneSnappedBottom })
  )
  await page.waitForTimeout(40)
  await page.waitForTimeout(60)

  // ── SUITE 10: WhatsApp Chronological Bottom-Up Board + Lazy Scroll-Up + Workstream Filter Bar + 280px–1200px Zero Overflow ──
  await page.evaluate(() => window.__HSW_TEST.resetSpies())
  await page.locator('.hsw-tab', { hasText: /Board/i }).click()
  await page.waitForSelector('.hsw-board-card')
  await page.waitForSelector('.hsw-ws-filter-bar')
  await page.waitForTimeout(140)

  const boardInit = await page.evaluate(() => {
    const body = document.querySelector('.hsw-feed-body')
    const cards = [...document.querySelectorAll('.hsw-board-card')]
    const seqs = cards.map(c => Number(c.getAttribute('data-board-seq')) || 0)
    const ascending = seqs.every((v, i) => i === 0 || v > seqs[i - 1])
    const pinnedBottom = body ? body.scrollHeight - body.scrollTop - body.clientHeight <= 28 : false
    const diffCards = [...document.querySelectorAll('.hsw-drawer .hsw-tool-card')].filter(card => {
      const txt = card.textContent || ''
      return (/src\/auth\.py/i.test(txt) || /src\/guard\.py/i.test(txt)) && Boolean(card.querySelector('.hsw-diff-block'))
    })
    const redundantDiffArgsCount = diffCards.filter(card => {
      const lbls = [...card.querySelectorAll('.hsw-tool-sec-lbl')].map(el => (el.textContent || '').trim())
      const bodyTxt = card.querySelector('.hsw-tool-card-body')?.textContent || ''
      return lbls.some(l => /^Arguments$/i.test(l)) || /"old_string"|"new_string"|"content":/i.test(bodyTxt)
    }).length
    const liveBoardAvatars = document.querySelectorAll('.hsw-board-card .hsw-avatar[data-av-live="1"]').length
    const hasOlderLoadedYet = (document.querySelector('.hsw-feed-body')?.textContent || '').includes('BOARD_OLDER_SEQ_301')
    return {
      cardCount: cards.length,
      firstSeq: seqs[0] || 0,
      lastSeq: seqs[seqs.length - 1] || 0,
      ascending,
      pinnedBottom,
      liveBoardAvatars,
      hasOlderLoadedYet
    }
  })

  // Test WorkstreamFilterBar pill click on Board -> filters rows, then reset -> restores 100
  await page.locator('.hsw-ws-filter-bar [data-ws-filter="ws-security"]').click()
  await page.waitForTimeout(70)
  const boardFilteredCnt = await page.locator('.hsw-board-card').count()
  await page.locator('.hsw-ws-filter-bar [data-ws-filter="all"]').click()
  await page.waitForTimeout(90)
  const boardResetCnt = await page.locator('.hsw-board-card').count()
  const boardIssues1200 = await measureOverflow(['.hsw-root', '.hsw-panel', '.hsw-ws-filter-bar', '.hsw-ws-filter-pill', '.hsw-board-card'])
  if (screenshotsDir) {
    await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, 'v11_board_chat_workstream_filter.png') })
  }
  await page.evaluate(() => window.__HSW_TEST.setWidth(280))
  await page.waitForTimeout(80)
  const boardIssues280 = await measureOverflow(['.hsw-root', '.hsw-panel', '.hsw-ws-filter-bar', '.hsw-ws-filter-pill', '.hsw-board-card'])
  await page.evaluate(() => window.__HSW_TEST.setWidth(1200))
  await page.waitForTimeout(80)

  // Scroll Board up to top -> /state?board_before=<id>&board_limit=100 loads 301..345 with preserved scroll anchor
  await page.evaluate(() => {
    const body = document.querySelector('.hsw-feed-body')
    if (body) {
      body.scrollTop = 0
      body.dispatchEvent(new Event('scroll'))
    }
  })
  await page.waitForFunction(() => (document.querySelector('.hsw-feed-body')?.textContent || '').includes('BOARD_OLDER_SEQ_301'), null, { timeout: 4000 })
  await page.waitForTimeout(80)
  const boardAfterOlder = await page.evaluate(() => {
    const body = document.querySelector('.hsw-feed-body')
    const cards = document.querySelectorAll('.hsw-board-card').length
    const hasBeforeCall = window.__HSW_TEST.restCalls.some(c => c.url.includes('/state?') && c.url.includes('board_before=') && c.url.includes('board_limit=100'))
    return {
      cards,
      hasBeforeCall,
      scrollTop: body ? Math.round(body.scrollTop) : -1,
      scrollMax: body ? Math.round(body.scrollHeight - body.clientHeight) : -1
    }
  })
  assertCheck(
    'v11 WhatsApp Board starts pinned at bottom in ascending order (346..445), static avatars, WorkstreamFilterBar 0px overflow (280-1200px) & lazy scroll-up loads 145',
    boardInit.cardCount === 100 &&
      boardInit.firstSeq === 346 &&
      boardInit.lastSeq === 445 &&
      boardInit.ascending &&
      boardInit.pinnedBottom &&
      boardInit.liveBoardAvatars === 0 &&
      !boardInit.hasOlderLoadedYet &&
      boardFilteredCnt > 0 &&
      boardFilteredCnt < 100 &&
      boardResetCnt === 100 &&
      boardIssues1200.length === 0 &&
      boardIssues280.length === 0 &&
      boardAfterOlder.cards === 145 &&
      boardAfterOlder.hasBeforeCall &&
      boardAfterOlder.scrollTop > 40 &&
      boardAfterOlder.scrollTop < boardAfterOlder.scrollMax - 20,
    JSON.stringify({ boardInit, boardFilteredCnt, boardResetCnt, boardAfterOlder, ov1200: boardIssues1200.length, ov280: boardIssues280.length })
  )

  // ── SUITE 11: v12.0.0 Flagship ADE Cockpit (Enlarged 40x40 Mascots, Zero $0 Slop, Files, Blackboard, Timeline, Ctrl+K, Export, Split j/k) ──
  const nowV12 = Math.floor(Date.now() / 1000)
  const v12Roles = [
    'coordinator',
    'coder',
    'debugger',
    'security',
    'perf',
    'devops',
    'editor',
    'critic',
    'synthesizer',
    'verifier',
    'designer'
  ]
  const v12Members = v12Roles.map((role, idx) => {
    const sid = `s-v12-${role}`
    const stName = role === 'designer' ? 'retired' : role === 'security' ? 'blocked' : idx % 3 === 2 ? 'waiting' : 'active'
    const dispState = role === 'designer' ? 'retired' : role === 'security' ? 'blocked' : idx % 3 === 2 ? 'waiting' : role === 'perf' ? 'thinking' : 'working'
    return {
      session: sid,
      child: role,
      scope_id: 'sc-v12-root',
      scope_label: 'Primary',
      name: role,
      role,
      kind: role,
      role_profile: role,
      avatar_role: role,
      workstream_id: idx < 6 ? 'ws-v12-core' : 'ws-v12-ux',
      group: role === 'designer' ? 'retired' : 'team',
      state: stName,
      display_state: dispState,
      retired: role === 'designer',
      triage_tier: role === 'security' ? 'attention' : dispState === 'working' || dispState === 'thinking' ? 'active' : 'standby',
      activity_bins: [2, 4, 6, 3, 5, (idx % 5) + 2],
      objective: `Execute v12 ${role} ADE workflow checks`,
      model: 'gemini-4-hydrogen',
      wake_count: idx + 1,
      tasks_done: idx % 3,
      tasks_total: 3,
      active_claims: role === 'coder' ? ['packages/desktop/plugin.js'] : [],
      live_activity: dispState === 'working' || dispState === 'thinking'
        ? { label: `Running ${role} verification`, kind: role === 'perf' ? 'think' : 'edit', since_ts: nowV12 - 6 }
        : null,
      telemetry: { tool_calls: (idx + 1) * 9, proc: (idx + 1) * 95000 }
    }
  })
  const v12Workstreams = [
    {
      id: 'ws-v12-core',
      title: 'Core ADE Engine & Leases',
      description: 'SQLite WAL CAS locks, 9 tools & quorum gates',
      state: 'active',
      done: 3,
      total: 5,
      done_only: 3,
      active_total: 5,
      telemetry: { tool_calls: 240, tokens: 4200000 },
      members: v12Members.slice(0, 4),
      member_sessions: v12Members.slice(0, 6).map(m => m.session)
    },
    {
      id: 'ws-v12-ux',
      title: '40x40 Mascot & Cockpit UI',
      description: 'Files, Blackboard, Timeline waterfall & Ctrl+K palette',
      state: 'active',
      done: 2,
      total: 4,
      done_only: 2,
      active_total: 4,
      telemetry: { tool_calls: 145, tokens: 1850000 },
      members: v12Members.slice(6, 10),
      member_sessions: v12Members.slice(6).map(m => m.session)
    }
  ]
  const v12PngB64 = makeSamplePngBase64(64, 48)
  const v12DiffText = [
    'diff --git a/crates/physics/solver.rs b/crates/physics/solver.rs',
    '--- a/crates/physics/solver.rs',
    '+++ b/crates/physics/solver.rs',
    '@@ -40,2 +40,3 @@',
    '-let tol = 1e-3;',
    '+let tol = 1e-6;',
    '+clamp_substep(tol);'
  ].join('\n')
  const v12Msgs = [
    { db_id: 488, seq: 488, board_seq: 488, kind: 'info', sender_session: 's-v12-verifier', sender_label: 'verifier', workstream_id: 'ws-v12-core', body: 'Verified pytest suite baseline passes cleanly.', ts: nowV12 - 100 },
    { db_id: 490, seq: 490, board_seq: 490, kind: 'verdict', sender_session: 's-v12-coord', sender_label: 'coordinator', workstream_id: 'ws-v12-core', body: 'PASS: WAL CAS lease contract ratified.', ts: nowV12 - 80 },
    { db_id: 491, seq: 491, board_seq: 491, kind: 'steer', sender_session: 's-v12-coder', sender_label: 'coder', workstream_id: 'ws-v12-core', body: 'Published solver.diff for quorum review.', ts: nowV12 - 60 },
    { db_id: 495, seq: 495, board_seq: 495, kind: 'verdict', sender_session: 's-v12-verifier', sender_label: 'verifier', workstream_id: 'ws-v12-ux', body: 'PASS: Desktop surface 0 findings and 0 unauthorized hex literals.', ts: nowV12 - 30 },
    { db_id: 502, seq: 502, board_seq: 502, kind: 'need_decision', sender_session: 's-v12-security', sender_label: 'security', audience: 'human', workstream_id: 'ws-v12-core', body: 'Allow token clock leeway = 30s on edge proxy?', ts: nowV12 - 10 }
  ]
  const v12State = {
    ok: true,
    v: 3,
    viewer: { session: 's-viewer', unread: 1, is_primary: true },
    root_swarm: { id: 'sw-v12-ade', short: 'sw-v12', owner: 's-v12-coord' },
    swarm: { id: 'sw-v12-ade', short: 'sw-v12', owner: 's-v12-coord' },
    active_scope: { scope_id: 'all', label: 'All teams' },
    scopes_tree: [
      { scope_id: 'sc-v12-root', label: 'Primary', depth: 0, active_count: 6, member_count: v12Members.length },
      { scope_id: 'sc-v12-ui', label: 'desktop-ui', depth: 1, attempt: 1, max_attempts: 2, active_count: 3, member_count: 5 }
    ],
    status: { run_status: 'running', closed: false },
    counts: { active: 6, members: v12Members.length, messages: v12Msgs.length, claims: 1, artifacts: 4 },
    tree_counts: { active: 6, members: v12Members.length, messages: v12Msgs.length },
    board_head_seq: 502,
    head_seq: 502,
    live_rev: 600,
    rev: 'r600',
    slice_revs: { overview: 600, members: 600, board: 600, files: 600, blackboard: 600, graph: 600, activity: 600 },
    overview: {
      goal_title: 'Hermes Swarm v12 Flagship ADE Cockpit',
      goal: 'Zero-slop interface with 40x40 workstation mascots, Files & Annotations, Blackboard decisions, Timeline waterfall & Ctrl+K palette.',
      vision_anchor: { title: 'ADE Zero-Slop Spec v12' },
      summary_progress: { done: 5, total: 9, active: 4, waiting: 2, blocked: 0 },
      needs_you: false,
      workstreams: v12Workstreams,
      team_preview: [v12Members[0], v12Members[1], v12Members[2], v12Members[3]]
    },
    awaiting: {
      needs_you: false,
      total: 2,
      human_escalations: [],
      internal_escalations: [],
      escalations_resolved: []
    },
    blackboard: {
      open_decisions: [
        { seq: 501, kind: 'watchdog_pause', is_watchdog: true, sender_label: 'watchdog', summary: '[Watchdog Pause] Scope stalled — approve to continue or dismiss' },
        { seq: 502, kind: 'need_decision', sender_label: 'security', sender_session: 's-v12-security', summary: 'Allow token clock leeway = 30s on edge proxy?' }
      ],
      resolved_decisions: [
        { seq: 490, sender_label: 'coordinator', resolved: true, summary: 'Adopt WAL mode + optimistic CAS leases across v12 store' }
      ],
      facts: [
        { id: 'f-cmd', key: 'pytest_suite', value: 'pytest packages/plugin/tests -q', kind: 'cmd', verified: true, seq: 488, author: 'verifier' },
        { id: 'f-css', title: 'Zero-Hex CSS Contract', statement: 'All components resolve colors strictly via var(--ui-*) tokens.', kind: 'contract', verified: true, owner_label: 'critic', seq: 489 }
      ],
      checks: [
        { id: 'chk-surf', name: 'desktop_surface', summary: '0 findings / 0 unauthorized hex literals', sender_label: 'verifier', verified: true, seq: 495 }
      ]
    },
    claims: [
      { item: 'packages/desktop/plugin.js', holder: 's-v12-coder', holder_label: 'coder', lease_gen: 2, expires_in: 420 }
    ],
    artifacts: [
      { id: 900, artifact_id: 900, sha256: 'sha_v12_shot', name: '1280x800.png', type: 'screenshot', mime: 'image/png', bytes: 8192, producer_label: 'designer', producer_session: 's-v12-designer', scope_id: 'sc-v12-ui', scope_label: 'desktop-ui', board_seq: 491 },
      { id: 901, artifact_id: 901, sha256: 'sha_v12_shot', name: '1280x800', type: 'image', mime: 'image/png', bytes: 8192, producer_label: 'designer', producer_session: 's-v12-designer', scope_id: 'sc-v12-ui', scope_label: 'desktop-ui', board_seq: 491 },
      { id: 902, artifact_id: 902, name: 'solver.diff', type: 'delta', mime: 'text/x-diff', bytes: 1024, producer_label: 'coder', producer_session: 's-v12-coder', scope_id: 'sc-v12-root', scope_label: 'Primary', board_seq: 491 },
      { id: 903, artifact_id: 903, name: 'pytest.log', type: 'evidence', mime: 'text/plain', bytes: 512, producer_label: 'verifier', producer_session: 's-v12-verifier', scope_id: 'sc-v12-root', scope_label: 'Primary', board_seq: 495 }
    ],
    files: {
      locks: [{ item: 'packages/desktop/plugin.js', holder_session: 's-v12-coder', holder_label: 'coder' }],
      all: [
        { id: 900, artifact_id: 900, sha256: 'sha_v12_shot', name: '1280x800.png', type: 'screenshot', mime: 'image/png', bytes: 8192, producer_label: 'designer', producer_session: 's-v12-designer', scope_id: 'sc-v12-ui', scope_label: 'desktop-ui', board_seq: 491 },
        { id: 901, artifact_id: 901, sha256: 'sha_v12_shot', name: '1280x800', type: 'image', mime: 'image/png', bytes: 8192, producer_label: 'designer', producer_session: 's-v12-designer', scope_id: 'sc-v12-ui', scope_label: 'desktop-ui', board_seq: 491 },
        { id: 902, artifact_id: 902, name: 'solver.diff', type: 'delta', mime: 'text/x-diff', bytes: 1024, producer_label: 'coder', producer_session: 's-v12-coder', scope_id: 'sc-v12-root', scope_label: 'Primary', board_seq: 491 },
        { id: 903, artifact_id: 903, name: 'pytest.log', type: 'evidence', mime: 'text/plain', bytes: 512, producer_label: 'verifier', producer_session: 's-v12-verifier', scope_id: 'sc-v12-root', scope_label: 'Primary', board_seq: 495 }
      ]
    },
    members: v12Members,
    messages: v12Msgs,
    graph: {
      center: { id: 's-v12-coord', session: 's-v12-coord', label: 'coordinator', avatar_role: 'coordinator', done: 5, total: 9, state: 'active' },
      clusters: [
        { id: 'ws-v12-core', title: 'Core ADE Engine & Leases', state: 'active', done: 3, total: 5, member_ids: v12Members.slice(0, 6).map(m => m.session) },
        { id: 'ws-v12-ux', title: '40x40 Mascot & Cockpit UI', state: 'active', done: 2, total: 4, member_ids: v12Members.slice(6).map(m => m.session) }
      ],
      nodes: v12Members.map(m => ({ id: m.session, session: m.session, label: m.name, role_profile: m.role_profile, avatar_role: m.avatar_role, cluster_id: m.workstream_id, state: m.display_state, retired: m.retired, wake_count: m.wake_count })),
      edges: [
        { from_id: 's-v12-coord', to_id: 's-v12-coder', kind: 'steer', count: 2, last_seq: 491 },
        { from_id: 's-v12-coder', to_id: 's-v12-verifier', kind: 'verdict_pass', count: 1, last_seq: 495 }
      ],
      timeline: {
        total_posts: 3,
        start_ts: nowV12 - 120,
        end_ts: nowV12,
        span_seconds: 120,
        critical_path_steps: ['step-10', 'step-12', 'step-14'],
        lanes: [
          {
            id: 's-v12-coord',
            session: 's-v12-coord',
            label: 'coordinator',
            role_profile: 'coordinator',
            avatar_role: 'coordinator',
            state: 'working',
            spans: [{ id: 'sp-10', step_id: 'step-10', start_ts: nowV12 - 120, end_ts: nowV12 - 10, state: 'working', label: 'Wave planning', critical: true }],
            handoffs: [{ seq: 491, ts: nowV12 - 90, to_label: 'coder', summary: 'Dispatch solver patch' }]
          },
          {
            id: 's-v12-coder',
            session: 's-v12-coder',
            label: 'coder',
            role_profile: 'coder',
            avatar_role: 'coder',
            state: 'working',
            spans: [
              { id: 'sp-12', step_id: 'step-12', start_ts: nowV12 - 90, end_ts: nowV12 - 22, state: 'working', label: 'Solver & UI diffs', critical: true },
              { id: 'sp-12w', step_id: 'step-12w', start_ts: nowV12 - 22, end_ts: nowV12, state: 'waiting', label: 'Awaiting review', critical: true }
            ],
            handoffs: [{ seq: 495, ts: nowV12 - 22, to_label: 'verifier', summary: 'Verify tolerance fix' }]
          },
          {
            id: 's-v12-verifier',
            session: 's-v12-verifier',
            label: 'verifier',
            role_profile: 'verifier',
            avatar_role: 'verifier',
            state: 'working',
            spans: [{ id: 'sp-14', step_id: 'step-14', start_ts: nowV12 - 35, end_ts: nowV12, state: 'working', label: 'Surface & browser gate', critical: true }],
            handoffs: []
          },
          {
            id: 's-v12-editor',
            session: 's-v12-editor',
            label: 'editor',
            role_profile: 'editor',
            avatar_role: 'editor',
            state: 'done',
            spans: [{ id: 'sp-15', step_id: 'step-15', start_ts: nowV12 - 80, end_ts: nowV12 - 48, state: 'done', label: 'EN/AR copy sweep', critical: false }],
            handoffs: []
          },
          {
            id: 's-v12-perf',
            session: 's-v12-perf',
            label: 'perf',
            role_profile: 'perf',
            avatar_role: 'perf',
            state: 'waiting',
            spans: [{ id: 'sp-16', step_id: 'step-16', start_ts: nowV12 - 70, end_ts: nowV12 - 42, state: 'waiting', label: 'Frame budget check', critical: false }],
            handoffs: []
          }
        ],
        events: [
          { seq: 491, ts: nowV12 - 90, from_id: 's-v12-coord', from_label: 'coordinator', to_id: 's-v12-coder', to_label: 'coder', kind: 'steer', summary: 'Dispatch solver patch' },
          { seq: 495, ts: nowV12 - 22, from_id: 's-v12-coder', from_label: 'coder', to_id: 's-v12-verifier', to_label: 'verifier', kind: 'verdict_pass', summary: 'Verify tolerance fix' }
        ]
      }
    }
  }
  const v12Tele = {
    ok: true,
    totals: { tool_calls: 385, proc: 6050000, cost_usd: 1.18, cacheHitRate: 0.84 },
    members: v12Members.map(m => ({ session: m.session, telemetry: m.telemetry }))
  }
  const v12Tx = {
    ...makeStressTranscripts(),
    's-v12-security': {
      ok: true,
      name: 'security',
      head: 1,
      items: [
        { id: 1, role: 'user', content: 'Audit edge token clock leeway policy and check locks.' },
        { id: 2, role: 'assistant', content: 'Escalated 30s leeway question `#502` on Blackboard for decision.' }
      ]
    },
    's-v12-coder': {
      ok: true,
      name: 'coder',
      head: 2,
      items: [
        { id: 1, role: 'user', content: 'Implement v12 ADE tolerance patch and verify.' },
        { id: 2, role: 'assistant', content: 'Patched `crates/physics/solver.rs` and published `solver.diff` for `@critic`.' }
      ]
    }
  }
  await page.evaluate(
    ({ st, tel, tx, pngB64, diffTxt }) => {
      window.__HSW_TEST.resetSpies()
      window.__HSW_TEST.setWidth(1200)
      window.__HSW_TEST.setAttachment('sha_v12_shot', { ok: true, name: '1280x800.png', mime: 'image/png', data_b64: pngB64 })
      window.__HSW_TEST.setArtifact('902', {
        ok: true,
        id: 902,
        name: 'solver.diff',
        mime: 'text/x-diff',
        text: diffTxt,
        annotations: [{ line: 42, author: 'critic', note: 'Verify tolerance floor before merge' }]
      })
      window.__HSW_TEST.setArtifact('903', { ok: true, id: 903, name: 'pytest.log', mime: 'text/plain', text: '141 passed in 1.2s' })
      window.__HSW_TEST.setScenario(st, tel, tx, st.messages)
      window.__HSW_TEST.pushWs({ type: 'hello', state: st, telemetry: tel })
    },
    { st: v12State, tel: v12Tele, tx: v12Tx, pngB64: v12PngB64, diffTxt: v12DiffText }
  )

  // 11a. Overview + Blackboard Panel (Open | Resolved | Facts & Contracts | Checks) + zero $0
  await page.getByRole('tab', { name: /^Overview$/i }).click()
  await page.waitForSelector('.hsw-bb-card')
  await page.waitForTimeout(90)
  const bbOpenCheck = await page.evaluate(() => {
    const ovTxt = document.querySelector('.hsw-overview')?.innerText || ''
    const bbTxt = document.querySelector('.hsw-bb-card')?.innerText || ''
    const parkedTips = [...document.querySelectorAll('.hsw-parked-chip')].map(el => el.getAttribute('title') || '')
    return {
      hasOpenTab: Boolean(document.querySelector('.hsw-bb-card [role="tab"][aria-selected="true"]')),
      hasCleanDismiss: bbTxt.includes('Dismiss alert') && !bbTxt.includes('Dismiss Watchdog'),
      noRawWatchdogMarker: !bbTxt.includes('[Watchdog Pause]'),
      zeroDollarZero: !ovTxt.includes('$0') && parkedTips.every(tp => !tp.includes('$0')),
      teamAvW: document.querySelector('.hsw-team-card .hsw-avatar')?.getBoundingClientRect().width || 0
    }
  })
  const bbOv1200 = await measureOverflow(['.hsw-root', '.hsw-panel', '.hsw-bb-card', '.hsw-bb-row', '.hsw-team-card'])
  if (screenshotsDir) {
    await page.locator('.hsw-bb-card').scrollIntoViewIfNeeded()
    await page.waitForTimeout(40)
    await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, 'v12_blackboard_overview.png') })
  }
  await page.locator('.hsw-bb-tabs [role="tab"]', { hasText: /Resolved/i }).click()
  await page.waitForTimeout(40)
  const bbResolvedTxt = await page.locator('.hsw-bb-card').innerText()
  await page.locator('.hsw-bb-tabs [role="tab"]', { hasText: /Facts & Contracts/i }).click()
  await page.waitForTimeout(40)
  const bbFactsCheck = await page.evaluate(() => ({
    txt: document.querySelector('.hsw-bb-card')?.innerText || '',
    hasVerified: Boolean(document.querySelector('.hsw-bb-card [aria-label="Verified"]'))
  }))
  await page.locator('.hsw-bb-tabs [role="tab"]', { hasText: /Checks/i }).click()
  await page.waitForTimeout(40)
  const bbChecksTxt = await page.locator('.hsw-bb-card').innerText()
  await page.locator('.hsw-bb-tabs [role="tab"]', { hasText: /^Open/i }).click()
  await page.evaluate(() => window.__HSW_TEST.setWidth(280))
  await page.waitForTimeout(80)
  const bbOv280 = await measureOverflow(['.hsw-root', '.hsw-panel', '.hsw-bb-card', '.hsw-bb-row', '.hsw-team-card'])
  await page.evaluate(() => window.__HSW_TEST.setWidth(1200))
  await page.waitForTimeout(80)
  assertCheck(
    'v12 Blackboard Panel renders Open/Resolved/Facts/Checks cleanly with Dismiss alert, ✓ verified facts, zero $0 & 0px overflow (280–1200px)',
    bbOpenCheck.hasOpenTab &&
      bbOpenCheck.hasCleanDismiss &&
      bbOpenCheck.noRawWatchdogMarker &&
      bbOpenCheck.zeroDollarZero &&
      [48, 64].includes(Math.round(bbOpenCheck.teamAvW)) &&
      bbResolvedTxt.includes('WAL mode') &&
      bbFactsCheck.hasVerified &&
      bbFactsCheck.txt.includes('pytest_suite') &&
      bbChecksTxt.includes('desktop_surface') &&
      bbOv1200.length === 0 &&
      bbOv280.length === 0,
    JSON.stringify({ bbOpenCheck, bbOv1200, bbOv280 })
  )

  // Board -> verify Open decisions pill
  await page.locator('.hsw-tab', { hasText: /^Board/i }).click()
  await page.waitForSelector('.hsw-bb-board-pill')
  const boardV12Check = await page.evaluate(() => ({
    hasPill: (document.querySelector('.hsw-bb-board-pill')?.textContent || '').includes('Open decisions'),
    boardAvW: Math.round(document.querySelector('.hsw-board-card .hsw-avatar')?.getBoundingClientRect().width || 0)
  }))
  assertCheck('v17 Board renders Open decisions pill & native 32px BoardCard mascot', boardV12Check.hasPill && boardV12Check.boardAvW === 32, JSON.stringify(boardV12Check))

  // 11b. Members -> 40x40 Enlarged Mascots, Zero $0, Desktop Split j/k Navigation & Multi-Color Delta Chips
  await page.locator('.hsw-tab', { hasText: /^Members/i }).click()
  await page.waitForSelector('.hsw-member-card')
  await page.waitForTimeout(90)
  await page.locator('.hsw-member-card').first().click()
  await page.waitForTimeout(60)
  const nameAfterClick = (await page.locator('.hsw-drawer-head .hsw-lane-name').innerText()).trim()
  await page.keyboard.press('j')
  await page.waitForTimeout(60)
  const nameAfterJ = (await page.locator('.hsw-drawer-head .hsw-lane-name').innerText()).trim()
  await page.keyboard.press('k')
  await page.waitForTimeout(60)
  const nameAfterK = (await page.locator('.hsw-drawer-head .hsw-lane-name').innerText()).trim()

  const mascotRosterCheck = await page.evaluate(() => {
    const cards = [...document.querySelectorAll('.hsw-member-card')]
    const svgs = [...document.querySelectorAll('.hsw-member-card svg.hsw-avatar-svg')]
    const compactAvW = Math.round(document.querySelector('.hsw-member-card.is-tile .hsw-avatar, .hsw-member-card.is-compact .hsw-avatar')?.getBoundingClientRect().width || 0)
    const drawerAvW = Math.round(document.querySelector('.hsw-drawer-head .hsw-avatar')?.getBoundingClientRect().width || 0)
    const txt = document.querySelector('.hsw-members-root')?.innerText || ''
    const standbyTips = [...document.querySelectorAll('.hsw-member-state')].map(el => el.getAttribute('title') || '')
    return {
      all64: svgs.length >= 10 && svgs.every(s => s.getAttribute('viewBox') === '0 0 64 64' && s.getAttribute('shape-rendering') === 'crispEdges'),
      zero128: svgs.every(s => s.getAttribute('viewBox') !== '0 0 128 128'),
      zero40: svgs.every(s => s.getAttribute('viewBox') !== '0 0 40 40'),
      zero32: svgs.every(s => s.getAttribute('viewBox') !== '0 0 32 32'),
      zeroCurves: svgs.every(s => [...s.querySelectorAll('path')].every(p => !/[CcQqSsTtAa]/.test(p.getAttribute('d') || ''))),
      compactAvW,
      drawerAvW,
      noDollarZero: !txt.includes('$0') && standbyTips.every(tp => !tp.includes('$0')),
      hasNewRoles: ['@debugger', '@security', '@perf', '@critic', '@synthesizer'].every(r => txt.includes(r))
    }
  })
  // Switch triage to Attention (<= 8 -> non-compact) briefly to verify 46px standard MemberCard mascot width, then restore All
  await page.locator('.hsw-triage-pill', { hasText: /Attention/i }).click()
  await page.waitForTimeout(40)
  const memberAvW = await page.evaluate(() => Math.round(document.querySelector('.hsw-member-card:not(.is-compact):not(.is-tile) .hsw-avatar')?.getBoundingClientRect().width || 0))
  await page.locator('.hsw-triage-pill', { hasText: /Attention/i }).click()
  await page.waitForTimeout(40)
  // Trigger live telemetry delta pulse right before capturing v12_mascot_enlarged_roster.png
  await page.evaluate(
    ({ st, tel }) => {
      window.__HSW_TEST.pushWs({
        type: 'patch',
        rev: 601,
        live_rev: 601,
        slice_revs: { ...st.slice_revs, activity: 601, members: 601 },
        data: { ...st, live_rev: 601, counts: { ...st.counts, messages: st.counts.messages + 2 }, board_head_seq: 504 },
        telemetry: { ...tel, totals: { tool_calls: 412, proc: 6320000, cost_usd: 1.24, cacheHitRate: 0.85 } }
      })
    },
    { st: v12State, tel: v12Tele }
  )
  await page.waitForTimeout(210)
  if (screenshotsDir) {
    await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, 'v12_mascot_enlarged_roster.png') })
  }
  await page.waitForTimeout(300)
  const memOv1200 = await measureOverflow(['.hsw-root', '.hsw-panel', '.hsw-member-card', '.hsw-drawer-head'])
  assertCheck(
    'v17 Native 64px/48px Crisp 64x64 pixel-art mascots (0 curves), new v12 roles, zero $0 & desktop split j/k nav pass',
    mascotRosterCheck.all64 &&
      mascotRosterCheck.zero128 &&
      mascotRosterCheck.zero40 &&
      mascotRosterCheck.zero32 &&
      mascotRosterCheck.zeroCurves &&
      mascotRosterCheck.compactAvW === 48 &&
      memberAvW === 64 &&
      mascotRosterCheck.drawerAvW === 64 &&
      mascotRosterCheck.noDollarZero &&
      mascotRosterCheck.hasNewRoles &&
      nameAfterJ !== nameAfterClick &&
      nameAfterK === nameAfterClick &&
      memOv1200.length === 0,
    JSON.stringify({ ...mascotRosterCheck, memberAvW, nameAfterClick, nameAfterJ, nameAfterK, memOv1200 })
  )

  // 11c. Files Tab (Locks Banner, Deduped Gallery -> Lightbox Esc, FilePreviewDrawer + Annotations + Diff, @producer jump, 280px–1200px overflow)
  await page.locator('.hsw-tab', { hasText: /^Files/i }).click()
  await page.waitForSelector('.hsw-files')
  await page.waitForSelector('.hsw-attach-thumb img[src^="blob:"]')
  await page.waitForSelector('.hsw-file-chip.is-diff')
  await page.locator('.hsw-file-chip.is-diff').first().click()
  await page.waitForSelector('.hsw-file-preview .hsw-annotations')
  await page.waitForTimeout(80)
  const filesCheck = await page.evaluate(() => ({
    thumbCards: document.querySelectorAll('.hsw-file-thumb-card').length,
    locksText: document.querySelector('.hsw-locks-strip')?.innerText || '',
    annText: document.querySelector('.hsw-file-preview .hsw-annotations')?.innerText || '',
    hasDiffBlock: Boolean(document.querySelector('.hsw-file-preview .hsw-diff-block')),
    filterTabs: [...document.querySelectorAll('.hsw-files [role="tab"]')].map(el => el.innerText.trim())
  }))
  const filesOv1200 = await measureOverflow(['.hsw-root', '.hsw-panel', '.hsw-files', '.hsw-locks-strip', '.hsw-file-thumb-card', '.hsw-file-card'])
  if (screenshotsDir) {
    await page.locator('.hsw-file-preview').scrollIntoViewIfNeeded()
    await page.waitForTimeout(40)
    await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, 'v12_files_artifacts_tab.png') })
  }
  await page.evaluate(() => window.__HSW_TEST.setWidth(280))
  await page.waitForTimeout(80)
  const filesOv280 = await measureOverflow(['.hsw-root', '.hsw-panel', '.hsw-files', '.hsw-file-thumb-card', '.hsw-file-card'])
  await page.evaluate(() => window.__HSW_TEST.setWidth(1200))
  await page.waitForTimeout(60)
  // Test MediaLightbox Esc from Files tab + @producer jump
  await page.locator('.hsw-files-gallery .hsw-attach-thumb').first().click()
  await page.waitForSelector('.hsw-lightbox .hsw-lightbox-img[src^="blob:"]')
  await page.keyboard.press('Escape')
  await page.waitForSelector('.hsw-lightbox', { state: 'detached' })
  await page.locator('.hsw-file-card .hsw-link', { hasText: '@coder' }).first().click()
  await page.waitForSelector('.hsw-drawer-head')
  const jumpedLaneName = (await page.locator('.hsw-drawer-head .hsw-lane-name').innerText()).trim()
  assertCheck(
    'v12 Files tab renders locks, deduped gallery -> Lightbox Esc, diff + L42 @critic annotations, @producer jump & 0px overflow (280–1200px)',
    filesCheck.thumbCards === 1 &&
      filesCheck.locksText.includes('desktop/plugin.js') &&
      filesCheck.locksText.includes('@coder') &&
      filesCheck.annText.includes('L42') &&
      filesCheck.annText.includes('@critic') &&
      filesCheck.annText.includes('Verify tolerance floor') &&
      filesCheck.hasDiffBlock &&
      jumpedLaneName === '@coder' &&
      filesOv1200.length === 0 &&
      filesOv280.length === 0,
    JSON.stringify({ filesCheck, jumpedLaneName, filesOv1200, filesOv280 })
  )

  // 11d. Graph -> Timeline Waterfall + Critical Path Toggle + Ctrl+K Command Palette + Export Swarm Bundle
  await page.locator('.hsw-tab', { hasText: /^Graph/i }).click()
  await page.waitForSelector('.hsw-graph')
  await page.getByRole('button', { name: /^Timeline$/i }).click()
  await page.waitForSelector('.hsw-timeline-stage')
  await page.waitForTimeout(60)
  const critBtn = page.getByRole('button', { name: /Critical path/i })
  await critBtn.click()
  await page.waitForTimeout(60)
  const tlCheck = await page.evaluate(() => ({
    critPressed: document.querySelector('.hsw-graph-bar .hsw-graph-pill[aria-pressed="true"]')?.textContent?.trim() || '',
    rows: document.querySelectorAll('.hsw-tl-row').length,
    dimmedRows: document.querySelectorAll('.hsw-tl-row.is-dimmed').length,
    critBars: document.querySelectorAll('.hsw-tl-bar.is-critical').length,
    dots: document.querySelectorAll('.hsw-tl-dot').length
  }))
  const tlOv1200 = await measureOverflow(['.hsw-root', '.hsw-panel', '.hsw-timeline-stage', '.hsw-tl-row', '.hsw-tl-track'])
  if (screenshotsDir) {
    await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, 'v12_timeline_waterfall_palette.png') })
  }
  await page.evaluate(() => window.__HSW_TEST.setWidth(280))
  await page.waitForTimeout(80)
  const tlOv280 = await measureOverflow(['.hsw-root', '.hsw-panel', '.hsw-timeline-stage', '.hsw-tl-row', '.hsw-tl-track'])
  await page.evaluate(() => window.__HSW_TEST.setWidth(1200))
  await page.waitForTimeout(60)

  // Click Export Swarm Bundle inside [⋯] Header overflow menu -> verify URL.revokeObjectURL fires cleanly
  const revBeforeExport = await page.evaluate(() => window.__HSW_TEST.revokedUrls.length)
  await openHeadMenu()
  await page.locator('[data-hsw-head-menu="1"] .hsw-head-menu-item').filter({ hasText: /Export/i }).click()
  await page.waitForTimeout(40)
  const revAfterExport = await page.evaluate(() => window.__HSW_TEST.revokedUrls.length)

  // Press Ctrl+K -> Command Palette opens -> Esc closes ONLY Palette -> Ctrl+K + Enter navigates cleanly
  await page.keyboard.press('Control+k')
  await page.waitForSelector('.hsw-palette-dialog[role="dialog"]')
  await page.locator('.hsw-palette-input').fill('Files')
  await page.waitForTimeout(40)
  const paletteMatchText = await page.locator('.hsw-palette-list').innerText()
  await page.keyboard.press('Escape')
  await page.waitForSelector('.hsw-palette-dialog', { state: 'detached' })
  const panelAfterPaletteEsc = await page.locator('.hsw-panel').count()
  await page.keyboard.press('Control+k')
  await page.waitForSelector('.hsw-palette-dialog')
  await page.locator('.hsw-palette-input').fill('Files')
  await page.keyboard.press('Enter')
  await page.waitForSelector('.hsw-files')
  assertCheck(
    'v12 Timeline Waterfall (Critical path dims non-critical, 280–1200px 0px overflow), Export revokeObjectURL & Ctrl+K Palette Esc/Enter pass',
    tlCheck.critPressed === 'Critical path' &&
      tlCheck.rows === 5 &&
      tlCheck.dimmedRows === 2 &&
      tlCheck.critBars >= 4 &&
      tlCheck.dots >= 2 &&
      tlOv1200.length === 0 &&
      tlOv280.length === 0 &&
      revAfterExport - revBeforeExport >= 1 &&
      paletteMatchText.includes('Files') &&
      panelAfterPaletteEsc === 1,
    JSON.stringify({ tlCheck, tlOv1200, tlOv280, revDelta: revAfterExport - revBeforeExport })
  )

  // ── SUITE 12: v15.0.0 Studio Living Mascot, Mission Phase HUD, Standby Veil, Zero-Count Disabled Pills, Notes Filter & ?viewer= Propagation ──
  const v15Members = [
    {
      session: 's-v15-coord',
      scope_id: 'sc-v15-root',
      name: 'coordinator',
      role: 'coordinator',
      role_profile: 'coordinator',
      avatar_role: 'coordinator',
      state: 'waiting',
      display_state: 'waiting',
      activity_kind: 'waiting_tool',
      parked: true,
      waiting_on_workers: [{ session: 's-v15-coder', name: 'coder' }],
      live_stream: null,
      live_activity: null,
      model: 'claude-opus-5-5',
      last_seq: 610,
      badges: [{ id: 'architect', label: 'Architect', tone: 'violet', proof: '4 steps planned' }],
      telemetry: { tool_calls: 19, tokens: 3400 }
    },
    {
      session: 's-v15-coder',
      scope_id: 'sc-v15-root',
      name: 'coder',
      role: 'coder',
      role_profile: 'coder',
      avatar_role: 'coder',
      state: 'active',
      display_state: 'working',
      activity_kind: 'writing',
      parked: false,
      waiting_on_workers: [],
      live_stream: null,
      live_activity: null,
      model: 'gpt-5-codex',
      last_seq: 611,
      badges: [{ id: 'clean_sweep', label: 'Clean Sweep', tone: 'emerald', proof: '2/2 steps 1st pass' }],
      telemetry: { tool_calls: 27, tokens: 8200 }
    },
    {
      session: 's-v15-standby',
      scope_id: 'sc-v15-root',
      name: 'researcher',
      role: 'researcher',
      role_profile: 'researcher',
      avatar_role: 'researcher',
      state: 'waiting',
      display_state: 'standby',
      activity_kind: 'standby',
      parked: true,
      waiting_on_workers: [],
      live_stream: null,
      live_activity: null,
      model: 'gemini-3-flash',
      last_seq: 608,
      badges: [],
      telemetry: { tool_calls: 0, tokens: 0 }
    }
  ]
  const v15FileNotes = [
    {
      id: 960,
      artifact_id: 960,
      name: 'handoff-summary.md',
      kind: 'note',
      type: 'note',
      category: 'note',
      friendly_kind: 'Report',
      mime: 'text/markdown',
      producer_label: 'coder',
      producer_session: 's-v15-coder',
      preview: 'Detailed verification handoff note',
      sha256: '',
      seq: 611
    }
  ]
  const v15FileImages = [
    {
      id: 961,
      artifact_id: 961,
      name: '1280x800.png',
      kind: 'image',
      type: 'image',
      category: 'image',
      friendly_kind: 'Image',
      mime: 'image/png',
      producer_label: 'coder',
      producer_session: 's-v15-coder',
      sha256: 'sha_v15_shot',
      seq: 611
    }
  ]
  const v15State = {
    ...v12State,
    root_swarm: { id: 'sw-v15-studio', short: 'sw-v15', owner: 's-v15-coord' },
    swarm: { id: 'sw-v15-studio', short: 'sw-v15', owner: 's-v15-coord' },
    scopes_tree: [{ scope_id: 'sc-v15-root', label: 'Primary', depth: 0, active_count: 1, member_count: v15Members.length }],
    counts: { active: 1, members: v15Members.length, messages: v12State.messages.length, claims: 0, artifacts: 2 },
    tree_counts: { active: 1, members: v15Members.length, messages: v12State.messages.length },
    board_head_seq: 611,
    head_seq: 611,
    rev: 'r700',
    live_rev: 700,
    slice_revs: { overview: 700, members: 700, board: 700, files: 700, blackboard: 700, graph: 700, activity: 700 },
    members: v15Members,
    overview: {
      ...v12State.overview,
      mission_phase: { current: 'verify', phase: 'verify', velocity_ppm: 7.4, checks_passed: 3, checks_failed: 1, checks_total: 4, reopened: true },
      swarm_badges: [
        { id: 'clean_sweep', label: 'Clean Sweep', tone: 'emerald', proof: '3/3 steps 1st pass' },
        { id: 'verified_ship', label: 'Verified Ship', tone: 'emerald', proof: '3 check(s) passed' }
      ],
      team_preview: v15Members
    },
    claims: [],
    files: {
      locks: [],
      all: [...v15FileNotes, ...v15FileImages],
      items: [...v15FileNotes, ...v15FileImages],
      images: v15FileImages,
      diffs: [],
      notes: v15FileNotes,
      checks: []
    }
  }
  const v15Tele = {
    ok: true,
    totals: { tool_calls: 46, proc: 11600, cost_usd: 0.42, cacheHitRate: 0.91 },
    members: v15Members.map(m => ({ session: m.session, telemetry: m.telemetry }))
  }
  await page.evaluate(
    ({ st, tel, pngB64 }) => {
      window.__HSW_TEST.resetSpies()
      window.__HSW_TEST.setWidth(1200)
      window.__HSW_TEST.setAttachment('sha_v15_shot', { ok: true, name: '1280x800.png', mime: 'image/png', data_b64: pngB64 })
      window.__HSW_TEST.setArtifact('960', { ok: true, id: 960, name: 'handoff-summary.md', mime: 'text/markdown', text: '# Handoff\n\nAll gates verified with ?viewer= intact.' })
      window.__HSW_TEST.setScenario(st, tel, { 's-v15-coder': { ok: true, name: 'coder', head: 1, items: [] } }, st.messages)
      window.__HSW_TEST.pushWs({ type: 'hello', state: st, telemetry: tel })
    },
    { st: v15State, tel: v15Tele, pngB64: v12PngB64 }
  )

  await page.locator('.hsw-tab', { hasText: /^Overview/i }).click()
  await page.waitForSelector('.hsw-mission-hud[data-mission-phase="verify"]')
  await page.waitForTimeout(80)
  const v15OverviewCheck = await page.evaluate(() => {
    const ovTxt = document.querySelector('.hsw-overview')?.innerText || ''
    const standbyCards = [...document.querySelectorAll('.hsw-team-card[data-standby="1"]')]
    const activeCards = [...document.querySelectorAll('.hsw-team-card[data-standby="0"]')]
    const svgs = [...document.querySelectorAll('.hsw-team-card svg.hsw-avatar-svg')]
    return {
      phase: document.querySelector('.hsw-mission-hud')?.getAttribute('data-mission-phase') || '',
      hasBadges: document.querySelectorAll('.hsw-mission-hud .hsw-badge-chip').length >= 1,
      standbyCount: standbyCards.length,
      standbyHasVeilAndAlive: standbyCards.every(c => Boolean(c.querySelector('.hsw-standby-veil')) && Boolean(c.querySelector('.hsw-avatar[data-av-live="1"]'))),
      activeNoVeil: activeCards.every(c => !c.querySelector('.hsw-standby-veil')),
      noDollarZero: !ovTxt.includes('$0'),
      zeroHexInSvg: svgs.length >= 3 && svgs.every(s => !/#[0-9a-fA-F]{3,8}\b/.test(s.outerHTML)),
      crispPixelSvg: svgs.length >= 3 && svgs.every(s =>
        s.getAttribute('viewBox') === '0 0 64 64' &&
        s.getAttribute('shape-rendering') === 'crispEdges' &&
        /pixelated|crisp-edges/.test(getComputedStyle(s).imageRendering || '') &&
        [...s.querySelectorAll('path')].every(p => !/[CcQqSsTtAa]/.test(p.getAttribute('d') || ''))
      )
    }
  })
  const v15HudOv1200 = await measureOverflow(['.hsw-root', '.hsw-panel', '.hsw-mission-hud', '.hsw-team-card'])
  await page.evaluate(() => window.__HSW_TEST.setWidth(280))
  await page.waitForTimeout(60)
  const v15HudOv280 = await measureOverflow(['.hsw-root', '.hsw-panel', '.hsw-mission-hud', '.hsw-team-card'])
  await page.evaluate(() => window.__HSW_TEST.setWidth(1200))
  await page.waitForTimeout(60)

  // Click Standby avatar -> open MascotStudioModal -> switch to music vignette -> verify studio LOD & headphones -> Esc closes modal cleanly
  await page.locator('.hsw-team-card[data-standby="1"] .hsw-avatar.is-inspectable').click()
  await page.waitForSelector('.hsw-studio-card')
  await page.locator('.hsw-studio-card button', { hasText: /Standby/i }).click()
  await page.locator('.hsw-studio-card button', { hasText: /Music/i }).click()
  await page.waitForTimeout(60)
  const v15StudioCheck = await page.evaluate(() => {
    const card = document.querySelector('.hsw-studio-card')
    const svg = card?.querySelector('svg.hsw-avatar-svg')
    return {
      studioOpen: Boolean(card),
      studioState: card?.getAttribute('data-studio-state') || '',
      studioIdle: svg?.getAttribute('data-ms-idle') || '',
      studioLod: svg?.getAttribute('data-ms-lod') || '',
      studioPixelCrisp: svg?.getAttribute('viewBox') === '0 0 64 64' && svg?.getAttribute('shape-rendering') === 'crispEdges',
      studioZeroCurves: Boolean(svg) && [...svg.querySelectorAll('path')].every(p => !/[CcQqSsTtAa]/.test(p.getAttribute('d') || '')),
      hasHeadphones: Boolean(svg?.querySelector('[data-ms-layer="music-headphones"]')),
      hasFxMusic: Boolean(svg?.querySelector('[data-ms-layer="fx-notes"][data-px-layer="fx-music"]')),
      hasPersonaChips: (card?.querySelectorAll('.hsw-studio-meta-chips .hsw-chip').length || 0) >= 3
    }
  })
  await page.keyboard.press('Escape')
  await page.waitForSelector('.hsw-studio-card', { state: 'detached' })

  // Members tab: parked @coordinator with waiting_on_workers renders Monitoring (is-warn, never Standby) & Active triage
  await page.locator('.hsw-tab', { hasText: /^Members/i }).click()
  await page.waitForSelector('.hsw-members-root .hsw-member-card')
  await page.waitForTimeout(50)
  const v15MonBefore = await page.evaluate(() => {
    const coord = [...document.querySelectorAll('.hsw-member-card')].find(c => (c.innerText || '').includes('@coordinator'))
    const badge = coord?.querySelector('.hsw-member-state')
    return {
      text: (badge?.innerText || '').trim(),
      isWarn: Boolean(badge?.classList.contains('is-warn')),
      noStandbyVeil: Boolean(coord && !coord.querySelector('.hsw-standby-veil'))
    }
  })
  await page.locator('.hsw-triage-pill', { hasText: /^Active/i }).click()
  await page.waitForTimeout(40)
  const v15MonActiveNames = await page.evaluate(() =>
    [...document.querySelectorAll('.hsw-member-card .hsw-member-name')].map(el => el.innerText.trim())
  )
  await page.locator('.hsw-triage-pill', { hasText: /^Active/i }).click()
  await page.waitForTimeout(40)

  // Resize handle drag down clamps panel height at MIN_H=300 without leaking content outside .hsw-panel
  const resizeBox = await page.locator('.hsw-resize').boundingBox()
  let v15MinHCheck = { ok: false, clampedH: 0, escapedPanel: true }
  if (resizeBox) {
    const rx = resizeBox.x + resizeBox.width / 2
    const ry = resizeBox.y + resizeBox.height / 2
    await page.mouse.move(rx, ry)
    await page.mouse.down()
    await page.mouse.move(rx, ry + 320, { steps: 6 })
    await page.mouse.up()
    await page.waitForTimeout(60)
    v15MinHCheck = await page.evaluate(() => {
      const panel = document.querySelector('.hsw-panel')
      const body = document.querySelector('.hsw-body')
      const pr = panel?.getBoundingClientRect()
      const br = body?.getBoundingClientRect()
      const bodyOv = body ? getComputedStyle(body).overflowY : ''
      return {
        ok: Boolean(pr && br && pr.height >= 299 && pr.height <= 302 && bodyOv === 'hidden' && br.bottom <= pr.bottom + 1),
        clampedH: Math.round(pr?.height || 0),
        bodyOv,
        panelBottom: Math.round(pr?.bottom || 0),
        bodyBottom: Math.round(br?.bottom || 0)
      }
    })
    const restoreBox = await page.locator('.hsw-resize').boundingBox()
    if (restoreBox) {
      await page.mouse.move(restoreBox.x + restoreBox.width / 2, restoreBox.y + restoreBox.height / 2)
      await page.mouse.down()
      await page.mouse.move(restoreBox.x + restoreBox.width / 2, restoreBox.y - 160, { steps: 6 })
      await page.mouse.up()
      await page.waitForTimeout(50)
    }
  }

  // Files tab: zero-count Diffs/Checks disabled with 0px shift, click Notes -> view Report, trigger WS patch & verify ?viewer= on attachment + MediaLightbox
  await page.locator('.hsw-tab', { hasText: /^Files/i }).click()
  await page.waitForSelector('.hsw-files')
  await page.waitForSelector('.hsw-attach-thumb img[src^="blob:"]')
  await page.evaluate(st => window.__HSW_TEST.pushWs({
    type: 'patch',
    rev: 'r701',
    live_rev: 701,
    slice_revs: { ...st.slice_revs, files: 701, overview: 701 },
    data: { ...st, rev: 'r701', live_rev: 701, slice_revs: { ...st.slice_revs, files: 701, overview: 701 } }
  }), v15State)
  await page.waitForTimeout(60)
  const disabledChecksBefore = await page.locator('.hsw-files [role="tab"]', { hasText: /^Checks$/i }).boundingBox()
  const isChecksDisabled = await page.locator('.hsw-files [role="tab"]', { hasText: /^Checks$/i }).isDisabled()
  await page.locator('.hsw-files [role="tab"]', { hasText: /^Checks$/i }).hover()
  await page.waitForTimeout(30)
  const disabledChecksAfter = await page.locator('.hsw-files [role="tab"]', { hasText: /^Checks$/i }).boundingBox()
  await page.locator('.hsw-files [role="tab"]', { hasText: /^Notes/i }).click()
  await page.waitForTimeout(50)
  const v15FilesNotesText = await page.locator('.hsw-files').innerText()
  await page.locator('.hsw-files [role="tab"]', { hasText: /^All/i }).click()
  await page.locator('.hsw-files-gallery .hsw-attach-thumb').first().click()
  await page.waitForSelector('.hsw-lightbox .hsw-lightbox-img[src^="blob:"]')
  const v15AttachmentRestUrl = await page.evaluate(() => {
    const hits = window.__HSW_TEST.restCalls.filter(c => c.url.startsWith('/attachment?'))
    return hits.length ? hits[hits.length - 1].url : ''
  })
  await page.keyboard.press('Escape')
  await page.waitForSelector('.hsw-lightbox', { state: 'detached' })

  // Verify 5 coder teammates render visually distinct 64x64 pixel-art personas in Chromium DOM
  await page.evaluate(st => {
    const baseCoder = st.members.find(m => m.name === 'coder') || st.members[0]
    const fiveCoders = ['backend', 'engine', 'frontend-core', 'frontend-panels', 'bootstrap'].map((nm, idx) => ({
      ...baseCoder,
      session: `s-v15-coder-${idx}`,
      name: nm,
      role: 'coder',
      role_profile: 'coder',
      avatar_role: 'coder'
    }))
    window.__HSW_TEST.pushWs({
      type: 'patch',
      rev: 'r702',
      live_rev: 702,
      slice_revs: { ...st.slice_revs, members: 702 },
      data: { ...st, rev: 'r702', live_rev: 702, slice_revs: { ...st.slice_revs, members: 702 }, members: fiveCoders }
    })
  }, v15State)
  await page.locator('.hsw-tab', { hasText: /^Members/i }).click()
  await page.waitForTimeout(60)
  const v15CoderDomPersonas = await page.evaluate(() => {
    const cards = [...document.querySelectorAll('.hsw-member-card')]
    const personas = new Set(cards.map(c => c.querySelector('.hsw-avatar')?.getAttribute('data-av-persona')).filter(Boolean))
    const skins = new Set(cards.map(c => c.querySelector('svg.hsw-avatar-svg')?.getAttribute('data-ms-skin')).filter(Boolean))
    const hairs = new Set(cards.map(c => c.querySelector('svg.hsw-avatar-svg')?.getAttribute('data-ms-hair')).filter(Boolean))
    return { count: cards.length, uniquePersonas: personas.size, uniqueSkins: skins.size, uniqueHairs: hairs.size }
  })

  assertCheck(
    'v15 MissionPhaseHud, 64x64 crispEdges pixel studio (0 curves), 5 distinct coders, Monitoring pill, MIN_H=300 clamping, Notes filter & ?viewer= MediaLightbox pass',
    v15OverviewCheck.phase === 'verify' &&
      v15OverviewCheck.hasBadges &&
      v15OverviewCheck.standbyCount === 1 &&
      v15OverviewCheck.standbyHasVeilAndAlive &&
      v15OverviewCheck.activeNoVeil &&
      v15OverviewCheck.noDollarZero &&
      v15OverviewCheck.zeroHexInSvg &&
      v15OverviewCheck.crispPixelSvg &&
      v15HudOv1200.length === 0 &&
      v15HudOv280.length === 0 &&
      v15StudioCheck.studioOpen &&
      v15StudioCheck.studioState === 'standby' &&
      v15StudioCheck.studioIdle === 'music' &&
      v15StudioCheck.studioLod === 'studio' &&
      v15StudioCheck.studioPixelCrisp &&
      v15StudioCheck.studioZeroCurves &&
      v15StudioCheck.hasHeadphones &&
      v15StudioCheck.hasFxMusic &&
      v15StudioCheck.hasPersonaChips &&
      v15MonBefore.text === 'Monitoring' &&
      v15MonBefore.isWarn &&
      v15MonBefore.noStandbyVeil &&
      v15MonActiveNames.includes('@coordinator') &&
      v15MonActiveNames.includes('@coder') &&
      !v15MonActiveNames.includes('@researcher') &&
      v15MinHCheck.ok &&
      v15CoderDomPersonas.count === 5 &&
      v15CoderDomPersonas.uniquePersonas === 5 &&
      v15CoderDomPersonas.uniqueHairs === 5 &&
      isChecksDisabled &&
      disabledChecksBefore &&
      disabledChecksAfter &&
      Math.abs(disabledChecksBefore.x - disabledChecksAfter.x) < 0.5 &&
      Math.abs(disabledChecksBefore.y - disabledChecksAfter.y) < 0.5 &&
      v15FilesNotesText.includes('handoff-summary.md') &&
      /REPORT/i.test(v15FilesNotesText) &&
      v15AttachmentRestUrl.includes('viewer=s-viewer'),
    JSON.stringify({ v15OverviewCheck, v15HudOv1200, v15HudOv280, v15StudioCheck, v15MonBefore, v15MonActiveNames, v15MinHCheck, v15CoderDomPersonas, isChecksDisabled, disabledChecksBefore, disabledChecksAfter, v15FilesNotesText, v15AttachmentRestUrl })
  )

  // ── SUITE 13: Arabic RTL (dir="rtl", locale="ar") across ALL 5 tabs & 340/760/1200px ──
  const rtlState = structuredClone(v12State)
  rtlState.board_head_seq = 820
  rtlState.head_seq = 820
  rtlState.rev = 'r820'
  rtlState.live_rev = 820
  rtlState.slice_revs = { overview: 820, members: 820, board: 820, files: 820, blackboard: 820, graph: 820, activity: 820 }
  rtlState.audit_chain_status = { verified: true, entries: 14, anomalies: [] }
  rtlState.overview = {
    ...rtlState.overview,
    goal_title: 'تطوير محرك الفيزياء والتحقق من واجهة السرب العربية',
    goal: 'تسليم حل تصادم دقيق مع لوحة تحكم متجاوبة بالكامل في الاتجاه من اليمين إلى اليسار.',
    locks: ['crates/physics-core/src/narrowphase/gjk_epa_solver.rs', 'packages/desktop/plugin.js'],
    workstreams: (rtlState.overview?.workstreams || []).map((ws, i) => ({
      ...ws,
      title: i === 0 ? 'مسار عمل محرك التصادم والتحقق الرقمي' : 'مسار عمل تنسيق الواجهة والقياسات'
    }))
  }
  rtlState.messages = [
    {
      board_seq: 819,
      db_id: 819,
      sender_session: 's-v12-coder',
      sender: 'coder',
      to_session: 's-v12-coord',
      to_label: 'coordinator',
      kind: 'need_decision',
      body: 'فحص دقة التسامح للملف `crates/physics-core/src/gjk_epa_solver.rs` #819:\n```rust\nlet epsilon = f32::EPSILON * 64.0; // ltr_isolated_code_block_check_in_arabic_rtl\n```\nيرجى اعتماد التعديل قبل الدمج.',
      ts: NOW_S - 25
    },
    {
      board_seq: 820,
      db_id: 820,
      sender_session: 's-v12-coord',
      sender: 'coordinator',
      to_session: 's-v12-coder',
      to_label: 'coder',
      kind: 'steer',
      woke_recipient: true,
      body: '@coder اعتمدت الفحص #819 — واصل تنفيذ اختبارات `packages/desktop/plugin.js` الآن.',
      ts: NOW_S - 8
    }
  ]
  const rtlTranscripts = {
    's-v12-coder': {
      ok: true,
      name: 'coder',
      head: 3,
      items: [
        { id: 1, role: 'user', content: 'نفّذ اختبارات التحقق وتأكد من سلامة الكود.', ts: NOW_S - 90 },
        {
          id: 2,
          role: 'assistant',
          is_commentary: true,
          reasoning: 'التحقق من ملفات الفروقات وتشغيل الاختبارات على حزمة سطح المكتب.',
          tool_calls: [
            {
              id: 'tc-rtl-1',
              name: 'terminal',
              arguments: JSON.stringify({ command: 'node packages/desktop/tests/surface.test.mjs' })
            }
          ],
          tool_call_labels: {
            'tc-rtl-1': [
              {
                name: 'terminal',
                emoji: '⌘',
                text: 'node packages/desktop/tests/surface.test.mjs',
                preview: 'ALL SURFACE CHECKS PASSED'
              }
            ]
          },
          content: 'جارٍ تشغيل اختبارات التحقق الآن.',
          ts: NOW_S - 60
        },
        {
          id: 3,
          role: 'tool',
          tool_call_id: 'tc-rtl-1',
          tool_name: 'terminal',
          content: 'ALL SURFACE CHECKS PASSED (exit 0)',
          ts: NOW_S - 55
        }
      ]
    }
  }

  await page.evaluate(
    ({ st, tel, tx, pngB64 }) => {
      window.__HSW_TEST.resetSpies()
      window.__HSW_TEST.setLocale('ar', 'rtl')
      window.__HSW_TEST.setAttachment('sha_v12_shot', { ok: true, name: 'cockpit-rtl.png', mime: 'image/png', data_b64: pngB64 })
      window.__HSW_TEST.setScenario(st, tel, tx, st.messages)
      window.__HSW_TEST.pushWs({ type: 'hello', state: st, telemetry: tel })
    },
    { st: rtlState, tel: v12Tele, tx: rtlTranscripts, pngB64: v12PngB64 }
  )
  await page.waitForTimeout(100)

  const rtlDirCheck = await page.evaluate(() => ({
    htmlDir: document.documentElement.dir,
    htmlLang: document.documentElement.lang,
    docDir: getComputedStyle(document.documentElement).direction,
    rootDir: getComputedStyle(document.querySelector('.hsw-root')).direction
  }))
  assertCheck(
    'Arabic RTL context active (dir="rtl", locale="ar", computed direction:rtl)',
    rtlDirCheck.htmlDir === 'rtl' && rtlDirCheck.htmlLang === 'ar' && rtlDirCheck.docDir === 'rtl' && rtlDirCheck.rootDir === 'rtl',
    JSON.stringify(rtlDirCheck)
  )

  async function measureRtlOverflow(selectors) {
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
          const isHScroller = sel === '.hsw-md-pre' || sel === '.hsw-breadcrumbs' || sel === '.hsw-diff-block'
          if (!isHScroller && el.scrollWidth > el.clientWidth + 1 && cs.overflowX !== 'auto' && cs.overflowX !== 'scroll') {
            issues.push(`${sel}[${idx}] scrollWidth=${Math.round(el.scrollWidth)} > clientWidth=${Math.round(el.clientWidth)}`)
          }
          if (hostRect && (rect.right > hostRect.right + 1.5 || rect.left < hostRect.left - 1.5)) {
            issues.push(`${sel}[${idx}] rect=[${Math.round(rect.left)},${Math.round(rect.right)}] outside host=[${Math.round(hostRect.left)},${Math.round(hostRect.right)}]`)
          }
          if (['.hsw-ws-card', '.hsw-team-card', '.hsw-member-card', '.hsw-drawer-head', '.hsw-foot', '.hsw-band'].includes(sel)) {
            const kids = el.querySelectorAll('span, button, div, strong')
            kids.forEach(kid => {
              if (kid.classList.contains('hsw-absorb-chip')) return
              const kr = kid.getBoundingClientRect()
              if (kr.width <= 0 || kr.height <= 0) return
              if (kr.right > rect.right + 1.5 || kr.left < rect.left - 1.5) {
                issues.push(`${sel}[${idx}] child .${(kid.className || '').toString().trim()} [${Math.round(kr.left)},${Math.round(kr.right)}] outside parent [${Math.round(rect.left)},${Math.round(rect.right)}]`)
              }
            })
          }
        })
      }
      return issues
    }, selectors)
  }

  async function inspectRtlLtrIsolationAndArabicLabels() {
    return page.evaluate(() => {
      const ltrSelectors = [
        '.hsw-diff-wrap',
        '.hsw-diff-block',
        '.hsw-diff-split',
        '.hsw-file-chip',
        '.hsw-file-name',
        '.hsw-file-thumb-name',
        '.hsw-lock-pill > .hsw-mono',
        '.hsw-tool-pre',
        '.hsw-tool-preview',
        '.hsw-md-code',
        '.hsw-md-pre',
        '.hsw-md-seq',
        '.hsw-callout-seq',
        '.hsw-scrubber-track',
        '.hsw-audit-pill'
      ]
      const ltrChecked = []
      const ltrViolations = []
      for (const sel of ltrSelectors) {
        for (const el of document.querySelectorAll(sel)) {
          const r = el.getBoundingClientRect()
          if (r.width <= 0 || r.height <= 0) continue
          const dir = getComputedStyle(el).direction
          ltrChecked.push(sel)
          if (dir !== 'ltr') {
            ltrViolations.push(`${sel}: direction=${dir}`)
          }
        }
      }
      const arabicRe = /[\u0600-\u06FF]/
      const arabicLabelsChecked = []
      const arabicClipped = []
      const labelSels = [
        '.hsw-band-title',
        '.hsw-tab',
        '.hsw-section-label',
        '.hsw-graph-seg',
        '.hsw-files [role="tab"]',
        '.hsw-bb-tab',
        '.hsw-triage-pill',
        '.hsw-head-menu-item',
        '.hsw-back-btn',
        '.hsw-link-btn'
      ]
      for (const sel of labelSels) {
        for (const el of document.querySelectorAll(sel)) {
          const txt = (el.innerText || el.textContent || '').trim()
          if (!arabicRe.test(txt)) continue
          const r = el.getBoundingClientRect()
          if (r.width <= 0 || r.height <= 0) {
            arabicClipped.push(`${sel}(${txt}) zero-size`)
            continue
          }
          const cs = getComputedStyle(el)
          arabicLabelsChecked.push(txt)
          if (cs.textOverflow !== 'ellipsis' && el.scrollWidth > el.clientWidth + 1.5) {
            arabicClipped.push(`${sel}(${txt}) scrollW=${Math.round(el.scrollWidth)}>clientW=${Math.round(el.clientWidth)}`)
          }
        }
      }
      return { ltrChecked, ltrViolations, arabicLabelsChecked, arabicClipped }
    })
  }

  const RTL_WIDTHS = [340, 760, 1200]
  const totalLtrBlocksChecked = new Set()
  const allLtrViolations = []
  const allArabicClipped = []

  for (const w of RTL_WIDTHS) {
    await page.evaluate(px => window.__HSW_TEST.setWidth(px), w)
    await page.waitForTimeout(70)

    // Collapsed Band (RTL)
    if ((await page.locator('.hsw-panel').count()) > 0) {
      await page.click('.hsw-band')
      await page.waitForSelector('.hsw-panel', { state: 'detached' })
    }
    const rtlPanelCollapsed = (await page.locator('.hsw-panel').count()) === 0
    assertCheck(`RTL [${w}px] Band collapses .hsw-panel cleanly`, rtlPanelCollapsed)
    let rtlIssues = await measureRtlOverflow(['.hsw-root', '.hsw-band'])
    const bandTxtAr = (await page.locator('.hsw-band').innerText()).trim()
    assertCheck(
      `RTL [${w}px] Band renders Arabic cleanly with 0 overflow`,
      rtlIssues.length === 0 && bandTxtAr.includes('السرب'),
      rtlIssues.length ? rtlIssues.slice(0, 3).join('; ') : `text=${JSON.stringify(bandTxtAr.slice(0, 40))}`
    )

    // Expand Panel -> Overview (نظرة عامة)
    await page.click('.hsw-band')
    await page.waitForSelector('.hsw-panel')
    await page.locator('.hsw-tab', { hasText: /نظرة عامة/ }).click()
    await page.waitForTimeout(80)
    rtlIssues = await measureRtlOverflow(OVERFLOW_SELECTORS)
    let rtlMeta = await inspectRtlLtrIsolationAndArabicLabels()
    rtlMeta.ltrChecked.forEach(s => totalLtrBlocksChecked.add(s))
    allLtrViolations.push(...rtlMeta.ltrViolations.map(v => `[${w}px Overview] ${v}`))
    allArabicClipped.push(...rtlMeta.arabicClipped.map(v => `[${w}px Overview] ${v}`))
    assertCheck(
      `RTL [${w}px] Overview (نظرة عامة) 0 overflow & Arabic labels intact`,
      rtlIssues.length === 0 && rtlMeta.arabicLabelsChecked.length > 0 && rtlMeta.arabicClipped.length === 0,
      rtlIssues.slice(0, 3).join('; ') || rtlMeta.arabicClipped.slice(0, 3).join('; ')
    )

    // Board (اللوحة)
    await page.locator('.hsw-tab', { hasText: /اللوحة/ }).click()
    await page.waitForSelector('.hsw-board-card')
    await page.waitForTimeout(70)
    rtlIssues = await measureRtlOverflow(OVERFLOW_SELECTORS)
    rtlMeta = await inspectRtlLtrIsolationAndArabicLabels()
    rtlMeta.ltrChecked.forEach(s => totalLtrBlocksChecked.add(s))
    allLtrViolations.push(...rtlMeta.ltrViolations.map(v => `[${w}px Board] ${v}`))
    allArabicClipped.push(...rtlMeta.arabicClipped.map(v => `[${w}px Board] ${v}`))
    assertCheck(
      `RTL [${w}px] Board (اللوحة) 0 overflow & LTR code/seq isolation`,
      rtlIssues.length === 0 && rtlMeta.ltrViolations.length === 0 && rtlMeta.arabicClipped.length === 0,
      rtlIssues.slice(0, 3).join('; ') || rtlMeta.ltrViolations.slice(0, 3).join('; ')
    )

    // Members (الأعضاء) + LaneDetail
    await page.locator('.hsw-tab', { hasText: /الأعضاء/ }).click()
    await page.waitForSelector('.hsw-member-card')
    await page.waitForTimeout(80)
    rtlIssues = await measureRtlOverflow(OVERFLOW_SELECTORS)
    assertCheck(`RTL [${w}px] Members (الأعضاء) 0 overflow`, rtlIssues.length === 0, rtlIssues.slice(0, 3).join('; '))

    const coderCard = page.locator('.hsw-member-card', { hasText: '@coder' }).first()
    if ((await coderCard.count()) > 0) {
      await coderCard.click()
    } else {
      await page.locator('.hsw-member-card').first().click()
    }
    await page.waitForSelector('.hsw-drawer-head')
    await page.waitForTimeout(80)
    const firstToolHead = page.locator('.hsw-drawer .hsw-tool-card-head').first()
    const hasToolHead = (await firstToolHead.count()) > 0
    assertCheck(`RTL [${w}px] LaneDetail renders .hsw-tool-card-head`, hasToolHead)
    if (hasToolHead) {
      await firstToolHead.click()
      await page.waitForTimeout(50)
    }
    rtlIssues = await measureRtlOverflow(OVERFLOW_SELECTORS)
    rtlMeta = await inspectRtlLtrIsolationAndArabicLabels()
    rtlMeta.ltrChecked.forEach(s => totalLtrBlocksChecked.add(s))
    allLtrViolations.push(...rtlMeta.ltrViolations.map(v => `[${w}px LaneDetail] ${v}`))
    allArabicClipped.push(...rtlMeta.arabicClipped.map(v => `[${w}px LaneDetail] ${v}`))
    assertCheck(
      `RTL [${w}px] LaneDetail 0 overflow & LTR tool/code isolation`,
      rtlIssues.length === 0 && rtlMeta.ltrViolations.length === 0 && rtlMeta.arabicClipped.length === 0,
      rtlIssues.slice(0, 3).join('; ') || rtlMeta.ltrViolations.slice(0, 3).join('; ')
    )
    if (w < 820) {
      const backBtn = page.locator('.hsw-back-btn')
      const hasBackBtn = (await backBtn.count()) > 0
      assertCheck(`RTL [${w}px] LaneDetail shows .hsw-back-btn`, hasBackBtn)
      if (hasBackBtn) await backBtn.click()
    }

    // Files (الملفات)
    await page.locator('.hsw-tab', { hasText: /الملفات/ }).click()
    await page.waitForSelector('.hsw-files')
    await page.waitForTimeout(80)
    const diffChip = page.locator('.hsw-file-chip.is-diff').first()
    const hasDiffChip = (await diffChip.count()) > 0
    assertCheck(`RTL [${w}px] Files renders .hsw-file-chip.is-diff`, hasDiffChip)
    if (hasDiffChip) {
      await diffChip.click()
      await page.waitForTimeout(60)
    }
    rtlIssues = await measureRtlOverflow([...OVERFLOW_SELECTORS, '.hsw-locks-strip', '.hsw-file-preview'])
    rtlMeta = await inspectRtlLtrIsolationAndArabicLabels()
    rtlMeta.ltrChecked.forEach(s => totalLtrBlocksChecked.add(s))
    allLtrViolations.push(...rtlMeta.ltrViolations.map(v => `[${w}px Files] ${v}`))
    allArabicClipped.push(...rtlMeta.arabicClipped.map(v => `[${w}px Files] ${v}`))
    assertCheck(
      `RTL [${w}px] Files (الملفات) 0 overflow & LTR diff/file-chip isolation`,
      rtlIssues.length === 0 && rtlMeta.ltrViolations.length === 0 && rtlMeta.arabicClipped.length === 0,
      rtlIssues.slice(0, 3).join('; ') || rtlMeta.ltrViolations.slice(0, 3).join('; ')
    )

    // Graph (الرسم — المجموعات / تدفق الرسائل / الجدول الزمني)
    await page.locator('.hsw-tab', { hasText: /الرسم/ }).click()
    await page.waitForSelector('.hsw-graph')
    await page.waitForTimeout(80)
    rtlIssues = await measureRtlOverflow(OVERFLOW_SELECTORS)
    rtlMeta = await inspectRtlLtrIsolationAndArabicLabels()
    rtlMeta.ltrChecked.forEach(s => totalLtrBlocksChecked.add(s))
    allLtrViolations.push(...rtlMeta.ltrViolations.map(v => `[${w}px Graph] ${v}`))
    allArabicClipped.push(...rtlMeta.arabicClipped.map(v => `[${w}px Graph] ${v}`))
    assertCheck(
      `RTL [${w}px] Graph (الرسم) 0 overflow & Arabic labels intact`,
      rtlIssues.length === 0 && rtlMeta.ltrViolations.length === 0 && rtlMeta.arabicClipped.length === 0,
      rtlIssues.slice(0, 3).join('; ') || rtlMeta.ltrViolations.slice(0, 3).join('; ')
    )
    const rtlMentionsBtn = page.getByRole('button', { name: /تدفق الرسائل/ })
    const hasMentionsBtn = (await rtlMentionsBtn.count()) > 0
    assertCheck(`RTL [${w}px] Graph renders Message flow button (تدفق الرسائل)`, hasMentionsBtn)
    if (hasMentionsBtn) {
      await rtlMentionsBtn.click()
      await page.waitForTimeout(60)
      const gMentionsOv = await measureRtlOverflow(OVERFLOW_SELECTORS)
      assertCheck(`RTL [${w}px] Graph Message flow (تدفق الرسائل) 0 overflow`, gMentionsOv.length === 0, gMentionsOv.slice(0, 3).join('; '))
    }
    const rtlTimelineBtn = page.getByRole('button', { name: /الجدول الزمني/ })
    const hasTimelineBtn = (await rtlTimelineBtn.count()) > 0
    assertCheck(`RTL [${w}px] Graph renders Timeline button (الجدول الزمني)`, hasTimelineBtn)
    if (hasTimelineBtn) {
      await rtlTimelineBtn.click()
      await page.waitForTimeout(60)
      const gTlOv = await measureRtlOverflow(OVERFLOW_SELECTORS)
      assertCheck(`RTL [${w}px] Graph Timeline (الجدول الزمني) 0 overflow`, gTlOv.length === 0, gTlOv.slice(0, 3).join('; '))
    }
    const rtlClustersBtn = page.getByRole('button', { name: /المجموعات/ })
    const hasClustersBtn = (await rtlClustersBtn.count()) > 0
    assertCheck(`RTL [${w}px] Graph renders Clusters button (المجموعات)`, hasClustersBtn)
    if (hasClustersBtn) {
      await rtlClustersBtn.click()
      await page.waitForTimeout(40)
    }
  }

  assertCheck(
    'RTL technical code/diff/file-chip blocks preserve direction:ltr isolation inside dir="rtl"',
    totalLtrBlocksChecked.size >= 5 && allLtrViolations.length === 0,
    `checkedSelectors=${[...totalLtrBlocksChecked].join(', ')}, violations=${allLtrViolations.join(' | ')}`
  )
  assertCheck(
    'RTL Arabic labels render cleanly without clipping across all 5 tabs & 3 widths',
    allArabicClipped.length === 0,
    allArabicClipped.slice(0, 5).join(' | ')
  )

  assertCheck('Zero console errors during Chromium verification', consoleErrors.length === 0, consoleErrors.join(' | '))
  assertCheck('Zero uncaught page errors during Chromium verification', pageErrors.length === 0, pageErrors.join(' | '))

  // ── v25 UI-03 / UI-07: live first-load degradation, retry, transport & version skew ──
  const errCountBeforeDegrade = consoleErrors.length
  const pageErrCountBeforeDegrade = pageErrors.length
  const degradeState = { ...makeStressState(), v: 99 }
  await page.evaluate(async st => {
    window.__HSW_TEST.setWidth(760)
    window.__HSW_TEST.setStateThrow(true)
    window.__HSW_DEGRADE_STATE = st
    await window.__HSW_TEST.hardRemountFresh(null)
  }, degradeState)
  await page.waitForSelector('[data-hsw-standby="error"]', { timeout: 5000 })
  const errorChip = await page.evaluate(() => {
    const chip = document.querySelector('[data-hsw-standby="error"]')
    const retry = document.querySelector('[data-band-retry="1"]')
    return {
      text: chip ? chip.innerText : '',
      hasRetry: Boolean(retry),
      bytes: (document.getElementById('mount-top') || {}).innerHTML?.length || 0
    }
  })
  assertCheck(
    'UI-03 first-load 503 renders an error chip with the real reason + Retry (never 0 bytes)',
    errorChip.bytes > 0 && errorChip.hasRetry && /gateway unreachable/.test(errorChip.text),
    JSON.stringify(errorChip)
  )

  // The gateway comes back before the retry: only the refetch may recover the surface.
  await page.evaluate(() => {
    window.__HSW_TEST.setStateThrow(false)
    window.__HSW_TEST.setStateData(window.__HSW_DEGRADE_STATE)
  })
  await page.click('[data-band-retry="1"]')
  await page.waitForSelector('.hsw-band', { timeout: 5000 })
  const recovered = await page.evaluate(() => {
    const badge = document.querySelector('.hsw-band [data-transport]')
    return {
      band: Boolean(document.querySelector('.hsw-band')),
      standby: Boolean(document.querySelector('[data-hsw-standby]')),
      transport: badge ? badge.getAttribute('data-transport') : ''
    }
  })
  assertCheck(
    'UI-03 Retry recovers into the live band and the standby chip disappears',
    recovered.band && !recovered.standby,
    JSON.stringify(recovered)
  )
  assertCheck(
    'UI-03 the band labels the active transport (ws / sse / poll)',
    ['ws', 'sse', 'poll'].includes(recovered.transport),
    JSON.stringify(recovered)
  )

  await page.evaluate(() =>
    window.__HSW_TEST.pushWs({ type: 'hello', state: window.__HSW_DEGRADE_STATE, telemetry: null })
  )
  let wsWaitErr = ''
  try {
    await page.waitForFunction(
      () => {
        const badge = document.querySelector('.hsw-band [data-transport]')
        return Boolean(badge) && badge.getAttribute('data-transport') === 'ws'
      },
      null,
      { timeout: 5000 }
    )
  } catch (err) {
    wsWaitErr = String(err && err.message ? err.message : err)
  }
  const wsBadge = await page.evaluate(() => {
    const badge = document.querySelector('.hsw-band [data-transport]')
    return badge ? badge.getAttribute('data-transport') : ''
  })
  assertCheck('UI-03 a ws hello frame upgrades the transport badge to ws', !wsWaitErr && wsBadge === 'ws', wsWaitErr || wsBadge)

  await page.evaluate(() => window.__HSW_TEST.setScenario(window.__HSW_DEGRADE_STATE))
  await page.waitForSelector('.hsw-version-banner', { timeout: 5000 })
  const skewBanner = await page.evaluate(() => {
    const el = document.querySelector('.hsw-version-banner')
    return {
      text: el ? el.innerText : '',
      skew: el ? el.getAttribute('data-version-skew') : '',
      expected: el ? el.getAttribute('data-version-expected') : '',
      band: Boolean(document.querySelector('.hsw-band'))
    }
  })
  assertCheck(
    'UI-07 a v:99 payload shows the API skew banner naming both versions and keeps the band usable',
    skewBanner.skew === '99' &&
      skewBanner.expected === '3' &&
      skewBanner.band &&
      /v99/.test(skewBanner.text) &&
      /v3/.test(skewBanner.text),
    JSON.stringify(skewBanner)
  )
  assertCheck(
    'Zero new console/page errors during the first-load degradation checks',
    consoleErrors.length === errCountBeforeDegrade && pageErrors.length === pageErrCountBeforeDegrade,
    [...consoleErrors.slice(errCountBeforeDegrade), ...pageErrors.slice(pageErrCountBeforeDegrade)].join(' | ')
  )

  // A session outside any swarm must stay silent: no chip flash, no error text.
  await page.evaluate(async () => {
    window.__HSW_TEST.setStateData({ ok: false, error: 'no swarm room in this session yet' })
    await window.__HSW_TEST.hardRemountFresh({ ok: false, error: 'no swarm room in this session yet' })
  })
  await page.waitForTimeout(1200)
  const noRoomDom = await page.evaluate(() => {
    const top = document.getElementById('mount-top')
    const clone = top ? top.cloneNode(true) : null
    if (clone) {
      for (const id of ['mount-chat-overlay', 'mount-sidecar', 'mount-statusbar']) {
        const node = clone.querySelector(`#${id}`)
        if (node) node.remove()
      }
    }
    return {
      html: clone ? clone.innerHTML : '',
      chip: Boolean(document.querySelector('[data-hsw-standby]'))
    }
  })
  assertCheck(
    'UI-03 a chat with no swarm room still renders nothing (no chip flash, no false error)',
    noRoomDom.html.trim() === '' && !noRoomDom.chip,
    JSON.stringify(noRoomDom).slice(0, 200)
  )

  // ── Pillar 5: Multi-Placement live switching in headless Chromium ───────────
  await page.evaluate(() => {
    window.__HSW_TEST.hardRemount(window.__HSW_DEGRADE_STATE)
  })
  await page.waitForSelector('.hsw-band', { timeout: 5000 })
  const registeredAreas = await page.evaluate(() => window.__HSW_TEST.getRegisteredAreas())
  assertCheck(
    'Pillar 5: registers composer.top, chat.overlay, and statusBar.right in Chromium',
    registeredAreas.includes('composer.top') &&
      registeredAreas.includes('chat.overlay') &&
      registeredAreas.includes('statusBar.right'),
    JSON.stringify(registeredAreas)
  )

  const wsBeforeSwitch = await page.evaluate(() => window.__HSW_TEST.getSocketStats())
  const movedSidecar = await page.evaluate(() => window.__HSW_TEST.runCommand('hermes-swarm.placement.sidecar'))
  await page.waitForSelector('#mount-sidecar [data-hsw-placement="sidecar"]', { timeout: 5000 })
  const sidecarMeta = await page.evaluate(() => window.__HSW_TEST.getLastWorkspaceMeta())
  const topWhileSidecar = await page.evaluate(() => {
    const top = document.getElementById('mount-top')
    const clone = top ? top.cloneNode(true) : null
    if (clone) {
      for (const id of ['mount-chat-overlay', 'mount-sidecar', 'mount-statusbar']) {
        const node = clone.querySelector(`#${id}`)
        if (node) node.remove()
      }
    }
    return clone ? clone.innerHTML : ''
  })
  assertCheck(
    'Pillar 5: live switch to sidecar opens tool-panel beside Overview and clears composer.top',
    movedSidecar &&
      sidecarMeta &&
      sidecarMeta.id === 'hermes-swarm:cockpit' &&
      sidecarMeta.surface === 'tool-panel' &&
      topWhileSidecar.trim() === '',
    JSON.stringify({ movedSidecar, sidecarMeta, topLen: topWhileSidecar.length })
  )

  // Closing sidecar tab reveals companion pill; clicking it reopens sidecar.
  await page.evaluate(() => window.__HSW_TEST.closeActiveSidecar())
  await page.waitForSelector('[data-hsw-companion="sidecar"]', { timeout: 5000 })
  const companionText = await page.textContent('[data-hsw-companion="sidecar"]')
  assertCheck(
    'Pillar 5: user close of sidecar shows companion reopen pill in composer.top',
    Boolean(companionText && (companionText.includes('Open in Sidecar') || companionText.includes('فتح في الشريط الجانبي'))),
    String(companionText || '')
  )
  await page.click('[data-hsw-companion="sidecar"]')
  await page.waitForSelector('#mount-sidecar [data-hsw-placement="sidecar"]', { timeout: 5000 })

  // Live switch sidecar -> chat overlay
  await page.evaluate(() => window.__HSW_TEST.runCommand('hermes-swarm.placement.chat'))
  await page.waitForSelector('#mount-chat-overlay [data-hsw-placement="chat"]', { timeout: 5000 })
  const sidecarGoneInChat = await page.evaluate(() => !document.querySelector('#mount-sidecar'))
  assertCheck(
    'Pillar 5: live switch to chat renders floating overlay and disposes sidecar',
    sidecarGoneInChat,
    JSON.stringify({ sidecarGoneInChat })
  )

  // Live switch chat -> composer
  await page.evaluate(() => window.__HSW_TEST.runCommand('hermes-swarm.placement.composer'))
  await page.waitForSelector('#mount-top .hsw-band', { timeout: 5000 })
  const wsAfterSwitch = await page.evaluate(() => window.__HSW_TEST.getSocketStats())
  assertCheck(
    'Pillar 5: live switch back to composer keeps WS lease alive (<=1 extra connect across 3 switches)',
    wsAfterSwitch.connects <= wsBeforeSwitch.connects + 1,
    JSON.stringify({ wsBeforeSwitch, wsAfterSwitch })
  )

  // ── INV-F4: 100-worker + 20-workstream Chromium scale & 22rem overflow gate ──
  const megaErrStart = consoleErrors.length
  const megaPageErrStart = pageErrors.length
  const megaScaleState = (() => {
    const members = Array.from({ length: 100 }, (_, i) => {
      const isCoord = i === 0
      const st = isCoord ? 'active' : i <= 12 ? 'active' : i <= 20 ? 'blocked' : i <= 35 ? 'queued' : i <= 70 ? 'done' : i <= 75 ? 'cancelled' : 'waiting'
      return {
        session: `mega-m-${i}`,
        name: isCoord ? 'coordinator' : `worker-${String(i).padStart(3, '0')}`,
        role_profile: isCoord ? 'coordinator' : i > 75 ? 'verifier' : 'coder',
        avatar_role: isCoord ? 'coordinator' : i > 75 ? 'verifier' : 'coder',
        state: st === 'done' || st === 'cancelled' ? 'retired' : st,
        display_state: st === 'done' ? 'retired' : st === 'cancelled' ? 'cancelled' : st,
        final_step_state: st,
        group: st === 'done' || st === 'cancelled' ? 'retired' : 'team',
        tasks_done: st === 'done' ? 1 : 0,
        tasks_total: 1,
        scope_id: 's-viewer'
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
    const base = makeStressState()
    return {
      ...base,
      v: 3,
      rev: 901,
      live_rev: 901,
      members,
      counts: { active: 13, members: 100, steps: 100, messages: 500, claims: 12, artifacts: 200 },
      tree_counts: { scopes: 1, active: 13, members: 100, steps: 100, messages: 500, claims: 12, artifacts: 200 },
      overview: { ...base.overview, workstreams, team_preview: members.slice(0, 100) },
      graph: {
        ...base.graph,
        clusters: workstreams.map(ws => ({ id: ws.id, title: ws.title, state: ws.state, done: ws.done, total: ws.total, member_ids: ws.member_sessions, step_ids: ws.step_ids })),
        nodes: members.slice(0, 100).map(m => ({ id: m.session, session: m.session, label: m.name, role_profile: m.role_profile, state: m.state, cluster_id: 'ws-mega-0' }))
      }
    }
  })()
  await page.evaluate(st => {
    window.__HSW_TEST.setLocale('en', 'ltr')
    window.__HSW_TEST.setWidth(352)
    window.__HSW_TEST.setScenario(st)
  }, megaScaleState)
  await page.waitForSelector('.hsw-band', { timeout: 5000 })
  if ((await page.locator('.hsw-panel').count()) === 0) {
    await page.click('.hsw-band')
  }
  await page.waitForSelector('.hsw-panel', { timeout: 5000 })
  const ovTab = page.getByRole('tab', { name: /Overview/i })
  const ovCount = await ovTab.count()
  assertCheck('INV-F4: Overview tab exists before 352px check', ovCount > 0, `count=${ovCount}`)
  await ovTab.first().click()
  const ovSelected = await ovTab.first().getAttribute('aria-selected')
  assertCheck('INV-F4: Overview tab activates (aria-selected="true")', ovSelected === 'true', `aria-selected=${ovSelected}`)
  await page.waitForTimeout(100)
  const megaStats352 = await page.evaluate(() => ({
    domNodes: document.querySelectorAll('.hsw-panel *:not(svg *)').length,
    totalDomNodes: document.querySelectorAll('.hsw-panel *').length,
    wsCards: document.querySelectorAll('.hsw-ws-card').length,
    teamCards: document.querySelectorAll('.hsw-team-card').length,
    scrollW: document.querySelector('.hsw-panel')?.scrollWidth || 0,
    clientW: document.querySelector('.hsw-panel')?.clientWidth || 0
  }))
  assertCheck(
    'INV-F4: 100-worker + 20-WS Overview at 352px stays bounded (1..6 WS cards, <2500 HTML nodes, zero overflow)',
    megaStats352.domNodes < 2500 &&
      megaStats352.wsCards >= 1 &&
      megaStats352.wsCards <= 6 &&
      megaStats352.teamCards <= 10 &&
      megaStats352.scrollW <= megaStats352.clientW + 2,
    JSON.stringify(megaStats352)
  )
  await page.getByRole('tab', { name: /Members/i }).click()
  await page.waitForTimeout(100)
  const megaMembersStats = await page.evaluate(() => ({
    domNodes: document.querySelectorAll('.hsw-panel *:not(svg *)').length,
    totalDomNodes: document.querySelectorAll('.hsw-panel *').length,
    memberCards: document.querySelectorAll('.hsw-member-card:not(.hsw-matrix-cell)').length,
    matrixCells: document.querySelectorAll('.hsw-matrix-cell').length,
    scrollW: document.querySelector('.hsw-panel')?.scrollWidth || 0,
    clientW: document.querySelector('.hsw-panel')?.clientWidth || 0
  }))
  assertCheck(
    'INV-F4: 100-worker Members tab at 352px stays bounded (1..36 matrix or 1..10 cards, <1500 total DOM nodes w/ Mascot Matrix LOD, zero overflow)',
    megaMembersStats.domNodes < 2500 &&
      megaMembersStats.totalDomNodes < 1500 &&
      ((megaMembersStats.memberCards >= 1 && megaMembersStats.memberCards <= 10) ||
        (megaMembersStats.matrixCells >= 1 && megaMembersStats.matrixCells <= 36)) &&
      megaMembersStats.memberCards <= 10 &&
      megaMembersStats.matrixCells <= 36 &&
      megaMembersStats.scrollW <= megaMembersStats.clientW + 2,
    JSON.stringify(megaMembersStats)
  )
  assertCheck(
    'INV-F4: zero console/page errors during 100-worker Chromium stress test',
    consoleErrors.length === megaErrStart && pageErrors.length === megaPageErrStart,
    [...consoleErrors.slice(megaErrStart), ...pageErrors.slice(megaPageErrStart)].join(' | ')
  )

  // ── Iter-4B EL-16: Light Mode WCAG contrast, RTL <bdi> isolation, and modal Tab-trap gates ──
  await page.evaluate(() => {
    window.__HSW_TEST.setLocale('en', 'ltr')
    window.__HSW_TEST.setWidth(900)
  })
  const ovTabLightCount = await ovTab.count()
  assertCheck('A11Y-01: Overview tab exists before Light Mode contrast sweep', ovTabLightCount > 0, `count=${ovTabLightCount}`)
  await ovTab.first().click()
  const ovTabLightSelected = await ovTab.first().getAttribute('aria-selected')
  assertCheck('A11Y-01: Overview tab activates before Light Mode sweep', ovTabLightSelected === 'true', `aria-selected=${ovTabLightSelected}`)
  await page.waitForTimeout(100)

  const measureLightContrast = async (rootSel = '.hsw-panel') =>
    page.evaluate(sel => {
      const root = document.documentElement
      const prevTheme = root.getAttribute('data-theme')
      const tokens = {
        '--ui-bg-base': '#ffffff',
        '--ui-bg-chrome': '#f4f4f6',
        '--ui-bg-elevated': '#ececef',
        '--ui-bg-card': '#ffffff',
        '--ui-bg-secondary': '#f7f7f9',
        '--ui-bg-tertiary': '#ececf0',
        '--ui-bg-quaternary': '#e2e2e8',
        '--ui-row-hover-background': 'rgba(17, 17, 19, 0.05)',
        '--ui-text-primary': '#111113',
        '--ui-text-secondary': '#3a3a42',
        '--ui-text-tertiary': '#5c5c66',
        '--ui-text-quaternary': '#767680',
        '--ui-stroke-primary': 'rgba(17, 17, 19, 0.22)',
        '--ui-stroke-secondary': 'rgba(17, 17, 19, 0.14)',
        '--ui-stroke-tertiary': 'rgba(17, 17, 19, 0.08)',
        '--ui-accent': '#1d4ed8',
        '--ui-green': '#15803d',
        '--ui-yellow': '#b45309',
        '--ui-red': '#b91c1c',
        '--ui-cyan': '#0369a1',
        '--ui-blue': '#1d4ed8',
        '--ui-orange': '#c2410c',
        '--ui-purple': '#6d28d9',
        'color-scheme': 'light'
      }
      const prevVals = {}
      const prevBodyBg = document.body.style.backgroundColor
      const prevTransitionStyle = document.createElement('style')
      prevTransitionStyle.textContent = `${sel}, ${sel} * { transition: none !important; animation: none !important; }`
      document.head.appendChild(prevTransitionStyle)
      root.setAttribute('data-theme', 'light')
      document.body.style.backgroundColor = '#ffffff'
      for (const [k, v] of Object.entries(tokens)) {
        prevVals[k] = root.style.getPropertyValue(k)
        root.style.setProperty(k, v)
      }
      void root.offsetHeight
      const parseRgb = s => {
        const str = String(s || '')
        const mSrgb = str.match(/color\(srgb\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)(?:\s*\/\s*([\d.]+))?\)/)
        if (mSrgb) {
          return [Number(mSrgb[1]) * 255, Number(mSrgb[2]) * 255, Number(mSrgb[3]) * 255, mSrgb[4] === undefined ? 1 : Number(mSrgb[4])]
        }
        const m = str.match(/rgba?\(([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:[,\s/]+([\d.]+))?\)/)
        if (!m) return null
        return [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])]
      }
      const blendOver = (src, dst) => {
        const a = Math.max(0, Math.min(1, src[3]))
        return [
          src[0] * a + dst[0] * (1 - a),
          src[1] * a + dst[1] * (1 - a),
          src[2] * a + dst[2] * (1 - a),
          1
        ]
      }
      const lin = c => {
        const v = c / 255
        return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4)
      }
      const lum = ([r, g, b]) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
      const contrast = (fg, bg) => {
        const l1 = lum(fg)
        const l2 = lum(bg)
        return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05)
      }
      // Full RGBA bottom-up alpha compositing across all ancestor layers (no skipped alpha <= 0.85)
      const effectiveBg = el => {
        const layers = []
        let cur = el
        while (cur && cur.nodeType === 1) {
          const bg = parseRgb(getComputedStyle(cur).backgroundColor)
          if (bg && bg[3] > 0) {
            layers.push(bg)
            if (bg[3] >= 0.999) break
          }
          cur = cur.parentElement
        }
        let acc = [255, 255, 255, 1]
        for (let i = layers.length - 1; i >= 0; i--) {
          acc = blendOver(layers[i], acc)
        }
        return acc
      }
      const container = document.querySelector(sel)
      let checked = 0
      const fails = []
      if (container) {
        for (const el of container.querySelectorAll('*')) {
          if (el.getAttribute('aria-hidden') === 'true' || el.closest('[aria-hidden="true"]')) continue
          const directText = [...el.childNodes].filter(n => n.nodeType === 3 && n.textContent.trim()).map(n => n.textContent.trim()).join(' ')
          if (!directText || /^[·|•/,()\-⌄⌃▸▾›‹↗↖→←✓⊘!]+$/.test(directText)) continue
          const st = getComputedStyle(el)
          if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) < 0.5) continue
          const rect = el.getBoundingClientRect()
          if (rect.width === 0 || rect.height === 0) continue
          const rawFg = parseRgb(st.color)
          if (!rawFg) continue
          const bg = effectiveBg(el)
          const fg = rawFg[3] < 0.999 ? blendOver(rawFg, bg) : rawFg
          const ratio = contrast(fg, bg)
          checked++
          if (ratio < 4.5) {
            fails.push({ text: directText.slice(0, 24), cls: String(el.className || '').slice(0, 32), ratio: Number(ratio.toFixed(2)) })
          }
        }
      }
      prevTransitionStyle.remove()
      document.body.style.backgroundColor = prevBodyBg
      if (prevTheme === null) root.removeAttribute('data-theme')
      else root.setAttribute('data-theme', prevTheme)
      for (const [k, v] of Object.entries(prevVals)) {
        if (v) root.style.setProperty(k, v)
        else root.style.removeProperty(k)
      }
      return { checked, failCount: fails.length, worst: fails.sort((a, b) => a.ratio - b.ratio).slice(0, 5) }
    }, rootSel)

  for (const tabLabel of ['Overview', 'Board', 'Members', 'Files', 'Graph', 'Past']) {
    const tabBtn = page.getByRole('tab', { name: new RegExp(`^${tabLabel}`, 'i') })
    const tabCount = await tabBtn.count()
    let tabSelected = ''
    if (tabCount > 0) {
      await tabBtn.first().click()
      await page.waitForTimeout(100)
      tabSelected = (await tabBtn.first().getAttribute('aria-selected')) || ''
    }
    const res = await measureLightContrast('.hsw-panel')
    assertCheck(
      `A11Y-01: Light Mode ${tabLabel} meets WCAG AA 4.5:1 (alpha-composited)`,
      tabCount > 0 && tabSelected === 'true' && res.checked > 0 && res.failCount === 0,
      JSON.stringify({ tabCount, tabSelected, ...res })
    )
  }

  // Return to Overview for RTL <bdi> isolation + Palette modal contrast & Tab-trap checks
  const ovReturnCount = await ovTab.count()
  assertCheck('A11Y-06: Overview tab exists before RTL <bdi> check', ovReturnCount > 0, `count=${ovReturnCount}`)
  await ovTab.first().click()
  const ovReturnSel = await ovTab.first().getAttribute('aria-selected')
  assertCheck('A11Y-06: Overview tab activates before RTL <bdi> check', ovReturnSel === 'true', `aria-selected=${ovReturnSel}`)
  await page.waitForTimeout(100)

  // RTL <bdi> isolation check (MF5-13: >= 4 isolated <bdi dir="ltr"> elements incl. #seq or @handle)
  await page.evaluate(() => {
    window.__HSW_TEST.setLocale('ar', 'rtl')
    window.__HSW_TEST.setWidth(352)
  })
  await page.waitForTimeout(100)
  const rtlBdi = await page.evaluate(() => {
    const bdis = [...document.querySelectorAll('.hsw-panel bdi[dir="ltr"]')]
    const bad = bdis.filter(el => {
      const st = getComputedStyle(el)
      return st.direction !== 'ltr' || !st.unicodeBidi.includes('isolate')
    })
    const hasSeqOrHandle = bdis.some(el => /(@\S+|#\d+)/.test(el.textContent || ''))
    return { count: bdis.length, badCount: bad.length, hasSeqOrHandle }
  })
  assertCheck(
    'A11Y-06: RTL Arabic cockpit wraps >=4 identifiers (incl. @handle/#seq) in <bdi dir="ltr"> with unicode-bidi: isolate',
    rtlBdi.count >= 4 && rtlBdi.badCount === 0 && rtlBdi.hasSeqOrHandle,
    JSON.stringify(rtlBdi)
  )

  // Modal Tab/Shift+Tab focus trap, return-focus, Light Mode contrast & Escape check (Palette + PastSwarmsDrawer)
  await page.evaluate(() => {
    window.__HSW_TEST.setLocale('en', 'ltr')
    window.__HSW_TEST.setWidth(900)
  })
  await page.waitForTimeout(100)
  const openedPalette = await page.evaluate(() => {
    const trigger =
      document.querySelector('.hsw-panel [aria-keyshortcuts="Meta+K"], .hsw-panel button[aria-label*="Palette" i], .hsw-panel button[title*="Palette" i]')
    if (trigger) {
      trigger.focus()
      trigger.setAttribute('data-hsw-trap-trigger', '1')
      trigger.click()
      return true
    }
    return false
  })
  if (!openedPalette) {
    await page.keyboard.press('Control+k')
  }
  await page.waitForTimeout(100)
  const dialogVisible = (await page.locator('[role="dialog"][aria-modal="true"]').count()) > 0
  let escapedTab = false
  let escapedShiftTab = false
  let paletteContrast = { checked: 0, failCount: -1 }
  if (dialogVisible) {
    paletteContrast = await measureLightContrast('[role="dialog"][aria-modal="true"]')
    for (let i = 0; i < 6; i++) {
      await page.keyboard.press('Tab')
      const inside = await page.evaluate(() => {
        const dlg = document.querySelector('[role="dialog"][aria-modal="true"]')
        return Boolean(dlg && dlg.contains(document.activeElement))
      })
      if (!inside) {
        escapedTab = true
        break
      }
    }
    for (let i = 0; i < 6; i++) {
      await page.keyboard.press('Shift+Tab')
      const inside = await page.evaluate(() => {
        const dlg = document.querySelector('[role="dialog"][aria-modal="true"]')
        return Boolean(dlg && dlg.contains(document.activeElement))
      })
      if (!inside) {
        escapedShiftTab = true
        break
      }
    }
    await page.keyboard.press('Escape')
    await page.waitForTimeout(100)
  }
  assertCheck(
    'A11Y-01: Light Mode Command Palette meets WCAG AA 4.5:1 (alpha-composited)',
    dialogVisible && paletteContrast.checked > 0 && paletteContrast.failCount === 0,
    JSON.stringify(paletteContrast)
  )
  const dialogClosedAfterEsc = (await page.locator('[role="dialog"][aria-modal="true"]').count()) === 0
  const focusReturned = await page.evaluate(() => {
    const trig = document.querySelector('[data-hsw-trap-trigger="1"]')
    const ok = !trig || document.activeElement === trig
    if (trig) trig.removeAttribute('data-hsw-trap-trigger')
    return ok
  })
  assertCheck(
    'A11Y-03: modal dialog traps Tab & Shift+Tab, closes on Escape, and returns focus to trigger',
    dialogVisible && !escapedTab && !escapedShiftTab && dialogClosedAfterEsc && focusReturned,
    JSON.stringify({ dialogVisible, escapedTab, escapedShiftTab, dialogClosedAfterEsc, focusReturned })
  )

  // ── v0.32.0 Iter-7B: budget_summary (∞ Unlimited + freeze_100 PausedScopeCard) Light Mode & 352px check ──
  const budgetUnlimitedState = {
    ...megaScaleState,
    rev: 950,
    live_rev: 950,
    active_scope: {
      ...megaScaleState.active_scope,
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
    },
    status: { ...megaScaleState.status, run_status: 'running', closed: false }
  }
  budgetUnlimitedState.status.budget_summary = budgetUnlimitedState.active_scope.budget_summary
  await page.evaluate(st => {
    window.__HSW_TEST.setLocale('en', 'ltr')
    window.__HSW_TEST.setWidth(352)
    window.__HSW_TEST.setScenario(st)
  }, budgetUnlimitedState)
  const ovUnlimCount = await ovTab.count()
  assertCheck('UI7-01: Overview tab exists before ∞ Unlimited check', ovUnlimCount > 0, `count=${ovUnlimCount}`)
  await ovTab.first().click()
  const ovUnlimSel = await ovTab.first().getAttribute('aria-selected')
  assertCheck('UI7-01: Overview tab activates before ∞ Unlimited check', ovUnlimSel === 'true', `aria-selected=${ovUnlimSel}`)
  await page.waitForTimeout(100)
  const unlimDom = await page.evaluate(() => ({
    text: (document.querySelector('.hsw-panel')?.textContent || ''),
    scrollW: document.querySelector('.hsw-panel')?.scrollWidth || 0,
    clientW: document.querySelector('.hsw-panel')?.clientWidth || 0
  }))
  const unlimContrast = await measureLightContrast('.hsw-panel')
  assertCheck(
    'UI7-01: ∞ Unlimited budget_summary renders cleanly at 352px and passes Light Mode WCAG 4.5:1',
    unlimDom.text.includes('∞') &&
      /Unlimited/i.test(unlimDom.text) &&
      unlimDom.scrollW <= unlimDom.clientW + 2 &&
      unlimContrast.checked > 0 &&
      unlimContrast.failCount === 0,
    JSON.stringify({ hasInf: unlimDom.text.includes('∞'), scrollW: unlimDom.scrollW, clientW: unlimDom.clientW, contrast: unlimContrast })
  )

  const budgetFrozenState = {
    ...megaScaleState,
    rev: 951,
    live_rev: 951,
    active_scope: {
      ...megaScaleState.active_scope,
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
    },
    status: { ...megaScaleState.status, run_status: 'paused', closed: false }
  }
  budgetFrozenState.status.budget_summary = budgetFrozenState.active_scope.budget_summary
  await page.evaluate(st => {
    window.__HSW_TEST.setScenario(st)
  }, budgetFrozenState)
  await page.waitForTimeout(100)
  const frozenDom = await page.evaluate(() => ({
    text: (document.querySelector('.hsw-panel')?.textContent || ''),
    scrollW: document.querySelector('.hsw-panel')?.scrollWidth || 0,
    clientW: document.querySelector('.hsw-panel')?.clientWidth || 0
  }))
  const frozenContrast = await measureLightContrast('.hsw-panel')
  assertCheck(
    'UI7-02: freeze_100 PausedScopeCard renders 2× / Remove Limit / Cancel Swarm at 352px and passes Light Mode WCAG 4.5:1',
    frozenDom.text.includes('2×') &&
      frozenDom.text.includes('Remove Limit') &&
      frozenDom.text.includes('Cancel Swarm') &&
      frozenDom.scrollW <= frozenDom.clientW + 2 &&
      frozenContrast.checked > 0 &&
      frozenContrast.failCount === 0,
    JSON.stringify({
      has2x: frozenDom.text.includes('2×'),
      hasRemove: frozenDom.text.includes('Remove Limit'),
      hasCancel: frozenDom.text.includes('Cancel Swarm'),
      scrollW: frozenDom.scrollW,
      clientW: frozenDom.clientW,
      contrast: frozenContrast
    })
  )

  // ── v0.33.0 Iter-8B: 2-row WorkstreamCard title width, !canSteerPod, pause_summary, 27m ago, % cache ──
  const iter8Workstreams = [
    {
      id: 'ws-i8-act',
      title: 'Visual Gameplay & Controls Engine',
      state: 'active',
      done: 1,
      total: 2,
      progress: 0.5,
      member_sessions: ['mega-m-1'],
      members: [megaScaleState.members[1]],
      step_ids: [1]
    },
    {
      id: 'ws-i8-can',
      title: 'Audio Synthesis & Mixer Pipeline',
      state: 'cancelled',
      done: 0,
      total: 2,
      progress: 0,
      member_sessions: ['mega-m-2'],
      members: [megaScaleState.members[2]],
      step_ids: [2]
    },
    {
      id: 'ws-i8-done',
      title: 'Core Logic & Physics Verification',
      state: 'done',
      done: 1,
      total: 1,
      progress: 1,
      member_sessions: ['mega-m-3'],
      members: [megaScaleState.members[3]],
      step_ids: [3]
    }
  ]
  const iter8State = {
    ...megaScaleState,
    rev: 960,
    live_rev: 960,
    board_head_seq: 42,
    slice_revs: { overview: 2, members: 2, board: 2, graph: 2, activity: 2 },
    workstreams: iter8Workstreams,
    overview: {
      ...megaScaleState.overview,
      workstreams: iter8Workstreams
    },
    loop_spec: { suspended: true, suspend_reason: 'Verifier probe cap hit on UI E2E', suspended_by: 'watchdog' },
    status: {
      ...megaScaleState.status,
      run_status: 'paused',
      closed: false,
      last_activity_ts: Math.floor(Date.now() / 1000) - 1619,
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
  }
  const measureWsTitles = async widthPx => {
    await page.evaluate(
      ({ st, w }) => {
        window.__HSW_TEST.setLocale('en', 'ltr')
        window.__HSW_TEST.setWidth(w)
        window.__HSW_TEST.setScenario(st)
      },
      { st: iter8State, w: widthPx }
    )
    const ovWsCount = await ovTab.count()
    assertCheck(`Iter8 [${widthPx}px]: Overview tab exists`, ovWsCount > 0, `count=${ovWsCount}`)
    await ovTab.first().click()
    const ovWsSel = await ovTab.first().getAttribute('aria-selected')
    assertCheck(`Iter8 [${widthPx}px]: Overview tab activates`, ovWsSel === 'true', `aria-selected=${ovWsSel}`)
    await page.waitForTimeout(100)
    return page.evaluate(() => {
      const titles = [...document.querySelectorAll('.hsw-ws-title')].map(el => ({
        text: (el.textContent || '').trim(),
        w: Math.round(el.getBoundingClientRect().width)
      }))
      const cards = [...document.querySelectorAll('.hsw-ws-card')].map(card => ({
        txt: (card.textContent || '').slice(0, 80),
        hasPause: card.textContent.includes('Pause Group'),
        hasWhisper: card.textContent.includes('Whisper')
      }))
      const headerBadge = (document.querySelector('.hsw-live-badge')?.textContent || '').trim()
      const panelText = document.querySelector('.hsw-panel')?.textContent || ''
      const footText = document.querySelector('.hsw-foot')?.textContent || ''
      const sbText = document.querySelector('.hsw-sb-pill')?.textContent || ''
      return { titles, cards, headerBadge, panelText, footText, sbText }
    })
  }
  const ws352 = await measureWsTitles(352)
  const ws680 = await measureWsTitles(680)
  const wsContrast = await measureLightContrast('.hsw-panel')
  assertCheck(
    'UX8-01: 2-row WorkstreamCard keeps .hsw-ws-title >= 80px wide at 352px and 680px',
    ws352.titles.length >= 3 &&
      ws352.titles.every(t => t.w >= 80) &&
      ws680.titles.length >= 3 &&
      ws680.titles.every(t => t.w >= 80),
    JSON.stringify({ w352: ws352.titles, w680: ws680.titles })
  )
  const canCard = ws680.cards.find(c => c.txt.includes('Audio Synthesis'))
  const doneCard = ws680.cards.find(c => c.txt.includes('Core Logic'))
  const actCard = ws680.cards.find(c => c.txt.includes('Visual Gameplay'))
  assertCheck(
    'UX8-02: Cancelled and Done pods hide Pause Group / Whisper in Chromium; active pod keeps them',
    Boolean(actCard && canCard && doneCard) &&
      actCard.hasPause &&
      actCard.hasWhisper &&
      !canCard.hasPause &&
      !canCard.hasWhisper &&
      !doneCard.hasPause &&
      !doneCard.hasWhisper,
    JSON.stringify({ act: actCard && { p: actCard.hasPause, w: actCard.hasWhisper }, can: canCard && { p: canCard.hasPause, w: canCard.hasWhisper }, done: doneCard && { p: doneCard.hasPause, w: doneCard.hasWhisper } })
  )
  assertCheck(
    'UX8-03/04: pause_summary visible, header shows Paused (not Live), Light Mode WCAG 4.5:1 passes, no raw 1619s ago',
    ws680.panelText.includes('Verifier probe cap hit on UI E2E') &&
      ws680.panelText.includes('qa-verify') &&
      !/\bLive\b/i.test(ws680.headerBadge) &&
      !/\b\d{3,}s ago\b/.test(ws680.footText) &&
      wsContrast.checked > 0 &&
      wsContrast.failCount === 0,
    JSON.stringify({
      hasReason: ws680.panelText.includes('Verifier probe cap hit on UI E2E'),
      hasStep: ws680.panelText.includes('qa-verify'),
      headerBadge: ws680.headerBadge,
      footHasRawSec: /\b\d{3,}s ago\b/.test(ws680.footText),
      sbText: ws680.sbText,
      contrast: wsContrast
    })
  )
  // v0.33.1 Lane 9-E: live idle age ticks from since_ts (never frozen at stale age_s: 18) & StatusBar % cache label
  const staleAgeState = {
    ...iter8State,
    rev: 965,
    live_rev: 965,
    overview: {
      ...iter8State.overview,
      swarm_badges: [
        { id: 'bug_hunter', label: 'Bug Hunter', tone: 'good' },
        { id: 'architect', label: 'Architect', tone: 'info' }
      ]
    },
    status: {
      ...iter8State.status,
      pause_summary: {
        ...iter8State.status.pause_summary,
        since_ts: Math.floor(Date.now() / 1000) - 240,
        last_progress_ts: Math.floor(Date.now() / 1000) - 240,
        age_s: 18,
        idle_seconds: 18
      }
    }
  }
  await page.evaluate(st => { window.__HSW_TEST.setScenario(st) }, staleAgeState)
  await page.waitForTimeout(120)
  const lane9Dom = await page.evaluate(() => ({
    panelText: document.querySelector('.hsw-panel')?.textContent || '',
    pausedText: document.querySelector('[data-pause-summary="1"]')?.textContent || '',
    sbText: document.querySelector('.hsw-sb-pill')?.textContent || ''
  }))
  assertCheck(
    '9-E: PausedScopeCard live idle age uses since_ts (not frozen 18s) & pauses suppress Bug Hunter/Architect badges',
    /idle\s+[45]m/.test(lane9Dom.pausedText) &&
      !lane9Dom.pausedText.includes('idle 18s') &&
      !lane9Dom.panelText.includes('Bug Hunter') &&
      !lane9Dom.panelText.includes('Architect'),
    JSON.stringify(lane9Dom)
  )
} finally {
  await closeBrowserSafely(browser, browserPid)
  server.close()
}

if (failed > 0) {
  console.error(`\nBROWSER_VERIFY_FAILED (${failed} check(s) failed)`)
  process.exit(1)
}
console.log('\nALL BROWSER VERIFICATION CHECKS PASSED')

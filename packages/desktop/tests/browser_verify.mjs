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
const DEFAULT_PLUGIN = resolve(HERE, '..', 'plugin.js')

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
  allBoardMessages: null,
  telemetryData: { ok: true, totals: { tool_calls: 0, proc: 0, cost_usd: 0, cacheHitRate: 0 }, members: [] },
  transcriptByMember: {},
  attachmentsByKey: {},
  artifactsByKey: {},
  openedSessions: [],
  sayCalls: [],
  restCalls: [],
  revokedUrls: []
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
  sayCalls: testState.sayCalls,
  restCalls: testState.restCalls,
  revokedUrls: testState.revokedUrls,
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
      `WAAPI ${b.label} spawns top-layer chip under reducedMotion:'reduce' + .01ms CSS`,
      m.spawned.length > 0 && m.waapiRunning && m.aboveAnchor && m.divesIntoCounter,
      `frames=${m.spawned.length}, apex->dive=${m.minApexTop.toFixed(1)}->${m.maxDiveTop.toFixed(1)}`
    )
    assertCheck(
      `WAAPI ${b.label} Beat 4 triggers ring, counter bounce/glow, odometer (${b.expectTxt}) & zero-leak reset`,
      m.ringFired && m.valWaapiFired && m.settled?.valText.includes(b.expectTxt) && m.cleanSettle,
      `texts=${m.uniqueTexts.join('->')}, ring=${m.ringFired}, valAnims=${m.valWaapiFired}, layerEnd=${m.settled?.layerChildren}, rest=${burst.restColor}->${m.settled?.valColor}`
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
    'WorkstreamCard merges live /ws telemetry (telFor) & escapes .hsw-rows overflow-y:auto cleanly',
    !wsBeforeTxt.includes('3.745M') && wsAfterTxt.includes('3.745M') && wsAfterTxt.includes('345 tools') && wsM.waapiRunning && wsEscapesRows && wsM.ringFired,
    `afterTok=${wsAfterTxt.includes('3.745M')}, afterCalls=${wsAfterTxt.includes('345 tools')}, escapedRows=${wsEscapesRows}`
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
    'Footer StatusPulse fires WAAPI pop + radial ring on run_status transition',
    statusChanged && statusRing && statusWaapi && statusBurst.samples[statusBurst.samples.length - 1]?.layerChildren === 0,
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
    'Collapsed Band delta chips escape ABOVE .composer-fade (overflow:hidden) & dive cleanly',
    bandM.waapiRunning && bandAboveFade && bandM.divesIntoCounter && bandM.ringFired && bandM.cleanSettle,
    `aboveFade=${bandAboveFade}, apex->dive=${bandM.minApexTop.toFixed(1)}->${bandM.maxDiveTop.toFixed(1)}, ring=${bandM.ringFired}, layerEnd=${bandM.settled?.layerChildren}`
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

  // FX / FX Lite toggle & persistence across page reload
  const fxBtn = page.locator('.hsw-fx-btn')
  const fxInitial = await page.evaluate(() => ({
    attr: document.querySelector('.hsw-root')?.getAttribute('data-hsw-fx'),
    btn: document.querySelector('.hsw-fx-btn')?.textContent?.trim(),
    pressed: document.querySelector('.hsw-fx-btn')?.getAttribute('aria-pressed')
  }))
  assertCheck('Head defaults to full FX mode', fxInitial.attr === 'full' && fxInitial.btn === 'FX' && fxInitial.pressed === 'true')

  await fxBtn.click()
  await page.waitForTimeout(60)
  const fxLiteAfterClick = await page.evaluate(() => ({
    attr: document.querySelector('.hsw-root')?.getAttribute('data-hsw-fx'),
    btn: document.querySelector('.hsw-fx-btn')?.textContent?.trim(),
    pressed: document.querySelector('.hsw-fx-btn')?.getAttribute('aria-pressed'),
    stored: window.localStorage.getItem('hsw:fxMode')
  }))
  assertCheck(
    'Clicking FX toggles to FX Lite & persists localStorage',
    fxLiteAfterClick.attr === 'lite' && fxLiteAfterClick.btn === 'FX Lite' && fxLiteAfterClick.pressed === 'false' && fxLiteAfterClick.stored === 'lite'
  )

  const liteBurst = await sampleWaapiBurst({ targetSelector: tokSelector, fxKeySubstr: 'foot-tok', durationMs: 650 }, () =>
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
  const liteFlashRan = liteBurst.samples.some(s => s.valAnimCount > 0)
  const liteUpdated = liteBurst.samples[liteBurst.samples.length - 1]?.valText.includes('83.420M')
  assertCheck(
    'FX Lite spawns 0 spatial flight chips/rings while preserving non-spatial WAAPI flash + instant value update',
    !liteAnyChip && liteFlashRan && liteUpdated,
    `chipsOrRings=${liteAnyChip}, flash=${liteFlashRan}, updated=${liteUpdated}`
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
  const persistedPanel = await page.evaluate(() => ({
    attr: document.querySelector('.hsw-root')?.getAttribute('data-hsw-fx'),
    btn: document.querySelector('.hsw-fx-btn')?.textContent?.trim(),
    stored: window.localStorage.getItem('hsw:fxMode')
  }))
  assertCheck(
    'FX Lite mode persists across full page reload',
    persistedAttrCollapsed === 'lite' && persistedPanel.attr === 'lite' && persistedPanel.btn === 'FX Lite' && persistedPanel.stored === 'lite'
  )

  // Toggle back to Full FX & verify full dive + ring return cleanly
  await page.locator('.hsw-fx-btn').click()
  await page.waitForTimeout(60)
  const restoredFull = await sampleWaapiBurst({ targetSelector: tokSelector, fxKeySubstr: 'foot-tok' }, () =>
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
    'Toggling back to FX restores full WAAPI flight + Beat 4 ring',
    restoredM.waapiRunning && restoredM.ringFired && restoredM.valWaapiFired && restoredM.cleanSettle,
    `frames=${restoredM.spawned.length}, ring=${restoredM.ringFired}, layerEnd=${restoredM.settled?.layerChildren}`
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
    const footer = document.querySelector('.hsw-lane-footer')
    const jump = document.querySelector('.hsw-jump-latest')
    if (!wrap || !footer || !jump) return { ok: false, reason: 'missing_el' }
    const wr = wrap.getBoundingClientRect()
    const fr = footer.getBoundingClientRect()
    const jr = jump.getBoundingClientRect()
    return {
      ok: fr.top >= wr.bottom - 1 && jr.top >= wr.bottom - 1 && fr.height > 0,
      wrapBottom: Math.round(wr.bottom),
      footerTop: Math.round(fr.top),
      jumpTop: Math.round(jr.top)
    }
  })
  assertCheck(
    'v10 Bug #1: Docked .hsw-lane-footer renders Jump to latest with ZERO overlap against .hsw-lane-scroll-wrap',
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
    'v10 Members 16-agent TriageBar (Attention/Active/Standby), compact cards & sparklines filter accurately',
    triageInit.pills === 3 &&
      triageInit.compactCards === 16 &&
      triageInit.sparklines >= 16 &&
      cntAtt === 4 &&
      cntAct === 6 &&
      cntStd === 6 &&
      cntAll === 16,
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

  // ── SUITE 8: v11.0.0 Pixel Hermes Girls + Multi-Color Tapering Delta Chips + Honest Workstream + Watchdog Controls ──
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
      name: `${role}-girl`,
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
        { session: 's-v11-coder', name: 'coder-girl', role: 'coder', avatar_role: 'coder', state: 'active', display_state: 'working' },
        { session: 's-v11-breaker', name: 'breaker-girl', role: 'breaker', avatar_role: 'breaker', state: 'blocked', display_state: 'blocked' },
        { session: 's-v11-coordinator', name: 'coordinator-girl', role: 'coordinator', avatar_role: 'coordinator', state: 'waiting', display_state: 'waiting' },
        { session: 's-v11-verifier', name: 'verifier-girl', role: 'verifier', avatar_role: 'verifier', state: 'active', display_state: 'working' }
      ],
      member_sessions: ['s-v11-coordinator', 's-v11-coder', 's-v11-breaker', 's-v11-verifier', 's-v11-chore', 's-v11-planner']
    },
    {
      id: 'ws-design',
      title: 'Pixel Mascot Studio',
      description: '24x24 Hermes girl rigs & translucent pills',
      state: 'active',
      done: 1,
      total: 3,
      done_only: 1,
      active_total: 3,
      members: [
        { session: 's-v11-designer', name: 'designer-girl', role: 'designer', avatar_role: 'designer', state: 'active', display_state: 'working' },
        { session: 's-v11-secretary', name: 'secretary-girl', role: 'secretary', avatar_role: 'secretary', state: 'active', display_state: 'working' }
      ],
      member_sessions: ['s-v11-designer', 's-v11-secretary']
    }
  ]

  const v11AllBoardMsgs = Array.from({ length: 145 }, (_, idx) => {
    const seqNum = 301 + idx
    const isSec = seqNum % 2 === 1
    const sender = isSec ? 's-v11-coder' : 's-v11-designer'
    const senderName = isSec ? 'coder-girl' : 'designer-girl'
    return {
      db_id: seqNum,
      seq: seqNum,
      board_seq: seqNum,
      kind: seqNum % 15 === 0 ? 'verdict' : seqNum % 7 === 0 ? 'steer' : 'info',
      sender_session: sender,
      sender_label: senderName,
      to_session: isSec ? 's-v11-coordinator' : 's-v11-secretary',
      to_label: isSec ? 'coordinator-girl' : 'secretary-girl',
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
        ? 'OLDER_BATCH_START_ITEM_1 Bootstrap task assigned to coder-girl.'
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
      name: 'coder-girl',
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
      wsAndWatchdogInit.dismissText === 'Dismiss Watchdog' &&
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
    const crisp = svgs.filter(s => s.getAttribute('viewBox') === '0 0 24 24' && s.getAttribute('shape-rendering') === 'crispEdges').length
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

  // Toggle FX Lite -> verify pixel girl animations calm down (data-av-live="0"), then restore Full FX
  await page.locator('.hsw-fx-btn').click()
  await page.waitForTimeout(60)
  const liteAvCheck = await page.evaluate(() => ({
    fxMode: document.querySelector('.hsw-root')?.getAttribute('data-hsw-fx'),
    liveAfterLite: document.querySelectorAll('.hsw-member-card .hsw-avatar[data-av-live="1"]').length
  }))
  await page.locator('.hsw-fx-btn').click()
  await page.waitForTimeout(80)
  const restoredAvLive = await page.evaluate(() => document.querySelectorAll('.hsw-member-card .hsw-avatar[data-av-live="1"]').length)
  assertCheck(
    'v11 Workstream Filter Members jump + 9-role 24x24 pixel mascot girls animate in Full FX and pause cleanly in FX Lite',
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
      await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, 'v11_pixel_girls_roster.png') })
    }
    return samplingPromise
  })()
  const chipToneColorSet = new Set(v11ChipProbe.tones.map(t => t[1]))
  assertCheck(
    'v11 AbsorbMetric delta chips render compact 9px multi-color translucent pills tapering down cleanly via WAAPI',
    v11ChipProbe.totalSeen >= 3 &&
      v11ChipProbe.fontSizes.includes('9px') &&
      v11ChipProbe.tones.length >= 3 &&
      chipToneColorSet.size >= 3 &&
      v11ChipProbe.maxScale >= 0.9 &&
      v11ChipProbe.minLateScale > 0 &&
      v11ChipProbe.minLateScale < v11ChipProbe.maxScale,
    JSON.stringify(v11ChipProbe)
  )
  await page.waitForTimeout(350)

  // ── SUITE 9: Chronological Sticky-Bottom Members -> Live Session + Inline Diffs + NormToolSig Dedup + Lazy-100 Scroll-Up ──
  await page.locator('.hsw-member-card', { hasText: 'coder-girl' }).click()
  await page.waitForSelector('.hsw-drawer')
  await page.waitForSelector('.hsw-drawer .hsw-thinking-block')
  await page.waitForSelector('.hsw-drawer .hsw-tool-card-head', { timeout: 5000 })
  await page.waitForTimeout(160)

  // Expand patch tool card first so +3 lines badge AND inline red/green diff AND Run unit probe AND Thinking all fit cleanly on screen
  await page.locator('.hsw-drawer .hsw-tool-card-head', { hasText: /src\/auth\.py/i }).click()
  await page.waitForSelector('.hsw-drawer .hsw-diff-block')
  await page.waitForTimeout(90)
  if (screenshotsDir) {
    await page.locator('#composer-host').screenshot({ path: join(screenshotsDir, 'v11_live_session_sticky_diff.png') })
  }
  await page.locator('.hsw-drawer .hsw-tool-card-head', { hasText: /src\/guard\.py/i }).click()
  await page.waitForTimeout(80)

  const liveLaneCheck = await page.evaluate(() => {
    const body = document.querySelector('.hsw-drawer .hsw-lane-body')
    const drawerText = document.querySelector('.hsw-drawer')?.textContent || ''
    const dupMatches = drawerText.match(/desktop\/plugin\.js/g) || []
    const toolCards = [...document.querySelectorAll('.hsw-drawer .hsw-tool-card')]
    const probeCard = toolCards.find(el => (el.textContent || '').includes('Run unit probe'))
    const thinkBlock = document.querySelector('.hsw-drawer .hsw-thinking-block')
    const diffAdd = document.querySelectorAll('.hsw-drawer .hsw-diff-block .hsw-diff-line.is-add').length
    const diffDel = document.querySelectorAll('.hsw-drawer .hsw-diff-block .hsw-diff-line.is-del').length
    const writeBadge = document.querySelector('.hsw-drawer .hsw-tool-badge.is-write')?.textContent?.trim() || ''
    const pinnedBottom = body ? body.scrollHeight - body.scrollTop - body.clientHeight <= 28 : false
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
      prematureBeforeCount: prematureBeforeCalls.length
    }
  })
  assertCheck(
    'v11 Live Session starts pinned at bottom with latest-100, puts completed recent_tools ABOVE active Thinking, dedups normToolSig & renders InlineDiff +3 lines',
    liveLaneCheck.pinnedBottom &&
      liveLaneCheck.dupCount === 1 &&
      liveLaneCheck.probeBottom > 0 &&
      liveLaneCheck.thinkTop >= liveLaneCheck.probeBottom - 2 &&
      liveLaneCheck.diffAdd >= 2 &&
      liveLaneCheck.diffDel >= 2 &&
      liveLaneCheck.writeBadge === '+3 lines' &&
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
    const hasTxBeforeCall = window.__HSW_TEST.restCalls.some(c => c.url.includes('/transcript?') && c.url.includes('before=') && c.url.includes('limit=100'))
    return {
      hasOlderLoaded: (document.querySelector('.hsw-drawer')?.textContent || '').includes('OLDER_BATCH_START_ITEM_1'),
      scrollTop: body ? Math.round(body.scrollTop) : -1,
      scrollMax: body ? Math.round(body.scrollHeight - body.clientHeight) : -1,
      hasTxBeforeCall,
      hasJumpBtn: Boolean(jump),
      footerNonOverlapping: wrapBox && footBox ? footBox.top >= wrapBox.bottom - 1.5 : false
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

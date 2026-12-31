/**
 * hermes-swarm v8 — zero-freeze fractal swarm cockpit of a session, inside that session.
 *
 * One contribution: `composer.top` (+ palette, keybind, composer action & middleware).
 * Pure REST polling (document.hidden-aware) + optional host `ctx.onEvent` invalidation, with structural
 * reference-preserving reconciliation and Hermes-native live member session streaming
 * (`Live Session` | `Board Posts`).
 */

import * as SdkNs from '@hermes/plugin-sdk'
import { Component, createContext, createElement, memo, useCallback, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const useIsomorphicLayoutEffect = typeof window !== 'undefined' ? useLayoutEffect : useEffect

/** Notify a parent scroll container synchronously before paint when an expandable card toggles. */
function useSnapOnExpand(open, onLayoutSnap) {
  const mountedRef = useRef(false)
  const snapRef = useRef(onLayoutSnap)
  snapRef.current = onLayoutSnap
  useIsomorphicLayoutEffect(() => {
    if (!mountedRef.current) {
      mountedRef.current = true
      return
    }
    if (typeof snapRef.current === 'function') snapRef.current()
  }, [open])
}

/** Pin a scroll container to its bottom and update scrollTop/scrollHeight tracking refs. */
function snapContainerBottom(el, prevTopRef, lastHRef) {
  el.scrollTop = el.scrollHeight
  prevTopRef.current = el.scrollTop
  if (lastHRef) lastHRef.current = el.scrollHeight
}

/** Ignore sentinel unpinning caused solely by downward content growth while still pinned. */
function handleStickySentinel(hit, root, nearBottomRef, prevTopRef, lastHRef, setPinnedBottom, setUnseenCount) {
  const vis = Boolean(hit.isIntersecting)
  if (!vis && nearBottomRef.current) {
    const scrolledUp = root.scrollTop < prevTopRef.current - 4
    const grew = lastHRef && root.scrollHeight > lastHRef.current + 2
    if (!scrolledUp && grew) {
      snapContainerBottom(root, prevTopRef, lastHRef)
      return
    }
  }
  if (vis !== nearBottomRef.current) {
    nearBottomRef.current = vis
    setPinnedBottom(vis)
    if (vis) setUnseenCount(0)
  }
}

const {
  atom,
  PanelEmpty,
  PALETTE_AREA,
  KEYBINDS_AREA,
  SearchField,
  StatusDot,
  cn,
  host,
  useComposerSession,
  usePluginI18n,
  useQuery,
  useValue
} = SdkNs

const SdkQueryClient = SdkNs.queryClient || null
const SdkMessageTextContent = SdkNs.MessageTextContent || null
const SdkGlyphSpinner = SdkNs.GlyphSpinner || null
const SdkDisclosureCaret = SdkNs.DisclosureCaret || null
const SdkCopyButton = SdkNs.CopyButton || null

const safeAtom = initial => {
  if (SdkNs && typeof SdkNs.atom === 'function') return SdkNs.atom(initial)
  let current = initial
  const listeners = new Set()
  return {
    get: () => current,
    set: next => {
      current = next
      for (const fn of listeners) fn(current)
    },
    listen: fn => {
      listeners.add(fn)
      return () => listeners.delete(fn)
    }
  }
}

const joinClasses = (...parts) => {
  if (SdkNs && typeof SdkNs.cn === 'function') return SdkNs.cn(...parts)
  return parts.filter(Boolean).join(' ')
}

const formatCompact = value => {
  const n = Number(value)
  if (!Number.isFinite(n) || n <= 0) return '0'
  if (SdkNs && typeof SdkNs.compactNumber === 'function') return String(SdkNs.compactNumber(n))
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`
  if (n >= 1_000) return `${(n / 1_000).toFixed(1).replace(/\.0$/, '')}k`
  return String(Math.round(n))
}

const formatPercent = value => {
  const n = Number(value)
  if (!Number.isFinite(n) || n < 0) return '0%'
  const clamped = Math.min(100, n)
  return `${clamped.toFixed(clamped % 1 === 0 ? 0 : 1)}%`
}

const normalizeDisplayMode = raw => {
  const s = String(raw || '').trim().toLowerCase()
  if (s === 'compact') return 'Compact'
  if (s === 'minimal') return 'Minimal'
  return 'Full'
}

const prefersReducedMotion = () =>
  typeof window !== 'undefined' &&
  typeof window.matchMedia === 'function' &&
  window.matchMedia('(prefers-reduced-motion: reduce)').matches

const ID = 'hermes-swarm'
const STATE_ACTIVE_MS = 1500 // active run
const STATE_MS = 3500 // expanded cockpit
const STATE_SLOW_MS = 10000 // collapsed
const STREAM_FALLBACK_MS = 1500
const TELEMETRY_STREAM_MS = 25000
const LANE_MS = 10000
const LANE_LIVE_MS = 12000
const SETTLED_HOLD_S = 2.5
const FEED_LIMIT = 100
/** Hard ceiling for merged transcript items, enforced on live merges AND older pages. */
const TRANSCRIPT_MAX_ITEMS = 1200
/** Bounded member window: never mount more than this many member cells at once. */
const MEMBERS_PAGE_CARDS = 10
const MEMBERS_PAGE_MATRIX = 36
const MEMBERS_WINDOW = MEMBERS_PAGE_CARDS
/** Board API contract this bundle was built against (`state.v`, board_state.API_VERSION). */
const STATE_API_VERSION = 3
const MD_CACHE_MAX = 600
const STREAM_MAX_CHARS = 64000
const STREAM_BASE_CAP = 256
const PLUGIN_VERSION_FALLBACK = '__HERMES_SWARM_PLUGIN_VERSION__'
const UI_KEY = 'ui.v3'
const GAMIFICATION_STORAGE_KEY = 'hsw:gamification:v1'
const UI_CAP = 40
const MIN_H = 300
const DEFAULT_H = 440
const MAX_FRACTION = 0.72

let _knownActiveMembers = 0
let _livePluginVersion = PLUGIN_VERSION_FALLBACK
const setKnownActiveMembers = count => {
  const n = Number(count)
  if (Number.isFinite(n) && n >= 0) _knownActiveMembers = n
}
const getLiveStreamCap = () => Math.max(STREAM_BASE_CAP, _knownActiveMembers * 2)
const setLivePluginVersion = v => {
  const s = String(v || '').trim()
  if (s) _livePluginVersion = s
}
const resolvePluginVersion = data => {
  const fromData = data && (data.plugin_version || data.version)
  if (typeof fromData === 'string' && fromData.trim()) return fromData.trim()
  return _livePluginVersion || PLUGIN_VERSION_FALLBACK
}

/**
 * Active live channel, mirrored into a store so chrome far from `useSwarmEvents`
 * (Band, panel Head) can label "live" / "poll" without prop drilling.
 * Declared next to `$swarmStatus` (below `createMiniStore`).
 */
export const normalizeTransport = raw => {
  const s = String(raw || '').toLowerCase().trim()
  return s === 'live' ? 'live' : 'poll'
}

/** `state.v` — the Board API contract version the gateway answered with (0 when unversioned). */
export const resolveStateApiVersion = data => {
  if (!data || typeof data !== 'object') return 0
  const raw = data.v !== undefined && data.v !== null ? data.v : data.api_version
  const n = Number(raw)
  return Number.isFinite(n) && n > 0 ? n : 0
}

/** Non-null when the gateway's state contract disagrees with this bundle's. */
const stateVersionSkew = data => {
  if (!data || typeof data !== 'object' || data.ok !== true) return null
  const api = resolveStateApiVersion(data)
  if (!api || api === STATE_API_VERSION) return null
  return { api, expected: STATE_API_VERSION, newer: api > STATE_API_VERSION }
}

/** `true` for an ok payload that never announced `v` (legacy gateway) — soft, not a hard skew. */
const isUnversionedState = data =>
  Boolean(data && typeof data === 'object' && data.ok === true && !resolveStateApiVersion(data))

/** ok:true but structurally hollow (no roster/counts/status/overview) — degraded, not empty. */
const isSkeletalState = data => {
  if (!data || typeof data !== 'object' || data.ok !== true) return false
  return (
    !Array.isArray(data.members) &&
    !data.counts &&
    !data.tree_counts &&
    !data.status &&
    !data.overview
  )
}

/** Non-null when the gateway's plugin version disagrees with the bundled one. */
const pluginVersionSkew = data => {
  const announced = String((data && data.plugin_version) || '').trim().replace(/^v/i, '')
  const bundled = String(PLUGIN_VERSION_FALLBACK || '').trim().replace(/^v/i, '')
  if (!announced || !bundled || bundled.startsWith('__HERMES')) return null
  if (announced === bundled) return null
  return { announced, bundled }
}

/** A resolved `{ok:false}` payload that means "this session has no swarm room". */
export const isNoRoomState = data => {
  if (!data || typeof data !== 'object') return false
  // v1.0.x REST /state answers `{ok: true, run: null, members: []}` when the chat has no swarm yet.
  if (
    data.ok === true &&
    data.run === null &&
    (!Array.isArray(data.members) || data.members.length === 0) &&
    !data.room
  ) {
    return true
  }
  if (data.ok !== false) return false
  const msg = String(data.error || data.message || '').toLowerCase()
  if (!msg) return true
  return /no\s+(swarm\s+)?room|room\s+not\s+found|not\s+found|no\s+active\s+swarm|not\s+in\s+a\s+swarm|no\s+swarm/.test(msg)
}

/** A rejected IPC/HTTP error that specifically means this local session has no swarm room yet. */
const isNoRoomError = error => {
  if (!error) return false
  const msg = String(typeof error === 'string' ? error : error.message || error.error || '').toLowerCase()
  if (!msg) return false
  if (/foreign|unauthorized|invalid[_\s-]?token|csrf|permission\s+denied/.test(msg)) return false
  return /no\s+(swarm\s+)?room\s+in\s+this\s+session|no\s+active\s+swarm|not\s+in\s+a\s+swarm|no_room/.test(msg)
}

/** Human-readable failure text from a query, whatever shape the SDK/route used. */
const stateErrorMessage = query => {
  const q = query || {}
  const d = q.data && typeof q.data === 'object' ? q.data : null
  const direct = d && typeof d.error === 'string' ? d.error.trim() : ''
  const err = q.error
  const fromErr =
    typeof err === 'string'
      ? err.trim()
      : err && typeof err.message === 'string'
        ? err.message.trim()
        : err && typeof err.error === 'string'
          ? err.error.trim()
          : ''
  return (direct || fromErr).slice(0, 240)
}

const TABS = ['overview', 'board', 'members', 'files', 'graph', 'past']

const createMiniStore = initial => {
  let current = initial
  const subs = new Set()
  return {
    get: () => current,
    set: next => {
      if (Object.is(current, next)) return
      current = next
      for (const fn of subs) {
        try {
          fn()
        } catch (err) {
          console.warn('[hermes-swarm] state store subscriber failed:', err)
        }
      }
    },
    subscribe: fn => {
      subs.add(fn)
      return () => subs.delete(fn)
    }
  }
}

const $ui = atom({ expanded: {}, tab: {}, height: {}, scopeId: {}, openSteps: {}, pastSwarm: {} })
const $liveStreams = createMiniStore({})
const $liveActivities = createMiniStore({})
const $swarmStatus = createMiniStore({})
const $statusBarSummary = createMiniStore({})
const $transport = createMiniStore('poll')
const UI_PLACEMENTS = ['sidecar', 'composer', 'chat']
const UI_PLACEMENT_DEFAULT = 'sidecar'
const UI_PLACEMENT_KEY = 'hsw:uiPlacement'
const normalizeUiPlacement = raw => {
  const s = String(raw || '').trim().toLowerCase()
  return UI_PLACEMENTS.includes(s) ? s : UI_PLACEMENT_DEFAULT
}
let _hasLocalPlacementOverride = false
const readStoredUiPlacement = (storage = null) => {
  try {
    if (storage && typeof storage.get === 'function') {
      const v = storage.get(UI_PLACEMENT_KEY)
      if (v) {
        _hasLocalPlacementOverride = true
        return normalizeUiPlacement(v)
      }
    }
  } catch (err) {
    console.warn('[hermes-swarm] failed to read ui_placement from storage:', err)
  }
  return UI_PLACEMENT_DEFAULT
}
const $placement = createMiniStore(readStoredUiPlacement())
const setUiPlacement = (next, { persist = true, storage = null } = {}) => {
  const mode = normalizeUiPlacement(next)
  _hasLocalPlacementOverride = true
  $placement.set(mode)
  if (persist) {
    try {
      if (storage && typeof storage.set === 'function') storage.set(UI_PLACEMENT_KEY, mode)
    } catch (err) {
      console.warn('[hermes-swarm] failed to write ui_placement to plugin storage:', err)
    }
  }
  return mode
}
const seedUiPlacement = (raw, { storage = null } = {}) => {
  if (_hasLocalPlacementOverride) return $placement.get()
  try {
    if (storage && typeof storage.get === 'function') {
      const stored = storage.get(UI_PLACEMENT_KEY)
      if (stored) {
        _hasLocalPlacementOverride = true
        const m = normalizeUiPlacement(stored)
        $placement.set(m)
        return m
      }
    }
  } catch (err) {
    console.warn('[hermes-swarm] failed to seed ui_placement into storage:', err)
  }
  const mode = normalizeUiPlacement(raw)
  $placement.set(mode)
  return mode
}
const cycleUiPlacement = (opts = {}) => {
  const cur = $placement.get()
  const idx = UI_PLACEMENTS.indexOf(cur)
  return setUiPlacement(UI_PLACEMENTS[(idx + 1) % UI_PLACEMENTS.length], opts)
}
const useUiPlacement = () => useSyncExternalStore($placement.subscribe, $placement.get, $placement.get)
const $sidecarOpen = createMiniStore(false)
const setSidecarOpen = on => $sidecarOpen.set(Boolean(on))
const useSidecarOpen = () => useSyncExternalStore($sidecarOpen.subscribe, $sidecarOpen.get, $sidecarOpen.get)
const PaneContext = createContext({ mountId: 'default', mascotMotion: 'smooth', uiPrefs: {} })
const _mountedPanes = new Set()
let _lastActivePaneId = ''

const $lightbox = createMiniStore({})
const getLightboxFor = (mountId = 'default') => {
  const map = $lightbox.get()
  return (map && map[mountId || 'default']) || null
}
const openLightbox = (item, mountId = 'default') => {
  const k = mountId || 'default'
  const cur = $lightbox.get() || {}
  $lightbox.set({ ...cur, [k]: item || null })
}
const closeLightbox = (mountId = 'default') => {
  const k = mountId || 'default'
  const cur = $lightbox.get() || {}
  if (!(k in cur)) return
  const next = { ...cur }
  delete next[k]
  $lightbox.set(next)
}

const $mascotInspector = createMiniStore({})
const getMascotInspectorFor = (mountId = 'default') => {
  const map = $mascotInspector.get()
  return (map && map[mountId || 'default']) || null
}
const openMascotInspector = (item, mountId = 'default') => {
  const k = mountId || 'default'
  const cur = $mascotInspector.get() || {}
  $mascotInspector.set({ ...cur, [k]: item || null })
}
const closeMascotInspector = (mountId = 'default') => {
  const k = mountId || 'default'
  const cur = $mascotInspector.get() || {}
  if (!(k in cur)) return
  const next = { ...cur }
  delete next[k]
  $mascotInspector.set(next)
}
const FX_MODE_KEY = 'hsw:fxMode'
// Prefs persist solely through the host-provided plugin storage (ctx.storage), bound at register().
let _prefStorage = null
const bindPrefStorage = storage => {
  _prefStorage = storage && typeof storage.get === 'function' && typeof storage.set === 'function' ? storage : null
}
const readPref = key => {
  try {
    return _prefStorage ? _prefStorage.get(key, null) : null
  } catch {
    return null
  }
}
const writePref = (key, value) => {
  try {
    if (_prefStorage) _prefStorage.set(key, value)
  } catch (err) {
    console.warn('[hermes-swarm] failed to persist preference:', err)
  }
}
const $fxMode = createMiniStore('full')
const setFxMode = next => {
  const mode = next === 'lite' ? 'lite' : 'full'
  $fxMode.set(mode)
  if (mode === 'lite') {
    _activeChips.clear()
    if (fxLayerEl) {
      while (fxLayerEl.firstChild) fxLayerEl.removeChild(fxLayerEl.firstChild)
    }
  }
  writePref(FX_MODE_KEY, mode)
}
const useFxMode = () => useSyncExternalStore($fxMode.subscribe, $fxMode.get, () => 'full')
// Wave 28.21B — EN/AR locale override. The host locale remains the default; an explicit choice
// (the cockpit's EN/ع toggle or the standalone `GET /ui` shell) persists locally and flips the
// whole surface between English/LTR and Arabic/RTL without a reload.
const LOCALE_OVERRIDE_KEY = 'hsw:localeOverride'
const $localeOverride = createMiniStore('')
const setLocaleOverride = next => {
  const raw = String(next || '').trim().toLowerCase()
  const value = raw === 'ar' || raw === 'en' ? raw : ''
  $localeOverride.set(value)
  writePref(LOCALE_OVERRIDE_KEY, value)
}
const hydratePrefs = storage => {
  bindPrefStorage(storage)
  const fx = readPref(FX_MODE_KEY)
  if (fx === 'lite' || fx === 'full') $fxMode.set(fx)
  const loc = String(readPref(LOCALE_OVERRIDE_KEY) || '').trim()
  if (loc === 'ar' || loc === 'en') $localeOverride.set(loc)
}
const useLocaleOverride = () => useSyncExternalStore($localeOverride.subscribe, $localeOverride.get, () => '')
const startedAtByKey = new Map()
const txCacheByKey = new Map()
const laneSyncListeners = new Map()
const addLaneSyncListener = (key, fn) => {
  if (!key || typeof fn !== 'function') return
  let set = laneSyncListeners.get(key)
  if (!set) {
    set = new Set()
    laneSyncListeners.set(key, set)
  }
  set.add(fn)
}
const removeLaneSyncListener = (key, fn) => {
  if (!key || typeof fn !== 'function') return
  const set = laneSyncListeners.get(key)
  if (!set) return
  set.delete(fn)
  if (set.size === 0) laneSyncListeners.delete(key)
}
const notifyLaneSync = key => {
  if (!key) return
  const set = laneSyncListeners.get(key)
  if (!set) return
  for (const fn of set) {
    try {
      fn()
    } catch (err) {
      console.warn('[hermes-swarm] lane sync listener failed:', err)
    }
  }
}
const boardFallbackListeners = new Set()
const mountedSessions = new Map()
let _mountSeq = 0

const storedSessionQueryParam = (viewer, storedSessionId) => {
  const v = String(viewer || '').trim()
  const s = String(storedSessionId || '').trim()
  return s && s !== v ? `&stored_session_id=${encodeURIComponent(s)}` : ''
}

const getRootSwarmId = d => {
  if (!d || typeof d !== 'object') return ''
  const rs = d.root_swarm || d.swarm || {}
  return String(rs.id || rs.root_swarm_id || rs.scope_id || rs.short || '').trim()
}

const resolveStoredSessionForViewer = (viewer, explicit = '') => {
  const exp = String(explicit || '').trim()
  if (exp) return exp
  const v = String(viewer || '').trim()
  if (!v) return ''
  for (const b of mountedSessions.values()) {
    if (b && b.viewer === v && b.storedSessionId) return b.storedSessionId
  }
  return ''
}

const withStoredSessionBody = (viewer, body, explicit = '') => {
  const stored = resolveStoredSessionForViewer(viewer, explicit)
  if (stored && stored !== String(viewer || '').trim()) return { ...body, stored_session: stored }
  return body
}

const collectBindingScopeAndMembers = data => {
  const scopeIds = new Set()
  const memberSessions = new Set()
  if (!data || typeof data !== 'object' || data.ok !== true) return { scopeIds, memberSessions }
  const rootId = getRootSwarmId(data)
  if (rootId) scopeIds.add(rootId)
  if (data.active_scope && data.active_scope.scope_id && data.active_scope.scope_id !== 'all') {
    scopeIds.add(String(data.active_scope.scope_id))
  }
  for (const sc of Array.isArray(data.scopes_tree) ? data.scopes_tree : []) {
    if (sc && sc.scope_id) scopeIds.add(String(sc.scope_id))
  }
  const addMem = m => {
    if (!m || typeof m !== 'object') return
    if (m.session) memberSessions.add(String(m.session))
    if (m.tip_session_id) memberSessions.add(String(m.tip_session_id))
  }
  for (const m of Array.isArray(data.members) ? data.members : []) addMem(m)
  for (const m of Array.isArray(data.overview && data.overview.team_preview) ? data.overview.team_preview : []) addMem(m)
  if (data.graph && typeof data.graph === 'object') {
    if (data.graph.center) addMem(data.graph.center)
    for (const n of Array.isArray(data.graph.nodes) ? data.graph.nodes : []) addMem(n)
  }
  return { scopeIds, memberSessions }
}

const normalizeSessionKey = raw => String(raw || '').trim()

const sessionKeyVariants = raw => {
  const s = normalizeSessionKey(raw)
  if (!s) return []
  const out = [s]
  const lower = s.toLowerCase()
  const dmIdx = lower.lastIndexOf(':dm:')
  if (dmIdx !== -1) {
    const tail = s.slice(dmIdx + 4).trim()
    if (tail && tail !== s) out.push(tail)
    return out
  }
  const parts = s.split(':')
  if (parts.length >= 3) {
    const tail = parts[parts.length - 1].trim()
    if (tail && tail !== s) out.push(tail)
  }
  return out
}

const isScopeReopenEvent = evtName => {
  const e = String(evtName || '').trim().toLowerCase()
  return (
    e === 'scope.reopened' ||
    e === 'scope_reopened' ||
    e === 'scope.reopen' ||
    e === 'scope_reopen' ||
    e === 'lifecycle.scope_reopened' ||
    e === 'lifecycle.scope.reopened' ||
    e === 'run.planned' ||
    e === 'run.dispatched'
  )
}

const isScopeLifecycleEvent = evtName => {
  const e = String(evtName || '').trim().toLowerCase()
  return (
    e === 'scope.opened' ||
    e === 'scope_opened' ||
    e.startsWith('run.') ||
    e.startsWith('worker.') ||
    e.startsWith('packet.') ||
    e.startsWith('control.') ||
    e.startsWith('circuit_breaker.') ||
    e.startsWith('delegation.') ||
    e.startsWith('budget.') ||
    isScopeReopenEvent(e)
  )
}

const payloadMatchesBinding = (binding, evtName, payload, { isStream = false } = {}) => {
  if (!binding) return false
  const p = payload && typeof payload === 'object' ? payload : {}
  const evOwner = String(p.root_owner_session || p.owner_session || '').trim()
  const evRoot = String(p.root_swarm_id || p.root_id || '').trim()
  const evScope = String(p.scope_id || '').trim()
  const evSess = String(p.session_id || p.tip_session_id || p.member_session || '').trim()
  const myOwners = new Set([
    ...sessionKeyVariants(binding.viewer),
    ...sessionKeyVariants(binding.storedSessionId)
  ])
  const ownerVariants = sessionKeyVariants(evOwner)
  const sessVariants = sessionKeyVariants(evSess)

  if (evOwner) {
    if (!ownerVariants.some(k => myOwners.has(k))) return false
    if (evRoot && binding.rootSwarmId && evRoot !== binding.rootSwarmId && !isScopeLifecycleEvent(evtName)) {
      return false
    }
    return true
  }
  if (evRoot) {
    if (binding.rootSwarmId) return evRoot === binding.rootSwarmId
    return Boolean(sessVariants.some(k => myOwners.has(k)))
  }
  if (evScope && binding.scopeIds && binding.scopeIds.size > 0) {
    if (binding.scopeIds.has(evScope)) return true
    if (binding.rootSwarmId) return false
  }
  if (evSess) {
    if (sessVariants.some(k => myOwners.has(k))) return true
    if (binding.memberSessions && sessVariants.some(k => binding.memberSessions.has(k))) return true
    return false
  }
  return Boolean(binding.rootSwarmId && !isStream)
}

const isStreamEventForMountedSurface = (evtName, payload) => {
  if (mountedSessions.size === 0) return false
  for (const binding of mountedSessions.values()) {
    if (payloadMatchesBinding(binding, evtName, payload, { isStream: true })) return true
  }
  return false
}

const pruneLiveStreamsToMounted = () => {
  const cur = $liveStreams.get()
  const keys = Object.keys(cur)
  if (!keys.length) return
  const allowedSessions = new Set()
  const allowedRoots = new Set()
  for (const b of mountedSessions.values()) {
    if (!b) continue
    if (b.viewer) allowedSessions.add(b.viewer)
    if (b.storedSessionId) allowedSessions.add(b.storedSessionId)
    if (b.rootSwarmId) allowedRoots.add(b.rootSwarmId)
    if (b.memberSessions) {
      for (const sid of b.memberSessions) allowedSessions.add(sid)
    }
  }
  let changed = false
  const next = {}
  for (const sid of keys) {
    const entry = cur[sid]
    const entryRoot = String((entry && entry.root_swarm_id) || '').trim()
    const keep = allowedSessions.has(sid) || (entryRoot && allowedRoots.has(entryRoot))
    if (keep) {
      next[sid] = entry
    } else {
      changed = true
      clearedTsBySid.delete(sid)
      clearedGenBySid.delete(sid)
    }
  }
  if (changed) $liveStreams.set(next)
  pruneLiveActivitiesToMounted(allowedSessions, allowedRoots)
}

const pruneLiveActivitiesToMounted = (allowedSessionsArg, allowedRootsArg) => {
  const cur = $liveActivities.get()
  const keys = Object.keys(cur)
  if (!keys.length) return
  let allowedSessions = allowedSessionsArg
  let allowedRoots = allowedRootsArg
  if (!allowedSessions || !allowedRoots) {
    allowedSessions = new Set()
    allowedRoots = new Set()
    for (const b of mountedSessions.values()) {
      if (!b) continue
      if (b.viewer) allowedSessions.add(b.viewer)
      if (b.storedSessionId) allowedSessions.add(b.storedSessionId)
      if (b.rootSwarmId) allowedRoots.add(b.rootSwarmId)
      if (b.memberSessions) {
        for (const sid of b.memberSessions) allowedSessions.add(sid)
      }
    }
  }
  let changed = false
  const next = {}
  for (const sid of keys) {
    const entry = cur[sid]
    const entryRoot = String((entry && entry.root_swarm_id) || '').trim()
    const keep = allowedSessions.has(sid) || (entryRoot && allowedRoots.has(entryRoot))
    if (keep) next[sid] = entry
    else changed = true
  }
  if (changed) $liveActivities.set(next)
}

function useSafeAtomValue(maybeAtom) {
  const subscribe = useCallback(
    cb => {
      if (maybeAtom && typeof maybeAtom.listen === 'function') return maybeAtom.listen(cb)
      if (maybeAtom && typeof maybeAtom.subscribe === 'function') return maybeAtom.subscribe(cb)
      return () => {}
    },
    [maybeAtom]
  )
  const getSnap = useCallback(
    () => (maybeAtom && typeof maybeAtom.get === 'function' ? maybeAtom.get() : null),
    [maybeAtom]
  )
  return useSyncExternalStore(subscribe, getSnap, getSnap)
}

const tailCap = (text, limit = STREAM_MAX_CHARS) => {
  const s = String(text || '')
  return s.length <= limit ? s : s.slice(-limit)
}

const rememberStartedAt = (key, explicitSec = 0) => {
  if (!key) return Date.now() / 1000
  const numExplicit = Number(explicitSec) || 0
  const existing = startedAtByKey.get(key)
  if (existing) {
    if (numExplicit > 0 && numExplicit < existing) {
      startedAtByKey.set(key, numExplicit)
      return numExplicit
    }
    return existing
  }
  const ts = numExplicit > 0 ? numExplicit : Date.now() / 1000
  if (startedAtByKey.size >= 500) {
    const oldest = startedAtByKey.keys().next().value
    if (oldest !== undefined) startedAtByKey.delete(oldest)
  }
  startedAtByKey.set(key, ts)
  return ts
}

const shallowEqObj = (a, b) => {
  if (a === b) return true
  if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false
  const ka = Object.keys(a)
  const kb = Object.keys(b)
  if (ka.length !== kb.length) return false
  for (let i = 0; i < ka.length; i++) {
    const k = ka[i]
    if (a[k] !== b[k]) {
      const va = a[k]
      const vb = b[k]
      if (!va || !vb || typeof va !== 'object' || JSON.stringify(va) !== JSON.stringify(vb)) return false
    }
  }
  return true
}

const reuseArrayItems = (prevArr, nextArr, keyFn) => {
  if (!Array.isArray(nextArr)) return nextArr
  if (!Array.isArray(prevArr) || !prevArr.length) return nextArr
  const byKey = new Map()
  for (let i = 0; i < prevArr.length; i++) {
    const it = prevArr[i]
    if (it && typeof it === 'object') byKey.set(keyFn(it, i), it)
  }
  let changed = prevArr.length !== nextArr.length
  const out = nextArr.map((it, i) => {
    if (!it || typeof it !== 'object') {
      if (prevArr[i] !== it) changed = true
      return it
    }
    const old = byKey.get(keyFn(it, i))
    if (old && shallowEqObj(old, it)) return old
    changed = true
    return it
  })
  return changed ? out : prevArr
}

const reconcileStateData = (prev, next) => {
  if (!next || typeof next !== 'object') return next
  if (next.plugin_version) setLivePluginVersion(next.plugin_version)
  if (!prev || typeof prev !== 'object' || !prev.ok || !next.ok) return next
  const prevRoot = getRootSwarmId(prev)
  const nextRoot = getRootSwarmId(next)
  if (prevRoot && nextRoot && prevRoot !== nextRoot) return next
  if (
    (Boolean((prev.status || {}).closed) && !Boolean((next.status || {}).closed)) ||
    (prev._optimisticReopen && !next._optimisticReopen)
  ) {
    return next
  }
  const out = { ...next }
  const prevRevs = prev.slice_revs || {}
  const nextRevs = next.slice_revs || {}
  const revEq = k => Boolean(prevRevs[k] && nextRevs[k] && prevRevs[k] === nextRevs[k])
  const sameIfAbsentOrEq = k => (!prevRevs[k] && !nextRevs[k]) || revEq(k)
  const overviewStable =
    revEq('overview') &&
    sameIfAbsentOrEq('budget') &&
    sameIfAbsentOrEq('waiting_reason') &&
    sameIfAbsentOrEq('reversibility') &&
    sameIfAbsentOrEq('scope_metrics') &&
    sameIfAbsentOrEq('capacity') &&
    sameIfAbsentOrEq('brain') &&
    sameIfAbsentOrEq('workstreams') &&
    sameIfAbsentOrEq('interaction_mode')
  if (overviewStable) {
    if (prev.overview) out.overview = prev.overview
    if (prev.awaiting) out.awaiting = prev.awaiting
  }
  if ((revEq('steps') || (!nextRevs.steps && !prevRevs.steps && overviewStable)) && prev.steps) {
    out.steps = prev.steps
  }
  if ((revEq('claims') || (!nextRevs.claims && !prevRevs.claims && overviewStable)) && prev.claims) {
    out.claims = prev.claims
  }
  if ((revEq('artifacts') || (!nextRevs.artifacts && !prevRevs.artifacts && overviewStable)) && prev.artifacts) {
    out.artifacts = prev.artifacts
  }
  if ((revEq('scopes') || (!nextRevs.scopes && !prevRevs.scopes && overviewStable)) && prev.scopes_tree) {
    out.scopes_tree = prev.scopes_tree
  }
  if (
    overviewStable &&
    sameIfAbsentOrEq('steps') &&
    sameIfAbsentOrEq('scopes') &&
    prev.active_scope
  ) {
    out.active_scope = prev.active_scope
  }
  if (
    prevRevs.board &&
    prevRevs.board === nextRevs.board &&
    prev.messages &&
    Number(next.board_head_seq ?? next.head_seq ?? 0) === Number(prev.board_head_seq ?? prev.head_seq ?? 0)
  ) {
    out.messages = prev.messages
  } else if (Array.isArray(next.messages) && Array.isArray(prev.messages)) {
    out.messages = reuseArrayItems(prev.messages, next.messages, m => String(m.db_id || m.board_seq || m.seq))
  }
  if (prevRevs.members && prevRevs.members === nextRevs.members && prevRevs.activity === nextRevs.activity && prev.members) {
    out.members = prev.members
  } else if (Array.isArray(next.members) && Array.isArray(prev.members)) {
    out.members = reuseArrayItems(prev.members, next.members, m => String(m.session || m.name || ''))
  }
  if (prevRevs.graph && prevRevs.graph === nextRevs.graph && prev.graph) {
    out.graph = prev.graph
  }
  if (prevRevs.files && prevRevs.files === nextRevs.files && prev.files) {
    out.files = prev.files
  }
  if (prevRevs.blackboard && prevRevs.blackboard === nextRevs.blackboard && prev.blackboard) {
    out.blackboard = prev.blackboard
  }
  return out
}

/** Board sequence a payload announces (`0` when it carries none). */
const stateBoardSeq = data => Number((data && (data.board_head_seq ?? data.head_seq)) || 0) || 0

/** Numeric revision when `rev` is numeric (`'12'`, `'r12'`), else null for opaque revision strings. */
const numericStateRev = rev => {
  const s = String(rev === undefined || rev === null ? '' : rev).trim().replace(/^r/i, '')
  return /^\d+$/.test(s) ? Number(s) : null
}

/**
 * OBS-02 — patch ordering. WS patches, SSE refetches and the HTTP refetch can interleave, so an
 * older `board_head_seq`/`rev` arriving after a newer one used to REWIND the cockpit (a stale
 * roster, a lost board message, an outdated `needs_you`). A patch is only applied when it is at
 * least as new as what we hold:
 *   - `board_head_seq` (or legacy `head_seq`) is the primary ordering key;
 *   - numeric `rev` breaks ties when the patch carries no sequence;
 *   - a patch announcing nothing (a slice-only patch) is always applied.
 */
export const compareStatePatchOrder = (prev, patch) => {
  if (!prev || typeof prev !== 'object' || !patch || typeof patch !== 'object' || !patch.data) return 'apply'
  const prevRoot = getRootSwarmId(prev)
  const patchRoot = getRootSwarmId(patch.data)
  if (prevRoot && patchRoot && prevRoot !== patchRoot) return 'stale'
  const prevSeq = stateBoardSeq(prev)
  const patchSeq = stateBoardSeq(patch.data) || Number(patch.board_head_seq ?? patch.head_seq ?? 0) || 0
  if (patchSeq > 0 && prevSeq > 0 && patchSeq < prevSeq) return 'stale'
  const prevRev = numericStateRev(prev.rev)
  const nextRev = numericStateRev(patch.rev ?? patch.data.rev)
  if (prevRev !== null && nextRev !== null && nextRev < prevRev && (patchSeq === 0 || patchSeq === prevSeq)) return 'stale'
  if ((patchSeq === 0 || patchSeq === prevSeq) && (prevRev === null || nextRev === null || prevRev === nextRev)) {
    const prevLiveRev = Number(prev.live_rev)
    const nextLiveRev = Number(patch.live_rev ?? patch.data.live_rev)
    if (Number.isFinite(prevLiveRev) && Number.isFinite(nextLiveRev) && nextLiveRev > 0 && prevLiveRev > 0 && nextLiveRev < prevLiveRev) {
      return 'stale'
    }
  }
  return 'apply'
}

export const mergeStatePatch = (prev, patch) => {
  if (!prev || typeof prev !== 'object' || !prev.ok || !patch || !patch.data) return null
  if (patch.data.plugin_version) setLivePluginVersion(patch.data.plugin_version)
  const prevRoot = getRootSwarmId(prev)
  const patchRoot = getRootSwarmId(patch.data)
  if (prevRoot && patchRoot && prevRoot !== patchRoot) return null
  if (Boolean((prev.status || {}).closed) && patch.data.status && patch.data.status.closed === false) return null
  // An out-of-order patch is dropped without refetching: the newer state is already on screen and a
  // refetch would race the same stale snapshot straight back in.
  if (compareStatePatchOrder(prev, patch) === 'stale') return prev
  const patchData = patch.data || {}
  const merged = {
    ...prev,
    ...patchData,
    rev: patch.rev ?? prev.rev,
    live_rev: patch.live_rev ?? prev.live_rev,
    slice_revs: patch.slice_revs || prev.slice_revs
  }
  // Fold telemetry-only / partial overview updates into merged.overview without clobbering sibling keys.
  const prevOverview = prev.overview && typeof prev.overview === 'object' ? prev.overview : null
  const patchOverview = patchData.overview && typeof patchData.overview === 'object' ? patchData.overview : null
  const patchOverviewDelta = patchData.overview_patch && typeof patchData.overview_patch === 'object' ? patchData.overview_patch : null
  const hasTeleSummary = Object.prototype.hasOwnProperty.call(patchData, 'telemetry_summary')
  const hasCacheHit = Object.prototype.hasOwnProperty.call(patchData, 'cache_hit_pct')
  const hasWsRecords = Object.prototype.hasOwnProperty.call(patchData, 'workstream_records')
  if (patchOverview || patchOverviewDelta || hasTeleSummary || hasCacheHit || hasWsRecords) {
    const baseOv = patchOverview
      ? (prevOverview ? { ...prevOverview, ...patchOverview } : { ...patchOverview })
      : { ...(prevOverview || {}) }
    if (patchOverviewDelta) {
      for (const k of Object.keys(patchOverviewDelta)) {
        if (k === '__proto__' || k === 'constructor' || k === 'prototype') continue
        baseOv[k] = patchOverviewDelta[k]
      }
    }
    if (hasTeleSummary) baseOv.telemetry_summary = patchData.telemetry_summary
    if (hasCacheHit) baseOv.cache_hit_pct = patchData.cache_hit_pct
    if (hasWsRecords && !patchOverview) baseOv.workstream_records = patchData.workstream_records
    merged.overview = baseOv
  }
  delete merged.overview_patch
  if (!patchData.status && prev.status && typeof prev.status === 'object') {
    const hasWaiting = Object.prototype.hasOwnProperty.call(patchData, 'waiting_reason')
    const hasScopeMetrics = Object.prototype.hasOwnProperty.call(patchData, 'scope_metrics')
    if (hasWaiting || hasScopeMetrics) {
      merged.status = {
        ...prev.status,
        ...(hasWaiting ? { waiting_reason: patchData.waiting_reason } : {}),
        ...(hasScopeMetrics ? { scope_metrics: patchData.scope_metrics } : {})
      }
    }
  }
  const mergedSeq = Math.max(stateBoardSeq(prev), stateBoardSeq(patch.data), Number(patch.board_head_seq ?? patch.head_seq ?? 0) || 0)
  if (mergedSeq > 0) merged.board_head_seq = mergedSeq
  if (Array.isArray(merged.members) && Array.isArray(prev.members) && merged.members !== prev.members) {
    merged.members = reuseArrayItems(prev.members, merged.members, m => String(m.session || m.name || ''))
  }
  if (Array.isArray(merged.messages) && Array.isArray(prev.messages) && merged.messages !== prev.messages) {
    merged.messages = reuseArrayItems(prev.messages, merged.messages, m => String(m.db_id || m.board_seq || m.seq))
  }
  return merged
}

const applyOptimisticReopenState = (prev, payload) => {
  if (!prev || typeof prev !== 'object' || prev.ok !== true) return prev
  const p = payload && typeof payload === 'object' ? payload : {}
  const targetCoordSess = String(p.coordinator_session || p.session_id || '').trim()
  const targetCoordName = String(p.coordinator_name || p.coordinator || '').trim().toLowerCase()
  const isCoordMatch = m => {
    if (!m || typeof m !== 'object') return false
    const sid = String(m.session || m.id || '').trim()
    const nm = String(m.name || m.label || '').trim().toLowerCase()
    const rp = String(m.role_profile || m.role || m.kind || '').trim().toLowerCase()
    if (targetCoordSess && sid === targetCoordSess) return true
    if (targetCoordName && nm === targetCoordName) return true
    return rp === 'coordinator' || rp === 'lead'
  }
  const nextMembers = Array.isArray(prev.members)
    ? prev.members.map(m =>
        isCoordMatch(m)
          ? { ...m, state: 'active', display_state: 'working', status: 'active', triage_tier: 'active', activity_kind: 'coordinating', stopped_ts: null }
          : m
      )
    : prev.members
  const prevCounts = prev.counts || {}
  const prevTreeCounts = prev.tree_counts || prevCounts
  const nextActive = Math.max(1, Number(prevCounts.active) || 0)
  const nextTreeActive = Math.max(1, Number(prevTreeCounts.active) || 0)
  const prevOverview = prev.overview || {}
  const prevProg = prevOverview.summary_progress || {}
  const nextOverview = {
    ...prevOverview,
    scope_cancelled: false,
    reopened: true,
    summary_progress: { ...prevProg, scope_cancelled: false },
    team_preview: Array.isArray(prevOverview.team_preview)
      ? prevOverview.team_preview.map(tm =>
          isCoordMatch(tm)
            ? { ...tm, state: 'active', display_state: 'working', status: 'active', triage_tier: 'active', activity_kind: 'coordinating', stopped_ts: null }
            : tm
        )
      : prevOverview.team_preview,
    workstreams: Array.isArray(prevOverview.workstreams)
      ? prevOverview.workstreams.map(ws => {
          const ms = Array.isArray(ws && ws.members) ? ws.members : []
          const hasCoord = ms.some(isCoordMatch)
          if (!hasCoord) return ws
          return {
            ...ws,
            state: 'active',
            members: ms.map(mm => (isCoordMatch(mm) ? { ...mm, state: 'active', display_state: 'working' } : mm))
          }
        })
      : prevOverview.workstreams
  }
  const prevGraph = prev.graph && typeof prev.graph === 'object' ? prev.graph : null
  const nextGraph = prevGraph
    ? {
        ...prevGraph,
        scope_cancelled: false,
        center: prevGraph.center ? { ...prevGraph.center, state: 'active' } : prevGraph.center,
        nodes: Array.isArray(prevGraph.nodes)
          ? prevGraph.nodes.map(n => (isCoordMatch(n) ? { ...n, state: 'active', retired: false } : n))
          : prevGraph.nodes,
        timeline:
          prevGraph.timeline && typeof prevGraph.timeline === 'object'
            ? {
                ...prevGraph.timeline,
                lanes: Array.isArray(prevGraph.timeline.lanes)
                  ? prevGraph.timeline.lanes.map(ln => {
                      if (!isCoordMatch(ln)) return ln
                      const spList = Array.isArray(ln.spans)
                        ? ln.spans.map((sp, i, arr) => (i === arr.length - 1 ? { ...sp, state: 'working' } : sp))
                        : ln.spans
                      return { ...ln, state: 'working', display_state: 'working', spans: spList }
                    })
                  : prevGraph.timeline.lanes
              }
            : prevGraph.timeline
      }
    : prevGraph
  return {
    ...prev,
    _optimisticReopen: true,
    rev: '',
    live_rev: -1,
    status: {
      ...(prev.status || {}),
      closed: false,
      closed_by: '',
      cancelled: false,
      scope_cancelled: false,
      reopened: true,
      run_status: 'running'
    },
    counts: { ...prevCounts, active: nextActive },
    tree_counts: { ...prevTreeCounts, active: nextTreeActive },
    overview: nextOverview,
    members: nextMembers,
    graph: nextGraph
  }
}

const clearedTsBySid = new Map()
const clearedGenBySid = new Map()

const markStreamCleared = (sid, tsSec = 0, streamGen = 0) => {
  if (!sid) return
  const cap = Math.max(256, getLiveStreamCap())
  const numTs = Number(tsSec) || 0
  if (numTs > 0) {
    if (clearedTsBySid.size >= cap && !clearedTsBySid.has(sid)) {
      const oldest = clearedTsBySid.keys().next().value
      if (oldest !== undefined) clearedTsBySid.delete(oldest)
    }
    clearedTsBySid.set(sid, Math.max(clearedTsBySid.get(sid) || 0, numTs))
  }
  const numGen = Number(streamGen) || 0
  if (numGen > 0) {
    if (clearedGenBySid.size >= cap && !clearedGenBySid.has(sid)) {
      const oldest = clearedGenBySid.keys().next().value
      if (oldest !== undefined) clearedGenBySid.delete(oldest)
    }
    clearedGenBySid.set(sid, Math.max(clearedGenBySid.get(sid) || 0, numGen))
  }
}

const isFullLiveSnap = snap =>
  Boolean(
    snap &&
      typeof snap === 'object' &&
      ('thinking_text' in snap || 'assistant_draft' in snap || (snap.active_tools && typeof snap.active_tools === 'object'))
  )

const isSettledHoldActive = entry => {
  if (!entry || String(entry.phase || '').toLowerCase() !== 'settled') return false
  const clientTs = Number(entry._settledClientTs || 0)
  return clientTs > 0 && Date.now() / 1000 - clientTs < SETTLED_HOLD_S
}

const mergeSnapWithPrev = (prev, snap) => {
  const snapGen = Number(snap && snap.stream_gen) || 0
  const prevGen = Number(prev && prev.stream_gen) || 0
  if (isFullLiveSnap(snap)) {
    return {
      ...snap,
      stream_gen: Math.max(snapGen, prevGen),
      stream_seq: Math.max(Number(snap.stream_seq) || 0, snapGen === prevGen ? Number(prev && prev.stream_seq) || 0 : 0),
      _settledClientTs:
        String(snap.phase || '').toLowerCase() === 'settled'
          ? Number((prev && prev._settledClientTs) || 0) || Date.now() / 1000
          : 0
    }
  }
  if (!prev || (snapGen > 0 && prevGen > 0 && snapGen > prevGen)) {
    return {
      session_id: String((snap && snap.session_id) || (prev && prev.session_id) || ''),
      root_swarm_id: String((snap && snap.root_swarm_id) || (prev && prev.root_swarm_id) || ''),
      scope_id: String((snap && snap.scope_id) || (prev && prev.scope_id) || ''),
      phase: String((snap && snap.phase) || 'thinking'),
      thinking_text: '',
      thinking_started_ts: Number(snap && snap.thinking_started_ts) || 0,
      assistant_draft: '',
      active_tools: {},
      recent_tools: [],
      turn_started_ts: Number(snap && snap.turn_started_ts) || Number(snap && snap.updated_ts) || 0,
      updated_ts: Number(snap && snap.updated_ts) || 0,
      settled_ts: Number(snap && snap.settled_ts) || 0,
      stream_gen: snapGen,
      stream_seq: Number(snap && snap.stream_seq) || 0,
      active_tool_count: Number(snap && snap.active_tool_count) || 0,
      active_tool_label: String((snap && snap.active_tool_label) || ''),
      _settledClientTs: String((snap && snap.phase) || '').toLowerCase() === 'settled' ? Date.now() / 1000 : 0
    }
  }
  const nextPhase = String((snap && snap.phase) || prev.phase || 'thinking')
  const settledNow = nextPhase.toLowerCase() === 'settled'
  return {
    ...prev,
    phase: nextPhase,
    active_tools: settledNow ? {} : prev.active_tools || {},
    active_tool_count: snap && snap.active_tool_count != null ? Number(snap.active_tool_count) || 0 : Object.keys(prev.active_tools || {}).length,
    active_tool_label: String((snap && snap.active_tool_label) ?? prev.active_tool_label ?? ''),
    stream_gen: Math.max(snapGen, prevGen),
    stream_seq: Math.max(Number(snap && snap.stream_seq) || 0, Number(prev.stream_seq) || 0),
    settled_ts: Number((snap && snap.settled_ts) || prev.settled_ts) || 0,
    updated_ts: Math.max(Number(snap && snap.updated_ts) || 0, Number(prev.updated_ts) || 0),
    _settledClientTs: settledNow ? Number(prev._settledClientTs || 0) || Date.now() / 1000 : 0
  }
}

const shouldSkipStaleSnap = (sid, snap, prev) => {
  const snapGen = Number(snap && snap.stream_gen) || 0
  const prevGen = Number(prev && prev.stream_gen) || 0
  const clearedGen = clearedGenBySid.get(sid) || 0
  const snapTs = Number(snap && snap.updated_ts) || 0
  const clearedTs = clearedTsBySid.get(sid) || 0
  if (snapGen > 0 && clearedGen > 0) {
    if (snapGen < clearedGen) return true
    if (snapGen === clearedGen && clearedTs > 0 && snapTs > 0 && snapTs <= clearedTs) return true
  } else if (clearedTs > 0 && snapTs > 0 && snapTs <= clearedTs) {
    return true
  }
  if (!prev) return false
  if (snapGen > 0 && prevGen > 0) {
    if (snapGen < prevGen) return true
    if (snapGen > prevGen) return false
    const snapSeq = Number(snap && snap.stream_seq) || 0
    const prevSeq = Number(prev && prev.stream_seq) || 0
    if (snapSeq > 0 && prevSeq > 0 && snapSeq < prevSeq) return true
  }
  return snapTs > 0 && Number(prev.updated_ts || 0) > 0 && snapTs < Number(prev.updated_ts || 0)
}

const syncLiveStreamsFromMembers = members => {
  if (!Array.isArray(members) || !members.length) return
  setKnownActiveMembers(members.filter(m => m && !isRetiredMember(m) && !isDormantMember(m)).length)
  const cap = getLiveStreamCap()
  const cur = $liveStreams.get()
  let next = null
  for (const m of members) {
    if (!m || !m.session) continue
    const sid = String(m.session)
    const snap = m.live_stream
    if (snap && typeof snap === 'object') {
      const prev = (next || cur)[sid]
      if (shouldSkipStaleSnap(sid, snap, prev)) continue
      const snapGen = Number(snap.stream_gen) || 0
      const clearedGen = clearedGenBySid.get(sid) || 0
      const snapTs = Number(snap.updated_ts || 0)
      const clearedTs = clearedTsBySid.get(sid) || 0
      if (snapGen > clearedGen && snapGen > 0) clearedGenBySid.delete(sid)
      if (clearedTs > 0 && snapTs > clearedTs) clearedTsBySid.delete(sid)
      const merged = mergeSnapWithPrev(prev, snap)
      if (!prev || merged !== prev) {
        if (!next) next = { ...cur }
        next[sid] = merged
      }
    } else if (
      cur[sid] &&
      !isSettledHoldActive(cur[sid]) &&
      (String(m.state || '').toLowerCase() !== 'active' || String(cur[sid].phase || '').toLowerCase() === 'settled')
    ) {
      if (!next) next = { ...cur }
      delete next[sid]
    }
  }
  if (next) $liveStreams.set(pruneMapObj(next, cap))
  syncLiveActivitiesFromMembers(members)
}

const syncLiveActivitiesFromMembers = members => {
  if (!Array.isArray(members) || !members.length) return
  const cur = $liveActivities.get()
  let next = null
  const nowSec = Date.now() / 1000
  for (const m of members) {
    if (!m || !m.session) continue
    const sid = String(m.session)
    const prev = (next || cur)[sid]
    if (!prev) continue
    const retired = isRetiredMember(m)
    const st = String(m.display_state || m.state || '').toLowerCase()
    const parked = !retired && isParkedState(st)
    const age = prev._clientTs ? nowSec - prev._clientTs : Infinity
    if (retired || (parked && age > 1.8 && (!m.activity_kind || m.activity_kind === 'standby'))) {
      if (!next) next = { ...cur }
      delete next[sid]
    }
  }
  if (next) $liveActivities.set(next)
}

const isSettledStreamEntry = entry =>
  Boolean(entry && (String(entry.phase || '').toLowerCase() === 'settled' || Number(entry._settledClientTs) > 0 || Number(entry.settled_ts) > 0))

const ACTIVITY_MAX_IDLE_S = 1800

const pruneMapObj = (obj, maxEntries) => {
  const keys = Object.keys(obj)
  if (keys.length <= maxEntries) return obj
  const settledKeys = keys
    .filter(k => isSettledStreamEntry(obj[k]))
    .sort((a, b) => Number((obj[a] && obj[a].updated_ts) || 0) - Number((obj[b] && obj[b].updated_ts) || 0))
  const dropNeed = keys.length - maxEntries
  const out = { ...obj }
  let dropped = 0
  for (const k of settledKeys) {
    if (dropped >= dropNeed) break
    delete out[k]
    dropped += 1
  }
  // Hard ceiling so orphaned non-settled streams never leak indefinitely.
  const hardMax = Math.max(maxEntries * 4, 64)
  const remKeys = Object.keys(out)
  if (remKeys.length > hardMax) {
    const oldest = remKeys.sort((a, b) => Number((out[a] && out[a].updated_ts) || 0) - Number((out[b] && out[b].updated_ts) || 0))
    for (let i = 0; i < remKeys.length - hardMax; i++) delete out[oldest[i]]
  }
  return out
}

const pruneActivityMapObj = (obj, maxEntries) => {
  const nowSec = Date.now() / 1000
  const out = {}
  const fresh = []
  for (const [k, v] of Object.entries(obj || {})) {
    const ts = Number((v && (v._clientTs || v.updated_ts)) || 0)
    if (ts > 0 && nowSec - ts > ACTIVITY_MAX_IDLE_S) continue
    fresh.push([k, v, ts])
  }
  if (fresh.length > maxEntries) {
    fresh.sort((a, b) => a[2] - b[2])
    fresh.splice(0, fresh.length - maxEntries)
  }
  for (const [k, v] of fresh) out[k] = v
  return out
}

const applyLiveStreamEvent = (evtName, payload) => {
  const sid = String((payload && (payload.session_id || payload.member_session || payload.tip_session_id)) || '').trim()
  if (!sid) return
  const payloadTs = Number(payload && payload.ts) || 0
  const nowSec = payloadTs || Date.now() / 1000
  const inGen = Number(payload && payload.stream_gen) || 0
  const inSeq = Number(payload && (payload.seq ?? payload.stream_seq)) || 0
  const cur = $liveStreams.get()
  const notifyLane = () => {
    notifyLaneSync(sid)
  }

  if (evtName === 'stream.clear') {
    const prev = cur[sid]
    const prevGen = Number(prev && prev.stream_gen) || 0
    if (inGen > 0 && prevGen > 0 && inGen < prevGen) return
    markStreamCleared(sid, payloadTs, Math.max(inGen, prevGen))
    if (prev) {
      const next = { ...cur }
      delete next[sid]
      $liveStreams.set(next)
    }
    notifyLane()
    return
  }

  const prevClearedGen = clearedGenBySid.get(sid) || 0
  const prevClearedTs = clearedTsBySid.get(sid) || 0
  if (inGen > 0 && prevClearedGen > 0) {
    if (inGen < prevClearedGen) return
    if (inGen === prevClearedGen && prevClearedTs > 0 && payloadTs > 0 && payloadTs <= prevClearedTs) return
    if (inGen > prevClearedGen || (prevClearedTs > 0 && payloadTs > prevClearedTs)) {
      clearedGenBySid.delete(sid)
      clearedTsBySid.delete(sid)
    }
  } else if (prevClearedTs > 0 && payloadTs > 0) {
    if (payloadTs <= prevClearedTs) return
    clearedTsBySid.delete(sid)
  }

  const existing = cur[sid]
  const existingGen = Number(existing && existing.stream_gen) || 0
  if (existing && inGen > 0 && existingGen > 0) {
    if (inGen < existingGen) return
    const existingSeq = Number(existing.stream_seq) || 0
    if (inGen === existingGen && inSeq > 0 && existingSeq > 0 && inSeq < existingSeq) return
  }
  const freshTurn = !existing || (inGen > 0 && existingGen > 0 && inGen > existingGen)
  const prev = freshTurn
    ? {
        session_id: sid,
        root_swarm_id: String((payload && payload.root_swarm_id) || ''),
        scope_id: String((payload && payload.scope_id) || ''),
        phase: 'thinking',
        thinking_text: '',
        thinking_started_ts: 0,
        assistant_draft: '',
        active_tools: {},
        recent_tools: [],
        turn_started_ts: Number(payload && payload.turn_started_ts) || nowSec,
        settled_ts: 0,
        stream_gen: inGen,
        stream_seq: inSeq,
        updated_ts: nowSec,
        _settledClientTs: 0,
        _clientTs: Date.now() / 1000
      }
    : existing
  const nextEntry = {
    ...prev,
    active_tools: { ...(prev.active_tools || {}) },
    recent_tools: [...(prev.recent_tools || [])],
    stream_gen: Math.max(inGen, Number(prev.stream_gen) || 0),
    stream_seq: inGen === (Number(prev.stream_gen) || 0) ? Math.max(inSeq, Number(prev.stream_seq) || 0) : inSeq || Number(prev.stream_seq) || 0,
    updated_ts: Math.max(nowSec, Number(prev.updated_ts) || 0),
    _clientTs: Date.now() / 1000
  }
  if (evtName === 'stream.settled') {
    nextEntry.active_tools = {}
    nextEntry.phase = 'settled'
    nextEntry.settled_ts = Number(payload && (payload.settled_ts || payload.ts)) || nowSec
    nextEntry._settledClientTs = Date.now() / 1000
    if (payload && payload.thinking_text) nextEntry.thinking_text = tailCap(payload.thinking_text)
    if (payload && payload.assistant_draft) nextEntry.assistant_draft = tailCap(payload.assistant_draft)
    $liveStreams.set(pruneMapObj({ ...cur, [sid]: nextEntry }, getLiveStreamCap()))
    notifyLane()
    return
  }
  nextEntry.settled_ts = 0
  nextEntry._settledClientTs = 0
  if (evtName === 'reasoning.delta' || evtName === 'thinking.delta') {
    const chunk = String((payload && payload.delta) || '')
    const append = payload && payload.append !== false
    nextEntry.thinking_text = tailCap(append ? (prev.thinking_text || '') + chunk : chunk)
    nextEntry.thinking_started_ts = Number(payload && payload.thinking_started_ts) || prev.thinking_started_ts || nowSec
    nextEntry.turn_started_ts = Number(payload && payload.turn_started_ts) || prev.turn_started_ts || nowSec
    if (!Object.keys(nextEntry.active_tools).length) nextEntry.phase = (payload && payload.phase) || 'thinking'
  } else if (evtName === 'stream.delta') {
    const chunk = String((payload && payload.delta) || '')
    const append = payload && payload.append !== false
    nextEntry.assistant_draft = tailCap(append ? (prev.assistant_draft || '') + chunk : chunk)
    nextEntry.turn_started_ts = Number(payload && payload.turn_started_ts) || prev.turn_started_ts || nowSec
    if (!Object.keys(nextEntry.active_tools).length) nextEntry.phase = (payload && payload.phase) || 'streaming'
  } else if (evtName === 'tool.start') {
    const tid = String((payload && payload.tool_call_id) || '') || `t-${Math.round(nowSec * 1000)}`
    nextEntry.active_tools[tid] = {
      tool_call_id: tid,
      tool_name: String((payload && payload.tool_name) || ''),
      emoji: String((payload && payload.emoji) || ''),
      label: String((payload && (payload.label || payload.tool_name)) || 'Running tool'),
      args_preview: String((payload && payload.args_preview) || '').slice(0, 512),
      started_ts: Number(payload && payload.started_ts) || nowSec
    }
    nextEntry.phase = 'tool_running'
  } else if (evtName === 'tool.complete') {
    const tid = String((payload && payload.tool_call_id) || '')
    const prevTool = (tid && nextEntry.active_tools[tid]) || {}
    if (tid) delete nextEntry.active_tools[tid]
    const doneEntry = {
      ...prevTool,
      tool_call_id: tid || prevTool.tool_call_id || '',
      tool_name: String((payload && payload.tool_name) || prevTool.tool_name || ''),
      emoji: String((payload && payload.emoji) || prevTool.emoji || ''),
      label: String((payload && payload.label) || prevTool.label || ''),
      args_preview: String((payload && payload.args_preview) || prevTool.args_preview || ''),
      started_ts: Number((payload && payload.started_ts) || prevTool.started_ts || nowSec),
      ok: payload ? payload.ok !== false : true,
      duration_s: Number(payload && payload.duration_s) || 0,
      ended_ts: Number(payload && payload.ended_ts) || nowSec
    }
    const filteredRecent = nextEntry.recent_tools.filter(rt => !doneEntry.tool_call_id || rt.tool_call_id !== doneEntry.tool_call_id)
    filteredRecent.push(doneEntry)
    nextEntry.recent_tools = filteredRecent.slice(-12)
    nextEntry.phase = Object.keys(nextEntry.active_tools).length ? 'tool_running' : (payload && payload.phase) || 'awaiting_tool'
    notifyLane()
  } else {
    return
  }
  $liveStreams.set(pruneMapObj({ ...cur, [sid]: nextEntry }, getLiveStreamCap()))
}

const setLiveStreamSnapshot = (sessionId, snap, msgTs = 0) => {
  const sid = String(sessionId || '').trim()
  if (!sid) return
  const cur = $liveStreams.get()
  const prev = cur[sid]
  if (!snap || typeof snap !== 'object') {
    const clientAge = prev && prev._clientTs ? Date.now() / 1000 - prev._clientTs : Infinity
    if (isSettledHoldActive(prev) || (prev && clientAge < 1.5 && !(msgTs > 0 && msgTs >= Number(prev.updated_ts || 0)))) {
      return
    }
    const prevGen = Number(prev && prev.stream_gen) || 0
    markStreamCleared(sid, Number(msgTs) || Number(prev && prev.updated_ts) || 0, prevGen)
    if (prev) {
      const next = { ...cur }
      delete next[sid]
      $liveStreams.set(next)
    }
    return
  }
  if (shouldSkipStaleSnap(sid, snap, prev)) return
  const snapGen = Number(snap.stream_gen || 0)
  const snapTs = Number(snap.updated_ts || 0)
  if (snapGen > 0) clearedGenBySid.delete(sid)
  if (snapTs > 0) clearedTsBySid.delete(sid)
  const merged = mergeSnapWithPrev(prev, snap)
  if (prev && merged === prev) return
  $liveStreams.set(pruneMapObj({ ...cur, [sid]: merged }, getLiveStreamCap()))
}

export const mergeTranscriptData = (
  prev,
  next,
  fallbackKey = '',
  { maxItems = TRANSCRIPT_MAX_ITEMS, isOlderPage = false, isIncremental = false } = {}
) => {
  if (!next || typeof next !== 'object') return prev
  if (next.ok === false) return next
  const nextItems = Array.isArray(next.items) ? next.items.slice() : []
  nextItems.sort((a, b) => (Number(a && a.id) || 0) - (Number(b && b.id) || 0))
  const prevItems = prev && prev.ok && Array.isArray(prev.items) ? prev.items : []
  const byId = new Map()
  for (const it of prevItems) if (it && it.id != null) byId.set(Number(it.id), it)
  for (const it of nextItems) if (it && it.id != null) byId.set(Number(it.id), it)
  const mergedItems = byId.size ? [...byId.values()].sort((a, b) => Number(a.id) - Number(b.id)) : nextItems
  // Hard ceiling for BOTH directions: live merges keep the newest window, older pages keep the
  // oldest window the reader just paged into. Neither may grow the lane past `maxItems`.
  const overCap = mergedItems.length > maxItems
  const capped = overCap
    ? isOlderPage
      ? mergedItems.slice(0, maxItems)
      : mergedItems.slice(-maxItems)
    : mergedItems
  const maxItemId = capped.length ? Number(capped[capped.length - 1].id) || 0 : 0
  const minItemId = capped.length ? Number(capped[0].id) || 0 : 0
  const head = Math.max(Number((prev && prev.head) || 0), Number(next.head || 0), maxItemId)
  const oldestId = minItemId || Number(next.oldest_id || (prev && prev.oldest_id) || 0)
  const hasMoreOlder = isOlderPage
    ? Boolean(next.has_more_older)
    : isIncremental && prev && prev.ok && 'has_more_older' in prev
      ? Boolean(prev.has_more_older)
      : 'has_more_older' in next
        ? Boolean(next.has_more_older)
        : Boolean(prev && prev.has_more_older)
  const totalCount = Math.max(Number((prev && prev.total_count) || 0), Number(next.total_count || 0), capped.length)
  const merged = {
    ...(prev && prev.ok ? prev : {}),
    ...next,
    items: capped,
    head,
    oldest_id: oldestId,
    has_more_older: hasMoreOlder,
    total_count: totalCount,
    count: capped.length
  }
  if (fallbackKey) {
    if (txCacheByKey.size >= 64) {
      const oldest = txCacheByKey.keys().next().value
      if (oldest !== undefined) txCacheByKey.delete(oldest)
    }
    txCacheByKey.set(fallbackKey, merged)
  }
  return merged
}

// Per-session projected stream selector: streaming deltas in Agent A never re-render Agent B.
function useMemberLiveStream(sessionId, tipSessionId, fallbackSnap) {
  const pickLatest = () => {
    const streams = $liveStreams.get() || {}
    const aRaw = sessionId ? streams[sessionId] : null
    const bRaw = tipSessionId && tipSessionId !== sessionId ? streams[tipSessionId] : null
    if (!aRaw && !bRaw) return null
    if (aRaw && bRaw) return (Number(bRaw.updated_ts) || 0) > (Number(aRaw.updated_ts) || 0) ? bRaw : aRaw
    return aRaw || bRaw || null
  }
  const picked = useSyncExternalStore($liveStreams.subscribe, pickLatest, pickLatest)
  const clearedGen = Math.max(
    sessionId ? clearedGenBySid.get(sessionId) || 0 : 0,
    tipSessionId ? clearedGenBySid.get(tipSessionId) || 0 : 0
  )
  const clearedTs = Math.max(
    sessionId ? clearedTsBySid.get(sessionId) || 0 : 0,
    tipSessionId ? clearedTsBySid.get(tipSessionId) || 0 : 0
  )
  const isUnexpired = s => {
    if (!s || typeof s !== 'object') return false
    const g = Number(s.stream_gen) || 0
    const ts = Number(s.updated_ts) || 0
    if (g > 0 && clearedGen > 0) {
      if (g < clearedGen) return false
      if (g === clearedGen && clearedTs > 0 && ts > 0 && ts <= clearedTs) return false
      return true
    }
    return !(clearedTs > 0 && ts > 0 && ts <= clearedTs)
  }
  const pick = isUnexpired(picked) ? picked : null
  const validFallback = isUnexpired(fallbackSnap) ? fallbackSnap : null
  if (pick && validFallback) {
    const pGen = Number(pick.stream_gen) || 0
    const fGen = Number(validFallback.stream_gen) || 0
    if (pGen > 0 && fGen > 0 && pGen !== fGen) return pGen > fGen ? pick : validFallback
    if (isFullLiveSnap(pick) && !isFullLiveSnap(validFallback)) return pick
    return (Number(pick.updated_ts) || 0) >= (Number(validFallback.updated_ts) || 0) ? pick : validFallback
  }
  return pick || validFallback || null
}

const normalizeActivityKind = raw => {
  const k = String(raw || '').toLowerCase().trim()
  if (!k) return ''
  if (k === 'think' || k === 'thinking' || k === 'reasoning') return 'thinking'
  if (k === 'edit' || k === 'write' || k === 'writing' || k === 'coding' || k === 'patch') return 'writing'
  if (k === 'read' || k === 'reading' || k === 'inspect') return 'reading'
  if (k === 'search' || k === 'searching' || k === 'grep' || k === 'find' || k === 'browser' || k === 'web') return 'searching'
  if (k === 'run' || k === 'running' || k === 'exec' || k === 'terminal' || k === 'tool' || k === 'shell') return 'running'
  if (k === 'wait' || k === 'waiting_tool' || k === 'awaiting_tool' || k === 'monitoring') return 'waiting_tool'
  if (k === 'coord' || k === 'coordinate' || k === 'coordinating' || k === 'post' || k === 'spawn' || k === 'delegate' || k === 'message') return 'coordinating'
  if (k === 'review' || k === 'reviewing' || k === 'verify' || k === 'audit') return 'reviewing'
  if (k === 'done' || k === 'submit' || k === 'completed' || k === 'passed' || k === 'shipped') return 'done'
  if (k === 'blocked' || k === 'escalate' || k === 'failed' || k === 'error') return 'blocked'
  if (k === 'standby' || k === 'idle' || k === 'parked' || k === 'waiting') return 'standby'
  return ''
}

const inferActivityKindFromTool = toolName => {
  const n = String(toolName || '').toLowerCase().trim()
  if (!n) return 'running'
  if (/read_file|view_file|cat|head|tail|inspect|list_dir|stat/.test(n)) return 'reading'
  if (/search|grep|find|ripgrep|glob|web_search|fetch|browser|crawl/.test(n)) return 'searching'
  if (/write_file|edit_file|patch|replace|apply_diff|create_file|multi_replace/.test(n)) return 'writing'
  if (/swarm_post|swarm_say|swarm_spawn|swarm_wake|swarm_delegate|send_message|post_message|handoff|assign/.test(n)) return 'coordinating'
  if (/review|verdict|verify|audit|lint|check/.test(n)) return 'reviewing'
  if (/wait|sleep|poll|watch/.test(n)) return 'waiting_tool'
  if (/submit|complete|finish|close/.test(n)) return 'done'
  return 'running'
}

const applyLiveActivityEvent = (evtName, payload) => {
  const p = payload && typeof payload === 'object' ? payload : {}
  const nowSec = Number(p.ts) || Date.now() / 1000
  const cur = $liveActivities.get()
  if (evtName === 'scope.closed' || evtName === 'scope_closed' || evtName === 'scope.cancelled' || evtName === 'scope_cancelled') {
    const scopeId = String(p.scope_id || '').trim()
    const rootId = String(p.root_swarm_id || p.root_id || '').trim()
    let changed = false
    const next = {}
    for (const [k, v] of Object.entries(cur)) {
      const hitScope = scopeId && v && v.scope_id === scopeId
      const hitRoot = rootId && v && v.root_swarm_id === rootId
      if (hitScope || hitRoot) changed = true
      else next[k] = v
    }
    if (changed) $liveActivities.set(next)
    return
  }
  const sid = String(p.session_id || p.member_session || p.tip_session_id || '').trim()
  if (!sid) return
  if (evtName === 'activity.clear' || evtName === 'stream.clear') {
    if (!cur[sid]) return
    const next = { ...cur }
    delete next[sid]
    $liveActivities.set(next)
    return
  }
  const prev = cur[sid] || {}
  let kind = ''
  let detail = ''
  let toolName = String(p.tool_name || prev.tool_name || '')
  let phase = String(p.phase || prev.phase || '')
  let state = String(p.state || prev.state || '')
  if (evtName === 'activity.update') {
    kind = normalizeActivityKind(p.activity_kind || p.kind || (p.tool_name ? inferActivityKindFromTool(p.tool_name) : ''))
    detail = cleanUiText(p.activity_detail || p.detail || p.label || '')
    toolName = String(p.tool_name || '')
    phase = String(p.phase || '')
    state = String(p.state || '')
  } else if (evtName === 'tool.generating') {
    kind = normalizeActivityKind(p.activity_kind || p.kind) || 'thinking'
    detail = cleanUiText(p.activity_detail || p.detail || p.label || (p.tool_name ? `Preparing ${p.tool_name}` : ''))
    toolName = String(p.tool_name || '')
    phase = 'thinking'
  } else if (evtName === 'tool.start') {
    kind = normalizeActivityKind(p.activity_kind || p.kind) || inferActivityKindFromTool(p.tool_name || p.label)
    detail = cleanUiText(p.activity_detail || p.label || p.args_preview || p.tool_name || '')
    toolName = String(p.tool_name || '')
    phase = 'tool_running'
  } else if (evtName === 'tool.complete') {
    kind = normalizeActivityKind(p.activity_kind) || 'thinking'
    detail = cleanUiText(p.activity_detail || '')
    toolName = ''
    phase = 'thinking'
  } else if (evtName === 'reasoning.delta' || evtName === 'thinking.delta') {
    kind = 'thinking'
    detail = prev.activity_kind === 'thinking' ? prev.activity_detail || '' : ''
    phase = 'thinking'
  } else if (evtName === 'stream.delta') {
    kind = 'writing'
    detail = prev.activity_kind === 'writing' ? prev.activity_detail || '' : ''
    phase = 'streaming'
  } else if (evtName === 'stream.settled') {
    if (cur[sid]) {
      const next = { ...cur }
      delete next[sid]
      $liveActivities.set(next)
    }
    return
  } else if (evtName.startsWith('step.')) {
    const sub = evtName.slice(5).toLowerCase()
    if (sub === 'done' || sub === 'completed' || sub === 'passed') {
      kind = 'done'
      detail = cleanUiText(p.summary || p.step_name || '')
    } else if (sub === 'failed' || sub === 'blocked' || sub === 'error') {
      kind = 'blocked'
      detail = cleanUiText(p.summary || p.error || p.step_name || '')
    } else if (sub === 'started' || sub === 'running' || sub === 'active') {
      kind = 'writing'
      detail = cleanUiText(p.step_name || p.label || '')
    } else {
      return
    }
  } else {
    return
  }
  const nextEntry = {
    session_id: sid,
    root_swarm_id: String(p.root_swarm_id || p.root_id || prev.root_swarm_id || ''),
    scope_id: String(p.scope_id || prev.scope_id || ''),
    activity_kind: kind,
    activity_detail: detail,
    tool_name: toolName,
    phase,
    state,
    since_ts: kind && kind === prev.activity_kind && prev.since_ts ? prev.since_ts : nowSec,
    updated_ts: nowSec,
    _clientTs: Date.now() / 1000
  }
  $liveActivities.set(pruneActivityMapObj({ ...cur, [sid]: nextEntry }, getLiveStreamCap()))
}

function projectStreamPhaseSig(s) {
  if (!s || typeof s !== 'object') return ''
  const tools = s.active_tools && typeof s.active_tools === 'object' ? Object.values(s.active_tools) : []
  const t0 = tools[0]
  return [
    s.phase || '',
    s.active_tool_kind || s.activity_kind || '',
    s.active_tool_name || (t0 && t0.tool_name) || '',
    s.activity_detail || (t0 && t0.label) || '',
    (t0 && t0.started_ts) || '',
    tools.length
  ].join('\u0001')
}

function projectActivitySig(a) {
  if (!a || typeof a !== 'object') return ''
  return [a.activity_kind || '', a.activity_detail || '', a.tool_name || '', a.phase || '', a.state || '', a.since_ts || ''].join('\u0001')
}

function useMemberLiveActivity(m, fallbackStream = null) {
  const sid = String((m && m.session) || '')
  const tip = String((m && m.tip_session_id) || '')
  // Projected per-session selectors: only re-render when THIS member's phase/tool fields change.
  // Streaming text deltas in this member or ANY other member produce the exact same snapshot string.
  const actSnap = useSyncExternalStore(
    $liveActivities.subscribe,
    () => {
      const map = $liveActivities.get() || {}
      const actA = sid ? map[sid] : null
      const actB = tip && tip !== sid ? map[tip] : null
      const ev = actA && actB ? ((Number(actB.updated_ts) || 0) > (Number(actA.updated_ts) || 0) ? actB : actA) : actA || actB || null
      return projectActivitySig(ev)
    },
    () => ''
  )
  const strPhaseSnap = useSyncExternalStore(
    $liveStreams.subscribe,
    () => {
      const map = $liveStreams.get() || {}
      const stA = sid ? map[sid] : null
      const stB = tip && tip !== sid ? map[tip] : null
      const st = stA && stB ? ((Number(stB.updated_ts) || 0) > (Number(stA.updated_ts) || 0) ? stB : stA) : stA || stB || null
      return projectStreamPhaseSig(st)
    },
    () => ''
  )
  const activities = $liveActivities.get() || {}
  const streams = $liveStreams.get() || {}
  const actA = sid ? activities[sid] : null
  const actB = tip && tip !== sid ? activities[tip] : null
  const liveEv = actA && actB ? ((Number(actB.updated_ts) || 0) > (Number(actA.updated_ts) || 0) ? actB : actA) : actA || actB || null
  const stA = sid ? streams[sid] : null
  const stB = tip && tip !== sid ? streams[tip] : null
  const liveStr = stA && stB ? ((Number(stB.updated_ts) || 0) > (Number(stA.updated_ts) || 0) ? stB : stA) : stA || stB || fallbackStream || (m && m.live_stream) || null
  void actSnap
  void strPhaseSnap

  const retired = isRetiredMember(m)
  const dormant = isDormantMember(m)
  const settled = isSettledMember(m)
  const rawState = String((m && (m.display_state || m.state)) || '').toLowerCase()
  const waitingOnWorkers = Array.isArray(m && m.waiting_on_workers) ? m.waiting_on_workers.filter(Boolean) : []
  const streamActiveTools = liveStr && liveStr.active_tools && typeof liveStr.active_tools === 'object' ? Object.values(liveStr.active_tools) : []
  const streamHasLiveActivity = Boolean(
    liveStr &&
      String(liveStr.phase || '').toLowerCase() !== 'settled' &&
      (streamActiveTools.length > 0 || String(liveStr.phase || '').toLowerCase() === 'thinking' || String(liveStr.phase || '').toLowerCase() === 'streaming')
  )
  const liveActiveEv = Boolean(liveEv && liveEv.activity_kind && !['standby', 'done', 'blocked'].includes(liveEv.activity_kind))
  const working = !retired && ((!settled && (isWorkingState(rawState) || streamHasLiveActivity)) || liveActiveEv)

  const evKind = liveEv ? normalizeActivityKind(liveEv.activity_kind) : ''
  const strTool = streamActiveTools[0] || null
  const strKind = liveStr
    ? normalizeActivityKind(liveStr.active_tool_kind || liveStr.activity_kind) ||
      (strTool ? inferActivityKindFromTool(strTool.tool_name || strTool.label) : '') ||
      normalizeActivityKind(liveStr.phase === 'thinking' ? 'thinking' : liveStr.phase === 'streaming' ? 'writing' : '')
    : ''
  const memKind = normalizeActivityKind((m && m.activity_kind) || (m && m.live_activity && m.live_activity.kind) || '')

  const isCancelledMember =
    isCancelledState(rawState) ||
    isCancelledState(memberFinalStepState(m)) ||
    (retired && isCancelledState(m && m.final_step_state)) ||
    /^cancelled$|^canceled$|^stopped$/i.test(String((liveEv && liveEv.activity_detail) || (m && m.activity_detail) || '').trim())

  let activityKind = ''
  if (isCancelledMember && !working) activityKind = 'cancelled'
  else if (retired || (settled && !working)) activityKind = 'done'
  else if (evKind) activityKind = evKind
  else if (strKind && (working || streamHasLiveActivity)) activityKind = strKind
  else if (memKind && (working || memKind === 'waiting_tool' || memKind === 'blocked' || memKind === 'done')) activityKind = memKind
  else if (waitingOnWorkers.length > 0) activityKind = 'waiting_tool'

  const phase = String((liveEv && liveEv.phase) || (liveStr && liveStr.phase) || '')
  const animState = isCancelledMember && !working
    ? 'cancelled'
    : retired || (settled && !working)
      ? 'done'
      : waitingOnWorkers.length > 0 && !working && !evKind
        ? 'waiting_tool'
        : resolveAvatarAnimState({ state: rawState, phase, activityKind, retired })

  const isStandby =
    !retired &&
    !settled &&
    !working &&
    animState === 'standby' &&
    waitingOnWorkers.length === 0 &&
    !isCancelledState(rawState)

  const activityDetail = cleanUiText(
    (liveEv && liveEv.activity_detail) ||
      (liveStr && liveStr.activity_detail) ||
      (m && m.activity_detail) ||
      (m && m.live_activity && (m.live_activity.detail || m.live_activity.label)) ||
      (waitingOnWorkers.length > 0 ? `Monitoring ${waitingOnWorkers.length} active` : '')
  )

  const toolName = String((liveEv && liveEv.tool_name) || (strTool && strTool.tool_name) || (liveStr && liveStr.active_tool_name) || (m && m.tool_name) || '')
  const sinceTs = Number(
    (liveEv && liveEv.since_ts) ||
      (strTool && strTool.started_ts) ||
      (m && m.thinking_since_ts) ||
      (m && m.live_activity && m.live_activity.since_ts) ||
      0
  )

  const baseLiveAct = m && m.live_activity && m.live_activity.label ? m.live_activity : null
  const pillKindMap = {
    thinking: 'think',
    writing: 'edit',
    reading: 'read',
    searching: 'search',
    running: 'run',
    waiting_tool: 'wait',
    coordinating: 'post',
    reviewing: 'read',
    done: 'submit',
    blocked: 'escalate'
  }
  const liveAct =
    !retired && (working || animState === 'waiting_tool')
      ? baseLiveAct && (!liveEv || !liveEv.activity_detail)
        ? { ...baseLiveAct, kind: pillKindMap[animState] || baseLiveAct.kind || 'think', detail: activityDetail || baseLiveAct.detail || baseLiveAct.label }
        : activityDetail
          ? {
              kind: pillKindMap[animState] || 'think',
              label: activityDetail,
              detail: activityDetail,
              since_ts: sinceTs
            }
          : null
      : null

  return {
    activityKind,
    activityDetail,
    toolName,
    phase,
    animState,
    working,
    retired,
    dormant,
    settled,
    isStandby,
    waitingOnWorkers,
    liveAct,
    liveStr,
    sinceTs
  }
}

// Older persisted blobs may predate a key; read through defaults, never index raw.
const uiAt = (ui, key, field) => (ui && ui[field] && ui[field][key]) || undefined

const COMPOSER_DRAFT_CAP = 64
const _composerDrafts = new Map()
const getComposerDraft = key => {
  const k = String(key || '')
  return k && _composerDrafts.has(k) ? _composerDrafts.get(k) : ''
}
const setComposerDraft = (key, value) => {
  const k = String(key || '')
  if (!k) return
  const v = String(value || '')
  if (!v) {
    _composerDrafts.delete(k)
    return
  }
  if (_composerDrafts.has(k)) _composerDrafts.delete(k)
  else if (_composerDrafts.size >= COMPOSER_DRAFT_CAP) {
    const oldest = _composerDrafts.keys().next().value
    if (oldest !== undefined) _composerDrafts.delete(oldest)
  }
  _composerDrafts.set(k, v)
}
const clearComposerDraft = key => {
  const k = String(key || '')
  if (k) _composerDrafts.delete(k)
}

/** Shared WCAG 2.2 AA modal focus trap + Escape (IME-safe) + return-focus hook. */
function useModalFocusTrap(ref, open, onClose) {
  const onCloseRef = useRef(onClose)
  onCloseRef.current = onClose
  useEffect(() => {
    if (!open || typeof document === 'undefined') return undefined
    const root = ref && ref.current
    const prevFocus = document.activeElement && typeof document.activeElement.focus === 'function' ? document.activeElement : null
    const getFocusables = () => {
      if (!root || typeof root.querySelectorAll !== 'function') return []
      return [...root.querySelectorAll('a[href],button:not([disabled]),textarea:not([disabled]),input:not([disabled]),select:not([disabled]),[tabindex]:not([tabindex="-1"])')].filter(
        el => el && el.offsetParent !== null
      )
    }
    if (root) {
      const f = getFocusables()
      if (f.length) {
        try { f[0].focus() } catch { /* ignore */ }
      } else if (typeof root.focus === 'function') {
        try { root.focus() } catch { /* ignore */ }
      }
    }
    const onKey = ev => {
      if (!ev || ev.isComposing || ev.keyCode === 229) return
      if (ev.key === 'Escape') {
        ev.stopPropagation()
        if (typeof ev.stopImmediatePropagation === 'function') ev.stopImmediatePropagation()
        if (typeof onCloseRef.current === 'function') onCloseRef.current()
        return
      }
      if (ev.key !== 'Tab' || !root) return
      const focusables = getFocusables()
      if (!focusables.length) {
        ev.preventDefault()
        return
      }
      const first = focusables[0]
      const last = focusables[focusables.length - 1]
      const cur = document.activeElement
      if (ev.shiftKey) {
        if (cur === first || !root.contains(cur)) {
          ev.preventDefault()
          last.focus()
        }
      } else if (cur === last || !root.contains(cur)) {
        ev.preventDefault()
        first.focus()
      }
    }
    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('keydown', onKey, true)
      if (prevFocus && prevFocus.isConnected && typeof prevFocus.focus === 'function') {
        try { prevFocus.focus() } catch { /* ignore */ }
      }
    }
  }, [ref, open])
}

const prune = state => {
  const keys = Object.keys((state && state.expanded) || {})
  const openStepSrc = (state && state.openSteps) || {}
  const stepKeys = Object.keys(openStepSrc)
  const maxOpenSteps = UI_CAP * 4
  if (keys.length <= UI_CAP && stepKeys.length <= maxOpenSteps) return state
  const keep = keys.length <= UI_CAP ? new Set(keys) : new Set(keys.slice(-UI_CAP))
  const grab = src => Object.fromEntries(Object.entries(src || {}).filter(([k]) => keep.has(k)))
  const nextOpenSteps =
    stepKeys.length <= maxOpenSteps
      ? openStepSrc
      : Object.fromEntries(stepKeys.slice(-maxOpenSteps).map(k => [k, openStepSrc[k]]))
  return {
    expanded: grab(state.expanded),
    tab: grab(state.tab),
    height: grab(state.height),
    scopeId: grab(state.scopeId),
    openSteps: nextOpenSteps,
    pastSwarm: grab(state.pastSwarm)
  }
}

const patchUi = (_key, value) => {
  const cur = $ui.get()
  $ui.set(prune({ ...cur, ...value }))
}

const setExpanded = (key, on) => patchUi(key, { expanded: { ...($ui.get().expanded || {}), [key]: on } })
const setTab = (key, tab) => patchUi(key, { tab: { ...($ui.get().tab || {}), [key]: tab } })
const setHeight = (key, px) => patchUi(key, { height: { ...($ui.get().height || {}), [key]: px } })
const setScopeId = (key, scopeId) => patchUi(key, { scopeId: { ...($ui.get().scopeId || {}), [key]: scopeId } })
const setPastSwarm = (key, swarmId) =>
  patchUi(key, { pastSwarm: { ...($ui.get().pastSwarm || {}), [key]: String(swarmId || '') } })


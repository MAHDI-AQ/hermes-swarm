/**
 * hermes-swarm v8 — zero-freeze fractal swarm cockpit of a session, inside that session.
 *
 * One contribution: `composer.top` (+ palette, keybind, composer action & middleware).
 * Event-driven WS (`hello` / `patch` / `lane_delta` / `heartbeat`) + Gateway `ctx.onEvent`
 * + SSE `/events` fallback with structural reference-preserving reconciliation and
 * Hermes-native live member session streaming (`Live Session` | `Board Posts`).
 */

import * as SdkNs from '@hermes/plugin-sdk'
import { Component, memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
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

const prefersReducedMotion = () =>
  typeof window !== 'undefined' &&
  typeof window.matchMedia === 'function' &&
  window.matchMedia('(prefers-reduced-motion: reduce)').matches

const ID = 'hermes-swarm'
const WS_PATH = '/ws'
const EVENTS_PATH = '/events'
const STATE_MS = 4000
const STATE_SLOW_MS = 20000
const STREAM_FALLBACK_MS = 25000
const TELEMETRY_STREAM_MS = 25000
const WS_FALLBACK_PROBE_MS = 3500
const LANE_MS = 10000
const LANE_LIVE_MS = 12000
const SETTLED_HOLD_S = 2.5
const FEED_LIMIT = 100
const MD_CACHE_MAX = 600
const STREAM_MAX_CHARS = 64000
const STREAM_MAX_SESSIONS = 96
const UI_KEY = 'ui.v3'
const UI_CAP = 40
const MIN_H = 180
const DEFAULT_H = 440
const MAX_FRACTION = 0.72

const TABS = ['overview', 'board', 'members', 'files', 'graph']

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
        } catch {
          /* isolate subscriber */
        }
      }
    },
    subscribe: fn => {
      subs.add(fn)
      return () => subs.delete(fn)
    }
  }
}

const $ui = atom({ expanded: {}, tab: {}, height: {}, scopeId: {}, openSteps: {} })
const $liveStreams = createMiniStore({})
const $swarmStatus = createMiniStore({})
const $lightbox = createMiniStore(null)
const openLightbox = item => $lightbox.set(item || null)
const closeLightbox = () => $lightbox.set(null)
const FX_MODE_KEY = 'hsw:fxMode'
const readStoredFxMode = () => {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return 'full'
    return window.localStorage.getItem(FX_MODE_KEY) === 'lite' ? 'lite' : 'full'
  } catch {
    return 'full'
  }
}
const $fxMode = createMiniStore(readStoredFxMode())
const setFxMode = next => {
  const mode = next === 'lite' ? 'lite' : 'full'
  $fxMode.set(mode)
  if (mode === 'lite') {
    _activeChips.clear()
    if (fxLayerEl) {
      while (fxLayerEl.firstChild) fxLayerEl.removeChild(fxLayerEl.firstChild)
    }
  }
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(FX_MODE_KEY, mode)
    }
  } catch {
    /* ignore storage sandbox */
  }
}
const useFxMode = () => useSyncExternalStore($fxMode.subscribe, $fxMode.get, () => 'full')
const startedAtByKey = new Map()
const txCacheByKey = new Map()
const laneSyncListeners = new Map()
const boardFallbackListeners = new Set()
const mountedSessions = new Map()
let _mountSeq = 0

const storedSessionQueryParam = (viewer, storedSessionId) => {
  const v = String(viewer || '').trim()
  const s = String(storedSessionId || '').trim()
  return s && s !== v ? `&stored_session=${encodeURIComponent(s)}` : ''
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

const isScopeReopenEvent = evtName => {
  const e = String(evtName || '').trim().toLowerCase()
  return (
    e === 'scope.reopened' ||
    e === 'scope_reopened' ||
    e === 'scope.reopen' ||
    e === 'scope_reopen' ||
    e === 'lifecycle.scope_reopened' ||
    e === 'lifecycle.scope.reopened'
  )
}

const isScopeLifecycleEvent = evtName => {
  const e = String(evtName || '').trim().toLowerCase()
  return e === 'scope.opened' || e === 'scope_opened' || isScopeReopenEvent(e)
}

const payloadMatchesBinding = (binding, evtName, payload, { isStream = false } = {}) => {
  if (!binding) return false
  const p = payload && typeof payload === 'object' ? payload : {}
  const evOwner = String(p.root_owner_session || p.owner_session || '').trim()
  const evRoot = String(p.root_swarm_id || p.root_id || '').trim()
  const evScope = String(p.scope_id || '').trim()
  const evSess = String(p.session_id || p.tip_session_id || p.member_session || '').trim()
  const myOwners = new Set([binding.viewer, binding.storedSessionId].filter(Boolean))

  if (evOwner) {
    if (!myOwners.has(evOwner)) return false
    if (evRoot && binding.rootSwarmId && evRoot !== binding.rootSwarmId && !isScopeLifecycleEvent(evtName)) {
      return false
    }
    return true
  }
  if (evRoot) {
    if (binding.rootSwarmId) return evRoot === binding.rootSwarmId
    return Boolean(evSess && myOwners.has(evSess))
  }
  if (evScope && binding.scopeIds && binding.scopeIds.size > 0) {
    if (binding.scopeIds.has(evScope)) return true
    if (binding.rootSwarmId) return false
  }
  if (evSess) {
    if (myOwners.has(evSess)) return true
    if (binding.memberSessions && binding.memberSessions.has(evSess)) return true
    if (isStream) {
      return Boolean(binding.rootSwarmId && (!binding.memberSessions || binding.memberSessions.size === 0))
    }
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
  if (prevRevs.overview && prevRevs.overview === nextRevs.overview) {
    if (prev.overview) out.overview = prev.overview
    if (prev.awaiting) out.awaiting = prev.awaiting
    if (prev.steps) out.steps = prev.steps
    if (prev.claims) out.claims = prev.claims
    if (prev.artifacts) out.artifacts = prev.artifacts
    if (prev.scopes_tree) out.scopes_tree = prev.scopes_tree
    if (prev.active_scope) out.active_scope = prev.active_scope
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

const mergeStatePatch = (prev, patch) => {
  if (!prev || typeof prev !== 'object' || !prev.ok || !patch || !patch.data) return null
  const prevRoot = getRootSwarmId(prev)
  const patchRoot = getRootSwarmId(patch.data)
  if (prevRoot && patchRoot && prevRoot !== patchRoot) return null
  if (Boolean((prev.status || {}).closed) && patch.data.status && patch.data.status.closed === false) return null
  const merged = {
    ...prev,
    ...(patch.data || {}),
    rev: patch.rev ?? prev.rev,
    live_rev: patch.live_rev ?? prev.live_rev,
    slice_revs: patch.slice_revs || prev.slice_revs
  }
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
        isCoordMatch(m) ? { ...m, state: 'active', display_state: 'working', status: 'active', stopped_ts: null } : m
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
  const numTs = Number(tsSec) || 0
  if (numTs > 0) {
    if (clearedTsBySid.size >= 64) {
      const oldest = clearedTsBySid.keys().next().value
      if (oldest !== undefined) clearedTsBySid.delete(oldest)
    }
    clearedTsBySid.set(sid, Math.max(clearedTsBySid.get(sid) || 0, numTs))
  }
  const numGen = Number(streamGen) || 0
  if (numGen > 0) {
    if (clearedGenBySid.size >= 64) {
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
  if (next) $liveStreams.set(pruneMapObj(next, STREAM_MAX_SESSIONS))
}

const pruneMapObj = (obj, maxEntries) => {
  const keys = Object.keys(obj)
  if (keys.length <= maxEntries) return obj
  keys.sort((a, b) => Number((obj[a] && obj[a].updated_ts) || 0) - Number((obj[b] && obj[b].updated_ts) || 0))
  const drop = keys.length - maxEntries
  const out = { ...obj }
  for (let i = 0; i < drop; i++) delete out[keys[i]]
  return out
}

const applyLiveStreamEvent = (evtName, payload) => {
  const sid = String((payload && payload.session_id) || '').trim()
  if (!sid) return
  const payloadTs = Number(payload && payload.ts) || 0
  const nowSec = payloadTs || Date.now() / 1000
  const inGen = Number(payload && payload.stream_gen) || 0
  const inSeq = Number(payload && (payload.seq ?? payload.stream_seq)) || 0
  const cur = $liveStreams.get()
  const notifyLane = () => {
    const notify = laneSyncListeners.get(sid)
    if (notify) notify()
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
    $liveStreams.set(pruneMapObj({ ...cur, [sid]: nextEntry }, STREAM_MAX_SESSIONS))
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
  $liveStreams.set(pruneMapObj({ ...cur, [sid]: nextEntry }, STREAM_MAX_SESSIONS))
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
  $liveStreams.set(pruneMapObj({ ...cur, [sid]: merged }, STREAM_MAX_SESSIONS))
}

const mergeTranscriptData = (
  prev,
  next,
  fallbackKey = '',
  { maxItems = 1200, isOlderPage = false, isIncremental = false } = {}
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
  const capped = !isOlderPage && mergedItems.length > maxItems ? mergedItems.slice(-maxItems) : mergedItems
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

function useMemberLiveStream(sessionId, tipSessionId, fallbackSnap) {
  const streams = useSyncExternalStore($liveStreams.subscribe, $liveStreams.get, $liveStreams.get)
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
  const aRaw = sessionId ? streams[sessionId] : null
  const bRaw = tipSessionId && tipSessionId !== sessionId ? streams[tipSessionId] : null
  const a = isUnexpired(aRaw) ? aRaw : null
  const b = isUnexpired(bRaw) ? bRaw : null
  const pick = a && b ? ((Number(b.updated_ts) || 0) > (Number(a.updated_ts) || 0) ? b : a) : a || b || null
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

// Older persisted blobs may predate a key; read through defaults, never index raw.
const uiAt = (ui, key, field) => (ui && ui[field] && ui[field][key]) || undefined

const prune = state => {
  const keys = Object.keys((state && state.expanded) || {})
  if (keys.length <= UI_CAP) return state
  const keep = new Set(keys.slice(-UI_CAP))
  const grab = src => Object.fromEntries(Object.entries(src || {}).filter(([k]) => keep.has(k)))
  return {
    expanded: grab(state.expanded),
    tab: grab(state.tab),
    height: grab(state.height),
    scopeId: grab(state.scopeId),
    openSteps: state.openSteps || {}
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

// ── formatters & identity helpers ──────────────────────────────────────────

const ago = seconds => {
  const n = Number(seconds)
  if (!Number.isFinite(n) || n < 0) return ''
  if (n < 45) return `${Math.round(n)}s`
  if (n < 3600) return `${Math.round(n / 60)}m`
  if (n < 86400) return `${Math.round(n / 3600)}h`
  return `${Math.round(n / 86400)}d`
}

const num = n => {
  const v = Number(n) || 0
  const av = Math.abs(v)
  if (av < 1000) return String(Math.round(v))
  if (av < 10000) {
    try {
      return new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 }).format(Math.round(v))
    } catch {
      return String(Math.round(v)).replace(/\B(?=(\d{3})+(?!\d))/g, ',')
    }
  }
  const digits = av >= 1000000 ? 3 : 2
  try {
    return new Intl.NumberFormat(undefined, {
      notation: 'compact',
      minimumFractionDigits: digits,
      maximumFractionDigits: digits
    }).format(v)
  } catch {
    if (av >= 1000000) return `${(v / 1000000).toFixed(3)}M`
    return `${(v / 1000).toFixed(2)}K`
  }
}

const clockOf = ts => {
  const ms = Number(ts) > 1e12 ? Number(ts) : Number(ts) * 1000
  if (!Number.isFinite(ms) || ms <= 0) return ''
  try {
    return new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' }).format(new Date(ms))
  } catch {
    return ''
  }
}

const money = cost => {
  const v = Number(cost) || 0
  if (!v) return ''
  return v < 100 ? `$${v.toFixed(2)}` : `$${v.toFixed(1)}`
}

const shortModel = model => {
  const s = String(model || '').trim()
  if (!s) return ''
  const parts = s.split('/')
  return parts[parts.length - 1]
}

const TONE = {
  active: 'good',
  working: 'good',
  done: 'good',
  review: 'review',
  waiting: 'parked',
  idle: 'parked',
  sleeping: 'parked',
  waiting_escalation: 'warn',
  cancelled: 'warn',
  canceled: 'warn',
  stopped: 'warn',
  skipped: 'warn',
  pending: 'muted',
  queued: 'muted',
  blocked: 'bad',
  failed: 'bad',
  error: 'bad'
}

const isParkedState = state => ['waiting', 'idle', 'sleeping'].includes(String(state || '').toLowerCase())

const isWorkingState = state => ['active', 'working'].includes(String(state || '').toLowerCase())

const isCancelledState = state => ['cancelled', 'canceled', 'stopped', 'skipped'].includes(String(state || '').toLowerCase())

const memberFinalStepState = m => {
  if (!m || typeof m !== 'object') return ''
  const explicit = String(m.final_step_state || '').trim().toLowerCase()
  if (explicit) return explicit
  const hist = Array.isArray(m.task_history) ? m.task_history : []
  for (let i = hist.length - 1; i >= 0; i--) {
    const h = hist[i]
    if (!h || typeof h !== 'object') continue
    const st = String(h.status || h.state || '').trim().toLowerCase()
    if (st) return st
  }
  return ''
}

const isSwarmCancelled = data => {
  if (!data || typeof data !== 'object') return false
  const st = data.status || {}
  const ov = data.overview || {}
  const sp = ov.summary_progress || {}
  const rs = data.root_swarm || data.swarm || {}
  const asc = data.active_scope || {}
  const runSt = String(st.run_status || '').toLowerCase()
  return Boolean(
    st.cancelled ||
      st.scope_cancelled ||
      ov.scope_cancelled ||
      sp.scope_cancelled ||
      runSt === 'cancelled' ||
      runSt === 'canceled' ||
      runSt === 'stopped' ||
      String(st.closed_by || asc.closed_by || rs.closed_by || '').toLowerCase() === 'cancelled'
  )
}

const toneOf = m => {
  if (isRetiredMember(m)) {
    return isCancelledState(memberFinalStepState(m)) ? 'warn' : 'muted'
  }
  const ds = String((m && m.display_state) || '').toLowerCase()
  if (ds && TONE[ds]) return TONE[ds]
  const s = String((m && (m.state || m.status)) || '').toLowerCase()
  return TONE[s] || 'muted'
}

function StateDot({ m, state, className = '', title = '' }) {
  const effective = state || (m && (m.display_state || m.state || m.status)) || ''
  const tone =
    !state && isRetiredMember(m) && isCancelledState(memberFinalStepState(m))
      ? 'warn'
      : TONE[String(effective).toLowerCase()] || 'muted'
  if (tone === 'parked') {
    return jsx('span', {
      className: cn('hsw-dot-parked', className),
      title: title || undefined,
      'aria-hidden': 'true'
    })
  }
  if (tone === 'review') {
    return jsx('span', {
      className: cn('hsw-dot-review', className),
      title: title || undefined,
      'aria-hidden': 'true'
    })
  }
  return jsx(StatusDot, {
    tone,
    className: cn(isWorkingState(effective) && 'hsw-dot-pulse', className),
    title: title || undefined,
    'aria-hidden': 'true'
  })
}

const cleanHandle = v => String(v || '').trim().replace(/^@+/, '')

const stripSwarmMarkers = s =>
  String(s || '')
    .replace(/<!--\s*swarm\b[\s\S]*?-->/gi, '')
    .replace(/^\s*\[(?:Watchdog\s*Pause|NEEDS_INFO|DECISION)\]\s*/gim, '')
    .replace(/\s*\((?:id|seq|scope)=[a-z0-9_.:-]+\)/gi, '')
    .trim()

const cleanUiText = s => stripSwarmMarkers(s).replace(/\s+/g, ' ').trim()

const EVIDENCE_SLUG_RE = /^evidence:[0-9a-f]{4,}$/i

const cleanCmdPreview = (raw, max = 96) => {
  let s = cleanUiText(raw)
  if (!s) return ''
  s = s.replace(/^\s*(?:\$|>\s*)+/, '').trim()
  s = s.replace(/^evidence:[0-9a-f]{4,}\s*[:\-–—]?\s*/i, '').trim()
  s = s.replace(/^cd\s+(?:"[^"]+"|'[^']+'|[^\s&;]+)\s*(?:&&|;)\s*/i, '').trim()
  if (!s) return ''
  return s.length <= max ? s : `${s.slice(0, max - 1).trimEnd()}…`
}

const humanizeCheckDisplay = (item, t) => {
  if (!item || typeof item !== 'object') return { title: '', detail: '', isSlug: false }
  const rawName = cleanUiText(item.title || item.key || item.name || '')
  const isSlug = EVIDENCE_SLUG_RE.test(rawName)
  const rawCmd = cleanCmdPreview(item.cmd || item.command || '', 96)
  const rawBody = cleanCmdPreview(item.body || '', 96)
  const rawSummary = cleanUiText(item.summary ?? item.statement ?? '')
  if (isSlug) {
    const title = rawCmd || rawSummary || rawBody || (typeof t === 'function' ? t('blackboard.checkFallback') : 'Verification check')
    const detail = rawSummary && rawSummary !== title ? rawSummary : ''
    return { title, detail, isSlug: true }
  }
  const title = rawName || rawCmd || rawBody || ''
  const valTxt =
    item.value !== undefined && item.value !== null
      ? cleanUiText(typeof item.value === 'object' ? JSON.stringify(item.value) : String(item.value))
      : ''
  const detailCandidate = rawSummary || valTxt || rawCmd || rawBody || ''
  const detail = detailCandidate && detailCandidate !== title ? detailCandidate : ''
  return { title, detail, isSlug: false }
}

const ACRONYMS = new Set(['ui', 'ux', 'qa', 'ci', 'cd', 'sre', 'api', 'db', 'pr', 'ws', 'sse'])

const friendlyRoleLabel = raw => {
  const s = String(raw || '').trim()
  if (!s) return ''
  return s
    .replace(/[_-]+/g, ' ')
    .replace(/\s+/g, ' ')
    .split(' ')
    .filter(Boolean)
    .map(w => (ACRONYMS.has(w.toLowerCase()) ? w.toUpperCase() : w.charAt(0).toUpperCase() + w.slice(1)))
    .join(' ')
}

const friendlyArtifactType = (t, raw) => {
  const k = String(raw || 'file').toLowerCase().trim()
  if (k === 'diff' || k === 'patch') return t('files.typeDiff')
  if (k === 'summary') return t('files.typeSummary')
  if (k === 'notes' || k === 'note') return t('files.typeNotes')
  if (k === 'image' || k === 'screenshot') return t('attachments.image')
  if (k === 'evidence' || k === 'check' || k === 'test') return t('files.typeCheck')
  if (k === 'log' || k === 'stdout' || k === 'stderr') return t('files.typeLog')
  if (k === 'file' || k === 'artifact') return t('attachments.file')
  return friendlyRoleLabel(k)
}

const clipText = (s, max = 52) => {
  const txt = cleanUiText(s)
  if (!txt || txt.length <= max) return txt
  return `${txt.slice(0, max - 1).trimEnd()}…`
}

const kindLabel = (t, kind) => {
  const k = String(kind || 'info').toLowerCase()
  if (k === 'steer') return t('feed.kindSteer')
  if (k === 'need_decision') return t('feed.kindDecision')
  if (k === 'verdict_pass') return t('feed.kindPass')
  if (k === 'verdict_fail') return t('feed.kindFail')
  if (k === 'verdict') return t('feed.kindVerdict')
  return t('feed.kindInfo')
}

const statusLabel = (t, runSt) => {
  const s = String(runSt || 'empty').toLowerCase()
  if (s === 'running') return t('foot.statusRunning')
  if (s === 'idle') return t('foot.statusIdle')
  if (s === 'done') return t('foot.statusDone')
  if (s === 'cancelled' || s === 'canceled') return t('foot.statusCancelled')
  if (s === 'stopped') return t('foot.statusStopped')
  if (s === 'closed') return t('foot.statusClosed')
  if (s === 'empty') return t('foot.statusEmpty')
  return t('foot.status', runSt)
}

const stateWord = (t, m) => {
  const ds = String((m && m.display_state) || '').toLowerCase()
  const state = String((m && m.state) || '').toLowerCase()
  const status = String((m && m.status) || '').toLowerCase()
  const finalStep = memberFinalStepState(m)
  if (ds === 'cancelled' || ds === 'canceled' || state === 'cancelled' || state === 'canceled' || status === 'cancelled' || status === 'canceled') return t('state.cancelled')
  if (ds === 'stopped' || state === 'stopped' || status === 'stopped') return t('state.stopped')
  if (ds === 'skipped' || state === 'skipped' || status === 'skipped') return t('state.stopped')
  if (ds === 'retired' || status === 'departed' || state === 'retired') {
    if (isCancelledState(finalStep)) return t('state.stopped')
    return t('state.departed')
  }
  if (ds === 'error' || state === 'error') return t('state.error')
  if (ds === 'working' || state === 'active' || state === 'working') return t('state.active')
  if (ds === 'waiting_escalation') return t('state.needsReply')
  if (ds === 'paused' || state === 'paused') return t('state.paused')
  if (ds === 'waiting' || isParkedState(state)) return t('state.waiting')
  if (status === 'done' || state === 'done') return t('state.done')
  if (state === 'blocked') return t('state.blocked')
  if (state === 'failed') return t('state.failed')
  if (state === 'review') return t('state.review')
  if (state === 'queued' || state === 'pending') return t('state.queued')
  return status || state || t('state.unknown')
}

const label = m => String((m && (m.name || m.role || m.child || m.session)) || '').trim()

// Pixel-Art Hermes Mascot Sprite System (40x40 crispEdges SVG, pure rgb()/rgba(), zero hex)
const MASCOT_VIEWBOX = '0 0 40 40'
const _C = '0123456789abcdefghijklmnopqrstuvwxyzABCD'
const _u = s => {
  const n = parseInt(s, 36)
  return [((n >> 10) & 31) * 8.226, ((n >> 5) & 31) * 8.226, (n & 31) * 8.226]
}
const _r = (v, a) =>
  a != null ? `rgba(${v[0] | 0},${v[1] | 0},${v[2] | 0},${a})` : `rgb(${v[0] | 0},${v[1] | 0},${v[2] | 0})`
const _m = (a, b, t) => a.map((x, i) => x + (b[i] - x) * t)
const _hi = (v, t) => _r(_m(v, [255, 252, 236], t))
const _lo = (v, t) => _r(_m(v, [24, 16, 52], t))
const _px = (s, y = -1) => {
  const o = []
  const p = y < 0
  if (!s) return o
  for (const l of s.split('/')) {
    const n = !p && l[1] === '*' ? +l[0] : 1
    const x0 = p ? _C.indexOf(l[1]) : 0
    const row = (p ? l.slice(2) : n > 1 ? l.slice(2) : l).replace(/(\d+)(.)/g, (_, k, c) => c.repeat(+k))
    if (p) y = _C.indexOf(l[0])
    for (let k = 0; k < n; k++, y++) {
      for (let j = 0, e; j < row.length; j = e) {
        const c = row[j]
        e = j + 1
        if (c === '.') continue
        while (e < row.length && row[e] === c) e++
        const x = x0 + j
        const w = e - j
        const u = o.find(r => r[0] === x && r[2] === w && r[4] === c && r[1] + r[3] === y)
        if (u) u[3]++
        else o.push([x, y, w, 1, c])
      }
    }
  }
  return o
}
const _e = (s, f) =>
  Object.fromEntries(
    s.split('|').map(x => {
      const i = x.indexOf(':')
      return [x.slice(0, i), f(x.slice(i + 1), x.slice(0, i))]
    })
  )
const PX_L = {
  body: _px(
    '20.n9on/18.no4kbBB3bkon/17.okkh4kbBBbbkkon/16.okkhHhh3kbBBbkkhon/16.okkhHHhHHhkkbBbkkhon/16.o3khhkhh4kbBd3kon/16.o7kK5kbd3khon/16.oK6kK5kbd4khon/16.oK5kqK4kKkd4khon/16.oK4qPPq4PqqKK4khon/16.oK12pqKK4khon/2*16.oK12pqKK3khHon/16.oK12pqKK4khon/16.oK3pP8pqKK4khon/15.okKprP5prrpqKK5khon/15.okKKq9pqKK5khon/14.okhKKoqppLr4pqKK4khhon/14.nhkKKoq3pP3pqKK4khhon/15.okKKoq6pqqKK4khko/16.ookKo5QoKK5khko/18.3o.Q3pQoKK4khko/22.oWWpWWoK3khko/21.ocWbbWWcoUUkko/20.o3UbdW3U4uo/19.o3U4uUU5uvon/18.o3U12uvvon/17.o3U13u3von',
    4
  ),
  ..._e(
    'desk:b1z5Sz/c0zS5m7Sz/d0zZ11mZz/e0zZ11mZz/f0zZ11mZz/g0zZ11mZz/h0zZ11mZz/i0zZ11mZz/j0zZ11mZz/k0zZ11mZz/l0zZ11mZz/m0zZ11mZz/n0zZ11mZz/o0zZ11mZz/p0zZ10mZgz/q1z5ZSS4Zz/r4zZssz/s4zZssz/t2zZ6Ssz/u1z10Zz/v040D/w07Dz22Sz9D/x06DzZgZsSzsSzsSzsSzsSzsSzsMZzDDzSSzDD/y06DzZZzSszSszSszSszSszSszSZZzDzZgZzDD/z06DzZMsZsSzsSzsSzsSzsSzsSzsMZzZssZzDD/A06DzZZSzszSsz9SzszSzSZz4ZzDD/B06Dz3Z20MZZzD3z3D/C07Dz22Zz9D/D040z|pa:fieen..n3eo/giweE..Eween/hiieW..WieIW/iiII3.pIIip/tpocUWo/ueoUUco3.opPPoo/vdoUWco3.oqppPPo/waooPPpo6.oQpQo/x9oPPppqo/y9opQpQpo/zagMg|pb:fieen..n3eo/giweE..Eween/hiieW..WieIW/iiII3.pIIip/tdoUWco/uaooPPpo9.ocUUo/v9oPPppqo8.ocWUo/waoQpQo7.opPPoo/xloqppPPo/ylopQpQpo/zmgMg|pk:fi3p..5p/gi3p..5p/hieep..p3en/ii3p..5p|glow:c2gt.MM/d2gM.4M..gM/e2A..ggMMtM/f2A3.MMggMt..A/g2a11.A/h2A..tMM.ggM..Aa/i2A3.ggMMtM..Aa/j2A..MMt.MMg..Aa/k2a11.Aa/l2A..gg4Mt..A/m2A3.MMtMMg..A/o2gM.t4Mgg|face:cgf/dgFf/egFf/fgFf/ggFf/hgFf/igFFf/jgFFf/kgFFf/lhFf/mhFf/nif/vaFf10.f/w9FFf9.Ff/x9Ff|sparkle:1AB/2zACA/3yB3CB/4zACA/5AB/6xA|alert:1y3A/2xAACAA/3xAACAA/4x5A/5xAACAA/6y3B|check:1y4A/2x4ACA/3xACACAA/4xAAC3A/5x6A/6y4B',
    v => _px(v)
  )
}
const PX_BASE = {
  ...Object.fromEntries(
    'o1msn4wbK2g6k42xh87nPp99pp7eqmolQhrlro7pLkvke1mtwpa7WogvEit8cisbz1msZ43ts6kuSd3qD2g5'
      .match(/.{4}/g)
      .map(e => [e[0], _r(_u(e.slice(1)))])
  ),
  G: _r([226, 244, 255], 0.36)
}
const PX_SP = _e('sparkle:p66p82pa3|alert:nyhgpyp98|check:5e83m3ohq', (v, k) => ({
  A: _r(_u(v.slice(0, 3))),
  B: _r(_u(v.slice(3, 6)), k === 'sparkle' ? 0.72 : null),
  C: _r(_u(v.slice(6, 9)))
}))
const PX_R = {}
const PX_RE = []
const _pc = new Map()
const PX_SRC = `coordinator;jd1p4ap2fp48nxq;0ooXo/1loXoXoXo/2loxXjxXo/3moy3xyo/4n3y;orchestrator
primary;bawmprikfp4aclb;0pj/1mX.XjX.X/2loXxjxXo/3moyxxyo;owner|authority
lead;54oe4f9b3m2np64;4tX/5sXjX/6ty/ssXj;supervisor|sub coordinator
architect;5tjdzzasfgf2p59;5toj/6sojXo/7tyo/glxx5.x/ihx..x..x3.x/jiyy4.3y/ssjX;(?<!release )manager
strategist;9p2jgfg73oayexr;2ooXo/3noXjXo/4my.y.y;strategy
planner;loop2noyzox6p8y;5foXX.XXo/6foxxjxxo/7foyy.yyo;plan|roadmap|pm
coder;3lj8lb5en7paf0f;7uXj/dvoXXo/evoXjo/fvoxjo/gvoxyo/hvoyyo/iuyy/jtj;
designer;ks2p0aouwn6bp75;0ooy/1jo7Xo/2hoXX6xXo/3goX9xo/4hoy9xo/5jo8yo;design\\w*|ui|ux(?! critic)|pixel|artist
documenter;c52l3zhunofuha7;0yXXo/1xXXxo/2wXXxo/3vXxxo/4uxxyo/5txyo/6tyo;docs?|readme|writer
verifier;4fia7q70z8lwohm;6uoXXo/7uoXjo/8uoxjo/9uoyyo/avoy/rojX;verify|tester|qa|review|fact checker
auditor;7dfgced3zjmmp3f;fhx8.x/glxx5.x/ihx..x..x3.x/jiyy4.3y;audit|forensics|inspector|skeptic|a11y
breaker;j3cotroq3n2hp3f;0hoX9.Xo/1hoxX7.Xxo/2ioxX5.Xxo/3joxy5.yxo/4joy7.yo;fuzzer|red team|adversarial
debugger;9z9i4sey1jppp3d;3so3Xo/4roxwGxo/5roxGGxo/6so3yo/7vojo/8woyo/rojX;debug\\w*|triage|bisect|bug
security;5v4chn8hmlkcp58;1no3Xo/2moXXjXXo/3moxXjXxo/4noyxyo/5ooyo/roxX/soyj;sec|infosec|appsec|secops|guard
perf;k83p6yp5zp6xbtr;1foXXo10.oXXo/2goxjXo6.oXjxo/3foXXyo6.oyXXo/4hoyXo4.oXyo/5ioyo4.oyo;performance|bench\\w*|profil\\w*|optim\\w*
devops;3ioa3e6wpo4np81;1ko6Xo/2ioXXxxjxxXo/3hoX8xo/4foXX9yo/5eo9yo;sre|infra|ci|cd|deploy\\w*|release
researcher;4epb0b7tnexnp74;6tXj/glxx4.jx/ihx..x..x3.x/jiyy4.3y;research|investigator|scout|explorer
librarian;ehdmmylrtmoep84;8voXxo/9voxjo/glxx5.x/ihy..y..y3.y/jixx4.3x;curator|archivist
briefer;5xzewvawvghrp67;evoXxo/fvoxjo/gvoyyo/huj/srXj;brief
analyst;4d2cin8jjdbzp64;fo3Xj/go3G.x/inx3.x/jo3y;analytics|data|metrics
secretary;j81p15o54o39p87;7voX.Xo/8voxjxo/9voy.yo/rojj;scribe|minutes
chore;6steydaz6e5wp8x;5tj/6sXjX/7ty/8ux;janitor|hygiene|cleanup|steward
editor;f70nclmgip4bn66;2xojj/3woXXo/4voXxo/5uoXxo/6toxxo/7soyyo/8syo;edit\\w*|copywriter|copy|proofread\\w*
critic;kqyoybotrnofp3f;egXj10.jX/fhX10.X/glxx5.x/ihx..x..x3.x/jiyy4.3y;critique|ux critic
synthesizer;egoltrjbzb0dp84;0ooXo/1kX..oXjXo..X/2jXjX.oyyo.XjX/3ky8.y;synth\\w*|distill\\w*|summar\\w*
refinery;j9hp1noxznd4bsv;5ko3Xo.o3Xo/6joxjGxooxjGxo/7ko3yo.o3yo;merge|integrat\\w*`
PX_SRC.split('\n').forEach(l => {
  const [r, p, a, al] = l.split(';')
  PX_R[r] = p
  PX_L[r] = _px(a)
  if (al) PX_RE.push([r, new RegExp(`\\b(${r === 'coordinator' ? '(?<!sub )coordinator' : r}|${al})\\b`)])
})
const getAvatarPalette = role => {
  if (_pc.has(role)) return _pc.get(role)
  const s = PX_R[role] || PX_R.coder
  const w = _u(s.slice(0, 3))
  const h = _u(s.slice(3, 6))
  const m = _u(s.slice(6, 9))
  const ac = s.length > 9 ? _u(s.slice(9, 12)) : h
  const jw = s.length > 12 ? _u(s.slice(12, 15)) : [255, 232, 148]
  const c = {
    ...PX_BASE,
    H: _r(_m([154, 174, 232], m, 0.24)),
    i: _lo(m, 0.42),
    I: _hi(m, 0.14),
    m: _r(_m([16, 22, 40], m, 0.28)),
    M: _r(m),
    g: _hi(m, 0.68),
    a: _r(m, 0.14),
    A: _r(m, 0.32),
    f: _r(m, 0.19),
    F: _r(_m(m, [255, 252, 240], 0.48), 0.36),
    j: _r(jw),
    t: _r(_m(m, jw, 0.56))
  }
  for (const [k, K, d, v, hi, lo] of [
    ['b', 'B', 'd', h, 0.44, 0.4],
    ['u', 'U', 'v', w, 0.34, 0.38],
    ['x', 'X', 'y', ac, 0.42, 0.42]
  ]) {
    c[k] = _r(v)
    c[K] = _hi(v, hi)
    c[d] = _lo(v, lo)
  }
  return _pc.set(role, { bg: _r(m, 0.14), bd: _r(m, 0.36), aura: _r(m, 0.28), fg: _r(h), c }).get(role)
}
const normalizeAvatarRole = (explicit, roleProfile, name) => {
  const r = String(explicit || '')
    .toLowerCase()
    .trim()
    .replace(/[_-]+/g, ' ')
  if (PX_R[r]) return r
  const combined = `${roleProfile || ''} ${name || ''}`.toLowerCase().replace(/[_-]+/g, ' ')
  for (const [k, re] of PX_RE) if (re.test(combined)) return k
  return 'coder'
}

const isRetiredMember = m => {
  if (!m) return false
  if (m.group === 'retired') return true
  if (m.group === 'team') return false
  const st = String(m.state || '').toLowerCase()
  const status = String(m.status || '').toLowerCase()
  return st === 'retired' || status === 'departed' || st === 'closed'
}

const splitGoalFallback = goalText => {
  const raw = String(goalText || '').trim()
  if (!raw) return { title: '', subtitle: '' }
  const firstBreak = raw.search(/[\n.?!]\s|:\s/)
  if (firstBreak > 12 && firstBreak < 100) {
    return {
      title: raw.slice(0, firstBreak).trim(),
      subtitle: raw.slice(firstBreak + 1).trim()
    }
  }
  if (raw.length <= 96) return { title: raw, subtitle: '' }
  const cut = raw.lastIndexOf(' ', 92)
  const idx = cut > 40 ? cut : 92
  return { title: `${raw.slice(0, idx).trim()}…`, subtitle: raw.slice(idx).trim() }
}

// ── shared animated pixel-art Hermes mascot avatars ─────────────────────

const _pxR = (rs, c, kp = 'r') =>
  rs.map((r, i) => jsx('rect', { x: r[0], y: r[1], width: r[2], height: r[3], fill: c[r[4]] }, `${kp}${i}`))
const _pxG = (id, rs, c) => jsx('g', { 'data-px-layer': id, children: _pxR(rs, c, id) }, id)
const RoleAvatarGlyph = memo(({ role, svgRef, animState = 'idle', pal }) => {
  const p = pal || getAvatarPalette(role)
  const st = { thinking: 'sparkle', blocked: 'alert', done: 'check' }[animState]
  return jsxs('svg', {
    ref: svgRef,
    viewBox: MASCOT_VIEWBOX,
    width: '100%',
    height: '100%',
    shapeRendering: 'crispEdges',
    className: 'hsw-avatar-svg',
    'aria-hidden': 'true',
    children: [
      _pxG('desk-bg', PX_L.desk, p.c),
      jsxs(
        'g',
        {
          'data-px-layer': 'body-rig',
          children: [
            ..._pxR(PX_L.body, p.c, 'b'),
            _pxG('pose-a', PX_L.pa, p.c),
            _pxG('pose-b', PX_L.pb, p.c),
            _pxG('pose-blink', PX_L.pk, p.c),
            ...(PX_L[role] ? _pxR(PX_L[role], p.c, 'a') : [])
          ]
        },
        'body-rig'
      ),
      _pxG('screen-glow', PX_L.glow, p.c),
      _pxG('face-light', PX_L.face, p.c),
      st ? _pxG(`fx-${st}`, PX_L[st], PX_SP[st]) : null
    ]
  })
})

const _avTracked = new Map()
let _avIo = null
let _avVisBound = false

const syncAvPlayback = entry => {
  const hidden = typeof document !== 'undefined' && Boolean(document.hidden)
  const shouldRun = !hidden && entry.visible
  for (const a of entry.anims) {
    try {
      if (a.playState === 'finished') continue
      if (shouldRun && a.playState === 'paused') a.play()
      else if (!shouldRun && a.playState === 'running') a.pause()
    } catch {
      /* ignore */
    }
  }
}

const onAvVisibility = () => {
  for (const entry of _avTracked.values()) syncAvPlayback(entry)
}

const ensureAvObservers = () => {
  if (typeof document !== 'undefined' && !_avVisBound) {
    document.addEventListener('visibilitychange', onAvVisibility)
    _avVisBound = true
  }
  if (typeof IntersectionObserver === 'function' && !_avIo) {
    _avIo = new IntersectionObserver(
      entries => {
        for (const ie of entries) {
          const rec = _avTracked.get(ie.target)
          if (!rec) continue
          rec.visible = ie.isIntersecting
          syncAvPlayback(rec)
        }
      },
      { rootMargin: '40px' }
    )
  }
}

const disposeAvatarFx = () => {
  for (const rec of _avTracked.values()) {
    for (const a of rec.anims) {
      try {
        a.cancel()
      } catch {
        /* ignore */
      }
    }
  }
  _avTracked.clear()
  if (_avIo) {
    try {
      _avIo.disconnect()
    } catch {
      /* ignore */
    }
    _avIo = null
  }
  if (_avVisBound && typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', onAvVisibility)
    _avVisBound = false
  }
}

const hashAvSeed = str => {
  const s = String(str || 'hermes')
  let h = 2166136261
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return h >>> 0
}

const resolveAvatarAnimState = ({ state = '', phase = '', activityKind = '', retired = false } = {}) => {
  if (retired) return 'done'
  const st = String(state || '').toLowerCase()
  const ph = String(phase || '').toLowerCase()
  const ak = String(activityKind || '').toLowerCase()
  if (['done', 'retired', 'departed', 'closed'].includes(st)) return 'done'
  if (['blocked', 'failed', 'error', 'waiting_escalation', 'attention'].includes(st)) return 'blocked'
  if (ph === 'thinking' || ph === 'reasoning' || ak === 'think' || st === 'review') return 'thinking'
  if (
    ['tool_running', 'streaming', 'awaiting_tool'].includes(ph) ||
    ['active', 'working'].includes(st) ||
    Boolean(ak)
  ) {
    return 'working'
  }
  return 'idle'
}

const safeWaapi = (el, keyframes, opts) => {
  if (!el || typeof el.animate !== 'function') return null
  try {
    return el.animate(keyframes, opts)
  } catch {
    return null
  }
}

function usePixelAvatarWaapi(wrapRef, svgRef, auraRef, { animState, size = 28, animated = true, seed = '' }) {
  const fxMode = useFxMode()
  const prevStateRef = useRef(animState)

  useEffect(() => {
    const prevState = prevStateRef.current
    prevStateRef.current = animState
    const wrap = wrapRef.current
    const svg = svgRef.current
    const aura = auraRef.current
    if (!wrap || !svg || !animated || fxMode === 'lite' || typeof window === 'undefined') return undefined

    const layer = name => svg.querySelector(`[data-px-layer="${name}"]`)
    const body = layer('body-rig')
    const poseA = layer('pose-a')
    const poseB = layer('pose-b')
    const blink = layer('pose-blink')
    const glow = layer('screen-glow')
    const face = layer('face-light')
    const sparkle = layer('fx-sparkle')
    const alertFx = layer('fx-alert')
    const checkFx = layer('fx-check')

    const anims = []
    const push = a => {
      if (a) anims.push(a)
    }
    const h = hashAvSeed(seed)
    const allowMotion = size >= 22

    if (animState === 'working') {
      const d2 = -(h % 380)
      const d4 = -(h % 760)
      const dGlow = -(h % 1140)
      push(
        safeWaapi(
          poseA,
          [
            { opacity: 1, offset: 0, easing: 'steps(1, end)' },
            { opacity: 0, offset: 0.5, easing: 'steps(1, end)' },
            { opacity: 1, offset: 1 }
          ],
          { duration: 380, iterations: Infinity, delay: d2 }
        )
      )
      push(
        safeWaapi(
          poseB,
          [
            { opacity: 0, offset: 0, easing: 'steps(1, end)' },
            { opacity: 1, offset: 0.5, easing: 'steps(1, end)' },
            { opacity: 0, offset: 1 }
          ],
          { duration: 380, iterations: Infinity, delay: d2 }
        )
      )
      if (allowMotion) {
        push(
          safeWaapi(
            body,
            [
              { transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'ease-out' },
              { transform: 'translate3d(0, 0.55px, 0)', offset: 0.22, easing: 'ease-in-out' },
              { transform: 'translate3d(0, -0.25px, 0)', offset: 0.5, easing: 'ease-out' },
              { transform: 'translate3d(0, 0.45px, 0)', offset: 0.74, easing: 'ease-in-out' },
              { transform: 'translate3d(0, 0, 0)', offset: 1 }
            ],
            { duration: 760, iterations: Infinity, delay: d4 }
          )
        )
      }
      push(
        safeWaapi(
          glow,
          [
            { opacity: 0.76, offset: 0, easing: 'ease-in-out' },
            { opacity: 1.0, offset: 0.17, easing: 'ease-in-out' },
            { opacity: 0.8, offset: 0.36, easing: 'ease-in-out' },
            { opacity: 0.97, offset: 0.54, easing: 'ease-in-out' },
            { opacity: 0.74, offset: 0.71, easing: 'ease-in-out' },
            { opacity: 0.94, offset: 0.86, easing: 'ease-in-out' },
            { opacity: 0.76, offset: 1 }
          ],
          { duration: 1140, iterations: Infinity, delay: dGlow }
        )
      )
      push(
        safeWaapi(
          face,
          [
            { opacity: 0.48, offset: 0, easing: 'ease-in-out' },
            { opacity: 0.88, offset: 0.19, easing: 'ease-in-out' },
            { opacity: 0.56, offset: 0.39, easing: 'ease-in-out' },
            { opacity: 0.84, offset: 0.56, easing: 'ease-in-out' },
            { opacity: 0.44, offset: 0.73, easing: 'ease-in-out' },
            { opacity: 0.78, offset: 0.88, easing: 'ease-in-out' },
            { opacity: 0.48, offset: 1 }
          ],
          { duration: 1140, iterations: Infinity, delay: dGlow }
        )
      )
      push(
        safeWaapi(
          aura,
          [
            { opacity: 0.42, offset: 0, easing: 'ease-in-out' },
            { opacity: 0.74, offset: 0.25, easing: 'ease-in-out' },
            { opacity: 0.5, offset: 0.55, easing: 'ease-in-out' },
            { opacity: 0.78, offset: 0.8, easing: 'ease-in-out' },
            { opacity: 0.42, offset: 1 }
          ],
          { duration: 1140, iterations: Infinity, delay: dGlow }
        )
      )
    } else if (animState === 'thinking') {
      const dT = -(h % 1800)
      const dS = -(h % 1450)
      if (allowMotion) {
        push(
          safeWaapi(
            body,
            [
              { transform: 'translate3d(0, 0, 0) scale(1)', offset: 0, easing: 'ease-in-out' },
              { transform: 'translate3d(0, -0.45px, 0) scale(1.018)', offset: 0.5, easing: 'ease-in-out' },
              { transform: 'translate3d(0, 0, 0) scale(1)', offset: 1 }
            ],
            { duration: 1800, iterations: Infinity, delay: dT }
          )
        )
      }
      push(
        safeWaapi(
          glow,
          [
            { opacity: 0.45, offset: 0, easing: 'ease-in-out' },
            { opacity: 0.92, offset: 0.5, easing: 'ease-in-out' },
            { opacity: 0.45, offset: 1 }
          ],
          { duration: 1800, iterations: Infinity, delay: dT }
        )
      )
      push(
        safeWaapi(
          face,
          [
            { opacity: 0.28, offset: 0, easing: 'ease-in-out' },
            { opacity: 0.72, offset: 0.5, easing: 'ease-in-out' },
            { opacity: 0.28, offset: 1 }
          ],
          { duration: 1800, iterations: Infinity, delay: dT }
        )
      )
      push(
        safeWaapi(
          sparkle,
          [
            { opacity: 0.22, transform: 'translate3d(0, 0.4px, 0) scale(0.78)', offset: 0, easing: 'ease-out' },
            { opacity: 1.0, transform: 'translate3d(0, -0.6px, 0) scale(1.12)', offset: 0.38, easing: 'ease-in-out' },
            { opacity: 0.45, transform: 'translate3d(0, -0.2px, 0) scale(0.9)', offset: 0.68, easing: 'ease-in-out' },
            { opacity: 0.92, transform: 'translate3d(0, -0.5px, 0) scale(1.06)', offset: 0.84, easing: 'ease-in' },
            { opacity: 0.22, transform: 'translate3d(0, 0.4px, 0) scale(0.78)', offset: 1 }
          ],
          { duration: 1450, iterations: Infinity, delay: dS }
        )
      )
      push(
        safeWaapi(
          aura,
          [
            { opacity: 0.3, offset: 0, easing: 'ease-in-out' },
            { opacity: 0.68, offset: 0.5, easing: 'ease-in-out' },
            { opacity: 0.3, offset: 1 }
          ],
          { duration: 1800, iterations: Infinity, delay: dT }
        )
      )
    } else if (animState === 'idle') {
      const dB = -(h % 3600)
      const dBlink = -(h % 4600)
      if (allowMotion) {
        push(
          safeWaapi(
            body,
            [
              { transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'ease-in-out' },
              { transform: 'translate3d(0, -0.45px, 0)', offset: 0.5, easing: 'ease-in-out' },
              { transform: 'translate3d(0, 0, 0)', offset: 1 }
            ],
            { duration: 3600, iterations: Infinity, delay: dB }
          )
        )
      }
      push(
        safeWaapi(
          blink,
          [
            { opacity: 0, offset: 0, easing: 'steps(1, end)' },
            { opacity: 1, offset: 0.93, easing: 'steps(1, end)' },
            { opacity: 0, offset: 0.965, easing: 'steps(1, end)' },
            { opacity: 0, offset: 1 }
          ],
          { duration: 4600, iterations: Infinity, delay: dBlink }
        )
      )
      push(
        safeWaapi(
          glow,
          [
            { opacity: 0.24, offset: 0, easing: 'ease-in-out' },
            { opacity: 0.38, offset: 0.5, easing: 'ease-in-out' },
            { opacity: 0.24, offset: 1 }
          ],
          { duration: 3600, iterations: Infinity, delay: dB }
        )
      )
      push(
        safeWaapi(
          face,
          [
            { opacity: 0.12, offset: 0, easing: 'ease-in-out' },
            { opacity: 0.22, offset: 0.5, easing: 'ease-in-out' },
            { opacity: 0.12, offset: 1 }
          ],
          { duration: 3600, iterations: Infinity, delay: dB }
        )
      )
      push(
        safeWaapi(
          aura,
          [
            { opacity: 0.12, offset: 0, easing: 'ease-in-out' },
            { opacity: 0.22, offset: 0.5, easing: 'ease-in-out' },
            { opacity: 0.12, offset: 1 }
          ],
          { duration: 3600, iterations: Infinity, delay: dB }
        )
      )
    } else if (animState === 'blocked') {
      const dA = -(h % 1350)
      if (allowMotion) {
        push(
          safeWaapi(
            body,
            [
              { transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'ease-in-out' },
              { transform: 'translate3d(-0.45px, 0, 0)', offset: 0.06, easing: 'ease-in-out' },
              { transform: 'translate3d(0.45px, 0, 0)', offset: 0.12, easing: 'ease-in-out' },
              { transform: 'translate3d(0, 0, 0)', offset: 0.18 },
              { transform: 'translate3d(0, 0, 0)', offset: 1 }
            ],
            { duration: 2200, iterations: Infinity, delay: -(h % 2200) }
          )
        )
      }
      push(
        safeWaapi(
          glow,
          [
            { opacity: 0.32, offset: 0, easing: 'ease-in-out' },
            { opacity: 0.54, offset: 0.5, easing: 'ease-in-out' },
            { opacity: 0.32, offset: 1 }
          ],
          { duration: 1350, iterations: Infinity, delay: dA }
        )
      )
      push(
        safeWaapi(
          alertFx,
          [
            { opacity: 0.45, transform: 'scale(0.9)', offset: 0, easing: 'ease-in-out' },
            { opacity: 1.0, transform: 'scale(1.1)', offset: 0.45, easing: 'ease-in-out' },
            { opacity: 0.45, transform: 'scale(0.9)', offset: 1 }
          ],
          { duration: 1350, iterations: Infinity, delay: dA }
        )
      )
      push(
        safeWaapi(
          aura,
          [
            { opacity: 0.3, transform: 'scale(0.96)', offset: 0, easing: 'ease-in-out' },
            { opacity: 0.88, transform: 'scale(1.04)', offset: 0.45, easing: 'ease-in-out' },
            { opacity: 0.3, transform: 'scale(0.96)', offset: 1 }
          ],
          { duration: 1350, iterations: Infinity, delay: dA }
        )
      )
    } else if (animState === 'done' && prevState !== 'done') {
      push(
        safeWaapi(
          checkFx,
          [
            { opacity: 0, transform: 'scale(0.68)', offset: 0, easing: 'cubic-bezier(0.22, 1.28, 0.36, 1)' },
            { opacity: 1, transform: 'scale(1.06)', offset: 0.65, easing: 'ease-out' },
            { opacity: 0.9, transform: 'scale(1)', offset: 1 }
          ],
          { duration: 480, iterations: 1, fill: 'forwards' }
        )
      )
      push(
        safeWaapi(
          glow,
          [
            { opacity: 0.62, offset: 0 },
            { opacity: 0.22, offset: 1 }
          ],
          { duration: 420, iterations: 1, easing: 'ease-out', fill: 'forwards' }
        )
      )
    }

    if (!anims.length) return undefined
    ensureAvObservers()
    const rec = { anims, visible: true }
    _avTracked.set(wrap, rec)
    if (_avIo) _avIo.observe(wrap)
    syncAvPlayback(rec)

    return () => {
      if (_avIo) {
        try {
          _avIo.unobserve(wrap)
        } catch {
          /* ignore */
        }
      }
      _avTracked.delete(wrap)
      for (const a of anims) {
        try {
          a.cancel()
        } catch {
          /* ignore */
        }
      }
    }
  }, [animState, size, animated, fxMode, seed, wrapRef, svgRef, auraRef])
}

export const RoleAvatar = memo(function RoleAvatar({
  role = 'coder',
  size = 28,
  retired = false,
  state = '',
  phase = '',
  activityKind = '',
  seed = '',
  animated,
  className = ''
}) {
  const norm = normalizeAvatarRole(role)
  const pal = getAvatarPalette(norm)
  const animState = resolveAvatarAnimState({ state, phase, activityKind, retired })
  const fxMode = useFxMode()
  const isAnimated = animated !== undefined ? Boolean(animated) : Boolean(state || phase || activityKind || retired)
  const isLive = isAnimated && fxMode !== 'lite' && animState !== 'done'
  const wrapRef = useRef(null)
  const svgRef = useRef(null)
  const auraRef = useRef(null)
  usePixelAvatarWaapi(wrapRef, svgRef, auraRef, {
    animState,
    size,
    animated: isAnimated,
    seed: seed || `${norm}:${size}`
  })
  return jsxs('span', {
    ref: wrapRef,
    className: cn('hsw-avatar', `is-${norm}`, retired && 'is-retired', className),
    'data-av-state': animState,
    'data-av-live': isLive ? '1' : '0',
    style: {
      width: `${size}px`,
      height: `${size}px`,
      minWidth: `${size}px`,
      color: pal.fg,
      backgroundColor: pal.bg,
      borderColor: animState === 'blocked' ? undefined : pal.bd
    },
    'aria-hidden': 'true',
    children: [
      jsx('span', { ref: auraRef, className: 'hsw-av-aura' }, 'aura'),
      jsx(RoleAvatarGlyph, { role: norm, svgRef, animState, pal }, 'glyph')
    ]
  })
})

// ── lightweight safe markdown renderer ────────────────────────────────────

function renderInlineMd(text, keyPrefix = 'in') {
  const parts = String(text || '').split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g)
  return parts
    .filter(p => p !== '')
    .map((part, idx) => {
      const k = `${keyPrefix}-${idx}`
      if (part.startsWith('`') && part.endsWith('`') && part.length >= 2) {
        return jsx('code', { className: 'hsw-md-code', children: part.slice(1, -1) }, k)
      }
      if (part.startsWith('**') && part.endsWith('**') && part.length >= 4) {
        return jsx('strong', { className: 'hsw-md-bold', children: part.slice(2, -2) }, k)
      }
      // Highlight @mentions and #seq tokens gently inside plain runs
      const tokens = part.split(/(@[a-zA-Z0-9_-]+|#[0-9]+\b)/g)
      if (tokens.length === 1) return part
      return tokens
        .filter(Boolean)
        .map((tok, j) => {
          const tk = `${k}-${j}`
          if (tok.startsWith('@')) return jsx('span', { className: 'hsw-md-mention', children: tok }, tk)
          if (tok.startsWith('#') && /^#\d+$/.test(tok)) return jsx('span', { className: 'hsw-md-seq', children: tok }, tk)
          return tok
        })
    })
}

const _mdParseCache = new Map()

function parseMdBlocks(raw) {
  if (_mdParseCache.has(raw)) {
    const cached = _mdParseCache.get(raw)
    _mdParseCache.delete(raw)
    _mdParseCache.set(raw, cached)
    return cached
  }
  const blocks = []
  const segments = raw.split(/(```[\s\S]*?```)/g)
  segments.forEach((seg, segIdx) => {
    if (!seg) return
    if (seg.startsWith('```') && seg.endsWith('```') && seg.length >= 6) {
      const sliced = seg.slice(3, -3)
      const langMatch = sliced.match(/^([a-zA-Z0-9_-]+)\r?\n([\s\S]*)$/)
      const lang = langMatch ? langMatch[1].toLowerCase() : ''
      const inner = langMatch ? langMatch[2] : sliced.replace(/^[a-zA-Z0-9_-]+\r?\n/, '')
      blocks.push({
        type: lang === 'diff' || lang === 'patch' ? 'diff' : 'pre',
        lang,
        key: `pre-${segIdx}`,
        text: inner.trimEnd()
      })
      return
    }
    const lines = seg.split(/\r?\n/)
    let listItems = []
    const flushList = tag => {
      if (!listItems.length) return
      blocks.push({ type: 'list', key: `ul-${segIdx}-${tag}`, items: listItems })
      listItems = []
    }
    lines.forEach((line, lineIdx) => {
      const trimmed = line.trim()
      if (!trimmed) {
        flushList(lineIdx)
        return
      }
      const bullet = trimmed.match(/^(?:[-*•])\s+(.*)$/)
      if (bullet) {
        listItems.push(bullet[1])
        return
      }
      flushList(lineIdx)
      const heading = trimmed.match(/^#{1,3}\s+(.*)$/)
      if (heading) {
        blocks.push({ type: 'h', key: `h-${segIdx}-${lineIdx}`, text: heading[1] })
        return
      }
      blocks.push({ type: 'p', key: `p-${segIdx}-${lineIdx}`, text: line })
    })
    flushList('end')
  })
  if (_mdParseCache.size >= MD_CACHE_MAX) {
    const oldest = _mdParseCache.keys().next().value
    if (oldest !== undefined) _mdParseCache.delete(oldest)
  }
  _mdParseCache.set(raw, blocks)
  return blocks
}

const InlineDiffBlock = memo(function InlineDiffBlock({ text }) {
  const lines = useMemo(() => String(text || '').replace(/\r\n/g, '\n').split('\n'), [text])
  return jsx('pre', {
    className: 'hsw-diff-block',
    children: jsx('code', {
      className: 'hsw-diff-code',
      children: lines.map((ln, idx) => {
        const cls =
          ln.startsWith('diff ') || ln.startsWith('+++') || ln.startsWith('---') || ln.startsWith('index ')
            ? 'is-meta'
            : ln.startsWith('@@')
              ? 'is-hunk'
              : ln.startsWith('+')
                ? 'is-add'
                : ln.startsWith('-')
                  ? 'is-del'
                  : 'is-ctx'
        return jsx('span', { className: cn('hsw-diff-line', cls), children: ln || ' ' }, `dl-${idx}`)
      })
    })
  })
})

const MdText = memo(function MdText({ text }) {
  const raw = String(text || '')
  const parsed = useMemo(() => (raw.trim() ? parseMdBlocks(raw) : []), [raw])
  if (!parsed.length) return null
  const blocks = parsed.map(b => {
    if (b.type === 'diff') {
      return jsx(InlineDiffBlock, { text: b.text }, b.key)
    }
    if (b.type === 'pre') {
      return jsx('pre', { className: 'hsw-md-pre', children: jsx('code', { children: b.text }) }, b.key)
    }
    if (b.type === 'list') {
      return jsx(
        'ul',
        {
          className: 'hsw-md-list',
          children: b.items.map((li, i) => jsx('li', { children: renderInlineMd(li, `${b.key}-${i}`) }, i))
        },
        b.key
      )
    }
    if (b.type === 'h') {
      return jsx('div', { className: 'hsw-md-h', children: renderInlineMd(b.text, b.key) }, b.key)
    }
    return jsx('p', { className: 'hsw-md-p', children: renderInlineMd(b.text, b.key) }, b.key)
  })
  return jsxs('div', { className: 'hsw-md', children: blocks })
})

// ── multimodal attachments, inline diffs & WAAPI lightbox ─────────────────

const RASTER_MIMES = new Set(['image/png', 'image/jpeg', 'image/jpg', 'image/webp', 'image/gif'])

const isRasterImageAttachment = att => {
  if (!att || typeof att !== 'object') return false
  const mime = String(att.mime || att.mime_type || '').toLowerCase()
  const name = String(att.name || att.path || '').toLowerCase()
  const kind = String(att.kind || att.type || '').toLowerCase()
  if (mime.includes('svg') || name.endsWith('.svg')) return false
  if (RASTER_MIMES.has(mime)) return true
  if (/\.(png|jpe?g|webp|gif)$/i.test(name)) return true
  return kind === 'image' && !mime
}

const isDiffAttachment = (att, loadedText = '') => {
  if (!att || typeof att !== 'object') return false
  const kind = String(att.kind || att.type || '').toLowerCase()
  const mime = String(att.mime || att.mime_type || '').toLowerCase()
  const name = String(att.name || att.path || '').toLowerCase()
  if (kind === 'diff' || mime === 'text/x-diff' || mime === 'text/x-patch' || /\.(diff|patch)$/i.test(name)) return true
  return Boolean(loadedText && /^(?:diff --git |@@ -\d+|\+\+\+ |--- )/m.test(loadedText))
}

const formatBytesShort = bytes => {
  const n = Number(bytes) || 0
  if (n <= 0) return ''
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / (1024 * 1024)).toFixed(1)} MB`
}

const decodeBase64ToBlobUrl = (b64, mime) => {
  if (!b64 || typeof atob !== 'function' || typeof Blob === 'undefined' || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
    return ''
  }
  try {
    const clean = String(b64).replace(/^data:[^;]+;base64,/i, '').replace(/\s+/g, '')
    const bin = atob(clean)
    const len = bin.length
    const bytes = new Uint8Array(len)
    for (let i = 0; i < len; i++) bytes[i] = bin.charCodeAt(i)
    const safeMime = RASTER_MIMES.has(String(mime || '').toLowerCase()) ? String(mime).toLowerCase() : 'image/png'
    return URL.createObjectURL(new Blob([bytes], { type: safeMime }))
  } catch {
    return ''
  }
}

function useAttachmentContent(ctx, scopeId, att, shouldLoad) {
  const isImage = isRasterImageAttachment(att)
  const inlineText = typeof (att && (att.text ?? att.body)) === 'string' ? String(att.text ?? att.body) : ''
  const inlineB64 = att && typeof att.data_b64 === 'string' ? att.data_b64 : ''
  const sha = String((att && att.sha256) || '').trim()
  const artId = String((att && (att.artifact_id || att.id)) || '').trim()
  const attName = String((att && (att.name || att.path)) || '')
  const attMime = String((att && (att.mime || att.mime_type)) || '')
  const restFn = ctx && typeof ctx.rest === 'function' ? ctx.rest : null

  const [state, setState] = useState(() => ({
    loading: false,
    error: '',
    text: inlineText,
    blobUrl: '',
    annotations: Array.isArray(att && att.annotations) ? att.annotations : []
  }))

  useEffect(() => {
    let cancelled = false
    let activeBlobUrl = ''
    const initAnnotations = Array.isArray(att && att.annotations) ? att.annotations : []

    const commitBlob = b64 => {
      const url = decodeBase64ToBlobUrl(b64, attMime)
      if (!url) return ''
      if (cancelled) {
        if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url)
        return ''
      }
      activeBlobUrl = url
      return url
    }

    if (inlineB64 && isImage) {
      const url = commitBlob(inlineB64)
      setState({ loading: false, error: url ? '' : 'decode_failed', text: '', blobUrl: url, annotations: initAnnotations })
      return () => {
        cancelled = true
        if (activeBlobUrl && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
          URL.revokeObjectURL(activeBlobUrl)
        }
      }
    }

    if (!isImage && inlineText && (!artId || !shouldLoad || initAnnotations.length > 0)) {
      setState({ loading: false, error: '', text: inlineText, blobUrl: '', annotations: initAnnotations })
      return undefined
    }

    if (!shouldLoad || (!sha && !artId) || !restFn) {
      setState({ loading: false, error: '', text: inlineText, blobUrl: '', annotations: initAnnotations })
      return undefined
    }

    setState(prev => ({ ...prev, loading: true, error: '' }))
    const qsScope = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
    const urlPath = sha
      ? `/attachment?sha256=${encodeURIComponent(sha)}${qsScope}`
      : `/artifact?id=${encodeURIComponent(artId)}${qsScope}`

    Promise.resolve(restFn(urlPath))
      .then(res => {
        if (cancelled) return
        if (!res || res.ok === false) {
          setState({
            loading: false,
            error: inlineText ? '' : String((res && res.error) || 'unavailable'),
            text: inlineText,
            blobUrl: '',
            annotations: initAnnotations
          })
          return
        }
        const rawText = typeof res.text === 'string' ? res.text : typeof res.body === 'string' ? res.body : inlineText
        const nextAnnotations = Array.isArray(res.annotations) ? res.annotations : initAnnotations
        if (isImage && res.data_b64) {
          const url = commitBlob(res.data_b64)
          setState({ loading: false, error: url ? '' : 'decode_failed', text: rawText, blobUrl: url, annotations: nextAnnotations })
          return
        }
        setState({ loading: false, error: '', text: rawText, blobUrl: '', annotations: nextAnnotations })
      })
      .catch(err => {
        if (cancelled) return
        setState({
          loading: false,
          error: inlineText ? '' : String((err && err.message) || 'unavailable'),
          text: inlineText,
          blobUrl: '',
          annotations: initAnnotations
        })
      })

    return () => {
      cancelled = true
      if (activeBlobUrl && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(activeBlobUrl)
      }
    }
  }, [shouldLoad, isImage, inlineText, inlineB64, sha, artId, attName, attMime, scopeId, restFn, att])

  return state
}

const AttachmentThumb = memo(function AttachmentThumb({ t, ctx, scopeId, att }) {
  const name = String((att && (att.name || att.caption || att.path)) || t('attachments.image'))
  const bytesTxt = formatBytesShort(att && (att.bytes ?? att.byte_size))
  const content = useAttachmentContent(ctx, scopeId, att, true)

  return jsxs('button', {
    type: 'button',
    className: cn('hsw-attach-thumb', content.loading && 'is-loading', content.error && 'is-err'),
    title: att && att.caption ? `${name} — ${att.caption}` : name,
    'aria-label': `${t('attachments.openMedia')}: ${name}`,
    onClick: () => openLightbox({ att, scopeId }),
    children: [
      jsx(
        'div',
        {
          className: 'hsw-attach-frame',
          children: content.blobUrl
            ? jsx('img', { className: 'hsw-attach-img', src: content.blobUrl, alt: name, loading: 'lazy' }, 'img')
            : jsx(
                'span',
                {
                  className: 'hsw-attach-placeholder',
                  children: content.error ? '!' : '🖼'
                },
                'ph'
              )
        },
        'frame'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-attach-cap',
          children: [
            jsx('span', { className: 'hsw-ellipsis', children: shortPath(name) }, 'nm'),
            bytesTxt ? jsx('span', { className: 'hsw-mono hsw-dim', children: bytesTxt }, 'sz') : null
          ]
        },
        'cap'
      )
    ]
  })
})

const FileChip = memo(function FileChip({ t, ctx, scopeId, att, expanded, onToggle }) {
  const rawName = String((att && (att.name || att.path || att.artifact_id || att.id)) || t('attachments.file'))
  const name = EVIDENCE_SLUG_RE.test(rawName.trim()) ? humanizeCheckDisplay(att, t).title || rawName : rawName
  const bytesTxt = formatBytesShort(att && (att.bytes ?? att.byte_size))
  const canOpen = Boolean((att && (att.sha256 || att.artifact_id || att.id || att.text || att.body)) && onToggle)
  const kindLabel = String((att && (att.kind || att.type)) || '').toLowerCase()
  const iconChar = isDiffAttachment(att) || kindLabel === 'diff' ? '±' : kindLabel === 'log' ? '≡' : '📎'

  return jsxs('button', {
    type: 'button',
    className: cn('hsw-file-chip', expanded && 'is-open', isDiffAttachment(att) && 'is-diff'),
    'aria-expanded': canOpen ? Boolean(expanded) : undefined,
    title: name,
    onClick: canOpen ? onToggle : undefined,
    children: [
      jsx('span', { className: 'hsw-file-ico', 'aria-hidden': 'true', children: iconChar }, 'ico'),
      jsx('span', { className: 'hsw-file-name hsw-mono', children: EVIDENCE_SLUG_RE.test(rawName.trim()) ? name : shortPath(name) }, 'nm'),
      bytesTxt ? jsx('span', { className: 'hsw-file-bytes hsw-mono hsw-dim', children: bytesTxt }, 'sz') : null,
      canOpen ? jsx('span', { className: 'hsw-file-caret hsw-dim', 'aria-hidden': 'true', children: expanded ? '⌄' : '›' }, 'cr') : null
    ]
  })
})

const FilePreviewDrawer = memo(function FilePreviewDrawer({ t, ctx, scopeId, att, onClose }) {
  const content = useAttachmentContent(ctx, scopeId, att, true)
  const rawName = String((att && (att.name || att.path)) || t('attachments.file'))
  const name = EVIDENCE_SLUG_RE.test(rawName.trim()) ? humanizeCheckDisplay(att, t).title || rawName : rawName
  const bodyText = content.text || ''
  const isDiff = isDiffAttachment(att, bodyText)

  return jsxs('div', {
    className: 'hsw-file-preview',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-file-preview-head',
          children: [
            jsx('span', { className: 'hsw-mono hsw-ellipsis', children: name }, 'nm'),
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            bodyText ? jsx(LaneCopyBtn, { text: bodyText, label: t('lane.copy') }, 'cp') : null,
            jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-copy-fallback',
                onClick: onClose,
                children: t('lane.collapse')
              },
              'cl'
            )
          ]
        },
        'hd'
      ),
      content.annotations && content.annotations.length
        ? jsxs(
            'div',
            {
              className: 'hsw-annotations',
              children: [
                jsx('span', { className: 'hsw-section-label-inline', children: t('files.annotations') }, 'lbl'),
                ...content.annotations.map((ann, idx) =>
                  jsxs(
                    'div',
                    {
                      className: 'hsw-ann-row',
                      children: [
                        ann && ann.line != null ? jsx('span', { className: 'hsw-chip hsw-mono', children: `L${ann.line}` }, 'ln') : null,
                        ann && ann.author ? jsx('span', { className: 'hsw-muted hsw-mono', children: `@${cleanHandle(ann.author)}` }, 'au') : null,
                        jsx('span', { children: cleanUiText(typeof ann === 'string' ? ann : (ann && (ann.note || ann.text || ann.message)) || '') }, 'tx')
                      ]
                    },
                    `ann-${idx}`
                  )
                )
              ]
            },
            'ann'
          )
        : null,
      content.loading
        ? jsx('div', { className: 'hsw-file-preview-msg hsw-dim', children: t('attachments.loading') }, 'ld')
        : content.error
          ? jsx('div', { className: 'hsw-file-preview-msg hsw-dim', children: t('attachments.unavailable') }, 'err')
          : bodyText
            ? isDiff
              ? jsx(InlineDiffBlock, { text: bodyText }, 'diff')
              : jsx('pre', { className: 'hsw-attach-pre', children: bodyText }, 'pre')
            : jsx('div', { className: 'hsw-file-preview-msg hsw-dim', children: t('attachments.emptyPreview') }, 'emp')
    ]
  })
})

const AttachmentStrip = memo(function AttachmentStrip({ t, ctx, scopeId, attachments, maxInitial = 6 }) {
  const list = useMemo(() => (Array.isArray(attachments) ? attachments.filter(Boolean) : []), [attachments])
  const [openKey, setOpenKey] = useState('')
  const [showAll, setShowAll] = useState(false)

  if (!list.length) return null
  const shown = showAll || list.length <= maxInitial ? list : list.slice(0, maxInitial)
  const activeEntry = shown.find((att, idx) => String(att.sha256 || att.artifact_id || att.id || att.name || idx) === openKey) || null

  return jsxs('div', {
    className: 'hsw-attach-strip-wrap',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-attach-strip',
          children: [
            ...shown.map((att, idx) => {
              const key = String(att.sha256 || att.artifact_id || att.id || att.name || idx)
              if (isRasterImageAttachment(att)) {
                return jsx(AttachmentThumb, { t, ctx, scopeId: att.scope_id || scopeId, att }, key)
              }
              return jsx(
                FileChip,
                {
                  t,
                  ctx,
                  scopeId: att.scope_id || scopeId,
                  att,
                  expanded: openKey === key,
                  onToggle: () => setOpenKey(cur => (cur === key ? '' : key))
                },
                key
              )
            }),
            !showAll && list.length > maxInitial
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link',
                    onClick: () => setShowAll(true),
                    children: t('attachments.showAll', list.length)
                  },
                  'all'
                )
              : showAll && list.length > maxInitial
                ? jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-link',
                      onClick: () => setShowAll(false),
                      children: t('lane.collapse')
                    },
                    'col'
                  )
                : null
          ]
        },
        'row'
      ),
      activeEntry
        ? jsx(
            FilePreviewDrawer,
            {
              t,
              ctx,
              scopeId: activeEntry.scope_id || scopeId,
              att: activeEntry,
              onClose: () => setOpenKey('')
            },
            `pv-${openKey}`
          )
        : null
    ]
  })
})

const MediaLightbox = memo(function MediaLightbox({ t, ctx, fxMode }) {
  const item = useSyncExternalStore($lightbox.subscribe, $lightbox.get, $lightbox.get)
  const cardRef = useRef(null)
  const att = item ? item.att : null
  const scopeId = item ? item.scopeId || '' : ''
  const content = useAttachmentContent(ctx, scopeId, att, Boolean(att))

  useEffect(() => {
    if (!att || typeof window === 'undefined') return undefined
    const onKey = ev => {
      if (ev.key === 'Escape') {
        ev.stopPropagation()
        if (typeof ev.stopImmediatePropagation === 'function') ev.stopImmediatePropagation()
        closeLightbox()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [att])

  useEffect(() => {
    const el = cardRef.current
    if (!att || !el || fxMode === 'lite' || prefersReducedMotion() || typeof el.animate !== 'function') return
    try {
      const anim = el.animate(
        [
          { opacity: 0, transform: 'scale(0.95)' },
          { opacity: 1, transform: 'scale(1)' }
        ],
        { duration: 180, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' }
      )
      return () => {
        try {
          anim.cancel()
        } catch {
          /* ignore */
        }
      }
    } catch {
      return undefined
    }
  }, [att, fxMode])

  if (!att) return null
  const name = String(att.name || att.path || t('attachments.image'))
  const bytesTxt = formatBytesShort(att.bytes ?? att.byte_size)
  const caption = String(att.caption || '').trim()

  return jsx('div', {
    className: 'hsw-lightbox',
    role: 'dialog',
    'aria-modal': 'true',
    'aria-label': name,
    onClick: e => {
      if (e.target === e.currentTarget) closeLightbox()
    },
    children: jsxs('div', {
      ref: cardRef,
      className: 'hsw-lightbox-card',
      children: [
        jsxs(
          'div',
          {
            className: 'hsw-lightbox-head',
            children: [
              jsx('span', { className: 'hsw-mono hsw-ellipsis', children: name }, 'nm'),
              bytesTxt ? jsx('span', { className: 'hsw-mono hsw-dim', children: bytesTxt }, 'sz') : null,
              jsx('span', { className: 'hsw-spacer' }, 'sp'),
              jsx(
                'button',
                {
                  type: 'button',
                  className: 'hsw-retire-btn',
                  onClick: closeLightbox,
                  children: t('attachments.close')
                },
                'close'
              )
            ]
          },
          'hd'
        ),
        jsx(
          'div',
          {
            className: 'hsw-lightbox-body',
            children: content.loading
              ? jsx('div', { className: 'hsw-dim', children: t('attachments.loading') }, 'ld')
              : content.blobUrl
                ? jsx('img', { className: 'hsw-lightbox-img', src: content.blobUrl, alt: name }, 'img')
                : content.text
                  ? isDiffAttachment(att, content.text)
                    ? jsx(InlineDiffBlock, { text: content.text }, 'diff')
                    : jsx('pre', { className: 'hsw-attach-pre', children: content.text }, 'pre')
                  : jsx('div', { className: 'hsw-dim', children: t('attachments.unavailable') }, 'err')
          },
          'bd'
        ),
        caption ? jsx('div', { className: 'hsw-lightbox-cap', children: caption }, 'cap') : null
      ]
    })
  })
})

// ── live activity & animated telemetry helpers ─────────────────────────────

function ActivityIcon({ kind }) {
  const k = String(kind || 'think').toLowerCase()
  const svgProps = {
    viewBox: '0 0 16 16',
    width: 12,
    height: 12,
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: '1.5',
    strokeLinecap: 'round',
    strokeLinejoin: 'round',
    className: 'hsw-act-ico',
    'aria-hidden': 'true'
  }
  if (k === 'read') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('path', { d: 'M1.5 8s2.4-4 6.5-4 6.5 4 6.5 4-2.4 4-6.5 4-6.5-4-6.5-4z' }, 'p1'),
        jsx('circle', { cx: '8', cy: '8', r: '1.8' }, 'c1')
      ]
    })
  }
  if (k === 'edit') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('path', { d: 'M11.2 2.3l2.5 2.5-7.7 7.7H3.5v-2.5l7.7-7.7z' }, 'p1'),
        jsx('path', { d: 'M9.6 3.9l2.5 2.5' }, 'p2')
      ]
    })
  }
  if (k === 'write') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('path', { d: 'M3.5 2.2h6l3 3v8.6h-9V2.2z' }, 'p1'),
        jsx('path', { d: 'M8 7v4' }, 'p2'),
        jsx('path', { d: 'M6 9h4' }, 'p3')
      ]
    })
  }
  if (k === 'run') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('path', { d: 'M3 4.5l3.5 3.5L3 11.5' }, 'p1'),
        jsx('path', { d: 'M8 11.5h5' }, 'p2')
      ]
    })
  }
  if (k === 'search') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('circle', { cx: '7', cy: '7', r: '4.2' }, 'c1'),
        jsx('path', { d: 'M10.2 10.2l3.3 3.3' }, 'p1')
      ]
    })
  }
  if (k === 'browser') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('circle', { cx: '8', cy: '8', r: '5.5' }, 'c1'),
        jsx('path', { d: 'M2.5 8h11' }, 'p1'),
        jsx('path', { d: 'M8 2.5c1.8 2 1.8 9 0 11' }, 'p2'),
        jsx('path', { d: 'M8 2.5c-1.8 2-1.8 9 0 11' }, 'p3')
      ]
    })
  }
  if (k === 'post') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('path', { d: 'M2.5 3.5h11v7.2H6.5l-3 2.5v-2.5h-1V3.5z' }, 'p1')
      ]
    })
  }
  if (k === 'spawn') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('circle', { cx: '4.5', cy: '3.5', r: '1.5' }, 'c1'),
        jsx('circle', { cx: '4.5', cy: '12.5', r: '1.5' }, 'c2'),
        jsx('circle', { cx: '11.5', cy: '6', r: '1.5' }, 'c3'),
        jsx('path', { d: 'M4.5 5v6M4.5 8c0-2 3-2 7-2' }, 'p1')
      ]
    })
  }
  if (k === 'submit') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('circle', { cx: '8', cy: '8', r: '5.5' }, 'c1'),
        jsx('path', { d: 'M5.5 8.2l1.8 1.8 3.4-3.6' }, 'p1')
      ]
    })
  }
  if (k === 'escalate') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('path', { d: 'M8 2.4L14 13H2L8 2.4z' }, 'p1'),
        jsx('path', { d: 'M8 6.5v3' }, 'p2'),
        jsx('circle', { cx: '8', cy: '11.2', r: '.6', fill: 'currentColor', stroke: 'none' }, 'c1')
      ]
    })
  }
  if (k === 'wait') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('circle', { cx: '8', cy: '8', r: '5.5' }, 'c1'),
        jsx('path', { d: 'M8 5v3.2l2.2 1.3' }, 'p1')
      ]
    })
  }
  return jsxs('svg', {
    ...svgProps,
    children: [
      jsx('circle', { cx: '8', cy: '8', r: '2.4' }, 'c1'),
      jsx('path', { d: 'M8 2.2v1.6M8 12.2v1.6M2.2 8h1.6M12.2 8h1.6' }, 'p1')
    ]
  })
}

const formatElapsed = secs => {
  const s = Math.max(0, Number(secs) || 0)
  if (s < 60) return `${s.toFixed(1)}s`
  const m = Math.floor(s / 60)
  const rem = Math.round(s % 60)
  return `${m}m ${String(rem).padStart(2, '0')}s`
}

const LiveElapsedTimer = memo(function LiveElapsedTimer({ startedTs, active = true, durationS = 0, className = '' }) {
  const fixedDur = Number(durationS) || 0
  const startSec = Number(startedTs) || 0
  const computeNow = () => (fixedDur > 0 ? fixedDur : startSec > 0 ? Math.max(0, Date.now() / 1000 - startSec) : 0)
  const [elapsed, setElapsed] = useState(computeNow)

  useEffect(() => {
    setElapsed(computeNow())
    if (!active || fixedDur > 0 || startSec <= 0 || typeof window === 'undefined') return undefined
    const id = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return
      setElapsed(Math.max(0, Date.now() / 1000 - startSec))
    }, 250)
    return () => clearInterval(id)
  }, [active, fixedDur, startSec])

  if (fixedDur <= 0 && startSec <= 0) return null
  return jsx('span', { className: cn('hsw-elapsed', className), children: formatElapsed(elapsed) })
})

const LiveActivityPill = memo(function LiveActivityPill({ activity, working }) {
  if (!activity || !activity.label) return null
  const kind = String(activity.kind || 'think').toLowerCase()
  const sinceTs = Number(activity.since_ts) || 0
  return jsxs('span', {
    className: cn('hsw-activity-pill', `is-${kind}`),
    title: activity.detail || activity.label,
    children: [
      jsx(ActivityIcon, { kind }, 'ico'),
      jsx('span', { className: 'hsw-activity-label', children: activity.label }, 'lbl'),
      working && sinceTs > 0
        ? jsx(LiveElapsedTimer, { startedTs: sinceTs, active: true, className: 'hsw-act-elapsed' }, 'tm')
        : null,
      working
        ? jsxs(
            'span',
            {
              className: 'hsw-eq-bars',
              'aria-hidden': 'true',
              children: [
                jsx('span', { className: 'hsw-eq-bar' }, 'b1'),
                jsx('span', { className: 'hsw-eq-bar' }, 'b2'),
                jsx('span', { className: 'hsw-eq-bar' }, 'b3')
              ]
            },
            'eq'
          )
        : null
    ]
  })
})

const MAX_ABSORB_CHIPS = 4
const MAX_GLOBAL_FX_NODES = 64
const ABSORB_IMPACT_MS = 650
const ABSORB_CHIP_LIFE_MS = 690
const ABSORB_COUNT_MS = 340
const ABSORB_POP_MS = 360
const ABSORB_FLASH_MS = 420
const ABSORB_CLASS_MS = 250
const ABSORB_RING_MS = 340
const ABSORB_FLASH_COOLDOWN_MS = 220
const ABSORB_STAGGER_X = [0, -10, 10, -5]
const FX_LAYER_ID = 'hermes-swarm-fx-layer'
const _activeChips = new Set()
const TONE_PALETTE = {
  // 7 Distinct Semantic Metric Categories (translucent glass pills, zero #hex)
  tokens: {
    fg: 'rgb(252, 211, 77)',
    glow: 'rgba(245, 158, 11, 0.42)',
    bg: 'rgba(245, 158, 11, 0.16)',
    pillBg: 'rgba(42, 30, 10, 0.58)',
    border: 'rgba(251, 191, 36, 0.48)'
  },
  tools: {
    fg: 'rgb(56, 218, 255)',
    glow: 'rgba(6, 182, 212, 0.44)',
    bg: 'rgba(6, 182, 212, 0.16)',
    pillBg: 'rgba(10, 32, 42, 0.58)',
    border: 'rgba(56, 218, 255, 0.5)'
  },
  posts: {
    fg: 'rgb(196, 155, 255)',
    glow: 'rgba(168, 85, 247, 0.44)',
    bg: 'rgba(168, 85, 247, 0.16)',
    pillBg: 'rgba(30, 18, 48, 0.58)',
    border: 'rgba(192, 132, 252, 0.5)'
  },
  activated: {
    fg: 'rgb(52, 232, 166)',
    glow: 'rgba(16, 185, 129, 0.46)',
    bg: 'rgba(16, 185, 129, 0.17)',
    pillBg: 'rgba(10, 36, 28, 0.58)',
    border: 'rgba(52, 211, 153, 0.52)'
  },
  standby: {
    fg: 'rgb(147, 197, 253)',
    glow: 'rgba(100, 149, 237, 0.36)',
    bg: 'rgba(100, 116, 139, 0.18)',
    pillBg: 'rgba(20, 29, 44, 0.58)',
    border: 'rgba(148, 184, 235, 0.44)'
  },
  retiring: {
    fg: 'rgb(253, 164, 175)',
    glow: 'rgba(244, 114, 146, 0.4)',
    bg: 'rgba(244, 114, 146, 0.16)',
    pillBg: 'rgba(44, 20, 28, 0.58)',
    border: 'rgba(251, 133, 152, 0.48)'
  },
  attention: {
    fg: 'rgb(255, 122, 92)',
    glow: 'rgba(239, 68, 68, 0.48)',
    bg: 'rgba(239, 68, 68, 0.18)',
    pillBg: 'rgba(48, 16, 16, 0.62)',
    border: 'rgba(249, 115, 86, 0.56)'
  },
  // Backward-compatible translucent aliases
  good: {
    fg: 'rgb(52, 232, 166)',
    glow: 'rgba(16, 185, 129, 0.46)',
    bg: 'rgba(16, 185, 129, 0.17)',
    pillBg: 'rgba(10, 36, 28, 0.58)',
    border: 'rgba(52, 211, 153, 0.52)'
  },
  cyan: {
    fg: 'rgb(56, 218, 255)',
    glow: 'rgba(6, 182, 212, 0.44)',
    bg: 'rgba(6, 182, 212, 0.16)',
    pillBg: 'rgba(10, 32, 42, 0.58)',
    border: 'rgba(56, 218, 255, 0.5)'
  },
  info: {
    fg: 'rgb(147, 197, 253)',
    glow: 'rgba(96, 165, 250, 0.4)',
    bg: 'rgba(96, 165, 250, 0.16)',
    pillBg: 'rgba(17, 28, 46, 0.58)',
    border: 'rgba(96, 165, 250, 0.48)'
  },
  warn: {
    fg: 'rgb(252, 211, 77)',
    glow: 'rgba(245, 158, 11, 0.42)',
    bg: 'rgba(245, 158, 11, 0.16)',
    pillBg: 'rgba(42, 30, 10, 0.58)',
    border: 'rgba(251, 191, 36, 0.48)'
  },
  bad: {
    fg: 'rgb(255, 122, 92)',
    glow: 'rgba(239, 68, 68, 0.48)',
    bg: 'rgba(239, 68, 68, 0.18)',
    pillBg: 'rgba(48, 16, 16, 0.62)',
    border: 'rgba(249, 115, 86, 0.56)'
  },
  neutral: {
    fg: 'rgb(147, 197, 253)',
    glow: 'rgba(100, 149, 237, 0.36)',
    bg: 'rgba(100, 116, 139, 0.16)',
    pillBg: 'rgba(20, 29, 44, 0.56)',
    border: 'rgba(148, 184, 235, 0.42)'
  }
}

let fxLayerEl = null
let fxMountRefs = 0

const getFxLayer = () => {
  if (typeof document === 'undefined' || !document.body) return null
  if (fxLayerEl && fxLayerEl.isConnected) {
    if (typeof fxLayerEl.showPopover === 'function') {
      try {
        if (!fxLayerEl.matches || !fxLayerEl.matches(':popover-open')) fxLayerEl.showPopover()
      } catch {
        /* fallback to fixed top overlay */
      }
    }
    return fxLayerEl
  }
  const existing = document.getElementById(FX_LAYER_ID)
  const el = existing || document.createElement('div')
  el.id = FX_LAYER_ID
  el.className = 'hsw-fx-layer'
  el.setAttribute('aria-hidden', 'true')
  if (!existing) {
    try {
      el.setAttribute('popover', 'manual')
    } catch {
      /* ignore */
    }
    document.body.appendChild(el)
  }
  if (typeof el.showPopover === 'function') {
    try {
      el.showPopover()
    } catch {
      /* fixed fallback stays at z-index 2147483000 */
    }
  }
  fxLayerEl = el
  return el
}

const disposeFxLayer = () => {
  fxMountRefs = 0
  _activeChips.clear()
  if (!fxLayerEl) return
  try {
    if (typeof fxLayerEl.hidePopover === 'function') fxLayerEl.hidePopover()
  } catch {
    /* ignore */
  }
  try {
    fxLayerEl.remove()
  } catch {
    /* ignore */
  }
  fxLayerEl = null
}

const retainFxLayer = () => {
  fxMountRefs += 1
  return () => {
    fxMountRefs = Math.max(0, fxMountRefs - 1)
    if (fxMountRefs === 0) disposeFxLayer()
  }
}

const trimFxLayer = layer => {
  if (!layer) return
  while (layer.childNodes.length >= MAX_GLOBAL_FX_NODES && layer.firstChild) {
    layer.removeChild(layer.firstChild)
  }
}

const measureAnchor = el => {
  if (!el || typeof el.getBoundingClientRect !== 'function' || typeof window === 'undefined') return null
  const rect = el.getBoundingClientRect()
  if (!rect || (rect.width <= 0 && rect.height <= 0)) return null
  const vw = window.innerWidth || 1280
  const vh = window.innerHeight || 720
  if (rect.bottom < -40 || rect.top > vh + 40 || rect.right < -40 || rect.left > vw + 40) return null
  if (typeof el.closest === 'function') {
    const scroller = el.closest('.hsw-rows, .hsw-feed-body')
    if (scroller && typeof scroller.getBoundingClientRect === 'function') {
      const sr = scroller.getBoundingClientRect()
      if (rect.bottom <= sr.top + 4 || rect.top >= sr.bottom - 4) return null
    }
  }
  const cx = Math.max(24, Math.min(vw - 24, rect.left + rect.width / 2))
  const cy = Math.max(12, Math.min(vh - 12, rect.top + rect.height / 2))
  const nearTop = rect.top < 40
  return { cx, cy, nearTop, width: rect.width, height: rect.height }
}

const spawnAbsorbFlight = ({ targetEl, text, tone, dx = 0, metricKey = '', ownedNodes, ownedTimers }) => {
  const layer = getFxLayer()
  const pt = measureAnchor(targetEl)
  if (!layer || !pt || typeof document === 'undefined') return
  trimFxLayer(layer)

  const pal = TONE_PALETTE[tone] || TONE_PALETTE.activated
  const estW = Math.max(20, Math.round(String(text || '').length * 5.2 + 11))
  const chipX = pt.cx + dx
  let chosenTier = 0
  let apexY = pt.nearTop ? 18 : -28
  for (let tier = 0; tier <= 3; tier++) {
    const rawApex = pt.nearTop ? 18 + tier * 16 : -28 - tier * 16
    const candAbsY = pt.nearTop
      ? Math.min((window.innerHeight || 720) - 14, pt.cy + rawApex)
      : Math.max(12, pt.cy + rawApex)
    let overlaps = false
    for (const a of _activeChips) {
      if (Math.abs(chipX - a.x) < (estW + a.estW) / 2 + 6 && Math.abs(candAbsY - a.y) < 15) {
        overlaps = true
        break
      }
    }
    chosenTier = tier
    apexY = candAbsY - pt.cy
    if (!overlaps) break
  }

  const chipEntry = { x: chipX, y: pt.cy + apexY, estW, tier: chosenTier }
  _activeChips.add(chipEntry)

  const chipEl = document.createElement('span')
  chipEl.className = `hsw-stat-delta hsw-absorb-chip is-fx-overlay is-tone-${tone}`
  chipEl.setAttribute('data-hsw-fx-chip', '1')
  chipEl.setAttribute('data-tone', tone)
  if (metricKey) chipEl.setAttribute('data-fx-key', metricKey)
  chipEl.setAttribute('aria-hidden', 'true')
  chipEl.textContent = text
  chipEl.style.left = `${pt.cx.toFixed(1)}px`
  chipEl.style.top = `${pt.cy.toFixed(1)}px`
  chipEl.style.color = pal.fg
  chipEl.style.backgroundColor = pal.pillBg
  chipEl.style.borderColor = pal.border
  chipEl.style.boxShadow = `inset 0 0.5px 0 rgba(255, 255, 255, 0.16), 0 2px 8px rgba(0, 0, 0, 0.34), 0 0 7px ${pal.glow}`
  layer.appendChild(chipEl)
  if (ownedNodes) ownedNodes.add(chipEl)

  const spawnY = pt.nearTop ? 6 : -6
  const hangY = pt.nearTop ? apexY + 2 : apexY - 2
  let cleaned = false
  const removeChip = () => {
    if (cleaned) return
    cleaned = true
    _activeChips.delete(chipEntry)
    if (ownedNodes) ownedNodes.delete(chipEl)
    try {
      chipEl.remove()
    } catch {
      /* ignore */
    }
  }

  if (typeof chipEl.animate === 'function') {
    const anim = chipEl.animate(
      [
        {
          transform: `translate3d(calc(-50% + ${(dx * 0.35).toFixed(1)}px), calc(-50% + ${spawnY}px), 0) scale(0.76)`,
          opacity: 0,
          offset: 0,
          easing: 'cubic-bezier(0.18, 0.96, 0.32, 1)'
        },
        {
          transform: `translate3d(calc(-50% + ${dx}px), calc(-50% + ${apexY}px), 0) scale(1)`,
          opacity: 0.94,
          offset: 0.18,
          easing: 'ease-in-out'
        },
        {
          transform: `translate3d(calc(-50% + ${dx}px), calc(-50% + ${hangY}px), 0) scale(0.96)`,
          opacity: 0.92,
          offset: 0.42,
          easing: 'cubic-bezier(0.32, 0.04, 0.62, 0.96)'
        },
        {
          transform: `translate3d(calc(-50% + ${(dx * 0.25).toFixed(1)}px), calc(-50% + ${(apexY * 0.36).toFixed(1)}px), 0) scale(0.74)`,
          opacity: 0.72,
          offset: 0.78,
          easing: 'cubic-bezier(0.45, 0, 0.75, 0.85)'
        },
        {
          transform: 'translate3d(-50%, -50%, 0) scale(0.55)',
          opacity: 0,
          offset: 1
        }
      ],
      { duration: ABSORB_IMPACT_MS, fill: 'forwards' }
    )
    anim.onfinish = removeChip
    anim.oncancel = removeChip
  }

  const safetyId = setTimeout(() => {
    if (ownedTimers) ownedTimers.delete(safetyId)
    removeChip()
  }, ABSORB_CHIP_LIFE_MS)
  if (ownedTimers) ownedTimers.add(safetyId)
}

const triggerImpactFx = ({ valEl, tone, lite = false, ownedNodes, ownedTimers }) => {
  if (!valEl || typeof valEl.animate !== 'function') return
  const pal = TONE_PALETTE[tone] || TONE_PALETTE.good
  let restCol = 'inherit'
  let restBg = 'transparent'
  try {
    if (typeof getComputedStyle === 'function') {
      const cs = getComputedStyle(valEl)
      if (cs && cs.color) restCol = cs.color
      if (cs && cs.backgroundColor) restBg = cs.backgroundColor
    }
  } catch {
    /* ignore */
  }

  try {
    valEl.animate(
      [
        { color: restCol, textShadow: '0 0 0 transparent', backgroundColor: restBg, boxShadow: '0 0 0 0 transparent', offset: 0 },
        { color: pal.fg, textShadow: `0 0 12px ${pal.glow}`, backgroundColor: pal.bg, boxShadow: `0 0 10px 1px ${pal.bg}`, offset: 0.16 },
        { color: pal.fg, textShadow: `0 0 8px ${pal.glow}`, backgroundColor: pal.bg, boxShadow: '0 0 6px 0 transparent', offset: 0.48 },
        { color: restCol, textShadow: '0 0 0 transparent', backgroundColor: restBg, boxShadow: '0 0 0 0 transparent', offset: 1 }
      ],
      { duration: ABSORB_FLASH_MS, easing: 'ease-out', fill: 'none' }
    )
  } catch {
    /* ignore unsupported WAAPI */
  }

  if (lite) return

  try {
    valEl.animate(
      [
        { transform: 'scale(1)', offset: 0 },
        { transform: 'scale(1.14)', offset: 0.24, easing: 'cubic-bezier(0.22, 1.35, 0.36, 1)' },
        { transform: 'scale(0.96)', offset: 0.56, easing: 'ease-in-out' },
        { transform: 'scale(1.03)', offset: 0.8, easing: 'ease-out' },
        { transform: 'scale(1)', offset: 1 }
      ],
      { duration: ABSORB_POP_MS, fill: 'none' }
    )
  } catch {
    /* ignore */
  }

  const layer = getFxLayer()
  const pt = measureAnchor(valEl)
  if (!layer || !pt || typeof document === 'undefined') return
  trimFxLayer(layer)

  const ringEl = document.createElement('span')
  ringEl.className = `hsw-fx-ring is-tone-${tone}`
  ringEl.setAttribute('data-hsw-fx-ring', '1')
  ringEl.setAttribute('aria-hidden', 'true')
  const ringW = Math.min(Math.max(Math.round(pt.width + 6), 24), 84)
  const ringH = Math.max(Math.round(pt.height + 4), 16)
  ringEl.style.left = `${pt.cx.toFixed(1)}px`
  ringEl.style.top = `${pt.cy.toFixed(1)}px`
  ringEl.style.width = `${ringW}px`
  ringEl.style.height = `${ringH}px`
  ringEl.style.borderWidth = '1px'
  ringEl.style.borderColor = pal.border
  ringEl.style.boxShadow = `0 0 8px ${pal.glow}`
  layer.appendChild(ringEl)
  if (ownedNodes) ownedNodes.add(ringEl)

  let ringDone = false
  const removeRing = () => {
    if (ringDone) return
    ringDone = true
    if (ownedNodes) ownedNodes.delete(ringEl)
    try {
      ringEl.remove()
    } catch {
      /* ignore */
    }
  }
  const rAnim = ringEl.animate(
    [
      { transform: 'translate3d(-50%, -50%, 0) scale(0.88)', opacity: 0.64 },
      { transform: 'translate3d(-50%, -50%, 0) scale(1.3)', opacity: 0 }
    ],
    { duration: ABSORB_RING_MS, easing: 'cubic-bezier(0.16, 1, 0.3, 1)', fill: 'forwards' }
  )
  rAnim.onfinish = removeRing
  rAnim.oncancel = removeRing
  const rSafety = setTimeout(() => {
    if (ownedTimers) ownedTimers.delete(rSafety)
    removeRing()
  }, ABSORB_RING_MS + 100)
  if (ownedTimers) ownedTimers.add(rSafety)
}

const MAX_ABSORB_KEYS = 400
const lastAbsorbByKey = new Map()
const readAbsorbKey = key => (key && lastAbsorbByKey.has(key) ? lastAbsorbByKey.get(key) : undefined)
const writeAbsorbKey = (key, val) => {
  if (!key) return
  if (lastAbsorbByKey.has(key)) lastAbsorbByKey.delete(key)
  lastAbsorbByKey.set(key, val)
  if (lastAbsorbByKey.size > MAX_ABSORB_KEYS) {
    const oldest = lastAbsorbByKey.keys().next().value
    if (oldest !== undefined) lastAbsorbByKey.delete(oldest)
  }
}
const scopeMetricKey = (data, slot) => {
  const root = (data && (data.root_swarm || data.swarm)) || {}
  const active = (data && data.active_scope) || {}
  const rId = root.scope_id || root.short || 'room'
  const aId = active.scope_id || 'all'
  return `${rId}|${aId}:${slot}`
}
const quantizeCents = v => Math.round((Number(v) || 0) * 100)

function useZeroOrigin(val) {
  const n = Number(val) || 0
  const sawZeroRef = useRef(n === 0)
  const originRef = useRef(null)
  if (n === 0) {
    sawZeroRef.current = true
    originRef.current = null
  } else if (sawZeroRef.current) {
    originRef.current = 0
    sawZeroRef.current = false
  }
  return originRef.current
}

const clearTimerSet = set => {
  if (!set) return
  for (const id of set) clearTimeout(id)
  set.clear()
}

const clearOwnedNodes = set => {
  if (!set) return
  for (const node of set) {
    try {
      node.remove()
    } catch {
      /* ignore */
    }
  }
  set.clear()
}

const AbsorbMetric = memo(function AbsorbMetric({
  rawValue,
  format,
  deltaFormat,
  quantize = Math.round,
  tone = 'neutral',
  gainTone = 'good',
  dropTone = 'warn',
  bidirectional = false,
  placement = 'above',
  animate = true,
  animateFrom = null,
  metricKey = '',
  minCh = 0,
  title = '',
  className = ''
}) {
  const qTarget = quantize(Number(rawValue) || 0)
  const storedOnMount = animate ? readAbsorbKey(metricKey) : undefined
  const initial =
    animate && storedOnMount !== undefined
      ? storedOnMount
      : animateFrom != null
        ? quantize(Number(animateFrom) || 0)
        : qTarget
  const fxMode = useFxMode()
  const [display, setDisplay] = useState(initial)
  const [impact, setImpact] = useState({ seq: 0, tone, flash: false })

  const wrapRef = useRef(null)
  const valRef = useRef(null)
  const displayRef = useRef(initial)
  const dispatchedRef = useRef(initial)
  const committedRef = useRef(initial)
  const prevKeyRef = useRef(metricKey)
  const rafRef = useRef(0)
  const timersRef = useRef(new Set())
  const impactTimersRef = useRef(new Set())
  const ownedNodesRef = useRef(new Set())
  const activeCountRef = useRef(0)
  const flashTimerRef = useRef(0)
  const nextIdRef = useRef(1)
  const lastFlashTsRef = useRef(0)
  const flightGenRef = useRef(0)
  const committedWaveRef = useRef(0)
  const nextWaveRef = useRef(1)
  const prevFxModeRef = useRef(fxMode)
  const latestTargetRef = useRef(qTarget)
  latestTargetRef.current = qTarget

  const cancelPendingFx = useCallback(() => {
    if (rafRef.current && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(rafRef.current)
      rafRef.current = 0
    }
    for (const id of impactTimersRef.current) {
      clearTimeout(id)
      timersRef.current.delete(id)
    }
    impactTimersRef.current.clear()
    clearOwnedNodes(ownedNodesRef.current)
    activeCountRef.current = 0
  }, [])

  const runCountUp = useCallback((toVal, ms) => {
    if (rafRef.current && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(rafRef.current)
    const fromVal = displayRef.current
    if (fromVal === toVal || typeof requestAnimationFrame !== 'function') {
      displayRef.current = toVal
      setDisplay(toVal)
      return
    }
    const startTs = typeof performance !== 'undefined' ? performance.now() : Date.now()
    const tick = now => {
      const p = Math.min(1, ((typeof now === 'number' ? now : Date.now()) - startTs) / ms)
      const val = p >= 1 ? toVal : fromVal + (toVal - fromVal) * (1 - (1 - p) ** 3)
      displayRef.current = val
      setDisplay(val)
      if (p < 1) rafRef.current = requestAnimationFrame(tick)
    }
    rafRef.current = requestAnimationFrame(tick)
  }, [])

  const deltaFormatRef = useRef(deltaFormat)
  deltaFormatRef.current = deltaFormat
  const runCountUpRef = useRef(runCountUp)
  runCountUpRef.current = runCountUp

  useEffect(
    () => () => {
      flightGenRef.current += 1
      cancelPendingFx()
      clearTimerSet(timersRef.current)
      flashTimerRef.current = 0
      dispatchedRef.current = committedRef.current
    },
    [cancelPendingFx]
  )

  useEffect(() => {
    if (prevKeyRef.current !== metricKey) {
      prevKeyRef.current = metricKey
      flightGenRef.current += 1
      cancelPendingFx()
      if (flashTimerRef.current) {
        clearTimeout(flashTimerRef.current)
        timersRef.current.delete(flashTimerRef.current)
        flashTimerRef.current = 0
      }
      const nextStored = animate ? readAbsorbKey(metricKey) : undefined
      const resetVal = nextStored !== undefined ? nextStored : qTarget
      displayRef.current = resetVal
      dispatchedRef.current = resetVal
      committedRef.current = resetVal
      setDisplay(resetVal)
      setImpact(s => (s.flash ? { ...s, flash: false } : s))
      if (nextStored === undefined) writeAbsorbKey(metricKey, qTarget)
    } else if (metricKey && !lastAbsorbByKey.has(metricKey)) {
      writeAbsorbKey(metricKey, initial)
    }

    const prev = dispatchedRef.current
    if (prev === qTarget) return
    dispatchedRef.current = qTarget
    const diff = qTarget - prev

    if (!animate || typeof window === 'undefined' || (diff < 0 && !bidirectional)) {
      flightGenRef.current += 1
      cancelPendingFx()
      committedRef.current = qTarget
      writeAbsorbKey(metricKey, qTarget)
      displayRef.current = qTarget
      setDisplay(qTarget)
      return
    }

    const chipTone = diff > 0 ? gainTone : dropTone
    const absD = Math.abs(diff)
    const df = deltaFormatRef.current
    const fmt = df ? df(absD, diff) : num(absD)
    if (fmt === '' || fmt === null || fmt === undefined) {
      flightGenRef.current += 1
      cancelPendingFx()
      committedRef.current = qTarget
      writeAbsorbKey(metricKey, qTarget)
      displayRef.current = qTarget
      setDisplay(qTarget)
      return
    }

    const lite = $fxMode.get() === 'lite'
    if (lite) {
      flightGenRef.current += 1
      cancelPendingFx()
      committedWaveRef.current = nextWaveRef.current++
      committedRef.current = qTarget
      writeAbsorbKey(metricKey, qTarget)
      displayRef.current = qTarget
      setDisplay(qTarget)
      if (flashTimerRef.current) {
        clearTimeout(flashTimerRef.current)
        timersRef.current.delete(flashTimerRef.current)
      }
      setImpact(s => ({ seq: s.seq + 1, tone: chipTone, flash: true }))
      triggerImpactFx({
        valEl: valRef.current || wrapRef.current,
        tone: chipTone,
        lite: true,
        ownedNodes: ownedNodesRef.current,
        ownedTimers: timersRef.current
      })
      const tFlash = setTimeout(() => {
        timersRef.current.delete(tFlash)
        if (flashTimerRef.current === tFlash) flashTimerRef.current = 0
        setImpact(s => (s.flash ? { ...s, flash: false } : s))
      }, ABSORB_CLASS_MS)
      flashTimerRef.current = tFlash
      timersRef.current.add(tFlash)
      return
    }

    const id = nextIdRef.current++
    const targetGen = flightGenRef.current
    const waveSeq = nextWaveRef.current++
    if (activeCountRef.current >= MAX_ABSORB_CHIPS) {
      for (const existing of ownedNodesRef.current) {
        if (existing.getAttribute && existing.getAttribute('data-hsw-fx-chip') === '1') {
          try {
            existing.remove()
          } catch {
            /* ignore */
          }
          ownedNodesRef.current.delete(existing)
          activeCountRef.current = Math.max(0, activeCountRef.current - 1)
          break
        }
      }
    }
    activeCountRef.current += 1
    spawnAbsorbFlight({
      targetEl: valRef.current || wrapRef.current,
      text: `${diff > 0 ? '+' : '-'}${fmt}`,
      tone: chipTone,
      dx: ABSORB_STAGGER_X[id % ABSORB_STAGGER_X.length],
      metricKey,
      ownedNodes: ownedNodesRef.current,
      ownedTimers: timersRef.current
    })

    const tDec = setTimeout(() => {
      timersRef.current.delete(tDec)
      activeCountRef.current = Math.max(0, activeCountRef.current - 1)
    }, ABSORB_CHIP_LIFE_MS)
    timersRef.current.add(tDec)

    const tImpact = setTimeout(() => {
      timersRef.current.delete(tImpact)
      impactTimersRef.current.delete(tImpact)
      if (flightGenRef.current !== targetGen || $fxMode.get() === 'lite') return
      if (waveSeq < committedWaveRef.current) return
      committedWaveRef.current = waveSeq
      committedRef.current = qTarget
      writeAbsorbKey(metricKey, qTarget)
      runCountUpRef.current(qTarget, ABSORB_COUNT_MS)
      const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
      if (now - lastFlashTsRef.current >= ABSORB_FLASH_COOLDOWN_MS) {
        lastFlashTsRef.current = now
        if (flashTimerRef.current) {
          clearTimeout(flashTimerRef.current)
          timersRef.current.delete(flashTimerRef.current)
        }
        setImpact(s => ({ seq: s.seq + 1, tone: chipTone, flash: true }))
        triggerImpactFx({
          valEl: valRef.current || wrapRef.current,
          tone: chipTone,
          lite: false,
          ownedNodes: ownedNodesRef.current,
          ownedTimers: timersRef.current
        })
        const tFlash = setTimeout(() => {
          timersRef.current.delete(tFlash)
          if (flashTimerRef.current === tFlash) flashTimerRef.current = 0
          setImpact(s => (s.flash ? { ...s, flash: false } : s))
        }, ABSORB_CLASS_MS)
        flashTimerRef.current = tFlash
        timersRef.current.add(tFlash)
      }
    }, ABSORB_IMPACT_MS)

    impactTimersRef.current.add(tImpact)
    timersRef.current.add(tImpact)
  }, [qTarget, animate, bidirectional, gainTone, dropTone, metricKey, cancelPendingFx])

  useEffect(() => {
    const wasLite = prevFxModeRef.current === 'lite'
    prevFxModeRef.current = fxMode
    if (wasLite || fxMode !== 'lite') return
    flightGenRef.current += 1
    cancelPendingFx()
    const latest = latestTargetRef.current
    if (committedRef.current !== latest || displayRef.current !== latest) {
      committedWaveRef.current = nextWaveRef.current++
      committedRef.current = latest
      dispatchedRef.current = latest
      writeAbsorbKey(metricKey, latest)
      displayRef.current = latest
      setDisplay(latest)
    }
  }, [fxMode, metricKey, cancelPendingFx])

  const impClass = impact.seq ? (impact.seq % 2 === 1 ? 'is-impact-a' : 'is-impact-b') : ''
  return jsxs('span', {
    ref: wrapRef,
    className: cn('hsw-stat-wrap hsw-absorb', `is-${tone}`, `is-place-${placement}`, impact.flash && `is-imp-${impact.tone}`, impClass, className),
    title: title || undefined,
    children: [
      jsx(
        'span',
        {
          ref: valRef,
          className: 'hsw-stat-val hsw-absorb-val',
          style: minCh ? { minWidth: `${minCh}ch`, textAlign: 'right' } : undefined,
          children: format(display)
        },
        'val'
      )
    ]
  })
})

const DualAbsorbMetric = memo(function DualAbsorbMetric({
  primary,
  secondary,
  format,
  primaryDeltaFormat,
  secondaryDeltaFormat,
  tone = 'neutral',
  primaryGainTone = 'good',
  primaryDropTone = 'warn',
  secondaryGainTone = 'info',
  secondaryDropTone = primaryDropTone,
  bidirectional = false,
  placement = 'above',
  animate = true,
  metricKey = '',
  title = '',
  className = ''
}) {
  const qA = Math.round(Number(primary) || 0)
  const qB = Math.round(Number(secondary) || 0)
  const storedOnMount = animate ? readAbsorbKey(metricKey) : undefined
  const initial =
    storedOnMount && typeof storedOnMount === 'object' ? { a: storedOnMount.a, b: storedOnMount.b } : { a: qA, b: qB }
  const fxMode = useFxMode()
  const [display, setDisplay] = useState(initial)
  const [impact, setImpact] = useState({ seq: 0, tone, flash: false })

  const wrapRef = useRef(null)
  const valRef = useRef(null)
  const displayRef = useRef(initial)
  const dispatchedRef = useRef(initial)
  const committedRef = useRef(initial)
  const prevKeyRef = useRef(metricKey)
  const rafRef = useRef(0)
  const timersRef = useRef(new Set())
  const impactTimersRef = useRef(new Set())
  const ownedNodesRef = useRef(new Set())
  const flashTimerRef = useRef(0)
  const nextIdRef = useRef(1)
  const lastFlashTsRef = useRef(0)
  const flightGenRef = useRef(0)
  const committedWaveRef = useRef(0)
  const nextWaveRef = useRef(1)
  const prevFxModeRef = useRef(fxMode)
  const latestPairRef = useRef({ a: qA, b: qB })
  latestPairRef.current = { a: qA, b: qB }

  const cancelPendingFx = useCallback(() => {
    if (rafRef.current && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(rafRef.current)
      rafRef.current = 0
    }
    for (const id of impactTimersRef.current) {
      clearTimeout(id)
      timersRef.current.delete(id)
    }
    impactTimersRef.current.clear()
    clearOwnedNodes(ownedNodesRef.current)
  }, [])

  const runDualCount = useCallback((toA, toB, ms) => {
    if (rafRef.current && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(rafRef.current)
    const from = displayRef.current
    if ((from.a === toA && from.b === toB) || typeof requestAnimationFrame !== 'function') {
      displayRef.current = { a: toA, b: toB }
      setDisplay({ a: toA, b: toB })
      return
    }
    const startTs = typeof performance !== 'undefined' ? performance.now() : Date.now()
    const tick = now => {
      const p = Math.min(1, ((typeof now === 'number' ? now : Date.now()) - startTs) / ms)
      const e = 1 - (1 - p) ** 3
      const next = p >= 1 ? { a: toA, b: toB } : { a: from.a + (toA - from.a) * e, b: from.b + (toB - from.b) * e }
      displayRef.current = next
      setDisplay(next)
      if (p < 1) rafRef.current = requestAnimationFrame(tick)
    }
    rafRef.current = requestAnimationFrame(tick)
  }, [])

  const primaryDeltaFormatRef = useRef(primaryDeltaFormat)
  primaryDeltaFormatRef.current = primaryDeltaFormat
  const secondaryDeltaFormatRef = useRef(secondaryDeltaFormat)
  secondaryDeltaFormatRef.current = secondaryDeltaFormat
  const runDualCountRef = useRef(runDualCount)
  runDualCountRef.current = runDualCount

  useEffect(
    () => () => {
      flightGenRef.current += 1
      cancelPendingFx()
      clearTimerSet(timersRef.current)
      flashTimerRef.current = 0
      dispatchedRef.current = committedRef.current
    },
    [cancelPendingFx]
  )

  useEffect(() => {
    if (prevKeyRef.current !== metricKey) {
      prevKeyRef.current = metricKey
      flightGenRef.current += 1
      cancelPendingFx()
      if (flashTimerRef.current) {
        clearTimeout(flashTimerRef.current)
        timersRef.current.delete(flashTimerRef.current)
        flashTimerRef.current = 0
      }
      const nextStored = animate ? readAbsorbKey(metricKey) : undefined
      const resetVal = nextStored && typeof nextStored === 'object' ? { a: nextStored.a, b: nextStored.b } : { a: qA, b: qB }
      displayRef.current = resetVal
      dispatchedRef.current = resetVal
      committedRef.current = resetVal
      setDisplay(resetVal)
      setImpact(s => (s.flash ? { ...s, flash: false } : s))
      if (nextStored === undefined) writeAbsorbKey(metricKey, { a: qA, b: qB })
    } else if (metricKey && !lastAbsorbByKey.has(metricKey)) {
      writeAbsorbKey(metricKey, initial)
    }

    const prev = dispatchedRef.current
    const diffA = qA - prev.a
    const diffB = qB - prev.b
    if (diffA === 0 && diffB === 0) return
    dispatchedRef.current = { a: qA, b: qB }

    const canAnimA = diffA > 0 || (bidirectional && diffA < 0)
    const canAnimB = diffB > 0 || (bidirectional && diffB < 0)
    if (!animate || typeof window === 'undefined' || (!canAnimA && !canAnimB)) {
      flightGenRef.current += 1
      cancelPendingFx()
      committedRef.current = { a: qA, b: qB }
      writeAbsorbKey(metricKey, { a: qA, b: qB })
      displayRef.current = { a: qA, b: qB }
      setDisplay({ a: qA, b: qB })
      return
    }

    const newChips = []
    let impTone = tone
    const pdf = primaryDeltaFormatRef.current
    const sdf = secondaryDeltaFormatRef.current
    if (canAnimA && diffA !== 0) {
      const cTone = diffA > 0 ? primaryGainTone : primaryDropTone
      impTone = cTone
      const absA = Math.abs(diffA)
      const fmtA = pdf ? pdf(absA, diffA) : num(absA)
      if (fmtA !== '' && fmtA !== null && fmtA !== undefined) {
        const idA = nextIdRef.current++
        newChips.push({ text: `${diffA > 0 ? '+' : '-'}${fmtA}`, tone: cTone, dx: ABSORB_STAGGER_X[idA % ABSORB_STAGGER_X.length] })
      }
    }
    if (canAnimB && diffB !== 0) {
      const cTone = diffB > 0 ? secondaryGainTone : secondaryDropTone
      if (diffA === 0) impTone = cTone
      const absB = Math.abs(diffB)
      const fmtB = sdf ? sdf(absB, diffB) : num(absB)
      if (fmtB !== '' && fmtB !== null && fmtB !== undefined) {
        const idB = nextIdRef.current++
        newChips.push({ text: `${diffB > 0 ? '+' : '-'}${fmtB}`, tone: cTone, dx: ABSORB_STAGGER_X[idB % ABSORB_STAGGER_X.length] })
      }
    }

    if (!newChips.length) {
      flightGenRef.current += 1
      cancelPendingFx()
      committedRef.current = { a: qA, b: qB }
      writeAbsorbKey(metricKey, { a: qA, b: qB })
      displayRef.current = { a: qA, b: qB }
      setDisplay({ a: qA, b: qB })
      return
    }

    const lite = $fxMode.get() === 'lite'
    if (lite) {
      flightGenRef.current += 1
      cancelPendingFx()
      committedWaveRef.current = nextWaveRef.current++
      committedRef.current = { a: qA, b: qB }
      writeAbsorbKey(metricKey, { a: qA, b: qB })
      displayRef.current = { a: qA, b: qB }
      setDisplay({ a: qA, b: qB })
      if (flashTimerRef.current) {
        clearTimeout(flashTimerRef.current)
        timersRef.current.delete(flashTimerRef.current)
      }
      setImpact(s => ({ seq: s.seq + 1, tone: impTone, flash: true }))
      triggerImpactFx({
        valEl: valRef.current || wrapRef.current,
        tone: impTone,
        lite: true,
        ownedNodes: ownedNodesRef.current,
        ownedTimers: timersRef.current
      })
      const tFlash = setTimeout(() => {
        timersRef.current.delete(tFlash)
        if (flashTimerRef.current === tFlash) flashTimerRef.current = 0
        setImpact(s => (s.flash ? { ...s, flash: false } : s))
      }, ABSORB_CLASS_MS)
      flashTimerRef.current = tFlash
      timersRef.current.add(tFlash)
      return
    }

    const targetGen = flightGenRef.current
    const waveSeq = nextWaveRef.current++
    const anchorEl = valRef.current || wrapRef.current
    for (const c of newChips.slice(-MAX_ABSORB_CHIPS)) {
      spawnAbsorbFlight({
        targetEl: anchorEl,
        text: c.text,
        tone: c.tone,
        dx: c.dx,
        metricKey,
        ownedNodes: ownedNodesRef.current,
        ownedTimers: timersRef.current
      })
    }

    const tImpact = setTimeout(() => {
      timersRef.current.delete(tImpact)
      impactTimersRef.current.delete(tImpact)
      if (flightGenRef.current !== targetGen || $fxMode.get() === 'lite') return
      if (waveSeq < committedWaveRef.current) return
      committedWaveRef.current = waveSeq
      committedRef.current = { a: qA, b: qB }
      writeAbsorbKey(metricKey, { a: qA, b: qB })
      runDualCountRef.current(qA, qB, ABSORB_COUNT_MS)
      const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
      if (now - lastFlashTsRef.current >= ABSORB_FLASH_COOLDOWN_MS) {
        lastFlashTsRef.current = now
        if (flashTimerRef.current) {
          clearTimeout(flashTimerRef.current)
          timersRef.current.delete(flashTimerRef.current)
        }
        setImpact(s => ({ seq: s.seq + 1, tone: impTone, flash: true }))
        triggerImpactFx({
          valEl: valRef.current || wrapRef.current,
          tone: impTone,
          lite: false,
          ownedNodes: ownedNodesRef.current,
          ownedTimers: timersRef.current
        })
        const tFlash = setTimeout(() => {
          timersRef.current.delete(tFlash)
          if (flashTimerRef.current === tFlash) flashTimerRef.current = 0
          setImpact(s => (s.flash ? { ...s, flash: false } : s))
        }, ABSORB_CLASS_MS)
        flashTimerRef.current = tFlash
        timersRef.current.add(tFlash)
      }
    }, ABSORB_IMPACT_MS)

    impactTimersRef.current.add(tImpact)
    timersRef.current.add(tImpact)
  }, [
    qA,
    qB,
    animate,
    bidirectional,
    tone,
    primaryGainTone,
    primaryDropTone,
    secondaryGainTone,
    secondaryDropTone,
    metricKey,
    cancelPendingFx
  ])

  useEffect(() => {
    const wasLite = prevFxModeRef.current === 'lite'
    prevFxModeRef.current = fxMode
    if (wasLite || fxMode !== 'lite') return
    flightGenRef.current += 1
    cancelPendingFx()
    const latest = latestPairRef.current
    if (
      committedRef.current.a !== latest.a ||
      committedRef.current.b !== latest.b ||
      displayRef.current.a !== latest.a ||
      displayRef.current.b !== latest.b
    ) {
      committedWaveRef.current = nextWaveRef.current++
      committedRef.current = latest
      dispatchedRef.current = latest
      writeAbsorbKey(metricKey, latest)
      displayRef.current = latest
      setDisplay(latest)
    }
  }, [fxMode, metricKey, cancelPendingFx])

  const impClass = impact.seq ? (impact.seq % 2 === 1 ? 'is-impact-a' : 'is-impact-b') : ''
  return jsxs('span', {
    ref: wrapRef,
    className: cn('hsw-stat-wrap hsw-absorb', `is-${tone}`, `is-place-${placement}`, impact.flash && `is-imp-${impact.tone}`, impClass, className),
    title: title || undefined,
    children: [
      jsx('span', { ref: valRef, className: 'hsw-stat-val hsw-absorb-val', children: format(display.a, display.b) }, 'val')
    ]
  })
})

const StatusPulse = memo(function StatusPulse({ runSt, label, title }) {
  const valRef = useRef(null)
  const prevRef = useRef(runSt)
  const nodesRef = useRef(new Set())
  const timersRef = useRef(new Set())

  useEffect(
    () => () => {
      for (const id of timersRef.current) clearTimeout(id)
      timersRef.current.clear()
      for (const node of nodesRef.current) {
        try {
          node.remove()
        } catch {
          /* ignore */
        }
      }
      nodesRef.current.clear()
    },
    []
  )

  useEffect(() => {
    if (prevRef.current === runSt) return
    prevRef.current = runSt
    if (typeof window === 'undefined' || !valRef.current) return
    const tone =
      runSt === 'running'
        ? 'activated'
        : runSt === 'done' || runSt === 'closed'
          ? 'standby'
          : runSt === 'error' || runSt === 'failed' || runSt === 'blocked' || runSt === 'cancelled' || runSt === 'stopped'
            ? 'attention'
            : runSt === 'waiting' || runSt === 'idle'
              ? 'standby'
              : 'info'
    triggerImpactFx({
      valEl: valRef.current,
      tone,
      lite: $fxMode.get() === 'lite',
      ownedNodes: nodesRef.current,
      ownedTimers: timersRef.current
    })
  }, [runSt])

  const stLower = String(runSt || '').toLowerCase()
  return jsx('span', {
    ref: valRef,
    className: cn(
      'hsw-stat-val hsw-absorb-val hsw-foot-status',
      stLower === 'running' && 'is-running',
      (stLower === 'cancelled' || stLower === 'canceled' || stLower === 'stopped') && 'is-cancelled'
    ),
    title,
    children: label
  })
})

const FootUpdated = memo(function FootUpdated({ t, lastSyncMs, initialNow = 0 }) {
  const [ago, setAgo] = useState(initialNow)
  useEffect(() => {
    if (!lastSyncMs || typeof window === 'undefined') {
      setAgo(initialNow)
      return undefined
    }
    const update = () => {
      if (typeof document !== 'undefined' && document.hidden) return
      setAgo(Math.max(1, Math.floor((Date.now() - lastSyncMs) / 1000)))
    }
    update()
    const id = setInterval(update, 1000)
    return () => clearInterval(id)
  }, [lastSyncMs, initialNow])

  if (ago <= 0) return null
  return jsxs('span', {
    className: 'hsw-foot-now-wrap',
    children: [
      jsx('span', { className: 'hsw-sep hsw-foot-sep-now', 'aria-hidden': 'true', children: ' · ' }, 'sep'),
      jsx('span', { className: 'hsw-foot-updated', children: t('foot.updated', ago) }, 'txt')
    ]
  })
})

const FootMetric = AbsorbMetric

// ── data hooks ─────────────────────────────────────────────────────────────

function useSwarmEvents(ctx, viewer, alive, onHint, { scopeId = 'all', storedSessionId = '', mountId = '', rootSwarmId = '', scopeIds = null, onPushPatch = null, onLaneDelta = null, onScopeReopened = null } = {}) {
  const [live, setLive] = useState(false)
  const [transport, setTransport] = useState('poll')
  const onHintRef = useRef(onHint)
  const onPatchRef = useRef(onPushPatch)
  const onLaneRef = useRef(onLaneDelta)
  const onReopenRef = useRef(onScopeReopened)
  const bindingRef = useRef({ viewer: '', storedSessionId: '', rootSwarmId: '', scopeIds: null })
  onHintRef.current = onHint
  onPatchRef.current = onPushPatch
  onLaneRef.current = onLaneDelta
  onReopenRef.current = onScopeReopened
  bindingRef.current = { viewer: String(viewer || ''), storedSessionId: String(storedSessionId || ''), rootSwarmId: String(rootSwarmId || ''), scopeIds }

  useEffect(() => {
    if (!alive || !viewer || !ctx?.rest) {
      setLive(false)
      setTransport('poll')
      return undefined
    }
    let closed = false
    let wsOpened = false
    let wsFrameSeen = false
    let wsFailCount = 0
    let roomReady = false
    let fallbackProbe = null
    let fallbackPollTimer = null
    let stream = null
    let fallbackTimer = null
    const storedParam = storedSessionQueryParam(viewer, storedSessionId)

    const closeFallbackSse = () => {
      if (fallbackProbe) {
        clearTimeout(fallbackProbe)
        fallbackProbe = null
      }
      if (fallbackPollTimer) {
        clearInterval(fallbackPollTimer)
        fallbackPollTimer = null
      }
      if (stream) {
        try {
          stream.close()
        } catch {
          /* already gone */
        }
        stream = null
      }
    }

    const startHttpPollFallback = () => {
      if (closed || fallbackPollTimer || wsFrameSeen) return
      if (onHintRef.current) onHintRef.current(null)
      fallbackPollTimer = setInterval(() => {
        if (!closed && !wsFrameSeen && onHintRef.current) onHintRef.current(null)
      }, 3500)
    }

    const isHttpOrigin = () =>
      typeof window !== 'undefined' && /^https?:$/i.test(String((window.location && window.location.protocol) || ''))

    const startFallbackSse = () => {
      if (closed || stream) return
      if (typeof EventSource === 'undefined' || !isHttpOrigin()) {
        startHttpPollFallback()
        return
      }
      try {
        stream = new EventSource(`/api/plugins/${ID}${EVENTS_PATH}?viewer=${encodeURIComponent(viewer)}${storedParam}`)
        const bump = ev => {
          if (closed || wsFrameSeen) return
          let parsed = null
          if (ev && typeof ev.data === 'string' && ev.data) {
            try {
              parsed = JSON.parse(ev.data)
            } catch {
              parsed = null
            }
          }
          setLive(true)
          setTransport('sse')
          if (onHintRef.current) onHintRef.current(parsed)
        }
        stream.onopen = () => {
          if (!closed && !wsFrameSeen) {
            setLive(true)
            setTransport('sse')
          }
        }
        stream.onmessage = bump
        if (typeof stream.addEventListener === 'function') stream.addEventListener('state', bump)
        stream.onerror = () => {
          if (!closed && !wsFrameSeen) {
            setLive(false)
            setTransport('poll')
            startHttpPollFallback()
          }
        }
      } catch {
        if (!wsFrameSeen) {
          setLive(false)
          setTransport('poll')
          startHttpPollFallback()
        }
      }
    }

    const unsubFallbackBoard = () => {
      const handler = (evtName, payload) => {
        if (closed) return
        const liveBinding = (mountId && mountedSessions.get(mountId)) || bindingRef.current
        if (!payloadMatchesBinding(liveBinding, evtName, payload, { isStream: false })) return
        const isLifecycle = isScopeLifecycleEvent(evtName)
        const isReopen = isScopeReopenEvent(evtName)
        if (isReopen) {
          roomReady = true
          setLive(true)
          if (onReopenRef.current) onReopenRef.current(payload)
          if (fallbackTimer) {
            clearTimeout(fallbackTimer)
            fallbackTimer = null
          }
          if (onHintRef.current) onHintRef.current({ type: 'scope_reopened', forceRefresh: true, scope_id: (payload && payload.scope_id) || '' })
          return
        }
        if (roomReady && stream && !isLifecycle) return
        if (roomReady && wsFrameSeen && !isLifecycle) return
        if (fallbackTimer) return
        fallbackTimer = setTimeout(() => {
          fallbackTimer = null
          if (!closed && onHintRef.current) onHintRef.current(isLifecycle ? { type: evtName, forceRefresh: true } : null)
        }, 120)
      }
      boardFallbackListeners.add(handler)
      return () => {
        boardFallbackListeners.delete(handler)
        if (fallbackTimer) {
          clearTimeout(fallbackTimer)
          fallbackTimer = null
        }
      }
    }
    const disposeFallbackEv = unsubFallbackBoard()

    if (typeof ctx.socket === 'function') {
      let dispose = null
      const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
      fallbackProbe = setTimeout(() => {
        if (!closed && !wsFrameSeen) startFallbackSse()
      }, WS_FALLBACK_PROBE_MS)

      try {
        dispose = ctx.socket(`${WS_PATH}?viewer=${encodeURIComponent(viewer)}${scopeParam}${storedParam}`, msg => {
          if (closed || !msg || typeof msg !== 'object') return
          if (msg.type === 'error' || msg.type === 'close') {
            wsFailCount += 1
            roomReady = false
            setLive(false)
            if (!wsOpened || wsFailCount >= 5) {
              wsFrameSeen = false
              startFallbackSse()
            }
            if (wsFailCount >= 5 && typeof dispose === 'function') {
              try {
                dispose()
              } catch {
                /* already closed */
              }
              dispose = null
            }
            return
          }
          wsFailCount = 0
          wsOpened = true
          wsFrameSeen = true
          closeFallbackSse()
          setTransport('ws')

          if (msg.type === 'ready') {
            roomReady = msg.ok !== false
            setLive(roomReady)
            return
          }
          if (msg.type === 'heartbeat' || msg.type === 'ping') {
            if (roomReady) setLive(true)
            return
          }
          if (msg.type === 'hello' || msg.type === 'patch') {
            const stOk = msg.state ? msg.state.ok !== false : true
            roomReady = stOk
            setLive(stOk)
            if (onPatchRef.current) onPatchRef.current(msg)
            return
          }
          if (msg.type === 'lane_delta') {
            roomReady = true
            setLive(true)
            if (msg.session_id) {
              setLiveStreamSnapshot(msg.session_id, msg.live_stream || null, Number(msg.ts) || 0)
            }
            if (onLaneRef.current) onLaneRef.current(msg)
            return
          }
          if (isScopeReopenEvent(msg.type) || isScopeReopenEvent(msg.event)) {
            roomReady = true
            setLive(true)
            if (onReopenRef.current) onReopenRef.current(msg.payload && typeof msg.payload === 'object' ? msg.payload : msg)
            if (onHintRef.current) onHintRef.current({ ...msg, forceRefresh: true })
            return
          }
          setLive(true)
          if (onHintRef.current) onHintRef.current(msg)
        })
      } catch {
        roomReady = false
        setLive(false)
        startFallbackSse()
      }
      return () => {
        closed = true
        setLive(false)
        disposeFallbackEv()
        closeFallbackSse()
        try {
          if (typeof dispose === 'function') dispose()
        } catch {
          /* already gone */
        }
      }
    }

    startFallbackSse()
    return () => {
      closed = true
      setLive(false)
      disposeFallbackEv()
      closeFallbackSse()
    }
  }, [ctx, viewer, alive, scopeId, storedSessionId])

  return { live, transport }
}

function useSwarm(ctx, viewer, scopeId, expanded, streaming = false, storedSessionId = '') {
  const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
  const storedParam = storedSessionQueryParam(viewer, storedSessionId)
  return useQuery({
    queryKey: [ID, 'state', viewer, scopeId || ''],
    queryFn: () => ctx.rest(`/state?viewer=${encodeURIComponent(viewer)}${scopeParam}${storedParam}&board_limit=100`),
    enabled: Boolean(viewer),
    refetchInterval: () =>
      typeof document !== 'undefined' && document.hidden
        ? false
        : streaming
          ? STREAM_FALLBACK_MS
          : expanded
            ? STATE_MS
            : STATE_SLOW_MS,
    refetchOnWindowFocus: !streaming,
    staleTime: streaming ? 10000 : 1500,
    retry: 0,
    placeholderData: (prev, prevQuery) => (prevQuery && prevQuery.queryKey[2] === viewer ? prev : undefined)
  })
}

function useTelemetry(ctx, viewer, scopeId, enabled, streaming = false, storedSessionId = '') {
  const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
  const storedParam = storedSessionQueryParam(viewer, storedSessionId)
  return useQuery({
    queryKey: [ID, 'telemetry', viewer, scopeId || ''],
    queryFn: () => ctx.rest(`/telemetry?viewer=${encodeURIComponent(viewer)}${scopeParam}${storedParam}`),
    enabled: Boolean(viewer && enabled),
    refetchInterval: streaming ? TELEMETRY_STREAM_MS : 15000,
    refetchOnWindowFocus: !streaming,
    staleTime: 8000,
    retry: 0
  })
}

function useLane(ctx, viewer, member, effectiveScopeId, tipSessionId, enabled, streaming = false, storedSessionId = '') {
  const scopeParam = effectiveScopeId ? `&scope_id=${encodeURIComponent(effectiveScopeId)}` : ''
  const storedParam = storedSessionQueryParam(viewer, resolveStoredSessionForViewer(viewer, storedSessionId))
  const cacheKey = `${viewer || ''}|${member || ''}|${effectiveScopeId || ''}`
  const qKey = [ID, 'lane', viewer, member, effectiveScopeId || '']
  const [loadingOlder, setLoadingOlder] = useState(false)
  const [pageOverride, setPageOverride] = useState({ key: '', data: null })
  const activeKeyRef = useRef(cacheKey)
  activeKeyRef.current = cacheKey

  useEffect(() => {
    setLoadingOlder(false)
  }, [cacheKey])

  const query = useQuery({
    queryKey: qKey,
    queryFn: async () => {
      const cached = txCacheByKey.get(cacheKey)
      const afterId = cached && cached.ok && Number(cached.head) > 0 ? Number(cached.head) : 0
      const afterParam = afterId > 0 ? `&after=${afterId}` : ''
      const res = await ctx.rest(
        `/transcript?viewer=${encodeURIComponent(viewer)}&member=${encodeURIComponent(member)}${scopeParam}${storedParam}&limit=${FEED_LIMIT}${afterParam}&include_tools=true`
      )
      return mergeTranscriptData(cached, res, cacheKey, { isIncremental: afterId > 0 })
    },
    enabled: Boolean(enabled && viewer && member),
    refetchInterval: streaming ? LANE_LIVE_MS : LANE_MS,
    refetchOnWindowFocus: !streaming,
    staleTime: streaming ? 8000 : 4000,
    retry: 0
  })

  useEffect(() => {
    if (!enabled || !member) return undefined
    let timer = null
    const trigger = () => {
      if (timer) return
      timer = setTimeout(() => {
        timer = null
        if (typeof query.refetch === 'function') query.refetch()
      }, 120)
    }
    laneSyncListeners.set(member, trigger)
    if (tipSessionId && tipSessionId !== member) laneSyncListeners.set(tipSessionId, trigger)
    return () => {
      if (timer) clearTimeout(timer)
      if (laneSyncListeners.get(member) === trigger) laneSyncListeners.delete(member)
      if (tipSessionId && laneSyncListeners.get(tipSessionId) === trigger) laneSyncListeners.delete(tipSessionId)
    }
  }, [enabled, member, tipSessionId, query])

  const cachedCur = txCacheByKey.get(cacheKey)
  const qItems = query.data && Array.isArray(query.data.items) ? query.data.items : []
  const oData = pageOverride.key === cacheKey ? pageOverride.data : cachedCur && cachedCur.ok ? cachedCur : null
  const oItems = oData && Array.isArray(oData.items) ? oData.items : []
  const effData = oItems.length > qItems.length || (!qItems.length && oData) ? oData : query.data

  const loadOlder = useCallback(async () => {
    if (loadingOlder || !viewer || !member) return null
    const cur = txCacheByKey.get(cacheKey) || effData
    if (!cur || cur.has_more_older === false) return null
    const items = Array.isArray(cur.items) ? cur.items : []
    const oldestId = Number(cur.oldest_id || (items[0] && items[0].id)) || 0
    if (!oldestId) return null
    const reqKey = cacheKey
    setLoadingOlder(true)
    try {
      const res = await ctx.rest(
        `/transcript?viewer=${encodeURIComponent(viewer)}&member=${encodeURIComponent(member)}${scopeParam}${storedParam}&limit=${FEED_LIMIT}&before=${oldestId}&include_tools=true`
      )
      if (!res || res.ok === false || activeKeyRef.current !== reqKey) return res
      const latest = txCacheByKey.get(reqKey) || cur
      const merged = mergeTranscriptData(latest, res, reqKey, { isOlderPage: true })
      setPageOverride({ key: reqKey, data: merged })
      if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
        SdkQueryClient.setQueryData(qKey, merged)
      }
      return merged
    } finally {
      if (activeKeyRef.current === reqKey) setLoadingOlder(false)
    }
  }, [loadingOlder, viewer, member, cacheKey, effData, ctx, scopeParam, qKey])

  const effQuery = useMemo(
    () => (effData !== query.data ? { ...query, data: effData } : query),
    [query, effData]
  )

  return { query: effQuery, cacheKey, qKey, loadOlder, loadingOlder }
}

// ── the band (collapsed composer strip) ────────────────────────────────────

function Band({ t, data, telemetry, expanded, onToggle, offline }) {
  const counts = data.tree_counts || data.counts || {}
  const active = Number(counts.active) || 0
  const total = Number(counts.members) || 0
  const unread = Number((data.viewer || {}).unread) || 0
  const swarmInfo = data.root_swarm || data.swarm || {}
  const short = swarmInfo.short || ''
  const closed = Boolean((data.status || {}).closed)
  const scopeCancelled = isSwarmCancelled(data)
  const needsYou = !closed && Boolean((data.awaiting || {}).needs_you ?? (data.overview || {}).needs_you)
  const awaiting = closed ? 0 : Number((data.awaiting || {}).total) || 0
  const totals = (telemetry || {}).totals || {}
  const headSeq = Number(data.board_head_seq ?? data.head_seq) || 0
  const callsVal = Number(totals.tool_calls || totals.calls) || 0
  const tokVal = Number(totals.proc) || 0
  const cachePct = Math.round((Number(totals.cacheHitRate) || 0) * 100)
  const unreadOrigin = useZeroOrigin(unread)
  const awaitOrigin = useZeroOrigin(awaiting)
  const bandKey = swarmInfo.scope_id || short || 'room'
  const showTele = !closed && (headSeq > 0 || callsVal > 0 || tokVal > 0 || cachePct > 0)

  return jsxs('button', {
    type: 'button',
    className: 'hsw-band',
    'aria-expanded': expanded,
    'aria-controls': `hsw-panel-${short}`,
    'aria-label': t('band.label', short, active, total),
    onClick: onToggle,
    'data-state': expanded ? 'open' : 'closed',
    children: [
      jsx(
        StatusDot,
        {
          tone: closed ? (scopeCancelled ? 'warn' : 'muted') : needsYou ? 'warn' : active > 0 ? 'good' : 'muted',
          className: 'hsw-band-dot',
          'aria-hidden': 'true'
        },
        'dot'
      ),
      jsx('span', { className: 'hsw-band-title', children: t('band.title') }, 'title'),
      jsx('span', { className: 'hsw-mono hsw-band-room', children: short }, 'room'),
      closed
        ? jsx(
            'span',
            {
              className: cn('hsw-band-count', scopeCancelled && 'is-cancelled'),
              children: scopeCancelled ? t('band.cancelled') : t('band.closed')
            },
            'count'
          )
        : jsx(
            DualAbsorbMetric,
            {
              primary: active,
              secondary: total,
              format: (a, b) => {
                const ra = Math.round(a)
                const rb = Math.round(b)
                return ra > 0 ? t('band.active', ra, rb) : t('band.idle', rb)
              },
              tone: 'muted',
              primaryGainTone: 'activated',
              primaryDropTone: 'standby',
              secondaryGainTone: 'activated',
              secondaryDropTone: 'retiring',
              bidirectional: true,
              animate: !expanded,
              placement: 'above',
              metricKey: `band:${bandKey}:counts`,
              className: 'hsw-band-count'
            },
            'count'
          ),
      showTele
        ? jsxs(
            'span',
            {
              className: 'hsw-band-tele',
              children: [
                tokVal > 0
                  ? jsx(
                      AbsorbMetric,
                      {
                        rawValue: tokVal,
                        format: v => t('panel.tokensCompact', num(Math.round(v))),
                        deltaFormat: d => num(Math.round(d)),
                        tone: 'neutral',
                        gainTone: 'tokens',
                        animate: !expanded,
                        placement: 'above',
                        metricKey: `band:${bandKey}:tok`,
                        title: t('foot.tokensTitle'),
                        className: 'hsw-mono hsw-band-m hsw-band-m-tok'
                      },
                      'btok'
                    )
                  : null,
                callsVal > 0
                  ? jsx(
                      AbsorbMetric,
                      {
                        rawValue: callsVal,
                        format: v => t('panel.callsCompact', num(Math.round(v))),
                        deltaFormat: d => num(Math.round(d)),
                        tone: 'neutral',
                        gainTone: 'tools',
                        animate: !expanded,
                        placement: 'above',
                        metricKey: `band:${bandKey}:calls`,
                        title: t('panel.callsTitle'),
                        className: 'hsw-mono hsw-band-m hsw-band-m-calls'
                      },
                      'bcalls'
                    )
                  : null,
                headSeq > 0
                  ? jsx(
                      AbsorbMetric,
                      {
                        rawValue: headSeq,
                        format: v => `#${Math.round(v)}`,
                        deltaFormat: d => String(Math.round(d)),
                        tone: 'neutral',
                        gainTone: 'posts',
                        animate: !expanded,
                        placement: 'above',
                        metricKey: `band:${bandKey}:seq`,
                        title: t('foot.postsTitle'),
                        className: 'hsw-mono hsw-band-m hsw-band-m-posts'
                      },
                      'bseq'
                    )
                  : null,
                cachePct > 0
                  ? jsx(
                      AbsorbMetric,
                      {
                        rawValue: cachePct,
                        format: v => `${Math.round(v)}%`,
                        deltaFormat: d => `${Math.round(d)}%`,
                        tone: 'neutral',
                        gainTone: 'good',
                        dropTone: 'warn',
                        bidirectional: true,
                        animate: !expanded,
                        placement: 'above',
                        metricKey: `band:${bandKey}:cache`,
                        title: t('foot.cacheTitle'),
                        className: 'hsw-mono hsw-band-m hsw-band-m-cache'
                      },
                      'bcache'
                    )
                  : null
              ]
            },
            'tele'
          )
        : null,
      needsYou
        ? jsx(
            'span',
            {
              className: 'hsw-pill hsw-pill-wait',
              title: t('overview.needsYou'),
              children: `? ${t('overview.needsYouBadge')}`
            },
            'needs'
          )
        : null,
      unread > 0
        ? jsx(
            AbsorbMetric,
            {
              rawValue: unread,
              format: v => String(Math.round(v)),
              deltaFormat: d => String(Math.round(d)),
              tone: 'info',
              gainTone: 'posts',
              animate: !expanded,
              placement: 'above',
              animateFrom: unreadOrigin,
              metricKey: `band:${bandKey}:unread`,
              title: t('band.unread', unread),
              className: 'hsw-pill'
            },
            'unread'
          )
        : null,
      !needsYou && awaiting > 0
        ? jsx(
            AbsorbMetric,
            {
              rawValue: awaiting,
              format: v => `⏳ ${Math.round(v)}`,
              deltaFormat: d => String(Math.round(d)),
              tone: 'warn',
              gainTone: 'attention',
              animate: !expanded,
              placement: 'above',
              animateFrom: awaitOrigin,
              metricKey: `band:${bandKey}:await`,
              title: t('await', awaiting),
              className: 'hsw-pill hsw-pill-wait'
            },
            'await'
          )
        : null,
      offline ? jsx('span', { className: 'hsw-band-offline', children: t('band.offline') }, 'offline') : null,
      jsx('span', { className: 'hsw-band-caret', 'aria-hidden': 'true', children: expanded ? '⌄' : '⌃' }, 'caret')
    ]
  })
}

// ── panel chrome & scope selector ──────────────────────────────────────────

const Head = memo(function Head({ t, data, tab, onTab, onClose, onOpenPalette = null, onExportBundle = null }) {
  const counts = data.counts || {}
  const headerCounts = data.tree_counts || counts
  const closed = Boolean((data.status || {}).closed)
  const scopeCancelled = isSwarmCancelled(data)
  const overview = data.overview || {}
  const needsYou = !closed && Boolean((data.awaiting || {}).needs_you ?? overview.needs_you)
  const swarmInfo = data.root_swarm || data.swarm || {}
  const activeScope = data.active_scope || {}
  const goalTitle = overview.goal_title || splitGoalFallback(overview.goal).title
  const panelHeading = goalTitle || `${t('panel.title')} ${swarmInfo.short || ''}`.trim()
  const activeMembers = Number(headerCounts.active) || 0
  const fxMode = useFxMode()
  const isLite = fxMode === 'lite'

  const boardCnt = Number(counts.messages) || (data.messages || []).length || 0
  const membersCnt = Number(counts.members) || (data.members || []).length || 0
  const filesCnt = useMemo(() => {
    const f = data.files
    if (f && Number.isFinite(Number((f.counts || {}).all))) return Number(f.counts.all)
    if (f && Array.isArray(f.items)) return f.items.length
    if (f && Array.isArray(f.all)) return f.all.length
    return normalizeFilesData(data).all.length
  }, [data])
  const boardOrigin = useZeroOrigin(boardCnt)
  const membersOrigin = useZeroOrigin(membersCnt)
  const filesOrigin = useZeroOrigin(filesCnt)

  const tabCount = name => {
    if (name === 'board') return boardCnt
    if (name === 'members') return membersCnt
    if (name === 'files') return filesCnt
    return 0
  }

  return jsxs('header', {
    className: 'hsw-head-wrap',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-head',
          children: [
            jsx('span', { className: 'hsw-head-title', title: overview.goal || panelHeading, children: panelHeading }, 'title'),
            activeScope.scope_id && activeScope.scope_id !== 'all' && activeScope.label
              ? jsx('span', { className: 'hsw-head-scope', children: activeScope.label }, 'scope')
              : null,
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            jsxs(
              'span',
              {
                className: cn(
                  'hsw-live-badge',
                  closed ? (scopeCancelled ? 'is-cancelled' : 'is-closed') : activeMembers > 0 ? 'is-live' : 'is-idle'
                ),
                children: [
                  jsx('span', { className: 'hsw-live-dot', 'aria-hidden': 'true' }, 'dot'),
                  jsx(
                    'span',
                    {
                      className: 'hsw-live-label',
                      children: closed ? (scopeCancelled ? t('band.cancelled') : t('band.closed')) : t('panel.live')
                    },
                    'lbl'
                  )
                ]
              },
              'live'
            ),
            onOpenPalette
              ? jsxs(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-head-btn hsw-head-tool-btn',
                    onClick: onOpenPalette,
                    title: t('panel.paletteHint'),
                    'aria-label': t('panel.paletteHint'),
                    children: [
                      jsx('span', { className: 'hsw-head-tool-lbl', children: t('panel.paletteBtn') }, 'lbl'),
                      jsx('kbd', { className: 'hsw-kbd', children: '⌘K' }, 'kbd')
                    ]
                  },
                  'palette'
                )
              : null,
            onExportBundle
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-head-btn hsw-head-tool-btn hsw-export-btn',
                    onClick: onExportBundle,
                    title: t('panel.exportHint'),
                    'aria-label': t('panel.exportHint'),
                    children: t('panel.exportBtn')
                  },
                  'export'
                )
              : null,
            jsx(
              'button',
              {
                type: 'button',
                className: cn('hsw-fx-btn', !isLite && 'is-on'),
                onClick: () => setFxMode(isLite ? 'full' : 'lite'),
                'aria-pressed': !isLite,
                title: t('panel.fxTitle'),
                'aria-label': t('panel.fxTitle'),
                children: t(isLite ? 'panel.fxLite' : 'panel.fxFull')
              },
              'fx'
            ),
            jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-icon-btn',
                onClick: onClose,
                'aria-label': t('panel.close'),
                title: t('panel.close'),
                children: '✕'
              },
              'close'
            )
          ]
        },
        'top'
      ),
      jsx(
        'div',
        {
          className: 'hsw-tabs',
          role: 'tablist',
          'aria-label': t('panel.tabs'),
          children: TABS.map(name => {
            const cnt = tabCount(name)
            const origin = name === 'board' ? boardOrigin : name === 'members' ? membersOrigin : name === 'files' ? filesOrigin : null
            return jsx(
              'button',
              {
                type: 'button',
                role: 'tab',
                'aria-selected': tab === name,
                className: cn('hsw-tab', tab === name && 'is-on', name === 'overview' && needsYou && 'has-alert'),
                onClick: () => onTab(name),
                children: [
                  jsx('span', { children: t(`tab.${name}`) }, 'lbl'),
                  name === 'overview' && needsYou
                    ? jsx('span', { className: 'hsw-tab-alert', children: '!' }, 'alert')
                    : cnt > 0
                      ? jsx(
                          AbsorbMetric,
                          {
                            rawValue: cnt,
                            format: v => num(Math.round(v)),
                            deltaFormat: d => num(Math.round(d)),
                            tone: 'muted',
                            gainTone: name === 'members' ? 'activated' : name === 'board' ? 'posts' : 'info',
                            placement: 'above',
                            animateFrom: origin,
                            metricKey: scopeMetricKey(data, `tab-${name}`),
                            className: 'hsw-tab-n'
                          },
                          'cnt'
                        )
                      : null
                ]
              },
              name
            )
          })
        },
        'tabs'
      )
    ]
  })
})

function Breadcrumbs({ t, data, onSelectScope }) {
  const activeScope = data.active_scope || {}
  const tree = data.scopes_tree || []
  if (tree.length <= 1) return null

  const treeCounts = data.tree_counts || data.counts || {}
  const isAll = activeScope.scope_id === 'all'
  const allTotal = Number(treeCounts.members ?? tree.reduce((acc, s) => acc + (Number(s.member_count) || 0), 0)) || 0

  return jsxs('nav', {
    className: 'hsw-breadcrumbs',
    'aria-label': t('scope.breadcrumbs'),
    children: [
      jsxs(
        'button',
        {
          type: 'button',
          className: cn('hsw-crumb', isAll && 'is-active'),
          'aria-current': isAll ? 'page' : undefined,
          onClick: () => onSelectScope('all'),
          children: [
            jsx('span', { className: 'hsw-crumb-lbl', children: t('scope.all') }, 'lbl'),
            jsx(
              AbsorbMetric,
              {
                rawValue: allTotal,
                format: v => `(${Math.round(v)})`,
                deltaFormat: d => Math.round(d),
                tone: 'muted',
                gainTone: 'activated',
                dropTone: 'retiring',
                bidirectional: true,
                placement: 'compact',
                metricKey: `${((data.root_swarm || data.swarm || {}).scope_id || 'room')}:crumb-all`,
                className: 'hsw-crumb-count'
              },
              'cnt'
            )
          ]
        },
        'all-btn'
      ),
      jsx('span', { className: 'hsw-crumb-sep', 'aria-hidden': 'true', children: '|' }, 'sep-all'),
      ...tree.map((s, idx) => {
        const isCurrent = activeScope.scope_id === s.scope_id
        const showIter = Number(s.max_attempts) > 1 || Number(s.attempt) > 1 || Number(s.depth) > 0
        const sActive = Number(s.active_count) || 0
        const sTotal = Number(s.member_count) || 0
        return jsxs(
          'span',
          {
            className: 'hsw-crumb-group',
            children: [
              idx > 0 ? jsx('span', { className: 'hsw-crumb-sep', 'aria-hidden': 'true', children: '▸' }, 'sep') : null,
              jsxs(
                'button',
                {
                  type: 'button',
                  className: cn('hsw-crumb', isCurrent && 'is-active'),
                  'aria-current': isCurrent ? 'page' : undefined,
                  onClick: () => onSelectScope(s.scope_id),
                  children: [
                    jsx('span', { className: 'hsw-crumb-lbl', children: s.label || s.scope_id }, 'lbl'),
                    jsx(
                      DualAbsorbMetric,
                      {
                        primary: sActive,
                        secondary: sTotal,
                        format: (a, b) => (Math.round(a) > 0 ? `(${Math.round(a)}/${Math.round(b)})` : `(${Math.round(b)})`),
                        tone: 'muted',
                        primaryGainTone: 'activated',
                        primaryDropTone: 'standby',
                        secondaryGainTone: 'activated',
                        secondaryDropTone: 'retiring',
                        bidirectional: true,
                        placement: 'compact',
                        metricKey: `crumb:${s.scope_id}`,
                        className: 'hsw-crumb-count'
                      },
                      'cnt'
                    ),
                    showIter
                      ? jsx(
                          'span',
                          {
                            className: 'hsw-crumb-iter',
                            children: t('scope.tryCount', Number(s.attempt) || 1, Number(s.max_attempts) || 1)
                          },
                          'iter'
                        )
                      : null
                  ]
                },
                'btn'
              )
            ]
          },
          s.scope_id
        )
      })
    ]
  })
}

const Foot = memo(function Foot({ t, data, telemetry, now = 0, lastSyncMs = 0 }) {
  const status = data.status || {}
  const totals = (telemetry || {}).totals || {}
  const counts = data.tree_counts || data.counts || {}
  const activeAgents = Number(counts.active) || 0
  const totalAgents = Number(counts.members) || 0
  const headSeq = Number(data.board_head_seq ?? data.head_seq) || 0
  const callsVal = Number(totals.tool_calls || totals.calls) || 0
  const tokVal = Number(totals.proc) || 0
  const costVal = Number(totals.cost_usd ?? totals.cost) || 0
  const hasCost = Boolean(money(costVal))
  const costZeroOrigin = useZeroOrigin(quantizeCents(costVal))
  const cachePct = Math.round((Number(totals.cacheHitRate) || 0) * 100)
  const scopeCancelled = isSwarmCancelled(data)
  const rawRunSt = String(status.run_status || 'empty').toLowerCase()
  const runSt =
    scopeCancelled && ['closed', 'done', 'idle', 'empty', ''].includes(rawRunSt)
      ? 'cancelled'
      : !status.closed && (rawRunSt === 'closed' || (Boolean(status.reopened) && rawRunSt === 'done'))
        ? activeAgents > 0
          ? 'running'
          : 'idle'
        : status.run_status || 'empty'

  return jsxs('footer', {
    className: 'hsw-foot',
    children: [
      jsx(
        DualAbsorbMetric,
        {
          primary: activeAgents,
          secondary: totalAgents,
          format: (a, b) => t('panel.counts', Math.round(a), Math.round(b)),
          tone: 'neutral',
          primaryGainTone: 'activated',
          primaryDropTone: 'standby',
          secondaryGainTone: 'activated',
          secondaryDropTone: 'retiring',
          bidirectional: true,
          placement: 'above',
          metricKey: scopeMetricKey(data, 'foot-counts'),
          title: t('panel.countsTitle')
        },
        'counts'
      ),
      jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }, 'sep-seq'),
      jsx(
        AbsorbMetric,
        {
          rawValue: headSeq,
          tone: 'neutral',
          gainTone: 'posts',
          format: v => t('foot.posts', Math.round(v)),
          deltaFormat: d => num(Math.round(d)),
          placement: 'above',
          metricKey: scopeMetricKey(data, 'foot-posts'),
          title: t('foot.postsTitle'),
          className: !headSeq ? 'is-zero' : ''
        },
        'posts'
      ),
      jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }, 'sep-calls'),
      jsx(
        AbsorbMetric,
        {
          rawValue: callsVal,
          tone: 'neutral',
          gainTone: 'tools',
          format: v => t('panel.calls', num(Math.round(v))),
          deltaFormat: d => num(Math.round(d)),
          placement: 'above',
          metricKey: scopeMetricKey(data, 'foot-calls'),
          title: t('panel.callsTitle'),
          className: !callsVal ? 'is-zero' : ''
        },
        'calls'
      ),
      jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }, 'sep-tok'),
      jsx(
        AbsorbMetric,
        {
          rawValue: tokVal,
          tone: 'neutral',
          gainTone: 'tokens',
          format: v => t('foot.tokens', num(Math.round(v))),
          deltaFormat: d => num(Math.round(d)),
          placement: 'above',
          metricKey: scopeMetricKey(data, 'foot-tok'),
          title: t('foot.tokensTitle'),
          className: !tokVal ? 'is-zero' : ''
        },
        'tok'
      ),
      hasCost ? jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }, 'sep-cost') : null,
      hasCost
        ? jsx(
            AbsorbMetric,
            {
              rawValue: costVal,
              quantize: quantizeCents,
              tone: 'warn',
              gainTone: 'tokens',
              format: c => money(c / 100) || '$0.00',
              deltaFormat: c => (c >= 1 ? `$${(c / 100).toFixed(2)}` : ''),
              animateFrom: costZeroOrigin,
              placement: 'above',
              metricKey: scopeMetricKey(data, 'foot-cost'),
              title: t('foot.costTitle')
            },
            'cost'
          )
        : null,
      jsx(
        AbsorbMetric,
        {
          rawValue: cachePct,
          tone: 'neutral',
          gainTone: 'good',
          dropTone: 'warn',
          bidirectional: true,
          format: v => t('foot.cache', Math.round(v)),
          deltaFormat: d => `${Math.round(d)}%`,
          placement: 'above',
          metricKey: scopeMetricKey(data, 'foot-cache'),
          title: t('foot.cacheTitle'),
          className: cn('hsw-foot-right hsw-foot-cache', !cachePct && 'is-zero')
        },
        'cache'
      ),
      jsx(
        StatusPulse,
        {
          runSt,
          label: statusLabel(t, runSt),
          title: t('foot.statusTitle')
        },
        'status'
      ),
      now > 0
        ? jsxs(
            'span',
            {
              className: 'hsw-foot-now-wrap',
              children: [
                jsx('span', { className: 'hsw-sep hsw-foot-sep-now', 'aria-hidden': 'true', children: ' · ' }, 'sep-now'),
                jsx('span', { className: 'hsw-foot-updated', children: t('foot.updated', now) }, 'updated')
              ]
            },
            'now'
          )
        : jsx(FootUpdated, { t, lastSyncMs }, 'now')
    ]
  })
})

// ── overview ──────────────────────────────────────────────────────────────

function deriveWorkstreamsFallback(data) {
  const overview = data.overview || {}
  if (Array.isArray(overview.workstreams) && overview.workstreams.length) {
    return overview.workstreams
  }
  const threads = overview.threads || []
  if (threads.length && threads.length <= 6) {
    return threads.map(th => ({
      id: String(th.id || th.title),
      title: String(th.title || th.id || ''),
      description: th.owner ? `@${th.owner}` : '',
      state: th.state || 'queued',
      done: Number(th.done) || (th.state === 'done' ? 1 : 0),
      total: Number(th.total) || 1,
      scope_id: th.scope_id || '',
      is_child_scope: Boolean(th.scope_id && th.scope_id !== (data.root_swarm || {}).id && th.total != null),
      step_ids: []
    }))
  }
  const steps = data.steps || []
  if (!steps.length) return []
  const done = steps.filter(s => String(s.status || s.state || '').toLowerCase() === 'done').length
  const cancelled = steps.filter(s => isCancelledState(s.status || s.state)).length
  const blocked = steps.some(s => ['failed', 'blocked', 'error'].includes(String(s.status || s.state || '').toLowerCase()))
  const active = steps.some(s => isWorkingState(s.status || s.state))
  const allStopped = !active && !blocked && cancelled > 0 && done + cancelled >= steps.length
  return [
    {
      id: 'all-work',
      title: 'Swarm workstream',
      description:
        cancelled > 0
          ? `${done} of ${steps.length} done · ${cancelled} stopped`
          : `${done} of ${steps.length} steps completed`,
      state: active ? 'active' : blocked ? 'blocked' : allStopped ? 'cancelled' : done === steps.length ? 'done' : 'queued',
      has_issues: blocked,
      issue_count: blocked ? steps.filter(s => ['failed', 'blocked', 'error'].includes(String(s.status || s.state || '').toLowerCase())).length : 0,
      done,
      cancelled,
      total: steps.length,
      scope_id: (data.active_scope || {}).scope_id || '',
      is_child_scope: false,
      step_ids: steps.map(s => s.id)
    }
  ]
}

function progressTone(state, done, total, cancelled = 0) {
  const s = String(state || '').toLowerCase()
  if (s === 'active' || s === 'working') return 'active'
  if (s === 'review') return 'review'
  if (s === 'blocked' || s === 'failed' || s === 'error') return 'bad'
  if (isCancelledState(s)) return 'cancelled'
  if (s === 'done' || (total > 0 && done >= total && cancelled <= 0)) return 'good'
  if (s === 'waiting_escalation') return 'warn'
  return 'muted'
}

function resolveWorkstreamDisplay(ws, done = 0, total = 0, cancelled = 0) {
  const rawMembers = Array.isArray(ws && ws.members) ? ws.members : []
  const workingMember = rawMembers.some(mm => !isRetiredMember(mm) && isWorkingState(mm.display_state || mm.state))
  const rawState = String((ws && ws.state) || '').toLowerCase()
  const effCancelled = Math.max(Number(cancelled) || 0, Number(ws && (ws.cancelled ?? ws.skipped)) || 0)
  const isWorking = workingMember || rawState === 'active' || rawState === 'working'
  const isCancelled =
    !isWorking &&
    (isCancelledState(rawState) ||
      (effCancelled > 0 && done < total && rawState !== 'blocked' && rawState !== 'failed' && rawState !== 'error' && rawState !== 'review'))
  const state = isWorking ? 'active' : isCancelled ? 'cancelled' : rawState || 'queued'
  const rawIssues = Number(ws && ws.issue_count) || 0
  const memberErr = rawMembers.some(mm => {
    const ms = String((mm && (mm.display_state || mm.state)) || '').toLowerCase()
    return ms === 'blocked' || ms === 'failed' || ms === 'error'
  })
  const staleIssue = rawState === 'blocked' || rawState === 'failed' || rawState === 'error'
  const hasIssues = Boolean((ws && ws.has_issues) || rawIssues > 0 || (isWorking && (staleIssue || memberErr)))
  const issueCount = rawIssues || (hasIssues ? 1 : 0)
  return {
    state,
    isWorking,
    isCancelled,
    hasIssues,
    issueCount,
    pTone: progressTone(state, done, total, effCancelled)
  }
}

function buildWorkstreamFilterIndex(data) {
  const list = deriveWorkstreamsFallback(data)
  const byId = new Map()
  const allMembers = (data && data.members) || []
  const byWsItem = list.map(ws => {
    const id = String(ws.id)
    const sessions = new Set()
    for (const s of ws.member_sessions || []) if (s) sessions.add(String(s))
    for (const mm of ws.members || []) if (mm && mm.session) sessions.add(String(mm.session))
    for (const m of allMembers) {
      if (!m || !m.session) continue
      const mWs = m.workstream_id ? String(m.workstream_id) : ''
      const mList = Array.isArray(m.workstream_ids) ? m.workstream_ids.map(String) : []
      if (mWs === id || mList.includes(id) || (ws.is_child_scope && ws.scope_id && m.scope_id === ws.scope_id)) {
        sessions.add(String(m.session))
      }
    }
    const wsCancelled = Number(ws.cancelled ?? ws.skipped) || 0
    const done = Number(ws.done_only ?? ws.done) || 0
    const rawTotal = Number(ws.total) || 0
    const total = wsCancelled > 0 ? Math.max(rawTotal, done + wsCancelled) : Number(ws.active_total ?? rawTotal) || 0
    const entry = {
      id,
      title: String(ws.title || id),
      scope_id: ws.scope_id || '',
      is_child_scope: Boolean(ws.is_child_scope),
      sessions,
      disp: resolveWorkstreamDisplay(ws, done, total, wsCancelled)
    }
    byId.set(id, entry)
    return entry
  })
  return { list: byWsItem, byId }
}

function matchesWorkstreamFilter(item, filterId, memberBySession, wsIndex, { isBoard = false } = {}) {
  if (!filterId || filterId === 'all' || !item) return true
  if (item.workstream_id && String(item.workstream_id) === filterId) return true
  if (Array.isArray(item.workstream_ids) && item.workstream_ids.some(x => String(x) === filterId)) return true
  const ws = wsIndex && wsIndex.byId ? wsIndex.byId.get(filterId) : null
  if (!ws) return true
  if (!isBoard) {
    if (item.session && ws.sessions.has(String(item.session))) return true
    if (ws.is_child_scope && ws.scope_id && item.scope_id === ws.scope_id) return true
    return false
  }
  const ss = item.sender_session ? String(item.sender_session) : ''
  const ts = item.to_session ? String(item.to_session) : ''
  if (ss && ws.sessions.has(ss)) return true
  if (ts && ws.sessions.has(ts)) return true
  if (ws.is_child_scope && ws.scope_id && item.scope_id === ws.scope_id) return true
  if (memberBySession) {
    const sm = ss ? memberBySession.get(ss) : null
    const tm = ts ? memberBySession.get(ts) : null
    if (sm && matchesWorkstreamFilter(sm, filterId, null, wsIndex)) return true
    if (tm && matchesWorkstreamFilter(tm, filterId, null, wsIndex)) return true
  }
  return false
}

const WorkstreamFilterBar = memo(function WorkstreamFilterBar({ t, wsIndex, value, onChange }) {
  if (!wsIndex || !Array.isArray(wsIndex.list) || !wsIndex.list.length || typeof onChange !== 'function') return null
  const activeId = value && wsIndex.byId.has(value) ? value : 'all'
  return jsxs('div', {
    className: 'hsw-ws-filter-bar',
    role: 'group',
    'aria-label': t('overview.threads'),
    children: [
      jsx(
        'button',
        {
          type: 'button',
          className: cn('hsw-filter-pill hsw-ws-filter-pill', activeId === 'all' && 'is-on'),
          'aria-pressed': activeId === 'all',
          'data-ws-filter': 'all',
          onClick: () => onChange('all'),
          children: t('feed.all')
        },
        'all'
      ),
      ...wsIndex.list.map(ws => {
        const isOn = activeId === ws.id
        return jsxs(
          'button',
          {
            type: 'button',
            className: cn('hsw-filter-pill hsw-ws-filter-pill', isOn && 'is-on'),
            'aria-pressed': isOn,
            'data-ws-filter': ws.id,
            title: ws.title,
            onClick: () => onChange(isOn ? 'all' : ws.id),
            children: [
              jsx(StateDot, { state: ws.disp.state }, 'dot'),
              jsx('span', { className: 'hsw-ws-filter-txt', children: ws.title }, 'txt')
            ]
          },
          ws.id
        )
      })
    ]
  })
})

function WorkstreamDetail({
  t,
  ctx,
  scopeId,
  data,
  workstream,
  onBack,
  onSelectScope,
  onFilterBoard = null,
  onFilterMembers = null,
  onSelectMember = null,
  onOpenFiles = null
}) {
  const [showRawEvidence, setShowRawEvidence] = useState(false)
  const [showAllDeliv, setShowAllDeliv] = useState(false)
  const [showAllEv, setShowAllEv] = useState(false)
  const [openArtKey, setOpenArtKey] = useState('')
  const allSteps = data.steps || []
  const members = data.members || []
  const stepIdSet = new Set((workstream.step_ids || []).map(Number))
  const resolveProducerSession = art => {
    if (!art) return ''
    if (art.producer_session) return String(art.producer_session)
    const target = cleanHandle(art.producer_label || '').toLowerCase()
    if (!target) return ''
    const hit = members.find(m => cleanHandle(m.name || m.role || '').toLowerCase() === target)
    return hit && hit.session ? String(hit.session) : ''
  }
  const renderArtifactRow = (a, idx, prefix) => {
    const key = `${prefix}-${a.id || a.artifact_id || a.sha256 || a.name || idx}`
    const att = { ...a, artifact_id: a.artifact_id || a.id, kind: a.kind || a.type }
    const artScope = a.scope_id || workstream.scope_id || (scopeId === 'all' ? '' : scopeId || '')
    const canPreview = Boolean(att.sha256 || att.data_b64 || att.text || att.body || att.mime || att.mime_type || att.artifact_id)
    const isOpen = openArtKey === key
    const prodSession = resolveProducerSession(a)
    return jsxs(
      'div',
      {
        className: 'hsw-deliv-row',
        children: [
          jsxs(
            'div',
            {
              className: 'hsw-task-row',
              children: [
                jsx('span', { className: 'hsw-chip', children: friendlyArtifactType(t, a.type || a.kind) }, 'tp'),
                isRasterImageAttachment(att)
                  ? jsx(AttachmentThumb, { t, ctx, scopeId: artScope, att }, 'th')
                  : jsx(
                      FileChip,
                      {
                        t,
                        ctx,
                        scopeId: artScope,
                        att,
                        expanded: isOpen,
                        onToggle: canPreview ? () => setOpenArtKey(cur => (cur === key ? '' : key)) : undefined
                      },
                      'fc'
                    ),
                jsx('span', { className: 'hsw-spacer' }, 'sp'),
                a.producer_label
                  ? prodSession && onSelectMember
                    ? jsx(
                        'button',
                        {
                          type: 'button',
                          className: 'hsw-link hsw-mono',
                          onClick: () => onSelectMember(prodSession),
                          children: `@${cleanHandle(a.producer_label)}`
                        },
                        'pr'
                      )
                    : jsx('span', { className: 'hsw-muted', children: `@${cleanHandle(a.producer_label)}` }, 'pr')
                  : null
              ]
            },
            'top'
          ),
          isOpen && canPreview
            ? jsx(
                FilePreviewDrawer,
                {
                  t,
                  ctx,
                  scopeId: artScope,
                  att,
                  onClose: () => setOpenArtKey('')
                },
                'prev'
              )
            : null
        ]
      },
      key
    )
  }
  const scopedSteps = stepIdSet.size
    ? allSteps.filter(s => stepIdSet.has(Number(s.id || s.step_id)))
    : workstream.scope_id
      ? allSteps.filter(s => s.scope_id === workstream.scope_id)
      : allSteps

  const claimsSummary = (data.overview || {}).claims_summary || {}
  const allDeliverables = claimsSummary.deliverables || (data.artifacts || []).filter(a => a.type !== 'evidence')
  const deliverables = allDeliverables.filter(
    a => !workstream.scope_id || !a.scope_id || a.scope_id === workstream.scope_id || stepIdSet.has(Number(a.step_id))
  )
  const rawEvidence = (data.artifacts || []).filter(
    a => a.type === 'evidence' && (!workstream.scope_id || !a.scope_id || a.scope_id === workstream.scope_id)
  )
  const rawCount = workstream.raw_evidence_count ?? rawEvidence.length
  const wsCancelled =
    Number(workstream.cancelled ?? workstream.skipped) ||
    scopedSteps.filter(s => isCancelledState(s.status || s.state)).length
  const done = Number(workstream.done_only ?? workstream.done) || 0
  const rawTotal = Number(workstream.total) || scopedSteps.length || 0
  const total = wsCancelled > 0 ? Math.max(rawTotal, done + wsCancelled) : Number(workstream.active_total ?? rawTotal) || scopedSteps.length || 0
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0
  const wsDisp = resolveWorkstreamDisplay(workstream, done, total, wsCancelled)
  const pTone = wsDisp.pTone
  const stepsOrigin = useZeroOrigin(scopedSteps.length)
  const delivOrigin = useZeroOrigin(deliverables.length)
  const rawOrigin = useZeroOrigin(rawCount)

  return jsxs('div', {
    className: 'hsw-rows hsw-overview',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-drill-head',
          children: [
            jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-back-btn',
                onClick: onBack,
                children: `‹ ${t('overview.back')}`
              },
              'back'
            ),
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            onFilterBoard
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link-btn hsw-ws-jump-btn',
                    onClick: () => onFilterBoard(workstream.id),
                    children: t('overview.filterBoard')
                  },
                  'f-board'
                )
              : null,
            onFilterMembers
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link-btn hsw-ws-jump-btn',
                    onClick: () => onFilterMembers(workstream.id),
                    children: t('overview.filterMembers')
                  },
                  'f-mem'
                )
              : null,
            workstream.is_child_scope && workstream.scope_id
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link-btn',
                    onClick: () => onSelectScope(workstream.scope_id),
                    children: t('scope.open')
                  },
                  'open-scope'
                )
              : null
          ]
        },
        'head'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-card hsw-drill-summary',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-ws-top',
                children: [
                  jsx(StateDot, { state: wsDisp.state }, 'dot'),
                  jsx('span', { className: 'hsw-ws-title', children: workstream.title }, 'title'),
                  jsx('span', { className: cn('hsw-ws-state', `is-${pTone}`), children: stateWord(t, { state: wsDisp.state }) }, 'st'),
                  wsCancelled > 0
                    ? jsx('span', { className: 'hsw-stopped-pill hsw-mono', children: t('overview.stoppedTag', wsCancelled) }, 'stp')
                    : null,
                  wsDisp.isWorking && wsDisp.hasIssues
                    ? jsx('span', { className: 'hsw-issue-pill', children: t('overview.issueCount', wsDisp.issueCount) }, 'iss')
                    : null,
                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                  jsxs(
                    'div',
                    {
                      className: 'hsw-prog-wrap',
                      children: [
                        jsx(
                          'div',
                          {
                            className: 'hsw-prog-track',
                            children: jsx('div', {
                              className: cn('hsw-prog-fill', `is-${pTone}`),
                              style: { transform: `scaleX(${(pct / 100).toFixed(3)})` }
                            })
                          },
                          'track'
                        ),
                        jsx(
                          DualAbsorbMetric,
                          {
                            primary: done,
                            secondary: total,
                            format: (d, tot) => `${Math.round(d)}/${Math.round(tot)}`,
                            tone: 'muted',
                            primaryGainTone: 'activated',
                            secondaryGainTone: 'info',
                            placement: 'below',
                            metricKey: `wsd:${workstream.scope_id || 'root'}:${workstream.id}:done`,
                            className: 'hsw-mono'
                          },
                          'cnt'
                        )
                      ]
                    },
                    'prog'
                  )
                ]
              },
              'top'
            ),
            workstream.description ? jsx('div', { className: 'hsw-ws-desc', children: workstream.description }, 'desc') : null
          ]
        },
        'summary'
      ),
      scopedSteps.length
        ? jsxs(
            'section',
            {
              className: 'hsw-section',
              children: [
                jsxs(
                  'div',
                  {
                    className: 'hsw-section-label',
                    children: [
                      jsx('span', { children: `${t('overview.tasks')} · ` }, 'txt'),
                      jsx(
                        AbsorbMetric,
                        {
                          rawValue: scopedSteps.length,
                          format: v => String(Math.round(v)),
                          deltaFormat: d => Math.round(d),
                          tone: 'muted',
                          gainTone: 'info',
                          placement: 'compact',
                          animateFrom: stepsOrigin,
                          metricKey: `wsd:${workstream.scope_id || 'root'}:${workstream.id}:steps`
                        },
                        'cnt'
                      )
                    ]
                  },
                  'lbl'
                ),
                ...scopedSteps.map(s => {
                  const sub = s.sub_progress || null
                  return jsxs(
                    'div',
                    {
                      className: 'hsw-task-row',
                      title: s.goal || '',
                      children: [
                        jsx(StateDot, { m: s }, 'dot'),
                        jsx('span', { className: 'hsw-task-name', children: s.name || s.role || `#${s.id}` }, 'nm'),
                        s.role_profile ? jsx('span', { className: 'hsw-chip', children: friendlyRoleLabel(s.role_profile) }, 'rp') : null,
                        s.attempt > 1 ? jsx('span', { className: 'hsw-mono hsw-muted', children: `×${s.attempt}` }, 'att') : null,
                        sub && sub.frozen ? jsx('span', { className: 'hsw-freeze-badge', children: t('steps.freeze') }, 'frz') : null,
                        jsx('span', { className: 'hsw-spacer' }, 'sp'),
                        jsx('span', { className: 'hsw-task-state', children: stateWord(t, s) }, 'st')
                      ]
                    },
                    `step-${s.id || s.step_id}`
                  )
                })
              ]
            },
            'steps-sec'
          )
        : null,
      deliverables.length
        ? jsxs(
            'section',
            {
              className: 'hsw-section',
              children: [
                jsxs(
                  'div',
                  {
                    className: 'hsw-section-label',
                    children: [
                      jsx('span', { children: `${t('overview.deliverables')} · ` }, 'txt'),
                      jsx(
                        AbsorbMetric,
                        {
                          rawValue: deliverables.length,
                          format: v => String(Math.round(v)),
                          deltaFormat: d => Math.round(d),
                          tone: 'muted',
                          gainTone: 'good',
                          placement: 'compact',
                          animateFrom: delivOrigin,
                          metricKey: `wsd:${workstream.scope_id || 'root'}:${workstream.id}:deliv`
                        },
                        'cnt'
                      ),
                      onOpenFiles
                        ? jsx(
                            'button',
                            {
                              type: 'button',
                              className: 'hsw-link hsw-ws-files-link',
                              onClick: onOpenFiles,
                              children: t('overview.openFiles')
                            },
                            'files-jmp'
                          )
                        : null
                    ]
                  },
                  'lbl'
                ),
                jsx(
                  'div',
                  {
                    className: 'hsw-deliv-list',
                    children: (showAllDeliv ? deliverables : deliverables.slice(0, 12)).map((a, idx) =>
                      renderArtifactRow(a, idx, 'art')
                    )
                  },
                  'list'
                ),
                deliverables.length > 12
                  ? jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-link',
                        onClick: () => setShowAllDeliv(v => !v),
                        children: showAllDeliv ? t('lane.collapse') : t('attachments.showAll', deliverables.length)
                      },
                      'more-deliv'
                    )
                  : null
              ]
            },
            'deliv-sec'
          )
        : null,
      rawCount > 0
        ? jsxs(
            'div',
            {
              className: 'hsw-evidence-collapse',
              children: [
                jsxs(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-accordion-btn',
                    'aria-expanded': showRawEvidence,
                    onClick: () => setShowRawEvidence(v => !v),
                    children: [
                      jsx(
                        AbsorbMetric,
                        {
                          rawValue: rawCount,
                          format: v => t('overview.rawEvidence', Math.round(v)),
                          deltaFormat: d => Math.round(d),
                          tone: 'muted',
                          gainTone: 'info',
                          placement: 'compact',
                          animateFrom: rawOrigin,
                          metricKey: `wsd:${workstream.scope_id || 'root'}:${workstream.id}:raw`,
                          className: 'hsw-muted'
                        },
                        'lbl'
                      ),
                      jsx('span', { className: 'hsw-spacer' }, 'sp'),
                      jsx('span', { className: 'hsw-dim', children: showRawEvidence ? '⌄' : '›' }, 'chv')
                    ]
                  },
                  'tgl'
                ),
                showRawEvidence && rawEvidence.length
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-accordion-body',
                        children: [
                          jsx(
                            'div',
                            {
                              className: 'hsw-deliv-list',
                              children: (showAllEv ? rawEvidence : rawEvidence.slice(0, 20)).map((a, idx) =>
                                renderArtifactRow(a, idx, 'ev')
                              )
                            },
                            'list'
                          ),
                          rawEvidence.length > 20
                            ? jsx(
                                'button',
                                {
                                  type: 'button',
                                  className: 'hsw-link',
                                  onClick: () => setShowAllEv(v => !v),
                                  children: showAllEv ? t('lane.collapse') : t('attachments.showAll', rawEvidence.length)
                                },
                                'more-ev'
                              )
                            : null
                        ]
                      },
                      'body'
                    )
                  : null
              ]
            },
            'ev-sec'
          )
        : null
    ]
  })
}

function wsChipTone(mm) {
  if (isRetiredMember(mm)) return isCancelledState(memberFinalStepState(mm)) ? 'warn' : 'retired'
  const s = String((mm && (mm.display_state || mm.state)) || '').toLowerCase()
  if (s === 'working' || s === 'active') return 'working'
  if (s === 'review') return 'review'
  if (s === 'waiting_escalation' || (mm && mm.waiting_on_label)) return 'warn'
  if (s === 'blocked' || s === 'failed' || s === 'error') return 'bad'
  if (isParkedState(s)) return 'parked'
  return 'muted'
}

const WorkstreamCard = memo(function WorkstreamCard({
  t,
  ws,
  telFor,
  onSelectWorkstream,
  onSelectMember,
  onFilterBoard = null,
  onFilterMembers = null
}) {
  const wsCancelled = Number(ws.cancelled ?? ws.skipped) || 0
  const done = Number(ws.done_only ?? ws.done) || 0
  const rawTotal = Number(ws.total) || 0
  const total = wsCancelled > 0 ? Math.max(rawTotal, done + wsCancelled) : Number(ws.active_total ?? rawTotal) || 0
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0
  const wsDisp = resolveWorkstreamDisplay(ws, done, total, wsCancelled)
  const pTone = wsDisp.pTone
  const wsMembers = Array.isArray(ws.members) ? ws.members : []
  const isLive = wsDisp.isWorking
  let memCalls = 0
  let memTok = 0
  if (telFor) {
    for (const mm of wsMembers) {
      const mt = (mm.session && telFor[mm.session]) || null
      if (!mt) continue
      memCalls += Number(mt.tool_calls || mt.calls) || 0
      memTok += Number(mt.tokens || mt.proc) || 0
    }
  }
  const tele = ws.telemetry || {}
  const calls = Math.max(Number(tele.tool_calls || tele.calls) || 0, memCalls)
  const tok = Math.max(Number(tele.tokens || tele.proc) || 0, memTok)
  const callsOrigin = useZeroOrigin(calls)
  const tokOrigin = useZeroOrigin(tok)
  const activeAct = ws.active_activity && ws.active_activity.label ? ws.active_activity : null
  const shownMembers = wsMembers.slice(0, 6)
  const overflowMembers = Math.max(0, wsMembers.length - 6)

  return jsxs('div', {
    role: 'button',
    tabIndex: 0,
    className: cn('hsw-card hsw-ws-card', isLive && 'is-live'),
    onClick: () => onSelectWorkstream(ws.id),
    onKeyDown: e => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault()
        onSelectWorkstream(ws.id)
      }
    },
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-ws-top',
          children: [
            jsx(StateDot, { state: wsDisp.state }, 'dot'),
            jsx('span', { className: 'hsw-ws-title', children: ws.title }, 'title'),
            jsx('span', { className: cn('hsw-ws-state', `is-${pTone}`), children: stateWord(t, { state: wsDisp.state }) }, 'st'),
            wsCancelled > 0
              ? jsx('span', { className: 'hsw-stopped-pill hsw-mono', children: t('overview.stoppedTag', wsCancelled) }, 'stp')
              : null,
            wsDisp.isWorking && wsDisp.hasIssues
              ? jsx('span', { className: 'hsw-issue-pill', children: t('overview.issueCount', wsDisp.issueCount) }, 'iss')
              : null,
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            calls || tok
              ? jsxs(
                  'span',
                  {
                    className: 'hsw-mono hsw-ws-tele',
                    children: [
                      calls
                        ? jsx(
                            AbsorbMetric,
                            {
                              rawValue: calls,
                              format: v => t('panel.callsCompact', num(Math.round(v))),
                              deltaFormat: d => num(Math.round(d)),
                              tone: 'muted',
                              gainTone: 'tools',
                              placement: 'compact',
                              animateFrom: callsOrigin,
                              metricKey: `ws:${ws.scope_id || 'root'}:${ws.id}:calls`,
                              title: t('panel.callsTitle')
                            },
                            'calls'
                          )
                        : null,
                      calls && tok ? jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: ' · ' }, 'sep') : null,
                      tok
                        ? jsx(
                            AbsorbMetric,
                            {
                              rawValue: tok,
                              format: v => t('panel.tokensCompact', num(Math.round(v))),
                              deltaFormat: d => num(Math.round(d)),
                              tone: 'muted',
                              gainTone: 'tokens',
                              placement: 'compact',
                              animateFrom: tokOrigin,
                              metricKey: `ws:${ws.scope_id || 'root'}:${ws.id}:tok`,
                              title: t('foot.tokensTitle')
                            },
                            'tok'
                          )
                        : null
                    ]
                  },
                  'tele'
                )
              : null,
            jsxs(
              'div',
              {
                className: 'hsw-prog-wrap',
                children: [
                  jsx(
                    'div',
                    {
                      className: 'hsw-prog-track',
                      children: jsx('div', {
                        className: cn('hsw-prog-fill', `is-${pTone}`),
                        style: { transform: `scaleX(${(pct / 100).toFixed(3)})` }
                      })
                    },
                    'track'
                  ),
                  jsx(
                    DualAbsorbMetric,
                    {
                      primary: done,
                      secondary: total,
                      format: (d, tot) => `${Math.round(d)}/${Math.round(tot)}`,
                      tone: 'muted',
                      primaryGainTone: 'activated',
                      secondaryGainTone: 'info',
                      placement: 'compact',
                      metricKey: `ws:${ws.scope_id || 'root'}:${ws.id}:done`,
                      className: 'hsw-mono hsw-muted'
                    },
                    'cnt'
                  ),
                  jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: '›' }, 'chev')
                ]
              },
              'prog'
            )
          ]
        },
        'top'
      ),
      shownMembers.length
        ? jsxs(
            'div',
            {
              className: 'hsw-ws-members',
              children: [
                ...shownMembers.map(mm => {
                  const chipName = String(mm.name || mm.role || mm.session || 'agent').trim()
                  const chipTone = wsChipTone(mm)
                  const waitClean = cleanHandle(mm.waiting_on_label)
                  return jsxs(
                    'span',
                    {
                      role: mm.session ? 'button' : undefined,
                      tabIndex: mm.session ? 0 : undefined,
                      className: cn('hsw-ws-chip', `is-${chipTone}`),
                      title: waitClean
                        ? `${chipName} · ${t('overview.waitingOn', waitClean)}`
                        : `${chipName} · ${stateWord(t, mm)}`,
                      onClick: e => {
                        e.stopPropagation()
                        if (mm.session && onSelectMember) onSelectMember(mm.session)
                      },
                      onKeyDown: e => {
                        if ((e.key === 'Enter' || e.key === ' ') && mm.session && onSelectMember) {
                          e.stopPropagation()
                          e.preventDefault()
                          onSelectMember(mm.session)
                        }
                      },
                      children: [
                        jsx('span', { className: cn('hsw-ws-chip-dot', `is-${chipTone}`), 'aria-hidden': 'true' }, 'd'),
                        jsx('span', { children: `@${chipName}` }, 'n')
                      ]
                    },
                    String(mm.session || chipName)
                  )
                }),
                overflowMembers > 0
                  ? jsx('span', { className: 'hsw-ws-chip-more', children: `+${overflowMembers}` }, 'more')
                  : null,
                onFilterBoard
                  ? jsx(
                      'span',
                      {
                        role: 'button',
                        tabIndex: 0,
                        className: 'hsw-ws-jump',
                        onClick: e => {
                          e.stopPropagation()
                          onFilterBoard(ws.id)
                        },
                        onKeyDown: e => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.stopPropagation()
                            e.preventDefault()
                            onFilterBoard(ws.id)
                          }
                        },
                        children: t('overview.filterBoard')
                      },
                      'jb'
                    )
                  : null,
                onFilterMembers
                  ? jsx(
                      'span',
                      {
                        role: 'button',
                        tabIndex: 0,
                        className: 'hsw-ws-jump',
                        onClick: e => {
                          e.stopPropagation()
                          onFilterMembers(ws.id)
                        },
                        onKeyDown: e => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.stopPropagation()
                            e.preventDefault()
                            onFilterMembers(ws.id)
                          }
                        },
                        children: t('overview.filterMembers')
                      },
                      'jm'
                    )
                  : null
              ]
            },
            'members'
          )
        : null,
      activeAct
        ? jsxs(
            'div',
            {
              className: 'hsw-ws-whisper',
              title: activeAct.detail || activeAct.label,
              children: [
                jsx(ActivityIcon, { kind: activeAct.kind }, 'ico'),
                jsx('span', { className: 'hsw-ellipsis', children: activeAct.label }, 'lbl')
              ]
            },
            'whisper'
          )
        : ws.description
          ? jsx('div', { className: 'hsw-ws-desc', children: ws.description }, 'desc')
          : null
    ]
  })
})

const TeamCard = memo(function TeamCard({ t, tm, tel, onSelectMember }) {
  const name = String(tm.name || tm.role || 'Coordinator').trim()
  const retired = isRetiredMember(tm)
  const working = !retired && isWorkingState(tm.display_state || tm.state)
  const parked = !retired && !working && isParkedState(tm.display_state || tm.state)
  const liveAct = working && tm.live_activity && tm.live_activity.label ? tm.live_activity : null
  const preview = String(tm.last_message_preview || tm.objective || '').trim()
  const waitClean = cleanHandle(tm.waiting_on_label)
  const mTel = tel || tm.telemetry || {}
  const callsCount = Number(mTel.tool_calls || mTel.calls) || 0
  const tokCount = Number(mTel.tokens || mTel.proc) || 0
  const lastSeq = Number(tm.last_seq) || 0
  const callsOrigin = useZeroOrigin(callsCount)
  const tokOrigin = useZeroOrigin(tokCount)
  const seqOrigin = useZeroOrigin(lastSeq)

  return jsxs('button', {
    type: 'button',
    className: cn('hsw-card hsw-team-card', working && 'is-live'),
    onClick: () => tm.session && onSelectMember(tm.session),
    children: [
      jsx(
        RoleAvatar,
        {
          role: normalizeAvatarRole(tm.avatar_role, tm.role_profile, name),
          size: 46,
          retired,
          state: tm.display_state || tm.state || '',
          activityKind: (tm.live_activity && tm.live_activity.kind) || '',
          seed: tm.session || name
        },
        'av'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-team-info',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-team-top',
                children: [
                  jsx('span', { className: 'hsw-team-name', children: name }, 'name'),
                  tm.state || tm.display_state ? jsx(StateDot, { m: tm }, 'dot') : null,
                  parked && !liveAct
                    ? jsx('span', { className: 'hsw-parked-chip', title: t('members.parkedHint'), children: t('members.parkedBadge') }, 'pk')
                    : null,
                  waitClean
                    ? jsx('span', { className: 'hsw-handoff-chip', children: t('overview.waitingOn', waitClean) }, 'wo')
                    : null,
                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                  callsCount > 0
                    ? jsx(
                        AbsorbMetric,
                        {
                          rawValue: callsCount,
                          format: v => t('panel.callsCompact', num(Math.round(v))),
                          deltaFormat: d => num(Math.round(d)),
                          tone: 'muted',
                          gainTone: 'tools',
                          placement: 'compact',
                          animateFrom: callsOrigin,
                          metricKey: `tm:${tm.session || name}:calls`,
                          className: 'hsw-mono hsw-dim'
                        },
                        'calls'
                      )
                    : null,
                  tokCount > 0
                    ? jsx(
                        AbsorbMetric,
                        {
                          rawValue: tokCount,
                          format: v => t('panel.tokensCompact', num(Math.round(v))),
                          deltaFormat: d => num(Math.round(d)),
                          tone: 'muted',
                          gainTone: 'tokens',
                          placement: 'compact',
                          animateFrom: tokOrigin,
                          metricKey: `tm:${tm.session || name}:tok`,
                          className: 'hsw-mono hsw-dim'
                        },
                        'tok'
                      )
                    : null,
                  lastSeq > 0
                    ? jsx(
                        AbsorbMetric,
                        {
                          rawValue: lastSeq,
                          format: v => `#${Math.round(v)}`,
                          deltaFormat: d => Math.round(d),
                          tone: 'dim',
                          gainTone: 'posts',
                          placement: 'compact',
                          animateFrom: seqOrigin,
                          metricKey: `tm:${tm.session || name}:seq`,
                          className: 'hsw-mono hsw-dim'
                        },
                        'seq'
                      )
                    : null
                ]
              },
              'top'
            ),
            liveAct ? jsx(LiveActivityPill, { activity: liveAct, working: true }, 'act') : null,
            preview ? jsx('div', { className: 'hsw-team-preview', children: preview }, 'prev') : null
          ]
        },
        'info'
      )
    ]
  })
})

const isWatchdogEscalation = esc =>
  Boolean(
    esc &&
      (/watchdog\s*pause/i.test(String(esc.summary || '')) ||
        /watchdog\s*pause/i.test(String(esc.body || '')) ||
        String(esc.kind || '').toLowerCase() === 'watchdog_pause' ||
        esc.is_watchdog)
  )

const isCheckFileEntry = item => {
  const kind = String((item && item.kind) || '').toLowerCase()
  const type = String((item && item.type) || '').toLowerCase()
  const name = String((item && (item.name || item.path)) || '').toLowerCase()
  if (
    type === 'evidence' ||
    kind === 'evidence' ||
    kind === 'verdict' ||
    kind === 'check' ||
    kind === 'test' ||
    kind === 'log' ||
    kind === 'stdout' ||
    kind === 'stderr'
  ) {
    return true
  }
  return /\.(log)$/i.test(name)
}

function normalizeFilesData(data) {
  const d = data || {}
  const serverFiles = d.files && typeof d.files === 'object' ? d.files : null
  const overview = d.overview || {}
  const claimsSummary = overview.claims_summary || {}
  const rawPool = []
  const serverList = serverFiles
    ? Array.isArray(serverFiles.items)
      ? serverFiles.items
      : Array.isArray(serverFiles.all)
        ? serverFiles.all
        : null
    : null
  if (serverList) {
    rawPool.push(...serverList)
  } else {
    if (Array.isArray(d.artifacts)) rawPool.push(...d.artifacts)
    if (Array.isArray(claimsSummary.deliverables)) rawPool.push(...claimsSummary.deliverables)
    for (const m of Array.isArray(d.messages) ? d.messages : []) {
      if (!m || !Array.isArray(m.attachments)) continue
      for (const att of m.attachments) {
        if (!att || typeof att !== 'object') continue
        rawPool.push({
          ...att,
          board_seq: m.board_seq ?? m.seq,
          producer_label: att.producer_label || m.sender_label || m.sender_name || '',
          producer_session: att.producer_session || m.sender_session || '',
          scope_id: att.scope_id || m.scope_id || '',
          scope_label: att.scope_label || m.scope_label || ''
        })
      }
    }
  }

  const byKey = new Map()
  for (const item of rawPool) {
    if (!item || typeof item !== 'object') continue
    const attId = item.artifact_id || item.id || ''
    const sha = String(item.sha256 || '').trim()
    const nm = String(item.name || item.path || attId || '').trim()
    if (!nm && !sha && !attId) continue
    const tp = String(item.type || item.kind || '').toLowerCase()
    const bodySig = String(item.body || item.cmd || '').trim().slice(0, 120)
    const key = sha
      ? `sha:${sha}`
      : !sha && (tp === 'evidence' || EVIDENCE_SLUG_RE.test(nm)) && bodySig
        ? `ev:${tp}:${nm}:${bodySig}`
        : attId
          ? `id:${attId}`
          : `nm:${nm}:${item.producer_session || item.producer_label || ''}`
    const prev = byKey.get(key)
    byKey.set(key, prev ? { ...prev, ...item } : item)
  }

  const all = [...byKey.values()].map(item => ({
    ...item,
    artifact_id: item.artifact_id || item.id,
    kind: item.kind || item.type || (isRasterImageAttachment(item) ? 'image' : 'file')
  }))
  const images = (serverFiles && Array.isArray(serverFiles.images) ? serverFiles.images : null) || all.filter(isRasterImageAttachment)
  const checks = (serverFiles && Array.isArray(serverFiles.checks) ? serverFiles.checks : null) || all.filter(it => !isRasterImageAttachment(it) && isCheckFileEntry(it))
  const diffs = (serverFiles && Array.isArray(serverFiles.diffs) ? serverFiles.diffs : null) || all.filter(it => !isRasterImageAttachment(it) && !isCheckFileEntry(it))
  const locks = (serverFiles && Array.isArray(serverFiles.locks) ? serverFiles.locks : null) || (claimsSummary.active || d.claims || [])
  return { all, images, diffs, checks, locks }
}

function normalizeBlackboardData(data) {
  const d = data || {}
  const bb = d.blackboard && typeof d.blackboard === 'object' ? d.blackboard : null
  const awaiting = d.awaiting || {}
  const overview = d.overview || {}
  const closed = Boolean((d.status || {}).closed)

  const rawOpen = bb && Array.isArray(bb.open_decisions)
    ? bb.open_decisions
    : closed
      ? []
      : [
          ...(Array.isArray(awaiting.human_escalations) ? awaiting.human_escalations : []),
          ...(Array.isArray(awaiting.internal_escalations) ? awaiting.internal_escalations : [])
        ]
  const rawResolved = bb && Array.isArray(bb.resolved_decisions)
    ? bb.resolved_decisions
    : (Array.isArray(awaiting.escalations_resolved) ? awaiting.escalations_resolved.filter(e => e && e.resolved) : [])

  const dedup = list => {
    const seen = new Set()
    const out = []
    for (const item of list) {
      if (!item || typeof item !== 'object') continue
      const k = String(item.seq ?? item.id ?? item.key ?? JSON.stringify(item))
      if (seen.has(k)) continue
      seen.add(k)
      out.push(item)
    }
    return out
  }

  const anchor = overview.vision_anchor || (d.active_scope || {}).vision_anchor
  const fallbackFacts = []
  if (anchor && (anchor.title || anchor.anchor)) {
    fallbackFacts.push({
      id: 'vision-anchor',
      title: anchor.title || anchor.anchor,
      body: anchor.summary || anchor.body || '',
      kind: 'contract',
      owner_label: anchor.owner_label || 'coordinator'
    })
  }
  const fallbackReviews = []
  for (const m of Array.isArray(d.messages) ? d.messages : []) {
    if (!m) continue
    const kind = String(m.kind || '').toLowerCase()
    if (kind === 'verdict' || kind === 'verdict_pass' || kind === 'verdict_fail') {
      fallbackReviews.push({
        seq: m.board_seq ?? m.seq,
        kind,
        sender_label: m.sender_label || m.sender_name || '',
        summary: clipText(m.body || '', 120)
      })
    } else if (kind === 'fact' || kind === 'contract') {
      fallbackFacts.push({
        seq: m.board_seq ?? m.seq,
        kind,
        sender_label: m.sender_label || m.sender_name || '',
        summary: clipText(m.body || '', 120)
      })
    }
  }

  const rawBbChecks = bb
    ? Array.isArray(bb.checks)
      ? bb.checks
      : bb.checks && Array.isArray(bb.checks.items)
        ? bb.checks.items
        : []
    : []
  const rawBbReviews = bb && Array.isArray(bb.reviews)
    ? bb.reviews.map(rv => ({
        ...rv,
        kind: rv.kind || 'review',
        title: rv.title || (rv.artifact_ref ? `Review: ${shortPath(rv.artifact_ref)}` : `Review #${rv.id || ''}`.trim()),
        summary:
          rv.summary ||
          `${rv.state || 'open'} · round ${rv.round || 1}/${rv.max_rounds || 2} · ${Number(rv.votes_count) || 0} votes${rv.blind && rv.state === 'open' ? ' (sealed)' : ''}`
      }))
    : []

  const facts = dedup([
    ...(bb && Array.isArray(bb.facts) ? bb.facts : []),
    ...(bb && Array.isArray(bb.contracts) ? bb.contracts : []),
    ...(bb ? [] : fallbackFacts)
  ])
  const checks = (() => {
    const raw = [
      ...rawBbChecks,
      ...rawBbReviews,
      ...(bb
        ? []
        : [
            ...fallbackReviews,
            ...((d.artifacts || []).filter(isCheckFileEntry).map(a => ({
              id: a.id || a.artifact_id || a.name,
              name: a.name,
              cmd: (a.meta && (a.meta.cmd || a.meta.command)) || '',
              body: a.body || '',
              summary: a.summary || '',
              sender_label: a.producer_label || '',
              kind: a.type || a.kind || 'check'
            })))
          ])
    ]
    const seen = new Set()
    const out = []
    for (const item of raw) {
      if (!item || typeof item !== 'object') continue
      const disp = humanizeCheckDisplay(item)
      const semKey =
        disp.isSlug || String(item.kind || '').toLowerCase() === 'evidence'
          ? `chk:${String(item.kind || 'check').toLowerCase()}:${disp.title}:${String(item.status || '').toLowerCase()}:${item.exit_code ?? ''}`
          : String(item.seq ?? item.id ?? item.key ?? JSON.stringify(item))
      if (seen.has(semKey)) continue
      seen.add(semKey)
      out.push(item)
    }
    return out
  })()

  return {
    open: dedup(rawOpen),
    resolved: dedup(rawResolved),
    facts,
    checks
  }
}

function exportSwarmBundle(data, telemetry) {
  if (typeof Blob === 'undefined' || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function' || typeof document === 'undefined') {
    return false
  }
  const d = data || {}
  const swarm = d.root_swarm || d.swarm || {}
  const payload = {
    version: '14.0.0',
    exported_at: new Date().toISOString(),
    swarm,
    active_scope: d.active_scope || null,
    status: d.status || null,
    overview: d.overview || null,
    members: d.members || [],
    steps: d.steps || [],
    files: d.files || normalizeFilesData(d),
    blackboard: d.blackboard || normalizeBlackboardData(d),
    messages: d.messages || [],
    telemetry: telemetry || null
  }
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  try {
    const a = document.createElement('a')
    a.href = url
    a.download = `hermes-swarm-${String(swarm.short || 'bundle').replace(/[^a-z0-9_-]+/gi, '-')}.json`
    a.style.display = 'none'
    document.body.appendChild(a)
    a.click()
    a.remove()
  } finally {
    URL.revokeObjectURL(url)
  }
  return true
}

const BlackboardPanel = memo(function BlackboardPanel({
  t,
  ctx,
  data,
  escHandled = {},
  escSending = null,
  escReplySeq = null,
  escReplyDraft = '',
  onSetReplySeq,
  onSetReplyDraft,
  onSubmitDecision,
  onSubmitWatchdog,
  onOpenBoardSeq,
  onSelectMember,
  onOpenBoardDecisions
}) {
  const bb = useMemo(() => normalizeBlackboardData(data), [data])
  const totalCount = bb.open.length + bb.resolved.length + bb.facts.length + bb.checks.length
  const [section, setSection] = useState(() => (bb.open.length ? 'open' : bb.facts.length ? 'facts' : bb.checks.length ? 'checks' : 'resolved'))
  const [showAll, setShowAll] = useState(false)

  useEffect(() => {
    const counts = { open: bb.open.length, resolved: bb.resolved.length, facts: bb.facts.length, checks: bb.checks.length }
    if ((counts[section] || 0) === 0 && totalCount > 0) {
      const next = ['open', 'facts', 'checks', 'resolved'].find(k => counts[k] > 0)
      if (next) setSection(next)
    }
  }, [bb.open.length, bb.resolved.length, bb.facts.length, bb.checks.length, totalCount, section])

  const openOrigin = useZeroOrigin(bb.open.length)

  if (totalCount === 0) return null

  const items = bb[section] || []
  const shown = showAll ? items : items.slice(0, 6)
  const members = data.members || []

  const jumpToSender = row => {
    if (!onSelectMember || !row) return
    if (row.sender_session || row.author_session) {
      onSelectMember(row.sender_session || row.author_session)
      return
    }
    const target = cleanHandle(row.sender_label || row.author_label || row.owner_label || row.producer_label || '').toLowerCase()
    if (!target) return
    const hit = members.find(m => cleanHandle(m.name || m.role || '').toLowerCase() === target)
    if (hit && hit.session) onSelectMember(hit.session)
  }

  return jsxs('section', {
    className: 'hsw-card hsw-bb-card',
    'aria-label': t('blackboard.title'),
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-bb-head',
          children: [
            jsx('span', { className: 'hsw-section-label-inline', children: t('blackboard.title') }, 'lbl'),
            bb.open.length > 0
              ? jsx(
                  AbsorbMetric,
                  {
                    rawValue: bb.open.length,
                    format: v => String(Math.round(v)),
                    deltaFormat: d => Math.round(d),
                    tone: 'wait',
                    gainTone: 'attention',
                    dropTone: 'activated',
                    bidirectional: true,
                    placement: 'compact',
                    animateFrom: openOrigin,
                    metricKey: scopeMetricKey(data, 'bb-open'),
                    className: 'hsw-pill'
                  },
                  'cnt'
                )
              : null,
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            onOpenBoardDecisions
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link',
                    onClick: onOpenBoardDecisions,
                    children: t('blackboard.viewAll')
                  },
                  'all'
                )
              : null
          ]
        },
        'hd'
      ),
      jsx(
        'div',
        {
          className: 'hsw-seg hsw-bb-tabs',
          role: 'tablist',
          'aria-label': t('blackboard.title'),
          children: [
            { id: 'open', label: t('blackboard.tabOpen'), count: bb.open.length },
            { id: 'resolved', label: t('blackboard.tabResolved'), count: bb.resolved.length },
            { id: 'facts', label: t('blackboard.tabFacts'), count: bb.facts.length },
            { id: 'checks', label: t('blackboard.tabChecks'), count: bb.checks.length }
          ].map(tb =>
            jsxs(
              'button',
              {
                type: 'button',
                role: 'tab',
                'aria-selected': section === tb.id,
                className: cn('hsw-seg-btn', section === tb.id && 'is-on'),
                onClick: () => {
                  setSection(tb.id)
                  setShowAll(false)
                },
                children: [
                  jsx('span', { children: tb.label }, 't'),
                  tb.count > 0 ? jsx('span', { className: 'hsw-mono hsw-dim', children: ` ${tb.count}` }, 'c') : null
                ]
              },
              tb.id
            )
          )
        },
        'tabs'
      ),
      jsx(
        'div',
        {
          className: 'hsw-bb-sub',
          children:
            section === 'open'
              ? t('blackboard.subOpen')
              : section === 'resolved'
                ? t('blackboard.subResolved')
                : section === 'facts'
                  ? t('blackboard.subFacts')
                  : t('blackboard.subChecks')
        },
        'sub'
      ),
      shown.length
        ? jsxs(
            'div',
            {
              className: 'hsw-bb-list',
              children: [
                ...shown.map((item, idx) => {
                  const seq = Number(item.seq || item.evidence_ref || item.board_seq || 0)
                  const handled = seq ? escHandled[seq] : ''
                  const sending = seq && escSending === seq
                  const replyOpen = seq && escReplySeq === seq
                  const who = cleanHandle(item.sender_label || item.author_label || item.owner_label || item.producer_label || item.author || '')
                  const isCheckRow = section === 'checks'
                  const checkDisp = isCheckRow ? humanizeCheckDisplay(item, t) : null
                  const headTitle = isCheckRow ? checkDisp.title : cleanUiText(item.title || item.key || item.name || '')
                  const rawVal = isCheckRow
                    ? checkDisp.detail
                    : item.summary ??
                      item.statement ??
                      (item.value !== undefined && item.value !== null
                        ? typeof item.value === 'object'
                          ? JSON.stringify(item.value)
                          : String(item.value)
                        : null) ??
                      item.body ??
                      item.cmd ??
                      ''
                  const detailTxt = cleanUiText(rawVal)
                  const showTitle = Boolean(headTitle && headTitle !== detailTxt)
                  const body = detailTxt || (showTitle ? '' : headTitle)
                  const stLower = String(item.status || item.state || '').toLowerCase()
                  const isVerified = Boolean(item.verified || stLower === 'verified' || stLower === 'passed' || stLower === 'converged')
                  const isFailed = !isVerified && (stLower === 'failed' || stLower === 'error')
                  const showActions = section === 'open' && seq > 0 && ctx
                  return jsxs(
                    'div',
                    {
                      className: 'hsw-bb-row',
                      children: [
                        jsxs(
                          'div',
                          {
                            className: 'hsw-bb-row-top',
                            children: [
                              seq > 0
                                ? jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: 'hsw-esc-chip hsw-mono',
                                      onClick: () => onOpenBoardSeq && onOpenBoardSeq(seq),
                                      children: `#${seq}`
                                    },
                                    'seq'
                                  )
                                : null,
                              item.kind
                                ? jsx('span', { className: 'hsw-chip', children: friendlyArtifactType(t, item.kind) }, 'kd')
                                : null,
                              isVerified
                                ? jsx('span', { className: 'hsw-chip is-kind-verdict', 'aria-label': 'Verified', children: '✓' }, 'ver')
                                : null,
                              isFailed
                                ? jsx(
                                    'span',
                                    {
                                      className: 'hsw-chip is-kind-fail hsw-mono',
                                      'aria-label': t('blackboard.checkFailed'),
                                      children: item.exit_code != null ? `✕ ${item.exit_code}` : '✕'
                                    },
                                    'fail'
                                  )
                                : null,
                              who
                                ? jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: 'hsw-link hsw-mono',
                                      onClick: () => jumpToSender(item),
                                      children: `@${who}`
                                    },
                                    'who'
                                  )
                                : null,
                              showTitle ? jsx('strong', { className: cn('hsw-bb-title', isCheckRow && 'hsw-mono'), children: headTitle }, 'ttl') : null,
                              body ? jsx('span', { className: 'hsw-bb-text', children: body }, 'txt') : null
                            ]
                          },
                          'top'
                        ),
                        showActions
                          ? jsxs(
                              'div',
                              {
                                className: 'hsw-esc-actions',
                                children: [
                                  jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: cn('hsw-esc-btn is-approve', handled === 'approved' && 'is-done'),
                                      disabled: Boolean(handled || sending),
                                      onClick: () => onSubmitDecision(item, t('overview.approveBody', seq), 'approved'),
                                      children: handled === 'approved' ? t('overview.approved') : t('overview.approve')
                                    },
                                    'app'
                                  ),
                                  jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: cn('hsw-esc-btn', replyOpen && 'is-open', handled === 'replied' && 'is-done'),
                                      disabled: Boolean(handled || sending),
                                      onClick: () => {
                                        onSetReplySeq(cur => (cur === seq ? null : seq))
                                        onSetReplyDraft('')
                                      },
                                      children: handled === 'replied' ? t('overview.replied') : t('feed.reply')
                                    },
                                    'rep'
                                  ),
                                  isWatchdogEscalation(item)
                                    ? jsx(
                                        'button',
                                        {
                                          type: 'button',
                                          className: cn('hsw-esc-btn is-dismiss', handled === 'dismissed' && 'is-done'),
                                          disabled: Boolean(handled || sending),
                                          onClick: () => onSubmitWatchdog(item, 'dismiss_watchdog', 'dismissed'),
                                          children: handled === 'dismissed' ? t('overview.dismissed') : t('overview.dismissWatchdog')
                                        },
                                        'wd-dismiss'
                                      )
                                    : null,
                                  isWatchdogEscalation(item)
                                    ? jsx(
                                        'button',
                                        {
                                          type: 'button',
                                          className: cn('hsw-esc-btn is-cancel', handled === 'cancelled' && 'is-done'),
                                          disabled: Boolean(handled || sending),
                                          onClick: () => onSubmitWatchdog(item, 'cancel_scope', 'cancelled'),
                                          children: handled === 'cancelled' ? t('overview.cancelled') : t('overview.cancelSwarm')
                                        },
                                        'wd-cancel'
                                      )
                                    : null
                                ]
                              },
                              'acts'
                            )
                          : null,
                        showActions && replyOpen && !handled
                          ? jsxs(
                              'div',
                              {
                                className: 'hsw-esc-reply-row',
                                children: [
                                  jsx(
                                    'input',
                                    {
                                      type: 'text',
                                      className: 'hsw-say-input',
                                      value: escReplyDraft,
                                      placeholder: t('overview.replyPlaceholder', seq),
                                      'aria-label': t('overview.replyPlaceholder', seq),
                                      onChange: ev => onSetReplyDraft(ev.target.value),
                                      onKeyDown: ev => {
                                        if (ev.key === 'Enter' && escReplyDraft.trim()) {
                                          ev.preventDefault()
                                          onSubmitDecision(item, escReplyDraft, 'replied')
                                        }
                                      }
                                    },
                                    'inp'
                                  ),
                                  jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: 'hsw-say-send',
                                      disabled: Boolean(sending || !escReplyDraft.trim()),
                                      onClick: () => onSubmitDecision(item, escReplyDraft, 'replied'),
                                      children: t('say.send')
                                    },
                                    'snd'
                                  )
                                ]
                              },
                              'rrow'
                            )
                          : null
                      ]
                    },
                    `bb-${section}-${item.seq || item.id || idx}`
                  )
                }),
                items.length > 6
                  ? jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-link',
                        onClick: () => setShowAll(v => !v),
                        children: showAll ? t('lane.collapse') : t('attachments.showAll', items.length)
                      },
                      'more'
                    )
                  : null
              ]
            },
            'list'
          )
        : jsx('div', { className: 'hsw-bb-empty hsw-dim', children: t('blackboard.empty') }, 'emp')
    ]
  })
})

const Overview = memo(function Overview({
  t,
  ctx,
  viewer,
  scopeId,
  data,
  telemetry,
  activeWorkstreamId,
  onSelectWorkstream,
  onSelectScope,
  onSelectMember,
  onOpenBoardSeq,
  onFilterBoard = null,
  onFilterMembers = null,
  onOpenFiles = null,
  onMutate
}) {
  const [tasksOpen, setTasksOpen] = useState(false)
  const [goalExpanded, setGoalExpanded] = useState(false)
  const [escHandled, setEscHandled] = useState({})
  const [escReplySeq, setEscReplySeq] = useState(null)
  const [escReplyDraft, setEscReplyDraft] = useState('')
  const [escSending, setEscSending] = useState(null)

  const overview = data.overview || {}
  const isClosed = Boolean((data.status || {}).closed)
  const isReopened = !isClosed && Boolean((data.status || {}).reopened || overview.reopened)
  const prevClosedOvRef = useRef(isClosed)
  useEffect(() => {
    if (prevClosedOvRef.current && !isClosed) setEscHandled({})
    prevClosedOvRef.current = isClosed
  }, [isClosed])
  const awaiting = data.awaiting || {}
  const needsYou = !isClosed && Boolean(awaiting.needs_you ?? overview.needs_you)
  const humanEscalations = useMemo(() => {
    if (isClosed) return []
    const explicit = Array.isArray(awaiting.human_escalations) ? awaiting.human_escalations : []
    if (explicit.length) return explicit.slice(-2).reverse()
    return (awaiting.escalations_resolved || [])
      .filter(e => e.audience === 'human' && !e.resolved)
      .slice(-2)
      .reverse()
  }, [isClosed, awaiting.human_escalations, awaiting.escalations_resolved])
  const internalEscalations = useMemo(() => {
    if (isClosed) return []
    return Array.isArray(awaiting.internal_escalations) ? awaiting.internal_escalations.slice(-3).reverse() : []
  }, [isClosed, awaiting.internal_escalations])
  const workstreams = useMemo(() => deriveWorkstreamsFallback(data), [data])
  const steps = data.steps || []
  const claims = (overview.claims_summary && overview.claims_summary.active) || data.claims || []
  const telFor = useMemo(() => {
    const map = {}
    for (const entry of (telemetry || {}).members || []) if (entry && entry.session) map[entry.session] = entry.telemetry || {}
    return map
  }, [telemetry])

  const teamPreview = useMemo(() => {
    if (Array.isArray(overview.team_preview) && overview.team_preview.length) return overview.team_preview
    const members = data.members || []
    if (!members.length) return []
    const preferred = members.filter(m =>
      ['coordinator', 'lead', 'primary', 'architect'].includes(normalizeAvatarRole(m.avatar_role, m.role_profile, m.name))
    )
    return (preferred.length ? preferred : members).slice(0, 3)
  }, [overview.team_preview, data.members])

  const summaryProg = overview.summary_progress || {}
  const scopeCancelled = isSwarmCancelled(data)
  const rawTotalTasks = Number(summaryProg.total ?? steps.length) || 0
  const cancelledTasks =
    Number(
      summaryProg.cancelled ??
        summaryProg.skipped ??
        steps.filter(s => isCancelledState(s.status || s.state)).length
    ) || 0
  const doneTasks =
    Number(
      summaryProg.done_only ??
        summaryProg.done ??
        steps.filter(s => String(s.status || s.state || '').toLowerCase() === 'done').length
    ) || 0
  const totalTasks =
    cancelledTasks > 0
      ? Math.max(rawTotalTasks, doneTasks + cancelledTasks)
      : Number(summaryProg.active_total ?? rawTotalTasks) || rawTotalTasks
  const allTasksDone = totalTasks > 0 && doneTasks >= totalTasks && cancelledTasks === 0 && !scopeCancelled && !isReopened
  const isTasksCancelled = cancelledTasks > 0 || (scopeCancelled && !allTasksDone)
  const locksOrigin = useZeroOrigin(claims.length)

  const selectedWs = activeWorkstreamId ? workstreams.find(w => w.id === activeWorkstreamId) || null : null
  if (selectedWs) {
    return jsx(WorkstreamDetail, {
      t,
      ctx,
      scopeId,
      data,
      workstream: selectedWs,
      onBack: () => onSelectWorkstream(null),
      onSelectScope,
      onFilterBoard,
      onFilterMembers,
      onSelectMember,
      onOpenFiles
    })
  }

  const submitWatchdogAction = async (esc, action, statusTag) => {
    if (!ctx || typeof ctx.rest !== 'function' || !viewer || escSending === esc.seq) return
    setEscSending(esc.seq)
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: esc.scope_id || (data.active_scope && data.active_scope.id) || (scopeId === 'all' ? '' : scopeId) || '',
          action,
          reply_to_seq: esc.seq
        })
      })
      if (out && out.ok) {
        setEscHandled(prev => ({ ...prev, [esc.seq]: statusTag }))
        if (onMutate) onMutate()
      }
    } finally {
      setEscSending(null)
    }
  }

  const submitEscalationDecision = async (esc, bodyText, statusTag) => {
    const body = String(bodyText || '').trim()
    if (!body || !ctx || typeof ctx.rest !== 'function' || !viewer || escSending === esc.seq) return
    setEscSending(esc.seq)
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: esc.scope_id || (data.active_scope && data.active_scope.id) || (scopeId === 'all' ? '' : scopeId) || '',
          to: esc.sender_session || esc.sender_label || 'coordinator',
          action: 'say',
          wake: true,
          kind: 'steer',
          reply_to_seq: esc.seq,
          body
        })
      })
      if (out && out.ok) {
        setEscHandled(prev => ({ ...prev, [esc.seq]: statusTag }))
        if (escReplySeq === esc.seq) {
          setEscReplySeq(null)
          setEscReplyDraft('')
        }
        if (onMutate) onMutate()
      }
    } finally {
      setEscSending(null)
    }
  }

  const anchor = overview.vision_anchor || (data.active_scope || {}).vision_anchor || {}
  const anchorTitle = typeof anchor === 'object' ? String(anchor.title || anchor.anchor || '').trim() : ''
  const fallbackGoal = splitGoalFallback(overview.goal)
  const goalTitle = String(overview.goal_title || fallbackGoal.title || '').trim()
  const goalSubtitle = String(overview.goal_subtitle !== undefined ? overview.goal_subtitle : fallbackGoal.subtitle || '').trim()

  if (!goalTitle && !workstreams.length && !steps.length && !teamPreview.length && !needsYou) {
    return jsx(PanelEmpty, {
      icon: 'compass',
      title: t('tab.overview'),
      description: t('overview.empty')
    })
  }

  const longSubtitle = goalSubtitle.length > 180
  const shownSubtitle = longSubtitle && !goalExpanded ? `${goalSubtitle.slice(0, 178).trim()}…` : goalSubtitle

  return jsxs('div', {
    className: 'hsw-rows hsw-overview',
    children: [
      needsYou
        ? jsxs(
            'div',
            {
              className: 'hsw-needs-you',
              role: 'status',
              children: [
                jsx('span', { className: 'hsw-pill hsw-pill-wait', children: '?' }, 'q'),
                jsxs(
                  'div',
                  {
                    className: 'hsw-needs-you-body',
                    children: [
                      jsx('strong', { children: t('overview.needsYou') }, 'ttl'),
                      humanEscalations.length
                        ? jsx(
                            'div',
                            {
                              className: 'hsw-needs-you-list',
                              children: humanEscalations.map(esc => {
                                const handled = escHandled[esc.seq]
                                const sending = escSending === esc.seq
                                const replyOpen = escReplySeq === esc.seq
                                return jsxs(
                                  'div',
                                  {
                                    className: 'hsw-esc-card',
                                    children: [
                                      jsxs(
                                        'div',
                                        {
                                          className: 'hsw-esc-row',
                                          children: [
                                            jsxs(
                                              'button',
                                              {
                                                type: 'button',
                                                className: 'hsw-esc-chip',
                                                onClick: () => onOpenBoardSeq(esc.seq),
                                                children: [
                                                  jsx('span', { className: 'hsw-mono', children: `#${esc.seq}` }, 'seq'),
                                                  jsx('span', { children: `@${esc.sender_label || t('common.assistant')}` }, 'snd'),
                                                  cleanUiText(esc.summary)
                                                    ? jsx('span', { className: 'hsw-muted', children: `· ${cleanUiText(esc.summary)}` }, 'sum')
                                                    : null
                                                ]
                                              },
                                              'chip'
                                            ),
                                            ctx && viewer
                                              ? jsxs(
                                                  'div',
                                                  {
                                                    className: 'hsw-esc-actions',
                                                    children: [
                                                      jsx(
                                                        'button',
                                                        {
                                                          type: 'button',
                                                          className: cn('hsw-esc-btn is-approve', handled === 'approved' && 'is-done'),
                                                          disabled: Boolean(handled || sending),
                                                          onClick: () =>
                                                            submitEscalationDecision(esc, t('overview.approveBody', esc.seq), 'approved'),
                                                          children: handled === 'approved' ? t('overview.approved') : t('overview.approve')
                                                        },
                                                        'app'
                                                      ),
                                                      jsx(
                                                        'button',
                                                        {
                                                          type: 'button',
                                                          className: cn('hsw-esc-btn', replyOpen && 'is-open', handled === 'replied' && 'is-done'),
                                                          disabled: Boolean(handled || sending),
                                                          onClick: () => {
                                                            setEscReplySeq(cur => (cur === esc.seq ? null : esc.seq))
                                                            setEscReplyDraft('')
                                                          },
                                                          children: handled === 'replied' ? t('overview.replied') : t('feed.reply')
                                                        },
                                                        'rep'
                                                      ),
                                                      isWatchdogEscalation(esc)
                                                        ? jsx(
                                                            'button',
                                                            {
                                                              type: 'button',
                                                              className: cn('hsw-esc-btn is-dismiss', handled === 'dismissed' && 'is-done'),
                                                              disabled: Boolean(handled || sending),
                                                              onClick: () => submitWatchdogAction(esc, 'dismiss_watchdog', 'dismissed'),
                                                              children: handled === 'dismissed' ? t('overview.dismissed') : t('overview.dismissWatchdog')
                                                            },
                                                            'wd-dismiss'
                                                          )
                                                        : null,
                                                      isWatchdogEscalation(esc)
                                                        ? jsx(
                                                            'button',
                                                            {
                                                              type: 'button',
                                                              className: cn('hsw-esc-btn is-cancel', handled === 'cancelled' && 'is-done'),
                                                              disabled: Boolean(handled || sending),
                                                              onClick: () => submitWatchdogAction(esc, 'cancel_scope', 'cancelled'),
                                                              children: handled === 'cancelled' ? t('overview.cancelled') : t('overview.cancelSwarm')
                                                            },
                                                            'wd-cancel'
                                                          )
                                                        : null
                                                    ]
                                                  },
                                                  'acts'
                                                )
                                              : null
                                          ]
                                        },
                                        'row'
                                      ),
                                      replyOpen && !handled
                                        ? jsxs(
                                            'div',
                                            {
                                              className: 'hsw-esc-reply-row',
                                              children: [
                                                jsx(
                                                  'input',
                                                  {
                                                    type: 'text',
                                                    className: 'hsw-say-input',
                                                    value: escReplyDraft,
                                                    placeholder: t('overview.replyPlaceholder', esc.seq),
                                                    'aria-label': t('overview.replyPlaceholder', esc.seq),
                                                    onChange: ev => setEscReplyDraft(ev.target.value),
                                                    onKeyDown: ev => {
                                                      if (ev.key === 'Enter' && escReplyDraft.trim()) {
                                                        ev.preventDefault()
                                                        submitEscalationDecision(esc, escReplyDraft, 'replied')
                                                      }
                                                    }
                                                  },
                                                  'inp'
                                                ),
                                                jsx(
                                                  'button',
                                                  {
                                                    type: 'button',
                                                    className: 'hsw-say-send',
                                                    disabled: Boolean(sending || !escReplyDraft.trim()),
                                                    onClick: () => submitEscalationDecision(esc, escReplyDraft, 'replied'),
                                                    children: t('say.send')
                                                  },
                                                  'snd'
                                                )
                                              ]
                                            },
                                            'rrow'
                                          )
                                        : null
                                    ]
                                  },
                                  String(esc.seq)
                                )
                              })
                            },
                            'list'
                          )
                        : jsx('span', { className: 'hsw-muted', children: t('overview.needsYouHint') }, 'hint')
                    ]
                  },
                  'body'
                ),
                jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link-btn',
                    onClick: () => onOpenBoardSeq(humanEscalations[0] ? humanEscalations[0].seq : null),
                    children: t('overview.viewBoard')
                  },
                  'btn'
                )
              ]
            },
            'needs-you'
          )
        : null,

      goalTitle || shownSubtitle
        ? jsxs(
            'div',
            {
              className: 'hsw-card hsw-goal-card',
              children: [
                jsxs(
                  'div',
                  {
                    className: 'hsw-goal-head',
                    children: [
                      jsx('span', { className: 'hsw-section-label-inline', children: t('overview.goal') }, 'lbl'),
                      anchorTitle && anchorTitle.toLowerCase() !== goalTitle.toLowerCase()
                        ? jsx('span', { className: 'hsw-vision-chip', title: anchorTitle, children: anchorTitle }, 'vis')
                        : null
                    ]
                  },
                  'head'
                ),
                goalTitle ? jsx('div', { className: 'hsw-goal-title', children: goalTitle }, 'title') : null,
                shownSubtitle
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-goal-sub',
                        children: [
                          jsx('span', { children: shownSubtitle }, 'txt'),
                          longSubtitle
                            ? jsx(
                                'button',
                                {
                                  type: 'button',
                                  className: 'hsw-inline-toggle',
                                  onClick: () => setGoalExpanded(v => !v),
                                  children: goalExpanded ? t('feed.collapse') : t('feed.showMore')
                                },
                                'tgl'
                              )
                            : null
                        ]
                      },
                      'sub'
                    )
                  : null
              ]
            },
            'goal'
          )
        : null,

      internalEscalations.length > 0
        ? jsxs(
            'div',
            {
              className: 'hsw-handoff-strip',
              children: [
                jsx('span', { className: 'hsw-section-label-inline', children: t('overview.internalHandoffs') }, 'lbl'),
                ...internalEscalations.map(esc => {
                  const target = cleanHandle(esc.waiting_on_label || esc.to_label || 'coordinator')
                  const sender = cleanHandle(esc.sender_label || '')
                  const clipped = clipText(esc.summary || '', 52)
                  const routeText = sender ? `@${sender} → @${target}` : t('overview.waitingOn', target)
                  const labelText = clipped ? `${routeText}: ${clipped}` : routeText
                  return jsxs(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-handoff-chip',
                      title: cleanUiText(esc.summary) || labelText,
                      onClick: () => onOpenBoardSeq(esc.seq),
                      children: [
                        jsx('span', { className: 'hsw-handoff-txt', children: labelText }, 'wo'),
                        jsx('span', { className: 'hsw-mono hsw-muted', children: `· ${t('feed.postTag', esc.seq)}` }, 'seq')
                      ]
                    },
                    String(esc.seq)
                  )
                })
              ]
            },
            'handoffs'
          )
        : null,

      rawTotalTasks > 0
        ? jsxs(
            'div',
            {
              className: 'hsw-card hsw-tasks-bar',
              children: [
                jsxs(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-accordion-btn',
                    'aria-expanded': tasksOpen,
                    onClick: () => setTasksOpen(v => !v),
                    children: [
                      jsx(
                        'span',
                        {
                          className: cn('hsw-check-ring', allTasksDone ? 'is-done' : isTasksCancelled && 'is-cancelled'),
                          'aria-hidden': 'true',
                          children: allTasksDone ? '✓' : isTasksCancelled ? '■' : '·'
                        },
                        'ring'
                      ),
                      jsx(
                        DualAbsorbMetric,
                        {
                          primary: doneTasks,
                          secondary: totalTasks,
                          format: (d, tot) =>
                            cancelledTasks > 0
                              ? t('overview.tasksDoneStopped', Math.round(d), Math.round(tot), cancelledTasks)
                              : t('overview.tasksDone', Math.round(d), Math.round(tot)),
                          tone: 'neutral',
                          primaryGainTone: 'activated',
                          secondaryGainTone: 'info',
                          placement: 'compact',
                          metricKey: scopeMetricKey(data, 'ov-tasks'),
                          className: 'hsw-tasks-summary'
                        },
                        'sum'
                      ),
                      cancelledTasks === 0 && scopeCancelled && !allTasksDone
                        ? jsx('span', { className: 'hsw-ws-state is-cancelled', children: t('state.cancelled') }, 'canc')
                        : null,
                      claims.length > 0
                        ? jsx(
                            AbsorbMetric,
                            {
                              rawValue: claims.length,
                              format: v => t('overview.locksBadge', Math.round(v)),
                              deltaFormat: d => Math.round(d),
                              tone: 'neutral',
                              gainTone: 'attention',
                              dropTone: 'activated',
                              bidirectional: true,
                              placement: 'compact',
                              animateFrom: locksOrigin,
                              metricKey: scopeMetricKey(data, 'ov-locks'),
                              className: 'hsw-chip'
                            },
                            'locks'
                          )
                        : null,
                      jsx('span', { className: 'hsw-spacer' }, 'sp'),
                      jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: tasksOpen ? '⌄' : '›' }, 'chv')
                    ]
                  },
                  'btn'
                ),
                tasksOpen
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-accordion-body',
                        children: [
                          ...steps.map(s => {
                            const sub = s.sub_progress || null
                            return jsxs(
                              'div',
                              {
                                className: 'hsw-task-row',
                                title: s.goal || '',
                                children: [
                                  jsx(StateDot, { m: s }, 'dot'),
                                  jsx('span', { className: 'hsw-task-name', children: s.name || s.role || `#${s.id}` }, 'nm'),
                                  s.role_profile ? jsx('span', { className: 'hsw-chip', children: friendlyRoleLabel(s.role_profile) }, 'rp') : null,
                                  s.attempt > 1 ? jsx('span', { className: 'hsw-mono hsw-muted', children: `×${s.attempt}` }, 'att') : null,
                                  sub && sub.frozen ? jsx('span', { className: 'hsw-freeze-badge', children: t('steps.freeze') }, 'frz') : null,
                                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                                  jsx('span', { className: 'hsw-task-state', children: stateWord(t, s) }, 'st')
                                ]
                              },
                              String(s.id || s.step_id)
                            )
                          }),
                          claims.length > 0
                            ? jsxs(
                                'div',
                                {
                                  className: 'hsw-locks-strip',
                                  children: [
                                    jsx('span', { className: 'hsw-section-label-inline', children: t('overview.locksBadge', claims.length) }, 'lbl'),
                                    ...claims.map(c =>
                                      jsxs(
                                        'span',
                                        {
                                          className: 'hsw-lock-pill',
                                          children: [
                                            jsx('span', { 'aria-hidden': 'true', children: '🔒' }, 'ico'),
                                            jsx('span', { className: 'hsw-mono', children: c.item }, 'it'),
                                            c.holder_label ? jsx('span', { className: 'hsw-muted', children: `@${c.holder_label}` }, 'hl') : null
                                          ]
                                        },
                                        String(c.item)
                                      )
                                    )
                                  ]
                                },
                                'locks'
                              )
                            : null
                        ]
                      },
                      'body'
                    )
                  : null
              ]
            },
            'tasks'
          )
        : null,

      workstreams.length
        ? jsxs(
            'section',
            {
              className: 'hsw-section',
              children: [
                jsx('div', { className: 'hsw-section-label', children: t('overview.threads') }, 'lbl'),
                jsx(
                  'div',
                  {
                    className: 'hsw-ws-grid',
                    children: workstreams.map(ws =>
                      jsx(
                        WorkstreamCard,
                        { t, ws, telFor, onSelectWorkstream, onSelectMember, onFilterBoard, onFilterMembers },
                        String(ws.id)
                      )
                    )
                  },
                  'grid'
                )
              ]
            },
            'threads'
          )
        : null,

      jsx(
        BlackboardPanel,
        {
          t,
          ctx,
          data,
          escHandled,
          escSending,
          escReplySeq,
          escReplyDraft,
          onSetReplySeq: setEscReplySeq,
          onSetReplyDraft: setEscReplyDraft,
          onSubmitDecision: submitEscalationDecision,
          onSubmitWatchdog: submitWatchdogAction,
          onOpenBoardSeq,
          onSelectMember,
          onOpenBoardDecisions: () => onOpenBoardSeq(humanEscalations[0] ? humanEscalations[0].seq : null)
        },
        'blackboard'
      ),

      teamPreview.length
        ? jsxs(
            'section',
            {
              className: 'hsw-section',
              children: [
                jsx('div', { className: 'hsw-section-label', children: t('overview.team') }, 'lbl'),
                jsx(
                  'div',
                  {
                    className: 'hsw-team-grid',
                    children: teamPreview.map(tm =>
                      jsx(
                        TeamCard,
                        { t, tm, tel: telFor[tm.session], onSelectMember },
                        String(tm.session || tm.name || tm.role || 'Coordinator')
                      )
                    )
                  },
                  'grid'
                )
              ]
            },
            'team'
          )
        : null
    ]
  })
})

// ── board (replaces Inbox; zero native <select>, markdown, full names) ──────

const KIND_FILTERS = [
  { id: 'all', key: 'feed.filterAll' },
  { id: 'need_decision', key: 'feed.filterDecisions' },
  { id: 'steer', key: 'feed.filterSteers' },
  { id: 'verdict', key: 'feed.filterVerdicts' }
]

function resolveSenderLabel(m, memberBySession) {
  if (m.sender_label) return String(m.sender_label)
  const mem = m.sender_session ? memberBySession.get(String(m.sender_session)) : null
  if (mem && (mem.name || mem.role)) return String(mem.name || mem.role)
  return String(m.sender_name || m.sender_role || m.sender || 'agent')
}

function resolveToLabel(m, memberBySession) {
  if (m.to_label) return String(m.to_label)
  const mem = m.to_session ? memberBySession.get(String(m.to_session)) : null
  if (mem && (mem.name || mem.role)) return String(mem.name || mem.role)
  return m.to ? String(m.to) : ''
}

const BoardCard = memo(function BoardCard({
  t,
  ctx,
  scopeId,
  m,
  senderLabel,
  toLabel,
  avatarRole,
  retired,
  isAllView,
  isHighlighted,
  isExpanded,
  onSelectScope,
  onToggleExpand,
  onAsk,
  onClearHighlight
}) {
  const boardSeq = m.board_seq ?? m.seq
  const bodyText = stripSwarmMarkers(m.body)
  const isLong = bodyText.length > 560 || bodyText.split('\n').length > 10
  const shownBody =
    isLong && !isExpanded
      ? `${bodyText.split('\n').slice(0, 9).join('\n').slice(0, 520).trimEnd()}…`
      : bodyText
  const kind = String(m.kind || 'info')

  return jsxs('article', {
    'data-board-seq': String(boardSeq),
    className: cn('hsw-board-card', `is-${kind}`, isHighlighted && 'is-highlighted'),
    onClick: isHighlighted && onClearHighlight ? onClearHighlight : undefined,
    children: [
      jsx(RoleAvatar, { role: avatarRole, size: 34, retired, animated: false }, 'av'),
      jsxs(
        'div',
        {
          className: 'hsw-board-main',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-feed-meta',
                children: [
                  jsx('span', { className: 'hsw-feed-from', children: `@${senderLabel}` }, 'from'),
                  toLabel ? jsx('span', { className: 'hsw-feed-to', children: `→ @${toLabel}` }, 'to') : null,
                  m.reply_to_seq ? jsx('span', { className: 'hsw-chip hsw-mono', children: `↩ #${m.reply_to_seq}` }, 'rep') : null,
                  kind && kind !== 'info'
                    ? jsx('span', { className: cn('hsw-chip', `is-kind-${kind}`), children: kindLabel(t, kind) }, 'kind')
                    : null,
                  m.woke_recipient ? jsx('span', { className: 'hsw-chip is-kind-woke', children: t('feed.woke') }, 'woke') : null,
                  m.channel && m.channel !== 'main' ? jsx('span', { className: 'hsw-chip', children: `#${m.channel}` }, 'ch') : null,
                  isAllView && m.scope_label && m.scope_id
                    ? jsx(
                        'button',
                        {
                          type: 'button',
                          className: 'hsw-chip hsw-scope-chip',
                          onClick: () => onSelectScope(m.scope_id),
                          children: m.scope_label
                        },
                        'scope'
                      )
                    : null,
                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                  jsx(
                    'span',
                    {
                      className: 'hsw-mono hsw-feed-time',
                      children: `${t('feed.postTag', boardSeq)}${clockOf(m.ts) ? ` · ${clockOf(m.ts)}` : ''}`
                    },
                    'time'
                  )
                ]
              },
              'meta'
            ),
            jsx('div', { className: 'hsw-feed-body-text', children: jsx(MdText, { text: shownBody }) }, 'body'),
            Array.isArray(m.attachments) && m.attachments.length
              ? jsx(
                  AttachmentStrip,
                  {
                    t,
                    ctx,
                    scopeId: m.scope_id || (scopeId === 'all' ? '' : scopeId || ''),
                    attachments: m.attachments
                  },
                  'att'
                )
              : null,
            jsxs(
              'div',
              {
                className: 'hsw-board-actions',
                children: [
                  isLong
                    ? jsx(
                        'button',
                        {
                          type: 'button',
                          className: 'hsw-link',
                          onClick: () => onToggleExpand(boardSeq),
                          children: isExpanded ? t('feed.collapse') : t('feed.showMore')
                        },
                        'more'
                      )
                    : null,
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-link',
                      onClick: () => onAsk({ name: senderLabel, role: senderLabel }),
                      children: t('feed.reply')
                    },
                    'reply'
                  )
                ]
              },
              'actions'
            )
          ]
        },
        'main'
      )
    ]
  })
})

const Board = memo(function Board({
  t,
  ctx,
  scopeId,
  data,
  onAsk,
  onSelectScope,
  highlightSeq,
  onClearHighlight,
  onLoadOlderBoard = null,
  workstreamFilter = 'all',
  onWorkstreamFilter = null
}) {
  const [query, setQuery] = useState('')
  const [filterOpen, setFilterOpen] = useState(false)
  const [kindFilter, setKindFilter] = useState('all')
  const [senderFilter, setSenderFilter] = useState('all')
  const [expandedSeqs, setExpandedSeqs] = useState({})
  const [pinnedBottom, setPinnedBottom] = useState(true)
  const [unseenCount, setUnseenCount] = useState(0)
  const searchWrapRef = useRef(null)
  const feedBodyRef = useRef(null)
  const feedContentRef = useRef(null)
  const feedSentinelRef = useRef(null)
  const nearBottomRef = useRef(true)
  const prevScrollTopRef = useRef(0)
  const scrollRestoreRef = useRef(null)
  const prevMetaRef = useRef({ count: 0, tailSeq: 0, scope: scopeId || '' })
  const didMountSnapRef = useRef(false)
  const lastSnapHRef = useRef(0)

  const messages = data.messages || []
  const members = data.members || []
  const isAllView = (data.scopes_tree || []).length > 1
  const boardHasOlder = Boolean(data.board_has_older)
  const boardLoadingOlder = Boolean(data.board_loading_older)

  const memberBySession = useMemo(() => {
    const map = new Map()
    for (const mem of members) {
      if (mem.session) map.set(String(mem.session), mem)
    }
    return map
  }, [members])

  const wsIndex = useMemo(() => buildWorkstreamFilterIndex(data), [data])
  const effWsFilter = workstreamFilter && wsIndex.byId.has(workstreamFilter) ? workstreamFilter : 'all'

  const senders = useMemo(() => {
    const seen = new Map()
    for (const m of messages) {
      const lbl = resolveSenderLabel(m, memberBySession)
      const key = String(m.sender_session || lbl)
      if (!key || seen.has(key)) continue
      seen.set(key, lbl)
    }
    return [...seen.entries()]
  }, [messages, memberBySession])

  useEffect(() => {
    const onKey = event => {
      const inField = event.target && /INPUT|TEXTAREA/.test(event.target.tagName || '')
      if (event.key === '/' && !inField) {
        const input = searchWrapRef.current && searchWrapRef.current.querySelector('input')
        if (input) {
          event.preventDefault()
          input.focus()
        }
      }
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('keydown', onKey)
      return () => window.removeEventListener('keydown', onKey)
    }
    return undefined
  }, [])

  useEffect(() => {
    if (!highlightSeq) return
    setKindFilter('all')
    setSenderFilter('all')
    setQuery('')
    if (onWorkstreamFilter) onWorkstreamFilter('all')
    if (typeof document !== 'undefined') {
      const el = document.querySelector(`[data-board-seq="${Number(highlightSeq)}"]`)
      if (el && typeof el.scrollIntoView === 'function') {
        nearBottomRef.current = false
        setPinnedBottom(false)
        el.scrollIntoView({ block: 'center', behavior: 'smooth' })
      }
    }
  }, [highlightSeq])

  const toggleExpandSeq = useCallback(seq => {
    setExpandedSeqs(prev => ({ ...prev, [seq]: !prev[seq] }))
  }, [])

  const bbOpenCount = useMemo(() => normalizeBlackboardData(data).open.length, [data])
  const q = query.trim().toLowerCase()
  const rows = useMemo(() => {
    return messages.filter(m => {
      if (effWsFilter !== 'all' && !matchesWorkstreamFilter(m, effWsFilter, memberBySession, wsIndex, { isBoard: true })) {
        return false
      }
      if (kindFilter !== 'all' && String(m.kind || 'info') !== kindFilter) return false
      const sLabel = resolveSenderLabel(m, memberBySession)
      const sKey = String(m.sender_session || sLabel)
      if (senderFilter !== 'all' && sKey !== senderFilter) return false
      if (!q) return true
      const toLabel = resolveToLabel(m, memberBySession)
      const seqNum = m.board_seq ?? m.seq
      return `${sLabel} ${toLabel} ${m.channel || ''} ${m.kind || ''} ${m.body || ''} #${seqNum}`
        .toLowerCase()
        .includes(q)
    })
  }, [messages, effWsFilter, wsIndex, kindFilter, senderFilter, q, memberBySession])

  const orderedRows = useMemo(
    () =>
      rows
        .slice()
        .sort((a, b) => (Number(a.board_seq ?? a.seq ?? a.db_id) || 0) - (Number(b.board_seq ?? b.seq ?? b.db_id) || 0)),
    [rows]
  )

  const hasActiveFilter = kindFilter !== 'all' || senderFilter !== 'all' || effWsFilter !== 'all'
  const canLazyOlder = boardHasOlder && !hasActiveFilter && !q && typeof onLoadOlderBoard === 'function'

  const triggerLoadOlder = useCallback(() => {
    const el = feedBodyRef.current
    if (!el || !canLazyOlder || boardLoadingOlder || scrollRestoreRef.current) return
    scrollRestoreRef.current = { prevH: el.scrollHeight, prevT: el.scrollTop, prevCount: orderedRows.length, started: false }
    onLoadOlderBoard()
  }, [canLazyOlder, boardLoadingOlder, orderedRows.length, onLoadOlderBoard])

  const boardHydrated = orderedRows.length > 0

  const handleBoardScroll = useCallback(() => {
    const el = feedBodyRef.current
    if (!el) return
    const curTop = el.scrollTop
    const prevTop = prevScrollTopRef.current
    prevScrollTopRef.current = curTop
    const scrolledUp = prevTop - curTop > 4
    const distFromBottom = el.scrollHeight - curTop - el.clientHeight
    const near = distFromBottom <= 36 && !scrolledUp
    if (near !== nearBottomRef.current) {
      nearBottomRef.current = near
      setPinnedBottom(near)
      if (near) setUnseenCount(0)
    }
    if (
      didMountSnapRef.current &&
      (scrolledUp || prevTop > 4) &&
      curTop <= 32 &&
      canLazyOlder &&
      !boardLoadingOlder &&
      !scrollRestoreRef.current
    ) {
      scrollRestoreRef.current = { prevH: el.scrollHeight, prevT: curTop, prevCount: orderedRows.length, started: false }
      onLoadOlderBoard()
    }
  }, [canLazyOlder, boardLoadingOlder, orderedRows.length, onLoadOlderBoard])

  const scrollToLatest = useCallback(() => {
    const el = feedBodyRef.current
    if (!el) return
    snapContainerBottom(el, prevScrollTopRef, lastSnapHRef)
    nearBottomRef.current = true
    setPinnedBottom(true)
    setUnseenCount(0)
  }, [])

  useIsomorphicLayoutEffect(() => {
    const el = feedBodyRef.current
    if (!el) return undefined
    const pending = scrollRestoreRef.current
    if (pending) {
      if (boardLoadingOlder) pending.started = true
      if (orderedRows.length > pending.prevCount) {
        const dh = el.scrollHeight - pending.prevH
        if (dh > 0) {
          el.scrollTop = pending.prevT + dh
          prevScrollTopRef.current = el.scrollTop
          lastSnapHRef.current = el.scrollHeight
        }
        scrollRestoreRef.current = null
      } else if (pending.started && !boardLoadingOlder) {
        scrollRestoreRef.current = null
      }
      return undefined
    }
    if (!highlightSeq && boardHydrated && (!didMountSnapRef.current || nearBottomRef.current)) {
      snapContainerBottom(el, prevScrollTopRef, lastSnapHRef)
      didMountSnapRef.current = true
      nearBottomRef.current = true
    }
    return undefined
  }, [orderedRows.length, boardLoadingOlder, boardHydrated, highlightSeq, expandedSeqs])

  const tailSeq = orderedRows.length
    ? Number(orderedRows[orderedRows.length - 1].board_seq ?? orderedRows[orderedRows.length - 1].seq ?? orderedRows[orderedRows.length - 1].db_id) || 0
    : 0

  useEffect(() => {
    const el = feedBodyRef.current
    const scopeChanged = prevMetaRef.current.scope !== (scopeId || '')
    const prevTail = prevMetaRef.current.tailSeq
    const prevCount = prevMetaRef.current.count
    prevMetaRef.current = { count: orderedRows.length, tailSeq, scope: scopeId || '' }

    if (scopeChanged) {
      didMountSnapRef.current = false
      scrollRestoreRef.current = null
      lastSnapHRef.current = 0
      nearBottomRef.current = true
      setPinnedBottom(true)
      setUnseenCount(0)
    }

    if (!el || scrollRestoreRef.current || highlightSeq) return undefined
    const isInitialSnap = !didMountSnapRef.current
    if (isInitialSnap || nearBottomRef.current) {
      const snap = () => {
        const node = feedBodyRef.current
        if (!node || scrollRestoreRef.current || highlightSeq) return
        snapContainerBottom(node, prevScrollTopRef, lastSnapHRef)
        if (orderedRows.length > 0) didMountSnapRef.current = true
      }
      if (typeof requestAnimationFrame === 'function') {
        const id = requestAnimationFrame(snap)
        return () => typeof cancelAnimationFrame === 'function' && cancelAnimationFrame(id)
      }
      snap()
    } else if (tailSeq > prevTail && orderedRows.length > prevCount) {
      setUnseenCount(c => c + Math.max(1, orderedRows.length - prevCount))
    }
    return undefined
  }, [orderedRows.length, tailSeq, scopeId, highlightSeq])

  useEffect(() => {
    if (typeof ResizeObserver === 'undefined') return undefined
    const root = feedBodyRef.current
    const content = feedContentRef.current
    if (!root || !content) return undefined
    const ro = new ResizeObserver(() => {
      if (scrollRestoreRef.current || highlightSeq) return
      if (nearBottomRef.current || (!didMountSnapRef.current && orderedRows.length > 0)) {
        snapContainerBottom(root, prevScrollTopRef, lastSnapHRef)
        if (orderedRows.length > 0) didMountSnapRef.current = true
      }
    })
    ro.observe(content)
    return () => ro.disconnect()
  }, [highlightSeq, orderedRows.length > 0])

  useEffect(() => {
    if (typeof IntersectionObserver === 'undefined') return undefined
    const root = feedBodyRef.current
    const sentinel = feedSentinelRef.current
    if (!root || !sentinel) return undefined
    const io = new IntersectionObserver(
      entries => {
        const hit = entries[0]
        if (!hit || scrollRestoreRef.current || !didMountSnapRef.current) return
        handleStickySentinel(hit, root, nearBottomRef, prevScrollTopRef, lastSnapHRef, setPinnedBottom, setUnseenCount)
      },
      { root, threshold: 0.05 }
    )
    io.observe(sentinel)
    return () => io.disconnect()
  }, [orderedRows.length > 0])

  return jsxs('div', {
    className: 'hsw-feed',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-toolbar',
          children: [
            jsx(
              'div',
              {
                ref: searchWrapRef,
                className: 'hsw-search-wrap',
                children: jsx(SearchField, {
                  value: query,
                  onChange: setQuery,
                  variant: 'box',
                  placeholder: t('feed.search'),
                  'aria-label': t('feed.search'),
                  containerClassName: 'hsw-search'
                })
              },
              'search'
            ),
            bbOpenCount > 0
              ? jsxs(
                  'button',
                  {
                    type: 'button',
                    className: cn('hsw-filter-pill hsw-bb-board-pill', kindFilter === 'need_decision' && 'is-on'),
                    onClick: () => setKindFilter(k => (k === 'need_decision' ? 'all' : 'need_decision')),
                    children: [
                      jsx('span', { children: t('blackboard.filterChip') }, 'lbl'),
                      jsx('span', { className: 'hsw-mono hsw-dim', children: ` ${bbOpenCount}` }, 'cnt')
                    ]
                  },
                  'bb-dec'
                )
              : null,
            jsxs(
              'button',
              {
                type: 'button',
                className: cn('hsw-filter-btn', (filterOpen || hasActiveFilter) && 'is-on'),
                'aria-expanded': filterOpen,
                'aria-label': t('feed.filter'),
                title: t('feed.filter'),
                onClick: () => setFilterOpen(v => !v),
                children: [
                  jsx('span', { 'aria-hidden': 'true', children: '≡' }, 'ico'),
                  hasActiveFilter ? jsx('span', { className: 'hsw-filter-dot', 'aria-hidden': 'true' }, 'dot') : null
                ]
              },
              'filter-btn'
            )
          ]
        },
        'toolbar'
      ),
      jsx(WorkstreamFilterBar, { t, wsIndex, value: effWsFilter, onChange: onWorkstreamFilter }, 'ws-filter'),
      filterOpen
        ? jsxs(
            'div',
            {
              className: 'hsw-filter-bar',
              children: [
                jsxs(
                  'div',
                  {
                    className: 'hsw-filter-group',
                    children: [
                      jsx('span', { className: 'hsw-filter-label', children: t('feed.kind') }, 'lbl'),
                      ...KIND_FILTERS.map(kf =>
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: cn('hsw-filter-pill', kindFilter === kf.id && 'is-on'),
                            onClick: () => setKindFilter(kf.id),
                            children: t(kf.key)
                          },
                          kf.id
                        )
                      )
                    ]
                  },
                  'kind-grp'
                ),
                senders.length > 1
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-filter-group',
                        children: [
                          jsx('span', { className: 'hsw-filter-label', children: t('feed.sender') }, 'lbl'),
                          jsx(
                            'button',
                            {
                              type: 'button',
                              className: cn('hsw-filter-pill', senderFilter === 'all' && 'is-on'),
                              onClick: () => setSenderFilter('all'),
                              children: t('feed.all')
                            },
                            'all'
                          ),
                          ...senders.map(([sid, sName]) =>
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: cn('hsw-filter-pill', senderFilter === sid && 'is-on'),
                                onClick: () => setSenderFilter(sid === senderFilter ? 'all' : sid),
                                children: `@${sName}`
                              },
                              sid
                            )
                          )
                        ]
                      },
                      'snd-grp'
                    )
                  : null
              ]
            },
            'filter-bar'
          )
        : null,
      jsx(
        'div',
        {
          ref: feedBodyRef,
          className: 'hsw-feed-body',
          onScroll: handleBoardScroll,
          children: jsx(
            'div',
            {
              ref: feedContentRef,
              className: 'hsw-feed-content',
              children: orderedRows.length
                ? [
                    canLazyOlder
                      ? jsx(
                          'div',
                          {
                            className: 'hsw-load-older-wrap',
                            children: jsx(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-load-older',
                                disabled: boardLoadingOlder,
                                onClick: triggerLoadOlder,
                                children: boardLoadingOlder ? t('lane.loadingOlder') : t('lane.loadOlder')
                              },
                              'btn'
                            )
                          },
                          'older'
                        )
                      : null,
                    ...orderedRows.map(m => {
                      const senderLabel = resolveSenderLabel(m, memberBySession)
                      const toLabel = resolveToLabel(m, memberBySession)
                      const senderMem = m.sender_session ? memberBySession.get(String(m.sender_session)) : null
                      const avatarRole = normalizeAvatarRole(
                        senderMem && senderMem.avatar_role,
                        senderMem && senderMem.role_profile,
                        senderLabel
                      )
                      const seqNum = m.board_seq ?? m.seq
                      return jsx(
                        BoardCard,
                        {
                          t,
                          ctx,
                          scopeId,
                          m,
                          senderLabel,
                          toLabel,
                          avatarRole,
                          retired: isRetiredMember(senderMem),
                          isAllView,
                          isHighlighted: Boolean(highlightSeq && Number(highlightSeq) === Number(seqNum)),
                          isExpanded: Boolean(expandedSeqs[seqNum]),
                          onSelectScope,
                          onToggleExpand: toggleExpandSeq,
                          onAsk,
                          onClearHighlight
                        },
                        String(m.db_id || seqNum)
                      )
                    }),
                    jsx('div', { ref: feedSentinelRef, className: 'hsw-lane-sentinel', 'aria-hidden': 'true' }, 'sentinel')
                  ]
                : jsx(PanelEmpty, { icon: 'comment', title: t('feed.empty'), description: t('feed.emptyHint') }, 'empty')
            },
            'content'
          )
        },
        'feed-body'
      ),
      !pinnedBottom && orderedRows.length
        ? jsx(
            'div',
            {
              className: 'hsw-lane-footer',
              children: jsx(
                'button',
                {
                  type: 'button',
                  className: 'hsw-jump-latest',
                  onClick: scrollToLatest,
                  children: unseenCount > 0 ? t('lane.jumpLatestN', unseenCount) : t('lane.jumpLatest')
                },
                'jump'
              )
            },
            'footer'
          )
        : null,
      jsx('div', { className: 'hsw-sr', 'aria-live': 'polite', children: t('feed.live', orderedRows.length) }, 'sr')
    ]
  })
})

// ── members & slide-over conversation drawer ──────────────────────────────

class ProseBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { failed: false }
  }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  render() {
    if (this.state.failed) return this.props.fallback
    return this.props.children
  }
}

const StreamingProse = memo(function StreamingProse({ text }) {
  const raw = String(text || '')
  if (!raw.trim()) return null
  return jsx('div', { className: 'hsw-stream-pre', children: raw })
})

const LaneProse = memo(function LaneProse({ text, streaming = false }) {
  const raw = String(text || '')
  if (!raw.trim()) return null
  if (streaming) return jsx(StreamingProse, { text: raw })
  const fallbackEl = jsx(MdText, { text: raw })
  if (typeof SdkMessageTextContent === 'function') {
    return jsx(ProseBoundary, {
      fallback: fallbackEl,
      children: jsx(SdkMessageTextContent, { text: raw, media: false, previewOnly: false })
    })
  }
  return fallbackEl
})

const LaneCopyBtn = memo(function LaneCopyBtn({ text, label = 'Copy', className = '' }) {
  const [copied, setCopied] = useState(false)
  const str = String(text || '')
  if (!str) return null
  if (typeof SdkCopyButton === 'function') {
    return jsx(SdkCopyButton, {
      text: str,
      appearance: 'inline',
      label,
      stopPropagation: true,
      className: cn('hsw-copy-btn', className)
    })
  }
  const onCopy = e => {
    e.stopPropagation()
    try {
      if (typeof SdkNs.writeClipboardText === 'function') {
        Promise.resolve(SdkNs.writeClipboardText(str)).catch(() => {})
      } else if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(str).catch(() => {})
      }
      setCopied(true)
      setTimeout(() => setCopied(false), 1200)
    } catch {
      /* clipboard unavailable */
    }
  }
  return jsx('button', {
    type: 'button',
    className: cn('hsw-copy-fallback', className),
    onClick: onCopy,
    title: label,
    'aria-label': label,
    children: copied ? '✓' : '⧉'
  })
})

const CaretIcon = ({ open, className = '' }) =>
  typeof SdkDisclosureCaret === 'function'
    ? jsx(SdkDisclosureCaret, { open: Boolean(open), size: '0.72rem', className })
    : jsx('span', { className: cn('hsw-item-caret', className), 'aria-hidden': 'true', children: open ? '⌄' : '›' })

const ToolSpinner = ({ label = 'Running' }) =>
  typeof SdkGlyphSpinner === 'function'
    ? jsx(SdkGlyphSpinner, { ariaLabel: label, spinner: 'braille', className: 'hsw-tool-spin' })
    : jsx('span', { className: 'hsw-dither-dot', 'aria-label': label, role: 'status' })

const parseJsonSafe = raw => {
  if (raw && typeof raw === 'object') return raw
  if (typeof raw !== 'string' || !raw.trim()) return null
  try {
    return JSON.parse(raw)
  } catch {
    return null
  }
}

const shortPath = p => {
  const s = String(p || '').trim()
  if (!s) return ''
  const norm = s.replace(/\\/g, '/')
  const parts = norm.split('/').filter(Boolean)
  return parts.length <= 2 ? norm : parts.slice(-2).join('/')
}

const stripDiffArgKeys = args => {
  if (!args || typeof args !== 'object') return null
  const omit = new Set([
    'diff',
    'patch',
    'old_string',
    'old_text',
    'OldString',
    'Target',
    'target',
    'new_string',
    'new_text',
    'NewString',
    'Replacement',
    'replacement',
    'edits',
    'Edits',
    'content',
    'Content',
    'text',
    'path',
    'Path',
    'target_file',
    'TargetFile',
    'file',
    'file_path'
  ])
  const rest = {}
  for (const [k, v] of Object.entries(args)) {
    if (!omit.has(k) && v !== undefined) rest[k] = v
  }
  return Object.keys(rest).length ? rest : null
}

const buildToolDiffMeta = (kind, parsedArgs) => {
  if (!parsedArgs || typeof parsedArgs !== 'object') return { diffText: '', writeLines: 0, compactArgs: parsedArgs }
  const targetPath = shortPath(
    parsedArgs.path || parsedArgs.Path || parsedArgs.target_file || parsedArgs.TargetFile || parsedArgs.file || ''
  )
  const fileLbl = targetPath || 'file'
  if (kind === 'edit') {
    const rawDiff =
      typeof parsedArgs.diff === 'string' && parsedArgs.diff.trim()
        ? parsedArgs.diff.trim()
        : typeof parsedArgs.patch === 'string' && parsedArgs.patch.trim()
          ? parsedArgs.patch.trim()
          : ''
    if (rawDiff) return { diffText: rawDiff, writeLines: 0, compactArgs: stripDiffArgKeys(parsedArgs) }
    const editsList = Array.isArray(parsedArgs.Edits)
      ? parsedArgs.Edits
      : Array.isArray(parsedArgs.edits)
        ? parsedArgs.edits
        : null
    const chunks = []
    if (editsList && editsList.length) {
      for (const ed of editsList) {
        if (!ed || typeof ed !== 'object') continue
        const oldTxt = ed.old_string ?? ed.old_text ?? ed.Target ?? ed.target
        const newTxt = ed.new_string ?? ed.new_text ?? ed.Replacement ?? ed.replacement
        if (typeof oldTxt !== 'string' && typeof newTxt !== 'string') continue
        chunks.push({ o: String(oldTxt || ''), n: String(newTxt || '') })
      }
    } else {
      const oldTxt = parsedArgs.old_string ?? parsedArgs.old_text ?? parsedArgs.Target ?? parsedArgs.target
      const newTxt = parsedArgs.new_string ?? parsedArgs.new_text ?? parsedArgs.Replacement ?? parsedArgs.replacement
      if (typeof oldTxt === 'string' || typeof newTxt === 'string') {
        chunks.push({ o: String(oldTxt || ''), n: String(newTxt || '') })
      }
    }
    if (chunks.length) {
      const out = [`--- ${fileLbl}`, `+++ ${fileLbl}`]
      let lineBudget = 160
      for (const ch of chunks) {
        const oLines = ch.o ? ch.o.replace(/\r\n/g, '\n').split('\n') : []
        const nLines = ch.n ? ch.n.replace(/\r\n/g, '\n').split('\n') : []
        out.push(`@@ -1,${oLines.length} +1,${nLines.length} @@`)
        for (const ln of oLines) {
          if (lineBudget-- <= 0) break
          out.push(`-${ln}`)
        }
        for (const ln of nLines) {
          if (lineBudget-- <= 0) break
          out.push(`+${ln}`)
        }
        if (lineBudget <= 0) {
          out.push('@@ truncated @@')
          break
        }
      }
      return { diffText: out.join('\n'), writeLines: 0, compactArgs: stripDiffArgKeys(parsedArgs) }
    }
  }
  if (kind === 'write') {
    const content = parsedArgs.content ?? parsedArgs.Content ?? parsedArgs.text
    if (typeof content === 'string' && content.length > 0) {
      const lines = content.replace(/\r\n/g, '\n').split('\n')
      const writeLines = lines.length
      const cap = 160
      const shown = lines.slice(0, cap).map(ln => `+${ln}`)
      if (lines.length > cap) shown.push(`@@ +${lines.length - cap} more lines @@`)
      const diffText = [`--- /dev/null`, `+++ ${fileLbl}`, `@@ -0,0 +1,${writeLines} @@`, ...shown].join('\n')
      return { diffText, writeLines, compactArgs: stripDiffArgKeys(parsedArgs) }
    }
  }
  return { diffText: '', writeLines: 0, compactArgs: parsedArgs }
}

const describeToolCall = (rawName, rawArgs, labelObj = null) => {
  let name = String(rawName || '').trim() || 'tool'
  let parsedArgs = parseJsonSafe(rawArgs)
  if (name === 'tool_call' && parsedArgs && Array.isArray(parsedArgs.calls) && parsedArgs.calls[0]) {
    const inner = parsedArgs.calls[0]
    if (inner && typeof inner === 'object') {
      name = String(inner.name || (inner.function && inner.function.name) || name)
      parsedArgs = parseJsonSafe(inner.arguments || (inner.function && inner.function.arguments)) || inner.arguments || parsedArgs
    }
  }
  const low = name.toLowerCase()
  let kind = 'think'
  let title = name
  let emoji = ''
  if (/read_file|view_file|read/.test(low)) {
    kind = 'read'
    title = 'Read'
  } else if (/edit|patch|replace/.test(low)) {
    kind = 'edit'
    title = 'Edit'
  } else if (/write_file|create/.test(low)) {
    kind = 'write'
    title = 'Write'
  } else if (/terminal|run_command|bash|shell|exec/.test(low)) {
    kind = 'run'
    title = 'Terminal'
  } else if (/search|grep|find|glob|rg/.test(low)) {
    kind = 'search'
    title = 'Search'
  } else if (/browser|web|fetch|navigate/.test(low)) {
    kind = 'browser'
    title = 'Web'
  } else if (/hive_post/.test(low)) {
    kind = 'post'
    title = 'Post'
  } else if (/hive_inbox/.test(low)) {
    kind = 'read'
    title = 'Inbox'
  } else if (/hive_spawn|hive_scope/.test(low)) {
    kind = 'spawn'
    title = low.includes('scope') ? 'Scope' : 'Spawn'
  } else if (/hive_submit/.test(low)) {
    kind = 'submit'
    title = 'Submit'
  } else if (/hive_memory/.test(low)) {
    kind = 'read'
    title = 'Memory'
  } else if (/hive_artifact/.test(low)) {
    kind = 'write'
    title = 'Artifact'
  } else if (/hive_task/.test(low)) {
    kind = 'post'
    title = 'Task'
  } else if (/hive_review/.test(low)) {
    kind = 'submit'
    title = 'Review'
  } else if (/hive_/.test(low)) {
    kind = 'post'
    title = name
  }

  let preview = ''
  const labelRows = Array.isArray(labelObj)
    ? labelObj.filter(x => x && typeof x === 'object')
    : labelObj && typeof labelObj === 'object'
      ? [labelObj]
      : []
  const firstLabel = labelRows[0] || null
  if (firstLabel) {
    if (firstLabel.emoji) emoji = String(firstLabel.emoji)
    const lblTitle = firstLabel.title || firstLabel.label || firstLabel.text
    if (lblTitle) title = String(lblTitle)
    const lblPreview = firstLabel.target || firstLabel.detail || firstLabel.preview
    if (lblPreview) preview = String(lblPreview)
    if (labelRows.length > 1) {
      const extraPreviews = labelRows
        .slice(1)
        .map(r => String(r.preview || r.target || r.text || '').trim())
        .filter(Boolean)
      if (extraPreviews.length) preview = `${preview ? `${preview} · ` : ''}+${labelRows.length - 1}`
    }
  } else if (typeof labelObj === 'string' && labelObj.trim()) {
    title = labelObj.trim()
  }

  if (!preview && parsedArgs && typeof parsedArgs === 'object') {
    const cand =
      parsedArgs.command ||
      parsedArgs.cmd ||
      parsedArgs.CommandLine ||
      parsedArgs.path ||
      parsedArgs.Path ||
      parsedArgs.target_file ||
      parsedArgs.TargetFile ||
      parsedArgs.pattern ||
      parsedArgs.query ||
      parsedArgs.url ||
      parsedArgs.name ||
      parsedArgs.action ||
      parsedArgs.to ||
      parsedArgs.objective ||
      parsedArgs.body ||
      ''
    if (cand) preview = parsedArgs.path || parsedArgs.Path || parsedArgs.TargetFile ? shortPath(cand) : String(cand)
  } else if (!preview && typeof rawArgs === 'string') {
    preview = rawArgs.trim()
  }
  preview = preview.replace(/\s+/g, ' ').trim().slice(0, 120)
  const cleanPreview =
    title && preview && preview.toLowerCase() === String(title).replace(/\s+/g, ' ').trim().toLowerCase() ? '' : preview
  const diffMeta = buildToolDiffMeta(kind, parsedArgs)
  const prettyArgs =
    diffMeta.compactArgs && typeof diffMeta.compactArgs === 'object'
      ? JSON.stringify(diffMeta.compactArgs, null, 2)
      : parsedArgs && typeof parsedArgs === 'object' && !diffMeta.diffText
        ? JSON.stringify(parsedArgs, null, 2)
        : typeof rawArgs === 'string' && !diffMeta.diffText
          ? rawArgs
          : ''
  return {
    name,
    kind,
    emoji,
    title,
    preview: cleanPreview,
    prettyArgs,
    diffText: diffMeta.diffText,
    writeLines: diffMeta.writeLines
  }
}

const dedupToolPreview = (title, preview) => {
  const tNorm = String(title || '').replace(/\s+/g, ' ').trim().toLowerCase()
  const pClean = String(preview || '').replace(/\s+/g, ' ').trim()
  if (!pClean) return ''
  if (tNorm && pClean.toLowerCase() === tNorm) return ''
  return pClean
}

const parseToolOutput = rawContent => {
  const text = String(rawContent || '').trim()
  if (!text) return { ok: true, exitCode: null, stdout: '', stderr: '', diff: '', text: '' }
  const parsed = parseJsonSafe(text)
  if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
    const exitCode = parsed.exit_code ?? parsed.returncode ?? parsed.code ?? null
    const ok =
      parsed.ok === false || (exitCode !== null && Number(exitCode) !== 0) || Boolean(parsed.error) ? false : true
    const stdout = typeof parsed.stdout === 'string' ? parsed.stdout : ''
    const stderr = typeof parsed.stderr === 'string' ? parsed.stderr : typeof parsed.error === 'string' ? parsed.error : ''
    const rawDiff =
      typeof parsed.diff === 'string'
        ? parsed.diff
        : typeof parsed.patch === 'string'
          ? parsed.patch
          : typeof parsed.unified_diff === 'string'
            ? parsed.unified_diff
            : ''
    const diff = rawDiff.trim()
    const summary = stdout || stderr || (typeof parsed.output === 'string' ? parsed.output : '') || (!diff ? JSON.stringify(parsed, null, 2) : '')
    return { ok, exitCode, stdout, stderr, diff, text: summary }
  }
  const hasErr = /^\s*(?:error|traceback|failed)[:\s]/i.test(text)
  const isRawDiff = /^(?:diff --git |---\s+\S+\n\+\+\+\s+\S+|@@\s+-\d+)/m.test(text)
  return { ok: !hasErr, exitCode: null, stdout: '', stderr: '', diff: isRawDiff ? text : '', text }
}

const ThinkingAccordion = memo(function ThinkingAccordion({ entry, t, onLayoutSnap }) {
  const userToggledRef = useRef(false)
  const prevStreamRef = useRef(Boolean(entry.streaming))
  const [open, setOpen] = useState(Boolean(entry.streaming))
  const startedTs = rememberStartedAt(entry.key, entry.startedTs)
  useSnapOnExpand(open, onLayoutSnap)

  useEffect(() => {
    const wasStreaming = prevStreamRef.current
    prevStreamRef.current = Boolean(entry.streaming)
    if (!wasStreaming && entry.streaming && !userToggledRef.current) {
      setOpen(true)
    } else if (wasStreaming && !entry.streaming && !userToggledRef.current) {
      setOpen(false)
    }
  }, [entry.streaming])

  const bodyText = String(entry.text || '').trim()
  const preview = bodyText ? bodyText.replace(/\s+/g, ' ').slice(0, 88) : ''

  return jsxs('div', {
    className: cn('hsw-thinking-block', entry.streaming && 'is-streaming', open && 'is-open'),
    children: [
      jsxs(
        'button',
        {
          type: 'button',
          className: 'hsw-thinking-head',
          'aria-expanded': open,
          onClick: () => {
            userToggledRef.current = true
            setOpen(v => !v)
          },
          children: [
            jsx(CaretIcon, { open, className: 'hsw-thinking-caret' }, 'caret'),
            jsx('span', { className: 'hsw-thinking-ico', 'aria-hidden': 'true', children: '✦' }, 'ico'),
            jsx(
              'span',
              {
                className: cn('hsw-thinking-title', entry.streaming && 'hsw-think-shimmer'),
                children: entry.streaming ? t('lane.thinking') : t('lane.thought')
              },
              'title'
            ),
            startedTs > 0 && entry.streaming
              ? jsx(LiveElapsedTimer, { startedTs, active: true, className: 'hsw-thinking-time' }, 'timer')
              : null,
            !open && preview ? jsx('span', { className: 'hsw-thinking-preview', children: preview }, 'prev') : null
          ]
        },
        'head'
      ),
      open && bodyText
        ? jsxs(
            'div',
            {
              className: 'hsw-thinking-body',
              children: [
                jsx('div', { className: 'hsw-thinking-text', children: jsx(LaneProse, { text: bodyText, streaming: Boolean(entry.streaming) }) }, 'txt'),
                jsx('div', { className: 'hsw-thinking-foot', children: jsx(LaneCopyBtn, { text: bodyText, label: t('lane.copy') }) }, 'foot')
              ]
            },
            'body'
          )
        : null
    ]
  })
})

const ToolExecutionCard = memo(function ToolExecutionCard({ entry, t, onLayoutSnap }) {
  const [open, setOpen] = useState(false)
  useSnapOnExpand(open, onLayoutSnap)
  const startedTs = entry.running ? rememberStartedAt(entry.key, entry.startedTs) : Number(entry.startedTs) || 0
  const hasDetail = Boolean(entry.diffText || entry.prettyArgs || entry.resultText || entry.stdout || entry.stderr)
  const heading = entry.emoji ? `${entry.emoji} ${entry.title}` : entry.title

  return jsxs('div', {
    className: cn('hsw-tool-card', entry.running && 'is-running', !entry.running && entry.ok === false && 'is-err', open && 'is-open'),
    children: [
      jsxs(
        'button',
        {
          type: 'button',
          className: 'hsw-tool-card-head',
          'aria-expanded': hasDetail ? open : undefined,
          onClick: hasDetail ? () => setOpen(v => !v) : undefined,
          children: [
            entry.running
              ? jsx(ToolSpinner, { label: heading }, 'sp')
              : jsx(
                  'span',
                  {
                    className: cn('hsw-tool-status', entry.ok === false ? 'is-err' : 'is-ok'),
                    'aria-hidden': 'true',
                    children: entry.ok === false ? '✕' : '✓'
                  },
                  'st'
                ),
            jsx(ActivityIcon, { kind: entry.kind }, 'ico'),
            jsx('span', { className: 'hsw-tool-title', children: heading }, 'tl'),
            entry.preview ? jsx('span', { className: 'hsw-tool-preview hsw-mono', children: entry.preview }, 'pv') : null,
            entry.writeLines > 0
              ? jsx('span', { className: 'hsw-tool-badge is-write hsw-mono', children: t('lane.writeLines', entry.writeLines) }, 'wl')
              : null,
            jsx('span', { className: 'hsw-spacer' }, 'gap'),
            entry.exitCode != null
              ? jsx(
                  'span',
                  {
                    className: cn('hsw-tool-exit hsw-mono', Number(entry.exitCode) === 0 ? 'is-ok' : 'is-err'),
                    children: `exit ${entry.exitCode}`
                  },
                  'ex'
                )
              : null,
            entry.running && startedTs > 0
              ? jsx(LiveElapsedTimer, { startedTs, active: true, className: 'hsw-tool-dur' }, 'tm')
              : Number(entry.durationS) > 0
                ? jsx(LiveElapsedTimer, { durationS: entry.durationS, active: false, className: 'hsw-tool-dur' }, 'tm')
                : null,
            hasDetail ? jsx(CaretIcon, { open, className: 'hsw-tool-caret' }, 'caret') : null
          ]
        },
        'head'
      ),
      open && hasDetail
        ? jsxs(
            'div',
            {
              className: 'hsw-tool-card-body',
              children: [
                entry.diffText
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-tool-sec',
                        children: [
                          jsxs(
                            'div',
                            {
                              className: 'hsw-tool-sec-head',
                              children: [
                                jsx(
                                  'span',
                                  {
                                    className: 'hsw-tool-sec-lbl',
                                    children: entry.kind === 'write' ? t('lane.writtenFile') : t('lane.diff')
                                  },
                                  'lbl'
                                ),
                                jsx(LaneCopyBtn, { text: entry.diffText, label: t('lane.copy') }, 'cp')
                              ]
                            },
                            'sh'
                          ),
                          jsx(InlineDiffBlock, { text: entry.diffText }, 'diff')
                        ]
                      },
                      'diff'
                    )
                  : null,
                entry.prettyArgs
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-tool-sec',
                        children: [
                          jsxs(
                            'div',
                            {
                              className: 'hsw-tool-sec-head',
                              children: [
                                jsx('span', { className: 'hsw-tool-sec-lbl', children: entry.kind === 'run' ? t('lane.commandArgs') : t('lane.arguments') }, 'lbl'),
                                jsx(LaneCopyBtn, { text: entry.prettyArgs, label: t('lane.copy') }, 'cp')
                              ]
                            },
                            'sh'
                          ),
                          jsx('pre', { className: 'hsw-tool-pre', children: entry.prettyArgs }, 'pre')
                        ]
                      },
                      'args'
                    )
                  : null,
                entry.stdout
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-tool-sec',
                        children: [
                          jsxs(
                            'div',
                            {
                              className: 'hsw-tool-sec-head',
                              children: [
                                jsx('span', { className: 'hsw-tool-sec-lbl', children: t('lane.stdout') }, 'lbl'),
                                jsx(LaneCopyBtn, { text: entry.stdout, label: t('lane.copy') }, 'cp')
                              ]
                            },
                            'sh'
                          ),
                          jsx('pre', { className: 'hsw-tool-pre', children: entry.stdout }, 'pre')
                        ]
                      },
                      'stdout'
                    )
                  : null,
                entry.stderr
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-tool-sec',
                        children: [
                          jsxs(
                            'div',
                            {
                              className: 'hsw-tool-sec-head',
                              children: [
                                jsx('span', { className: 'hsw-tool-sec-lbl is-err', children: t('lane.stderr') }, 'lbl'),
                                jsx(LaneCopyBtn, { text: entry.stderr, label: t('lane.copy') }, 'cp')
                              ]
                            },
                            'sh'
                          ),
                          jsx('pre', { className: 'hsw-tool-pre is-err', children: entry.stderr }, 'pre')
                        ]
                      },
                      'stderr'
                    )
                  : null,
                !entry.stdout && !entry.stderr && entry.resultText
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-tool-sec',
                        children: [
                          jsxs(
                            'div',
                            {
                              className: 'hsw-tool-sec-head',
                              children: [
                                jsx('span', { className: 'hsw-tool-sec-lbl', children: t('lane.result') }, 'lbl'),
                                jsx(LaneCopyBtn, { text: entry.resultText, label: t('lane.copy') }, 'cp')
                              ]
                            },
                            'sh'
                          ),
                          jsx('pre', { className: 'hsw-tool-pre', children: entry.resultText }, 'pre')
                        ]
                      },
                      'res'
                    )
                  : null
              ]
            },
            'body'
          )
        : null
    ]
  })
})

const ToolRunGroup = memo(function ToolRunGroup({ tools, t, onLayoutSnap }) {
  if (!Array.isArray(tools) || !tools.length) return null
  return jsx('div', {
    className: 'hsw-tool-run',
    children: tools.map(entry => jsx(ToolExecutionCard, { entry, t, onLayoutSnap }, entry.key))
  })
})

const TurnSystemCard = memo(function TurnSystemCard({ entry, t, onLayoutSnap }) {
  const [open, setOpen] = useState(false)
  useSnapOnExpand(open, onLayoutSnap)
  const text = String(entry.text || '')
  return jsxs('div', {
    className: 'hsw-turn-sys',
    children: [
      jsxs(
        'button',
        {
          type: 'button',
          className: 'hsw-turn-sys-head',
          'aria-expanded': open,
          onClick: () => setOpen(v => !v),
          children: [
            jsx(CaretIcon, { open }, 'c'),
            jsx('span', { className: 'hsw-chip', children: t('lane.systemNote') }, 'tag'),
            jsx('span', { className: 'hsw-ellipsis hsw-dim', children: text.replace(/\s+/g, ' ').slice(0, 96) }, 'pv')
          ]
        },
        'h'
      ),
      open ? jsx('pre', { className: 'hsw-tool-pre', children: text }, 'b') : null
    ]
  })
})

const TurnUserCard = memo(function TurnUserCard({ entry, t, onLayoutSnap }) {
  const [open, setOpen] = useState(false)
  useSnapOnExpand(open, onLayoutSnap)
  const text = String(entry.text || '').trim()
  const long = text.length > 520 || text.split('\n').length > 8
  const shown = long && !open ? `${text.split('\n').slice(0, 6).join('\n').slice(0, 420)}…` : text
  return jsxs('div', {
    className: 'hsw-turn-user',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-turn-user-meta',
          children: [
            jsx('span', { className: 'hsw-turn-user-tag', children: t('lane.instruction') }, 'tag'),
            entry.ts ? jsx('span', { className: 'hsw-mono hsw-dim', children: clockOf(entry.ts) }, 'tm') : null,
            long
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link',
                    onClick: () => setOpen(v => !v),
                    children: t(open ? 'lane.collapse' : 'lane.expand')
                  },
                  'more'
                )
              : null
          ]
        },
        'meta'
      ),
      jsx('div', { className: 'hsw-turn-user-body', children: jsx(LaneProse, { text: shown }) }, 'body')
    ]
  })
})

const TurnProseCard = memo(function TurnProseCard({ entry, t }) {
  return jsxs('div', {
    className: cn('hsw-turn-prose', entry.streaming && 'is-streaming'),
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-turn-prose-body',
          children: [
            jsx(LaneProse, { text: entry.text, streaming: Boolean(entry.streaming) }, 'md'),
            entry.streaming ? jsx('span', { className: 'hsw-dither-dot is-inline', 'aria-hidden': 'true' }, 'cur') : null
          ]
        },
        'body'
      ),
      !entry.streaming && (entry.ts || entry.text)
        ? jsxs(
            'div',
            {
              className: 'hsw-turn-prose-meta',
              children: [
                entry.ts ? jsx('span', { className: 'hsw-mono hsw-dim', children: clockOf(entry.ts) }, 'ts') : null,
                jsx(LaneCopyBtn, { text: entry.text, label: t('lane.copy') }, 'cp')
              ]
            },
            'meta'
          )
        : null
    ]
  })
})

const TurnCommentaryCard = memo(function TurnCommentaryCard({ entry, t, onLayoutSnap }) {
  const [open, setOpen] = useState(false)
  useSnapOnExpand(open, onLayoutSnap)
  const text = String(entry.text || '').trim()
  const preview = text ? text.replace(/\s+/g, ' ').slice(0, 110) : ''

  return jsxs('div', {
    className: cn('hsw-commentary', open && 'is-open'),
    children: [
      jsxs(
        'button',
        {
          type: 'button',
          className: 'hsw-commentary-head',
          'aria-expanded': open,
          onClick: () => setOpen(v => !v),
          children: [
            jsx(CaretIcon, { open, className: 'hsw-thinking-caret' }, 'caret'),
            jsx('span', { className: 'hsw-commentary-tag', children: t('lane.commentary') }, 'tag'),
            !open && preview ? jsx('span', { className: 'hsw-commentary-preview', children: preview }, 'pv') : null,
            entry.ts ? jsx('span', { className: 'hsw-mono hsw-dim hsw-commentary-ts', children: clockOf(entry.ts) }, 'ts') : null
          ]
        },
        'head'
      ),
      open && text
        ? jsxs(
            'div',
            {
              className: 'hsw-commentary-body',
              children: [
                jsx('div', { className: 'hsw-commentary-text', children: jsx(LaneProse, { text, streaming: false }) }, 'txt'),
                jsx('div', { className: 'hsw-thinking-foot', children: jsx(LaneCopyBtn, { text, label: t('lane.copy') }) }, 'foot')
              ]
            },
            'body'
          )
        : null
    ]
  })
})

const makeToolEntry = ({
  key,
  id,
  desc,
  parsedOut = null,
  startedTs = 0,
  durationS = 0,
  running = false,
  ok = true,
  overrideTitle = '',
  overrideEmoji = '',
  overridePreview = '',
  includeOut = true
}) => {
  const title = overrideTitle || desc.title
  const preview = overridePreview ? dedupToolPreview(title, overridePreview) : desc.preview
  const diffText = (includeOut && parsedOut && parsedOut.diff) || desc.diffText || ''
  return {
    key,
    id,
    toolName: desc.name,
    title,
    emoji: overrideEmoji || desc.emoji,
    kind: desc.kind,
    preview,
    prettyArgs: desc.prettyArgs || '',
    diffText,
    writeLines: desc.writeLines || 0,
    startedTs,
    durationS,
    running,
    ok: includeOut && parsedOut ? parsedOut.ok : ok,
    exitCode: includeOut && parsedOut ? parsedOut.exitCode : null,
    stdout: includeOut && parsedOut ? parsedOut.stdout : '',
    stderr: includeOut && parsedOut ? parsedOut.stderr : '',
    resultText: includeOut && parsedOut ? parsedOut.text : ''
  }
}

const normToolSig = (toolName, preview) => {
  const n = String(toolName || '').toLowerCase().trim()
  const p = String(preview || '').replace(/\s+/g, ' ').trim().toLowerCase().slice(0, 96)
  return `${n}|${p}`
}

function buildLiveTurnEntries(rawItems, liveStream, member, showTools, showThinking) {
  const sorted = Array.isArray(rawItems)
    ? rawItems.slice().sort((a, b) => (Number(a && a.id) || 0) - (Number(b && b.id) || 0))
    : []

  const toolResultById = new Map()
  const pairedToolRows = new Set()
  for (const row of sorted) {
    if (!row || row.role !== 'tool') continue
    const tcid = String(row.tool_call_id || '').trim()
    if (tcid) toolResultById.set(tcid, row)
  }

  const entries = []
  const persistedToolIds = new Set()
  const persistedTailTools = []
  let latestPersistedToolTs = 0
  let pendingTools = []
  const recordPersistedTool = item => {
    pendingTools.push(item)
    persistedTailTools.push(item)
    if (persistedTailTools.length > 24) persistedTailTools.shift()
    const ts = Number(item.startedTs) || 0
    if (ts > latestPersistedToolTs) latestPersistedToolTs = ts
  }
  const flushToolRun = tag => {
    if (!pendingTools.length) return
    entries.push({ type: 'tool_run', key: `tr-${tag}`, tools: pendingTools })
    pendingTools = []
  }

  for (const row of sorted) {
    if (!row) continue
    const rid = String(row.id || entries.length)
    const role = String(row.role || '').toLowerCase()

    if (role === 'system') {
      flushToolRun(`pre-${rid}`)
      const sysTxt = String(row.content || row.text || '').trim()
      if (sysTxt) entries.push({ type: 'system', key: `sys-${rid}`, text: sysTxt, ts: row.ts })
      continue
    }

    if (role === 'user') {
      flushToolRun(`pre-${rid}`)
      const uTxt = String(row.content || row.text || '').trim()
      if (uTxt) entries.push({ type: 'user', key: `usr-${rid}`, text: uTxt, ts: row.ts })
      continue
    }

    if (role === 'assistant') {
      const thinkTxt = String(row.reasoning || row.reasoning_content || '').trim()
      if (thinkTxt && showThinking) {
        flushToolRun(`pre-th-${rid}`)
        entries.push({
          type: 'thinking',
          key: `th-${rid}`,
          text: thinkTxt,
          startedTs: Number(row.ts) || 0,
          streaming: false
        })
      }

      const rawCalls = Array.isArray(row.tool_calls) ? row.tool_calls : []
      const proseTxt = String(row.content || '').trim()
      const isCommentary = Boolean(row.is_commentary || (rawCalls.length > 0 && row.finish_reason !== 'stop'))
      if (proseTxt && rawCalls.length > 0) {
        flushToolRun(`pre-cm-${rid}`)
        entries.push({ type: 'commentary', key: `cm-${rid}`, text: proseTxt, ts: row.ts, streaming: false })
      }
      if (rawCalls.length && showTools) {
        const labelMap = row.tool_call_labels && typeof row.tool_call_labels === 'object' ? row.tool_call_labels : null
        rawCalls.forEach((tc, idx) => {
          if (!tc || typeof tc !== 'object') return
          const tcid = String(tc.id || '').trim()
          const fn = tc.function && typeof tc.function === 'object' ? tc.function : tc
          const tName = String(fn.name || tc.name || row.tool_name || 'tool')
          const tArgs = fn.arguments !== undefined ? fn.arguments : tc.arguments
          const matchedRes = tcid ? toolResultById.get(tcid) : null
          if (matchedRes) {
            pairedToolRows.add(matchedRes.id)
          }
          if (tcid) persistedToolIds.add(tcid)
          const rawLabelEntry = labelMap ? (Array.isArray(labelMap) ? labelMap[idx] : labelMap[tcid] || labelMap[tName]) : null
          const outParsed = matchedRes ? parseToolOutput(matchedRes.content || matchedRes.text) : null
          const parsedBridge = tName === 'tool_call' ? parseJsonSafe(tArgs) : null
          const innerCalls =
            parsedBridge && Array.isArray(parsedBridge.calls) && parsedBridge.calls.length > 0 ? parsedBridge.calls : null
          if (innerCalls) {
            const labelList = Array.isArray(rawLabelEntry)
              ? rawLabelEntry
              : rawLabelEntry && typeof rawLabelEntry === 'object'
                ? [rawLabelEntry]
                : []
            innerCalls.forEach((inner, cIdx) => {
              const iObj = inner && typeof inner === 'object' ? inner : {}
              const iFn = iObj.function && typeof iObj.function === 'object' ? iObj.function : iObj
              const iName = String(iFn.name || iObj.name || tName)
              const iArgs = iFn.arguments !== undefined ? iFn.arguments : iObj.arguments !== undefined ? iObj.arguments : iObj
              const iLbl = labelList[cIdx] || (cIdx === 0 ? labelList[0] : null)
              const desc = describeToolCall(iName, iArgs, iLbl)
              const isLastInner = cIdx === innerCalls.length - 1
              recordPersistedTool(
                makeToolEntry({
                  key: `tc-${rid}-${tcid || idx}-${cIdx}`,
                  id: cIdx === 0 ? tcid || `${rid}-${idx}` : `${tcid || `${rid}-${idx}`}-${cIdx}`,
                  desc,
                  parsedOut: outParsed,
                  startedTs: Number(row.ts) || 0,
                  includeOut: isLastInner
                })
              )
            })
            return
          }
          const desc = describeToolCall(tName, tArgs, rawLabelEntry)
          recordPersistedTool(
            makeToolEntry({
              key: `tc-${rid}-${tcid || idx}`,
              id: tcid || `${rid}-${idx}`,
              desc,
              parsedOut: outParsed,
              startedTs: Number(row.ts) || 0
            })
          )
        })
      } else if (rawCalls.length) {
        for (const tc of rawCalls) {
          if (tc && tc.id) {
            persistedToolIds.add(String(tc.id))
            const mr = toolResultById.get(String(tc.id))
            if (mr) pairedToolRows.add(mr.id)
          }
        }
      }

      if (proseTxt && rawCalls.length === 0) {
        flushToolRun(`pre-pr-${rid}`)
        entries.push({
          type: isCommentary ? 'commentary' : 'prose',
          key: `${isCommentary ? 'cm' : 'pr'}-${rid}`,
          text: proseTxt,
          ts: row.ts,
          streaming: false
        })
      }
      continue
    }

    if (role === 'tool') {
      if (pairedToolRows.has(row.id) || !showTools) continue
      const tcid = String(row.tool_call_id || '').trim()
      if (tcid) persistedToolIds.add(tcid)
      const desc = describeToolCall(row.tool_name || row.tool || 'tool', null, row.tool_call_labels)
      const outParsed = parseToolOutput(row.content || row.text)
      recordPersistedTool(
        makeToolEntry({
          key: `to-${rid}`,
          id: String(row.tool_call_id || rid),
          desc,
          parsedOut: outParsed,
          startedTs: Number(row.ts) || 0
        })
      )
    }
  }
  flushToolRun('settled-end')

  const persistedToolSigs = new Set()
  for (const pt of persistedTailTools) {
    persistedToolSigs.add(normToolSig(pt.toolName, pt.preview))
    persistedToolSigs.add(normToolSig(pt.title, pt.preview))
  }

  const retired = isRetiredMember(member)
  const working = !retired && isWorkingState(member.display_state || member.state)
  const liveAct = working && member.live_activity && member.live_activity.label ? member.live_activity : null
  const streamPhase = String((liveStream && liveStream.phase) || '').toLowerCase()
  const streamSettled = streamPhase === 'settled'
  const streamAlive = !retired && Boolean(liveStream && (working || (streamPhase && streamPhase !== 'idle')))

  if (streamAlive && liveStream) {
    const turnStart = Number(liveStream.turn_started_ts) || 0
    const isPersistedTailDup = text => {
      const norm = String(text || '').replace(/\s+/g, ' ').trim()
      if (!norm) return false
      for (let i = sorted.length - 1; i >= Math.max(0, sorted.length - 6); i--) {
        const r = sorted[i]
        if (!r || String(r.role || '').toLowerCase() !== 'assistant') continue
        const rowTs = Number(r.ts) || 0
        if (turnStart > 0 && rowTs > 0 && rowTs + 2.0 < turnStart) continue
        const rProse = String(r.content || '').replace(/\s+/g, ' ').trim()
        const rThink = String(r.reasoning || r.reasoning_content || '').replace(/\s+/g, ' ').trim()
        if (
          (rProse && (rProse === norm || rProse.endsWith(norm) || (norm.length >= 24 && rProse.includes(norm)))) ||
          (rThink && (rThink === norm || rThink.endsWith(norm) || (norm.length >= 24 && rThink.includes(norm))))
        ) {
          return true
        }
      }
      return false
    }
    const liveThink = String(liveStream.thinking_text || '').trim()
    const draftTxt = String(liveStream.assistant_draft || '')
    const hasDraft = Boolean(draftTxt.trim()) && !isPersistedTailDup(draftTxt)
    const isThinkingActive = !streamSettled && streamPhase === 'thinking'
    const hasThinkingEntry = Boolean(showThinking && (liveThink || isThinkingActive) && !isPersistedTailDup(liveThink))

    const finishedRecentTools = []
    const activeTools = []
    const activeList = Object.values((liveStream && liveStream.active_tools) || {})
    const activeIdSet = new Set()
    const activeSigSet = new Set()
    if (showTools) {
      for (const at of activeList) {
        if (!at) continue
        const tid = String(at.tool_call_id || '').trim()
        const desc = describeToolCall(at.tool_name || 'tool', at.args || at.arguments || null, at.label)
        const item = makeToolEntry({
          key: `lat-${tid || at.started_ts || activeTools.length}`,
          id: tid,
          desc,
          startedTs: Number(at.started_ts) || (liveAct && liveAct.since_ts) || 0,
          running: true,
          ok: true,
          overrideTitle: at.label || desc.title,
          overrideEmoji: at.emoji || desc.emoji,
          overridePreview: at.args_preview || desc.preview,
          includeOut: false
        })
        if (tid) activeIdSet.add(tid)
        activeSigSet.add(normToolSig(item.toolName, item.preview))
        activeTools.push(item)
      }
      if (!activeList.length && liveAct && String(liveAct.kind || '').toLowerCase() !== 'think') {
        const preview = dedupToolPreview(liveAct.label, liveAct.detail)
        activeTools.push({
          key: `lact-${liveAct.since_ts || liveAct.label}`,
          id: `lact-${liveAct.label}`,
          toolName: liveAct.label,
          title: liveAct.label,
          emoji: '',
          kind: String(liveAct.kind || 'run').toLowerCase(),
          preview,
          prettyArgs: '',
          diffText: '',
          writeLines: 0,
          startedTs: Number(liveAct.since_ts) || 0,
          durationS: 0,
          running: true,
          ok: true,
          exitCode: null,
          stdout: '',
          stderr: '',
          resultText: ''
        })
      }

      const recentList = Array.isArray(liveStream.recent_tools) ? liveStream.recent_tools : []
      const seenRecentKeys = new Set()
      for (const rt of recentList) {
        if (!rt) continue
        const tid = String(rt.tool_call_id || '').trim()
        if (tid && (persistedToolIds.has(tid) || activeIdSet.has(tid))) continue
        const desc = describeToolCall(rt.tool_name || 'tool', rt.args || rt.arguments || null, rt.label)
        const title = rt.label || desc.title
        const preview = dedupToolPreview(title, rt.args_preview || desc.preview)
        const sigA = normToolSig(desc.name, preview)
        const sigB = normToolSig(title, preview)
        const rtTs = Number(rt.started_ts) || 0
        if (activeSigSet.has(sigA)) continue
        if (
          (persistedToolSigs.has(sigA) || persistedToolSigs.has(sigB)) &&
          (!tid || persistedToolIds.size === 0 || (rtTs > 0 && latestPersistedToolTs > 0 && rtTs <= latestPersistedToolTs + 1.5))
        ) {
          continue
        }
        const dedupK = tid || `${sigA}|${Math.round(rtTs)}`
        if (seenRecentKeys.has(dedupK)) continue
        seenRecentKeys.add(dedupK)
        finishedRecentTools.push(
          makeToolEntry({
            key: `lrt-${tid || rt.started_ts || finishedRecentTools.length}`,
            id: tid,
            desc,
            startedTs: rtTs,
            durationS: Number(rt.duration_s) || 0,
            running: false,
            ok: rt.ok !== false,
            overrideTitle: title,
            overrideEmoji: rt.emoji || desc.emoji,
            overridePreview: rt.args_preview || desc.preview,
            includeOut: false
          })
        )
      }
      finishedRecentTools.sort((a, b) => (Number(a.startedTs) || 0) - (Number(b.startedTs) || 0))
    }

    const isToolsActive = !streamSettled && (activeTools.length > 0 || streamPhase === 'tool_running' || streamPhase === 'awaiting_tool')
    const thinkEntry = hasThinkingEntry
      ? {
          type: 'thinking',
          key: `live-th-${liveStream.turn_started_ts || liveStream.thinking_started_ts || 'cur'}`,
          text: liveThink,
          startedTs: Number(liveStream.thinking_started_ts || liveStream.turn_started_ts) || 0,
          streaming: isThinkingActive || (!streamSettled && !hasDraft && !activeTools.length)
        }
      : null

    // Chronological: older completed live-turn tools come FIRST; active Thinking/tool/prose sit at the VERY BOTTOM
    if (showTools && finishedRecentTools.length) {
      entries.push({ type: 'tool_run', key: 'tr-live-recent', tools: finishedRecentTools })
    }
    if (isThinkingActive) {
      if (showTools && activeTools.length) {
        entries.push({ type: 'tool_run', key: 'tr-live-active', tools: activeTools })
      }
      if (thinkEntry) entries.push(thinkEntry)
    } else {
      if (thinkEntry) entries.push(thinkEntry)
      if (hasDraft && isToolsActive) {
        entries.push({
          type: 'commentary',
          key: `live-cm-${liveStream.turn_started_ts || 'cur'}`,
          text: draftTxt,
          ts: 0,
          streaming: false
        })
      }
      if (showTools && activeTools.length) {
        entries.push({ type: 'tool_run', key: 'tr-live-active', tools: activeTools })
      }
      if (hasDraft && !isToolsActive) {
        entries.push({
          type: 'prose',
          key: `live-pr-${liveStream.turn_started_ts || 'cur'}`,
          text: draftTxt,
          ts: 0,
          streaming: !streamSettled
        })
      }
    }
  } else if (working && liveAct && showTools && String(liveAct.kind || '').toLowerCase() !== 'think') {
    entries.push({
      type: 'tool_run',
      key: 'tr-act-only',
      tools: [
        {
          key: `lact-${liveAct.since_ts || liveAct.label}`,
          id: `lact-${liveAct.label}`,
          toolName: liveAct.label,
          title: liveAct.label,
          emoji: '',
          kind: String(liveAct.kind || 'run').toLowerCase(),
          preview: String(liveAct.detail || ''),
          prettyArgs: '',
          diffText: '',
          writeLines: 0,
          startedTs: Number(liveAct.since_ts) || 0,
          durationS: 0,
          running: true,
          ok: true,
          exitCode: null,
          stdout: '',
          stderr: '',
          resultText: ''
        }
      ]
    })
  }

  return entries
}

function LaneSay({ t, ctx, viewer, scopeId, member, closed, onMutate, onTranscriptMutate }) {
  const [text, setText] = useState('')
  const [state, setState] = useState('')
  const name = label(member)
  const retired = isRetiredMember(member)
  const parked = !retired && !closed && (isParkedState(member.state) || String(member.state || '').toLowerCase() === 'error')

  const send = useCallback(async () => {
    const body = text.trim()
    if (!body || !viewer || closed || retired) return
    setState(parked ? 'waking' : 'sending')
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: scopeId || '',
          to: member.session || name,
          action: parked ? 'wake' : 'say',
          wake: true,
          kind: 'steer',
          body
        })
      })
      if (out && out.ok) {
        setText('')
        setState(out.woke ? 'woke' : 'sent')
        if (onTranscriptMutate) onTranscriptMutate()
        if (onMutate) onMutate()
      } else {
        setState(String((out && out.error) || t('say.failed')))
      }
    } catch (err) {
      setState(String(err && err.message ? err.message : t('say.failed')))
    }
  }, [ctx, viewer, scopeId, member, name, text, parked, closed, retired, onMutate, onTranscriptMutate, t])

  if (closed || retired) {
    return jsx('div', {
      className: 'hsw-say is-archived',
      children: jsx('span', {
        className: 'hsw-say-archived',
        children: retired ? t('say.retiredNote', name) : t('say.closedNote')
      })
    })
  }

  const statusText =
    state === 'waking'
      ? t('say.waking', name)
      : state === 'woke'
        ? t('say.woke')
        : state === 'sent'
          ? t('say.sent')
          : state

  return jsxs('div', {
    className: 'hsw-say',
    children: [
      jsx(
        'input',
        {
          className: 'hsw-say-input',
          value: text,
          placeholder: parked ? t('say.wakePlaceholder', name) : t('say.steerPlaceholder', name),
          'aria-label': parked ? t('say.wakePlaceholder', name) : t('say.steerPlaceholder', name),
          onChange: event => {
            setText(event.target.value)
            if (state && state !== 'sending' && state !== 'waking') setState('')
          },
          onKeyDown: event => {
            if (event.key === 'Enter' && !event.shiftKey) {
              event.preventDefault()
              send()
            }
          }
        },
        'input'
      ),
      jsx(
        'button',
        {
          type: 'button',
          className: cn('hsw-say-send', parked && 'is-wake'),
          onClick: send,
          disabled: state === 'sending' || state === 'waking' || !text.trim(),
          children: parked ? t('say.wakeSend') : t('say.steer')
        },
        'send'
      ),
      statusText ? jsx('span', { className: 'hsw-say-state', children: statusText }, 'state') : null
    ]
  })
}

export function LaneDetail({
  t,
  ctx,
  viewer,
  scopeId,
  member,
  telemetry,
  closed,
  isRootOwner,
  boardMessages = [],
  allMembers = [],
  artifacts = [],
  wsLive = false,
  showBack = true,
  onSelectScope = null,
  onBack,
  onAsk,
  onOpenSession,
  onMutate
}) {
  const [unitBusy, setUnitBusy] = useState('')
  const [unitHint, setUnitHint] = useState('')
  const [tasksExpanded, setTasksExpanded] = useState(false)
  const [artifactsOpen, setArtifactsOpen] = useState(false)
  const [viewMode, setViewMode] = useState('session')
  const [showTools, setShowTools] = useState(true)
  const [showThinking, setShowThinking] = useState(true)
  const [expandedBoardSeqs, setExpandedBoardSeqs] = useState({})
  const [pinnedBottom, setPinnedBottom] = useState(true)
  const [unseenCount, setUnseenCount] = useState(0)

  const laneBodyRef = useRef(null)
  const laneContentRef = useRef(null)
  const laneSentinelRef = useRef(null)
  const nearBottomRef = useRef(true)
  const prevMemberRef = useRef(member.session || '')
  const prevViewModeRef = useRef(viewMode)
  const prevCountRef = useRef(0)
  const prevScrollTopRef = useRef(0)
  const scrollRestoreRef = useRef(null)
  const didMountSnapRef = useRef(false)
  const lastSnapHRef = useRef(0)

  const effectiveScopeId = member.scope_id || (scopeId === 'all' ? '' : scopeId || '')
  const tipSessionId = member.tip_session_id || ''
  const { query: q, loadOlder, loadingOlder } = useLane(ctx, viewer, member.session, effectiveScopeId, tipSessionId, true, wsLive)
  const hasMoreOlder = Boolean(q.data && q.data.has_more_older)
  const name = (q.data || {}).name || label(member)
  const tel = telemetry || member.telemetry || {}
  const avatarRole = normalizeAvatarRole(member.avatar_role, member.role_profile || member.kind, name)
  const retired = isRetiredMember(member)
  const rawStateLower = String(member.display_state || member.state || '').toLowerCase()
  const paused = !retired && (rawStateLower === 'paused' || rawStateLower === 'frozen')
  const working = !retired && isWorkingState(member.display_state || member.state)
  const liveStream = useMemberLiveStream(member.session, tipSessionId, (q.data || {}).live_stream || member.live_stream)
  const liveAct = working && member.live_activity && member.live_activity.label ? member.live_activity : null
  const claims = member.active_claims || []
  const modelName = shortModel(member.model)
  const taskHistory = Array.isArray(member.task_history) ? member.task_history : []
  const tasksTotal = Number(member.tasks_total ?? taskHistory.length) || 0
  const tasksDone = Number(member.tasks_done ?? taskHistory.filter(x => x.status === 'done').length) || 0
  const apiError = q.data && q.data.ok === false ? String(q.data.error || t('lane.errorHint')) : ''
  const laneCalls = Number(tel.tool_calls || tel.calls) || 0
  const laneTokens = Number(tel.proc || tel.tokens) || 0
  const callsOrigin = useZeroOrigin(laneCalls)
  const tokOrigin = useZeroOrigin(laneTokens)
  const waitClean = cleanHandle(member.waiting_on_label)

  const memberArtifacts = useMemo(() => {
    const list = Array.isArray(artifacts) ? artifacts : []
    const sid = String(member.session || '')
    const nm = String(name || '').toLowerCase()
    return list
      .filter(a => {
        if (!a) return false
        const ps = String(a.producer_session || a.session || '')
        const pl = String(a.producer_label || a.producer || '').toLowerCase()
        if (sid && ps && ps === sid) return true
        if (nm && pl && pl === nm) return true
        return false
      })
      .map(a => ({ ...a, artifact_id: a.artifact_id || a.id, kind: a.kind || a.type }))
  }, [artifacts, member.session, name])

  const sessionEntries = useMemo(
    () => buildLiveTurnEntries((q.data || {}).items || [], liveStream, member, showTools, showThinking),
    [q.data, liveStream, member, showTools, showThinking]
  )

  const memberBySession = useMemo(() => {
    const map = new Map()
    for (const mm of allMembers || []) if (mm && mm.session) map.set(String(mm.session), mm)
    return map
  }, [allMembers])

  const memberBoardPosts = useMemo(() => {
    const list = Array.isArray(boardMessages) ? boardMessages : []
    const sid = String(member.session || '')
    const tip = String(member.tip_session_id || '')
    const handleRe = name ? new RegExp(`@${name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\b`, 'i') : null
    return list
      .filter(m => {
        if (!m) return false
        if (sid && (m.sender_session === sid || m.to_session === sid || m.sender_canonical === sid || m.to_canonical === sid)) return true
        if (tip && (m.sender_session === tip || m.to_session === tip)) return true
        if (name && (String(m.sender || '').toLowerCase() === name.toLowerCase() || String(m.to_label || '').toLowerCase() === name.toLowerCase())) {
          return true
        }
        return Boolean(handleRe && handleRe.test(String(m.body || '')))
      })
      .slice()
      .sort((a, b) => (Number(a.board_seq ?? a.seq ?? a.db_id) || 0) - (Number(b.board_seq ?? b.seq ?? b.db_id) || 0))
  }, [boardMessages, member.session, member.tip_session_id, name])

  const laneCommitSig = `${member.session || ''}:${member.last_seq || 0}:${laneCalls}`
  const laneActSig = `${(member.live_activity && member.live_activity.since_ts) || 0}:${(member.live_activity && member.live_activity.label) || ''}`
  const prevLaneVerRef = useRef({ commit: laneCommitSig, act: laneActSig })
  useEffect(() => {
    const prev = prevLaneVerRef.current
    const commitChanged = prev.commit !== laneCommitSig
    const actChanged = prev.act !== laneActSig
    prevLaneVerRef.current = { commit: laneCommitSig, act: laneActSig }
    if ((commitChanged || (!wsLive && actChanged)) && typeof q.refetch === 'function') {
      q.refetch()
    }
  }, [laneCommitSig, laneActSig, wsLive, q])

  const triggerLoadOlder = useCallback(() => {
    const el = laneBodyRef.current
    if (!el || viewMode !== 'session' || loadingOlder || !hasMoreOlder) return
    scrollRestoreRef.current = { prevH: el.scrollHeight, prevT: el.scrollTop, prevCount: sessionEntries.length, started: false }
    loadOlder()
  }, [viewMode, loadingOlder, hasMoreOlder, sessionEntries.length, loadOlder])

  const txHydrated = viewMode === 'board' ? memberBoardPosts.length > 0 : Boolean(q.data && q.data.ok !== false)

  const handleScroll = useCallback(() => {
    const el = laneBodyRef.current
    if (!el) return
    const curTop = el.scrollTop
    const prevTop = prevScrollTopRef.current
    prevScrollTopRef.current = curTop
    const scrolledUp = prevTop - curTop > 4
    const distFromBottom = el.scrollHeight - curTop - el.clientHeight
    const near = distFromBottom <= 36 && !scrolledUp
    if (near !== nearBottomRef.current) {
      nearBottomRef.current = near
      setPinnedBottom(near)
      if (near) setUnseenCount(0)
    }
    if (
      didMountSnapRef.current &&
      txHydrated &&
      (scrolledUp || prevTop > 4) &&
      viewMode === 'session' &&
      curTop <= 32 &&
      hasMoreOlder &&
      !loadingOlder &&
      !scrollRestoreRef.current
    ) {
      scrollRestoreRef.current = { prevH: el.scrollHeight, prevT: curTop, prevCount: sessionEntries.length, started: false }
      loadOlder()
    }
  }, [txHydrated, viewMode, hasMoreOlder, loadingOlder, sessionEntries.length, loadOlder])

  const snapIfPinned = useCallback(() => {
    const el = laneBodyRef.current
    if (!el || scrollRestoreRef.current) return
    if (nearBottomRef.current) {
      snapContainerBottom(el, prevScrollTopRef, lastSnapHRef)
    }
  }, [])

  const scrollToLatest = useCallback(() => {
    const el = laneBodyRef.current
    if (!el) return
    snapContainerBottom(el, prevScrollTopRef, lastSnapHRef)
    nearBottomRef.current = true
    setPinnedBottom(true)
    setUnseenCount(0)
  }, [])

  const activeCount = viewMode === 'board' ? memberBoardPosts.length : sessionEntries.length
  const tailSig =
    viewMode === 'board'
      ? `b:${memberBoardPosts.length}:${memberBoardPosts.length ? memberBoardPosts[memberBoardPosts.length - 1].db_id || memberBoardPosts[memberBoardPosts.length - 1].seq || 0 : 0}`
      : `s:${sessionEntries.length}:${liveStream ? (liveStream.assistant_draft || '').length + ':' + (liveStream.thinking_text || '').length + ':' + Object.keys(liveStream.active_tools || {}).length : 0}`

  useIsomorphicLayoutEffect(() => {
    const el = laneBodyRef.current
    if (!el) return undefined
    const switchedMember = prevMemberRef.current !== (member.session || '')
    const switchedMode = prevViewModeRef.current !== viewMode
    if (switchedMember || switchedMode) {
      prevMemberRef.current = member.session || ''
      prevViewModeRef.current = viewMode
      scrollRestoreRef.current = null
      didMountSnapRef.current = false
      lastSnapHRef.current = 0
      nearBottomRef.current = true
      prevCountRef.current = activeCount
      setPinnedBottom(true)
      setUnseenCount(0)
    }
    const pending = scrollRestoreRef.current
    if (pending && viewMode === 'session') {
      if (loadingOlder) pending.started = true
      if (sessionEntries.length > pending.prevCount) {
        const dh = el.scrollHeight - pending.prevH
        if (dh > 0) {
          el.scrollTop = pending.prevT + dh
          prevScrollTopRef.current = el.scrollTop
          lastSnapHRef.current = el.scrollHeight
        }
        scrollRestoreRef.current = null
      } else if (pending.started && !loadingOlder) {
        scrollRestoreRef.current = null
      }
      return undefined
    }
    if (!pending && txHydrated && (viewMode === 'session' || viewMode === 'board') && (!didMountSnapRef.current || nearBottomRef.current)) {
      snapContainerBottom(el, prevScrollTopRef, lastSnapHRef)
      didMountSnapRef.current = true
      nearBottomRef.current = true
    }
    return undefined
  }, [member.session, sessionEntries.length, loadingOlder, viewMode, txHydrated, activeCount, tailSig, expandedBoardSeqs])

  useEffect(() => {
    if (viewMode !== 'session' && viewMode !== 'board') return undefined
    const deltaItems = Math.max(0, activeCount - prevCountRef.current)
    prevCountRef.current = activeCount

    const el = laneBodyRef.current
    if (!el || scrollRestoreRef.current) return undefined
    if (!didMountSnapRef.current || nearBottomRef.current) {
      const snap = () => {
        const curEl = laneBodyRef.current
        if (!curEl || scrollRestoreRef.current) return
        snapContainerBottom(curEl, prevScrollTopRef, lastSnapHRef)
        if (txHydrated) didMountSnapRef.current = true
      }
      if (typeof requestAnimationFrame === 'function') {
        const id = requestAnimationFrame(snap)
        return () => typeof cancelAnimationFrame === 'function' && cancelAnimationFrame(id)
      }
      snap()
    } else if (deltaItems > 0) {
      setUnseenCount(c => c + deltaItems)
    }
    return undefined
  }, [member.session, viewMode, tailSig, activeCount, txHydrated])

  useEffect(() => {
    if ((viewMode !== 'session' && viewMode !== 'board') || typeof ResizeObserver === 'undefined') return undefined
    const root = laneBodyRef.current
    const content = laneContentRef.current
    if (!root || !content) return undefined
    const ro = new ResizeObserver(() => {
      if (scrollRestoreRef.current) return
      if (nearBottomRef.current || (!didMountSnapRef.current && txHydrated)) {
        snapContainerBottom(root, prevScrollTopRef, lastSnapHRef)
        if (txHydrated) didMountSnapRef.current = true
      }
    })
    ro.observe(content)
    return () => ro.disconnect()
  }, [viewMode, member.session, txHydrated])

  useEffect(() => {
    if ((viewMode !== 'session' && viewMode !== 'board') || typeof IntersectionObserver === 'undefined') return undefined
    const root = laneBodyRef.current
    const sentinel = laneSentinelRef.current
    if (!root || !sentinel) return undefined
    const io = new IntersectionObserver(
      entries => {
        const hit = entries[0]
        if (!hit || scrollRestoreRef.current || !didMountSnapRef.current) return
        handleStickySentinel(hit, root, nearBottomRef, prevScrollTopRef, lastSnapHRef, setPinnedBottom, setUnseenCount)
      },
      { root, threshold: 0.05 }
    )
    io.observe(sentinel)
    return () => io.disconnect()
  }, [viewMode, member.session, txHydrated, activeCount > 0])

  const handleUnitAction = useCallback(
    async action => {
      if (unitBusy || retired || closed || isRootOwner || !viewer) return
      setUnitBusy(action)
      setUnitHint('')
      try {
        const out = await ctx.rest('/say', {
          method: 'POST',
          body: withStoredSessionBody(viewer, { viewer, scope_id: effectiveScopeId, to: member.session || name, action })
        })
        if (out && out.ok) {
          setUnitHint(action === 'pause' ? t('lane.pausedAck') : action === 'resume' ? t('lane.resumedAck') : action === 'nudge' ? t('lane.nudgedAck') : '')
          if (typeof q.refetch === 'function') q.refetch()
          if (onMutate) onMutate()
        }
      } finally {
        setUnitBusy('')
      }
    },
    [unitBusy, retired, closed, isRootOwner, viewer, ctx, effectiveScopeId, member, name, q, onMutate, t]
  )

  return jsxs('section', {
    className: 'hsw-drawer',
    'aria-label': name,
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-drawer-head',
          children: [
            showBack
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-back-btn',
                    onClick: onBack,
                    'aria-label': t('lane.back'),
                    title: t('lane.back'),
                    children: `‹ ${t('members.back')}`
                  },
                  'back'
                )
              : null,
            jsx(
              RoleAvatar,
              {
                role: avatarRole,
                size: 58,
                retired,
                state: member.display_state || member.state || '',
                phase: (liveStream && liveStream.phase) || '',
                activityKind: (liveAct && liveAct.kind) || '',
                seed: member.session || name
              },
              'av'
            ),
            jsxs(
              'div',
              {
                className: 'hsw-drawer-ident',
                children: [
                  jsxs(
                    'div',
                    {
                      className: 'hsw-drawer-title-row',
                      children: [
                        jsx('span', { className: 'hsw-lane-name', children: `@${name}` }, 'nm'),
                        jsx(StateDot, { m: member }, 'dot'),
                        jsx('span', { className: 'hsw-muted', children: stateWord(t, member) }, 'st'),
                        waitClean
                          ? jsx('span', { className: 'hsw-handoff-chip', children: t('overview.waitingOn', waitClean) }, 'wo')
                          : null
                      ]
                    },
                    'trow'
                  ),
                  liveAct
                    ? jsx(LiveActivityPill, { activity: liveAct, working: true }, 'act')
                    : member.objective || (q.data || {}).goal
                      ? jsx('div', { className: 'hsw-drawer-obj', children: member.objective || (q.data || {}).goal }, 'obj')
                      : null
                ]
              },
              'ident'
            ),
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            modelName || laneCalls || laneTokens
              ? jsxs(
                  'div',
                  {
                    className: 'hsw-drawer-meta',
                    children: [
                      modelName ? jsx('span', { className: 'hsw-mono hsw-dim', children: modelName }, 'mdl') : null,
                      laneCalls
                        ? jsx(
                            AbsorbMetric,
                            {
                              rawValue: laneCalls,
                              format: v => t('panel.callsCompact', num(Math.round(v))),
                              deltaFormat: d => num(Math.round(d)),
                              tone: 'muted',
                              gainTone: 'tools',
                              placement: 'below',
                              animateFrom: callsOrigin,
                              metricKey: `lane:${member.session || name}:calls`,
                              title: t('panel.callsTitle'),
                              className: 'hsw-mono hsw-muted'
                            },
                            'calls'
                          )
                        : null,
                      laneTokens
                        ? jsx(
                            AbsorbMetric,
                            {
                              rawValue: laneTokens,
                              format: v => t('panel.tokensCompact', num(Math.round(v))),
                              deltaFormat: d => num(Math.round(d)),
                              tone: 'muted',
                              gainTone: 'tokens',
                              placement: 'below',
                              animateFrom: tokOrigin,
                              metricKey: `lane:${member.session || name}:tok`,
                              title: t('foot.tokensTitle'),
                              className: 'hsw-mono hsw-muted'
                            },
                            'tok'
                          )
                        : null
                    ]
                  },
                  'meta'
                )
              : null,
            jsxs(
              'div',
              {
                className: 'hsw-drawer-actions',
                children: [
                  unitHint ? jsx('span', { className: 'hsw-unit-feedback', children: unitHint }, 'ufb') : null,
                  !closed && !retired && !isRootOwner
                    ? jsxs(
                        'div',
                        {
                          className: 'hsw-unit-controls',
                          children: [
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-unit-btn',
                                disabled: Boolean(unitBusy),
                                onClick: () => handleUnitAction('nudge'),
                                title: t('lane.nudgeHint'),
                                children: t('lane.nudge')
                              },
                              'nudge'
                            ),
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: cn('hsw-unit-btn', paused && 'is-resume'),
                                disabled: Boolean(unitBusy),
                                onClick: () => handleUnitAction(paused ? 'resume' : 'pause'),
                                title: paused ? t('lane.resumeHint') : t('lane.pauseHint'),
                                children: paused ? t('lane.resume') : t('lane.pause')
                              },
                              'pause-res'
                            ),
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-retire-btn',
                                disabled: Boolean(unitBusy),
                                onClick: () => handleUnitAction('retire'),
                                title: t('lane.retireHint'),
                                children: t('lane.retire')
                              },
                              'retire'
                            )
                          ]
                        },
                        'u-ctrl'
                      )
                    : null,
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-icon-btn',
                      onClick: () => onAsk(member),
                      title: t('lane.ask'),
                      'aria-label': t('lane.ask'),
                      children: '@'
                    },
                    'ask'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-icon-btn',
                      onClick: () => onOpenSession(member),
                      title: t('lane.open'),
                      'aria-label': t('lane.open'),
                      children: '↗'
                    },
                    'open'
                  )
                ]
              },
              'actions'
            )
          ]
        },
        'head'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-lane-bar',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-seg',
                role: 'tablist',
                'aria-label': t('lane.viewLabel'),
                children: [
                  jsx(
                    'button',
                    {
                      type: 'button',
                      role: 'tab',
                      'aria-selected': viewMode === 'session',
                      className: cn('hsw-seg-btn', viewMode === 'session' && 'is-on'),
                      onClick: () => setViewMode('session'),
                      children: t('lane.liveSession')
                    },
                    'v-session'
                  ),
                  jsxs(
                    'button',
                    {
                      type: 'button',
                      role: 'tab',
                      'aria-selected': viewMode === 'board',
                      className: cn('hsw-seg-btn', viewMode === 'board' && 'is-on'),
                      onClick: () => setViewMode('board'),
                      children: [
                        jsx('span', { children: t('lane.boardPosts') }, 'lbl'),
                        memberBoardPosts.length
                          ? jsx(
                              AbsorbMetric,
                              {
                                rawValue: memberBoardPosts.length,
                                format: v => String(Math.round(v)),
                                deltaFormat: d => Math.round(d),
                                tone: 'muted',
                                gainTone: 'posts',
                                placement: 'compact',
                                metricKey: `lane:${member.session || name}:posts`,
                                className: 'hsw-lane-tab-cnt'
                              },
                              'cnt'
                            )
                          : null
                      ]
                    },
                    'v-board'
                  )
                ]
              },
              'seg'
            ),
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            viewMode === 'session'
              ? jsxs(
                  'div',
                  {
                    className: 'hsw-lane-toggles',
                    children: [
                      jsx(
                        'button',
                        {
                          type: 'button',
                          className: cn('hsw-filter-pill', showThinking && 'is-on'),
                          'aria-pressed': showThinking,
                          onClick: () => setShowThinking(v => !v),
                          children: t('lane.toggleThinking')
                        },
                        't-think'
                      ),
                      jsx(
                        'button',
                        {
                          type: 'button',
                          className: cn('hsw-filter-pill', showTools && 'is-on'),
                          'aria-pressed': showTools,
                          onClick: () => setShowTools(v => !v),
                          children: t('lane.toggleTools')
                        },
                        't-tools'
                      )
                    ]
                  },
                  'toggles'
                )
              : null
          ]
        },
        'bar'
      ),
      taskHistory.length > 1
        ? jsxs(
            'div',
            {
              className: 'hsw-drawer-tasks',
              children: [
                jsxs(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-drawer-tasks-toggle',
                    'aria-expanded': tasksExpanded,
                    onClick: () => setTasksExpanded(v => !v),
                    children: [
                      jsx(
                        DualAbsorbMetric,
                        {
                          primary: tasksDone,
                          secondary: tasksTotal,
                          format: (d, tot) => t('members.tasksLabel', Math.round(d), Math.round(tot)),
                          tone: 'muted',
                          primaryGainTone: 'activated',
                          secondaryGainTone: 'info',
                          placement: 'compact',
                          metricKey: `lane:${member.session || name}:tasks`,
                          className: 'hsw-section-label-inline'
                        },
                        'lbl'
                      ),
                      jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: tasksExpanded ? '⌄' : '›' }, 'chv')
                    ]
                  },
                  'tgl'
                ),
                tasksExpanded
                  ? jsx(
                      'div',
                      {
                        className: 'hsw-drawer-tasks-list',
                        children: taskHistory.map(th =>
                          jsxs(
                            'span',
                            {
                              className: 'hsw-task-pill',
                              children: [
                                jsx(StateDot, { state: th.status }, 'dot'),
                                jsx('span', { children: th.name || `#${th.step_id}` }, 'nm'),
                                th.attempt > 1 ? jsx('span', { className: 'hsw-mono hsw-dim', children: `×${th.attempt}` }, 'att') : null
                              ]
                            },
                            String(th.step_id)
                          )
                        )
                      },
                      'list'
                    )
                  : null
              ]
            },
            'tasks'
          )
        : null,
      claims.length
        ? jsx(
            'div',
            {
              className: 'hsw-drawer-claims',
              children: claims.map(item =>
                jsxs(
                  'span',
                  {
                    className: 'hsw-lock-pill',
                    children: [
                      jsx('span', { 'aria-hidden': 'true', children: '🔒' }, 'ico'),
                      jsx('span', { className: 'hsw-mono', children: item }, 'it')
                    ]
                  },
                  item
                )
              )
            },
            'claims'
          )
        : null,
      memberArtifacts.length
        ? jsxs(
            'div',
            {
              className: 'hsw-drawer-artifacts',
              children: [
                jsxs(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-drawer-tasks-toggle',
                    'aria-expanded': artifactsOpen,
                    onClick: () => setArtifactsOpen(v => !v),
                    children: [
                      jsx('span', { className: 'hsw-section-label-inline', children: t('attachments.memberArtifacts') }, 'lbl'),
                      jsx('span', { className: 'hsw-mono hsw-dim', children: String(memberArtifacts.length) }, 'cnt'),
                      jsx('span', { className: 'hsw-spacer' }, 'sp'),
                      jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: artifactsOpen ? '⌄' : '›' }, 'chv')
                    ]
                  },
                  'tgl'
                ),
                artifactsOpen
                  ? jsx(AttachmentStrip, { t, ctx, scopeId: effectiveScopeId, attachments: memberArtifacts, maxInitial: 8 }, 'strip')
                  : null
              ]
            },
            'artifacts'
          )
        : null,
      jsx(
        'div',
        {
          className: 'hsw-lane-scroll-wrap',
          children: jsx(
            'div',
            {
              ref: laneBodyRef,
              className: 'hsw-lane-body',
              onScroll: viewMode === 'session' || viewMode === 'board' ? handleScroll : undefined,
              children: jsx(
                'div',
                {
                  ref: laneContentRef,
                  className: 'hsw-lane-content',
                  children:
                    viewMode === 'board'
                      ? memberBoardPosts.length
                        ? [
                            ...memberBoardPosts.map(m => {
                              const senderLabel = resolveSenderLabel(m, memberBySession)
                              const toLabel = resolveToLabel(m, memberBySession)
                              const senderMem = m.sender_session ? memberBySession.get(String(m.sender_session)) : null
                              const seqNum = m.board_seq ?? m.seq
                              return jsx(
                                BoardCard,
                                {
                                  t,
                                  ctx,
                                  scopeId: effectiveScopeId,
                                  m,
                                  senderLabel,
                                  toLabel,
                                  avatarRole: normalizeAvatarRole(
                                    senderMem && senderMem.avatar_role,
                                    senderMem && senderMem.role_profile,
                                    senderLabel
                                  ),
                                  retired: isRetiredMember(senderMem),
                                  isAllView: false,
                                  isHighlighted: false,
                                  isExpanded: Boolean(expandedBoardSeqs[seqNum]),
                                  onSelectScope: onSelectScope || (() => {}),
                                  onToggleExpand: seq => setExpandedBoardSeqs(p => ({ ...p, [seq]: !p[seq] })),
                                  onAsk,
                                  onClearHighlight: null
                                },
                                `mb-${m.db_id || seqNum}`
                              )
                            }),
                            jsx('div', { ref: laneSentinelRef, className: 'hsw-lane-sentinel', 'aria-hidden': 'true' }, 'sentinel')
                          ]
                        : jsx(PanelEmpty, { icon: 'comment', title: t('lane.boardEmpty'), description: t('lane.boardEmptyHint') }, 'b-empty')
                      : q.isLoading && !q.data && !liveStream
                        ? jsx('div', { className: 'hsw-lane-loading', children: t('lane.loading') }, 'loading')
                        : q.isError || apiError
                          ? jsx(PanelEmpty, { icon: 'warning', title: t('lane.error'), description: apiError || t('lane.errorHint') }, 'err')
                          : sessionEntries.length
                            ? [
                                hasMoreOlder
                                  ? jsx(
                                      'div',
                                      {
                                        className: 'hsw-load-older-wrap',
                                        children: jsx(
                                          'button',
                                          {
                                            type: 'button',
                                            className: 'hsw-load-older',
                                            disabled: loadingOlder,
                                            onClick: triggerLoadOlder,
                                            children: loadingOlder ? t('lane.loadingOlder') : t('lane.loadOlder')
                                          },
                                          'btn'
                                        )
                                      },
                                      'older'
                                    )
                                  : null,
                                ...sessionEntries.map(entry => {
                                  if (entry.type === 'thinking') return jsx(ThinkingAccordion, { entry, t, onLayoutSnap: snapIfPinned }, entry.key)
                                  if (entry.type === 'tool_run') return jsx(ToolRunGroup, { tools: entry.tools, t, onLayoutSnap: snapIfPinned }, entry.key)
                                  if (entry.type === 'user') return jsx(TurnUserCard, { entry, t, onLayoutSnap: snapIfPinned }, entry.key)
                                  if (entry.type === 'system') return jsx(TurnSystemCard, { entry, t, onLayoutSnap: snapIfPinned }, entry.key)
                                  if (entry.type === 'commentary') return jsx(TurnCommentaryCard, { entry, t, onLayoutSnap: snapIfPinned }, entry.key)
                                  return jsx(TurnProseCard, { entry, t }, entry.key)
                                }),
                                jsx('div', { ref: laneSentinelRef, className: 'hsw-lane-sentinel', 'aria-hidden': 'true' }, 'sentinel')
                              ]
                            : jsx(PanelEmpty, { icon: 'comment-discussion', title: t('lane.empty'), description: t('lane.emptyHint') }, 'empty')
                },
                'content'
              )
            },
            'body'
          )
        },
        'scroll'
      ),
      (viewMode === 'session' || viewMode === 'board') && !pinnedBottom
        ? jsx(
            'div',
            {
              className: 'hsw-lane-footer',
              children: jsx(
                'button',
                {
                  type: 'button',
                  className: 'hsw-jump-latest',
                  onClick: scrollToLatest,
                  children: unseenCount > 0 ? t('lane.jumpLatestN', unseenCount) : t('lane.jumpLatest')
                },
                'jump'
              )
            },
            'footer'
          )
        : null,
      jsx(
        LaneSay,
        {
          t,
          ctx,
          viewer,
          scopeId: effectiveScopeId,
          member,
          closed,
          onMutate,
          onTranscriptMutate: () => typeof q.refetch === 'function' && q.refetch()
        },
        'say'
      )
    ]
  })
}

const resolveMemberTriageTier = m => {
  const raw = String((m && m.triage_tier) || '').toLowerCase()
  if (raw === 'attention' || raw === 'active' || raw === 'standby') return raw
  const st = String((m && (m.display_state || m.state)) || '').toLowerCase()
  if (
    Boolean(m && m.waiting_on_label) ||
    (Number(m && m.unread) || 0) > 0 ||
    st === 'waiting_escalation' ||
    st === 'blocked' ||
    st === 'failed' ||
    st === 'error'
  ) {
    return 'attention'
  }
  if (m && !isRetiredMember(m) && isWorkingState(m.display_state || m.state)) return 'active'
  return 'standby'
}

const TRIAGE_ORDER = { attention: 0, active: 1, standby: 2 }

const MemberSparkline = memo(function MemberSparkline({ bins, tone = 'info' }) {
  const pts = useMemo(() => {
    if (!Array.isArray(bins) || bins.length < 2) return ''
    const nums = bins.map(v => Math.max(0, Number(v) || 0))
    const max = Math.max(1, ...nums)
    const w = 36
    const h = 12
    const padY = 1.5
    return nums
      .map((val, idx) => {
        const x = nums.length === 1 ? w : (idx / (nums.length - 1)) * w
        const y = h - padY - (val / max) * (h - padY * 2)
        return `${x.toFixed(1)},${y.toFixed(1)}`
      })
      .join(' ')
  }, [bins])
  if (!pts) return null
  return jsx(
    'span',
    {
      className: cn('hsw-spark-wrap', `is-${tone}`),
      'aria-hidden': 'true',
      children: jsx(
        'svg',
        {
          className: 'hsw-spark-svg',
          width: '36',
          height: '12',
          viewBox: '0 0 36 12',
          children: jsx('polyline', {
            points: pts,
            fill: 'none',
            stroke: 'currentColor',
            strokeWidth: '1.4',
            strokeLinecap: 'round',
            strokeLinejoin: 'round'
          })
        },
        'svg'
      )
    }
  )
})

const MemberCard = memo(function MemberCard({ t, m, tel, isAllView, active, compact = false, onSelect, onSelectScope }) {
  const name = label(m)
  const retired = isRetiredMember(m)
  const avatarRole = normalizeAvatarRole(m.avatar_role, m.role_profile || m.kind, name)
  const objective = String(m.objective || m.role_profile || m.kind || '').trim()
  const modelStr = shortModel(m.model)
  const lastSeq = Number(m.last_seq) || 0
  const rawPreview = String(m.last_message_preview || '').trim()
  const activeTaskName = String((m.active_task && m.active_task.name) || '').trim()
  const preview =
    rawPreview ||
    (activeTaskName && activeTaskName.toLowerCase() !== name.toLowerCase() && activeTaskName !== objective
      ? activeTaskName
      : t('members.noPostsYet'))
  const activeClaims = m.active_claims || []
  const stateTone = toneOf(m)
  const working = !retired && isWorkingState(m.display_state || m.state)
  const parked = !retired && !working && isParkedState(m.display_state || m.state)
  const liveAct = working && m.live_activity && m.live_activity.label ? m.live_activity : null
  const wakeCount = Number(m.wake_count) || 0
  const tasksTotal = Number(m.tasks_total) || 0
  const tasksDone = Number(m.tasks_done) || 0
  const mTel = tel || m.telemetry || {}
  const callsCount = Number(mTel.tool_calls || mTel.calls) || 0
  const tokCount = Number(mTel.tokens || mTel.proc) || 0
  const unreadCnt = Number(m.unread) || 0
  const waitClean = cleanHandle(m.waiting_on_label)

  const callsOrigin = useZeroOrigin(callsCount)
  const tokOrigin = useZeroOrigin(tokCount)
  const seqOrigin = useZeroOrigin(lastSeq)
  const unreadOrigin = useZeroOrigin(unreadCnt)

  const metaNodes = []
  if (tasksTotal > 1) {
    metaNodes.push(
      jsx(
        DualAbsorbMetric,
        {
          primary: tasksDone,
          secondary: tasksTotal,
          format: (d, tot) => `${Math.round(d)}/${Math.round(tot)} ${t('members.tasksShort')}`,
          tone: 'muted',
          primaryGainTone: 'activated',
          secondaryGainTone: 'info',
          placement: 'compact',
          metricKey: `mb:${m.session || name}:tasks`
        },
        'tasks'
      )
    )
  }
  if (wakeCount > 1) {
    metaNodes.push(
      jsx(
        AbsorbMetric,
        {
          rawValue: wakeCount,
          format: v => t('members.wakeCount', Math.round(v)),
          deltaFormat: d => `${Math.round(d)}×`,
          tone: 'muted',
          gainTone: 'activated',
          placement: 'compact',
          metricKey: `mb:${m.session || name}:wake`
        },
        'wake'
      )
    )
  }
  if (modelStr) metaNodes.push(jsx('span', { children: modelStr }, 'mdl'))
  if (callsCount > 0) {
    metaNodes.push(
      jsx(
        AbsorbMetric,
        {
          rawValue: callsCount,
          format: v => t('panel.callsCompact', num(Math.round(v))),
          deltaFormat: d => num(Math.round(d)),
          tone: 'muted',
          gainTone: 'tools',
          placement: 'compact',
          animateFrom: callsOrigin,
          metricKey: `mb:${m.session || name}:calls`
        },
        'calls'
      )
    )
  }
  if (tokCount > 0) {
    metaNodes.push(
      jsx(
        AbsorbMetric,
        {
          rawValue: tokCount,
          format: v => t('panel.tokensCompact', num(Math.round(v))),
          deltaFormat: d => num(Math.round(d)),
          tone: 'muted',
          gainTone: 'tokens',
          placement: 'compact',
          animateFrom: tokOrigin,
          metricKey: `mb:${m.session || name}:tok`
        },
        'tok'
      )
    )
  }
  if (lastSeq > 0) {
    metaNodes.push(
      jsx(
        AbsorbMetric,
        {
          rawValue: lastSeq,
          format: v => `#${Math.round(v)}`,
          deltaFormat: d => Math.round(d),
          tone: 'muted',
          gainTone: 'posts',
          placement: 'compact',
          animateFrom: seqOrigin,
          metricKey: `mb:${m.session || name}:seq`
        },
        'seq'
      )
    )
  } else if (m.last_seen_s != null) {
    metaNodes.push(jsx('span', { children: ago(m.last_seen_s) }, 'ago'))
  }

  return jsxs('button', {
    type: 'button',
    className: cn('hsw-member-card', compact && 'is-compact', retired && 'is-retired', working && 'is-live', active && 'is-selected'),
    onClick: () => onSelect(m),
    children: [
      jsx(
        RoleAvatar,
        {
          role: avatarRole,
          size: compact ? 38 : 46,
          retired,
          state: m.display_state || m.state || '',
          phase: (m.live_stream && m.live_stream.phase) || '',
          activityKind: (m.live_activity && m.live_activity.kind) || '',
          seed: m.session || name
        },
        'av'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-member-body',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-member-top',
                children: [
                  jsx('span', { className: 'hsw-member-name', children: `@${name}` }, 'nm'),
                  jsxs(
                    'span',
                    {
                      className: cn('hsw-member-state', `is-${stateTone}`),
                      title: parked ? t('members.parkedHint') : undefined,
                      children: [
                        jsx(StateDot, { m }, 'dot'),
                        jsx(
                          'span',
                          {
                            children: waitClean ? t('overview.waitingOn', waitClean) : stateWord(t, m)
                          },
                          'txt'
                        )
                      ]
                    },
                    'state'
                  ),
                  objective ? jsx('span', { className: 'hsw-member-obj', title: objective, children: objective }, 'obj') : null,
                  isAllView && m.scope_label && m.scope_id
                    ? jsx(
                        'span',
                        {
                          role: 'button',
                          tabIndex: 0,
                          className: 'hsw-chip hsw-scope-chip',
                          onClick: e => {
                            e.stopPropagation()
                            onSelectScope(m.scope_id)
                          },
                          onKeyDown: e => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.stopPropagation()
                              e.preventDefault()
                              onSelectScope(m.scope_id)
                            }
                          },
                          children: m.scope_label
                        },
                        'scope'
                      )
                    : null,
                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                  activeClaims.length
                    ? jsxs(
                        'span',
                        {
                          className: 'hsw-lock-pill',
                          title: activeClaims.join(', '),
                          children: [
                            jsx('span', { 'aria-hidden': 'true', children: '🔒' }, 'ico'),
                            jsx(
                              'span',
                              { className: 'hsw-mono', children: activeClaims.length === 1 ? activeClaims[0] : activeClaims.length },
                              'it'
                            )
                          ]
                        },
                        'claims'
                      )
                    : null,
                  unreadCnt > 0
                    ? jsx(
                        AbsorbMetric,
                        {
                          rawValue: unreadCnt,
                          format: v => String(Math.round(v)),
                          deltaFormat: d => Math.round(d),
                          tone: 'info',
                          gainTone: 'posts',
                          placement: 'compact',
                          animateFrom: unreadOrigin,
                          metricKey: `mb:${m.session || name}:unread`,
                          className: 'hsw-pill'
                        },
                        'unread'
                      )
                    : null,
                  Array.isArray(m.activity_bins) && m.activity_bins.length >= 2
                    ? jsx(MemberSparkline, { bins: m.activity_bins, tone: working ? 'good' : stateTone }, 'spark')
                    : null,
                  metaNodes.length
                    ? jsx(
                        'span',
                        {
                          className: 'hsw-mono hsw-member-meta',
                          children: metaNodes.flatMap((node, idx) =>
                            idx > 0 ? [jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: ' · ' }, `sep-${idx}`), node] : [node]
                          )
                        },
                        'meta'
                      )
                    : null
                ]
              },
              'top'
            ),
            liveAct ? jsx(LiveActivityPill, { activity: liveAct, working: true }, 'act') : null,
            preview ? jsx('div', { className: 'hsw-member-preview', children: preview }, 'prev') : null
          ]
        },
        'body'
      )
    ]
  })
})

const Members = memo(function Members({
  t,
  ctx,
  viewer,
  scopeId,
  data,
  telemetry,
  wsLive = false,
  selected,
  onSelect,
  onSelectScope,
  onAsk,
  onOpenSession,
  onMutate,
  workstreamFilter = 'all',
  onWorkstreamFilter = null
}) {
  const [query, setQuery] = useState('')
  const [triageFilter, setTriageFilter] = useState('all')
  const [cursorSession, setCursorSession] = useState(null)
  const [retiredOpen, setRetiredOpen] = useState(null)
  const [isWide, setIsWide] = useState(false)
  const membersRootRef = useRef(null)
  const searchWrapRef = useRef(null)
  const membersClosed = Boolean((data.status || {}).closed)
  const prevClosedMemRef = useRef(membersClosed)
  useEffect(() => {
    if (prevClosedMemRef.current && !membersClosed) setRetiredOpen(null)
    prevClosedMemRef.current = membersClosed
  }, [membersClosed])

  useEffect(() => {
    const el = membersRootRef.current
    if (!el || typeof ResizeObserver === 'undefined') return undefined
    const update = w => {
      const width = Number(w) || 0
      setIsWide(prev => (width >= 820 ? true : width > 0 && width < 800 ? false : prev))
    }
    update(el.getBoundingClientRect ? el.getBoundingClientRect().width : 0)
    const ro = new ResizeObserver(entries => {
      for (const entry of entries) {
        update(entry.contentRect ? entry.contentRect.width : 0)
      }
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const members = data.members || []
  const isAllView = (data.scopes_tree || []).length > 1

  const telFor = useMemo(() => {
    const map = {}
    for (const entry of (telemetry || {}).members || []) if (entry.session) map[entry.session] = entry.telemetry || {}
    return map
  }, [telemetry])

  const wsIndex = useMemo(() => buildWorkstreamFilterIndex(data), [data])
  const effWsFilter = workstreamFilter && wsIndex.byId.has(workstreamFilter) ? workstreamFilter : 'all'

  const q = query.trim().toLowerCase()
  const searchMatched = useMemo(() => {
    const byWs =
      effWsFilter === 'all' ? members : members.filter(m => matchesWorkstreamFilter(m, effWsFilter, null, wsIndex))
    if (!q) return byWs
    return byWs.filter(m =>
      [label(m), m.role, m.kind, m.role_profile, m.objective, m.goal, m.last_message_preview, m.model]
        .some(v => String(v || '').toLowerCase().includes(q))
    )
  }, [members, effWsFilter, wsIndex, q])

  const triageCounts = useMemo(() => {
    const counts = { attention: 0, active: 0, standby: 0 }
    for (const m of searchMatched) {
      if (isRetiredMember(m)) continue
      const tier = resolveMemberTriageTier(m)
      if (counts[tier] != null) counts[tier]++
    }
    return counts
  }, [searchMatched])

  const teamRows = useMemo(() => {
    const activeList = searchMatched.filter(m => !isRetiredMember(m))
    const byTier =
      triageFilter === 'all' ? activeList : activeList.filter(m => resolveMemberTriageTier(m) === triageFilter)
    if (byTier.length <= 8) return byTier
    return byTier.slice().sort((a, b) => {
      const da = TRIAGE_ORDER[resolveMemberTriageTier(a)] ?? 9
      const db = TRIAGE_ORDER[resolveMemberTriageTier(b)] ?? 9
      if (da !== db) return da - db
      return String(label(a)).localeCompare(String(label(b)))
    })
  }, [searchMatched, triageFilter])

  const retiredRows = useMemo(() => {
    if (triageFilter !== 'all') return []
    return searchMatched.filter(m => isRetiredMember(m))
  }, [searchMatched, triageFilter])
  const denseMode = teamRows.length > 8
  const filtered = useMemo(() => [...teamRows, ...retiredRows], [teamRows, retiredRows])
  const showRetired = retiredOpen !== null ? retiredOpen : teamRows.length === 0 || Boolean(q)
  const navRows = useMemo(() => (showRetired ? [...teamRows, ...retiredRows] : teamRows), [teamRows, retiredRows, showRetired])

  useEffect(() => {
    const splitOpen = Boolean(selected && isWide)
    const onKey = event => {
      if (event.defaultPrevented) return
      if (selected && !isWide) return
      const inField = event.target && /INPUT|TEXTAREA|SELECT/.test(event.target.tagName || '')
      if (event.key === '/' && !inField) {
        const input = searchWrapRef.current && searchWrapRef.current.querySelector('input')
        if (input) {
          event.preventDefault()
          input.focus()
        }
        return
      }
      if (inField) return
      if (event.key !== 'j' && event.key !== 'k' && event.key !== 'Enter') return
      if (!navRows.length) return
      if (event.key === 'Enter') {
        const hit = navRows.find(m => m.session === (cursorSession || selected)) || navRows[0]
        if (hit) {
          event.preventDefault()
          onSelect(hit)
        }
        return
      }
      event.preventDefault()
      const idx = navRows.findIndex(m => m.session === (cursorSession || selected))
      const next = idx < 0 ? 0 : event.key === 'j' ? Math.min(navRows.length - 1, idx + 1) : Math.max(0, idx - 1)
      if (navRows[next]) {
        setCursorSession(navRows[next].session)
        if (splitOpen) onSelect(navRows[next])
      }
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('keydown', onKey)
      return () => window.removeEventListener('keydown', onKey)
    }
    return undefined
  }, [navRows, cursorSession, selected, isWide, onSelect])

  const selectedMember = selected
    ? members.find(m => m.session === selected) ||
      (data.overview && Array.isArray(data.overview.team_preview)
        ? data.overview.team_preview.find(tm => tm.session === selected)
        : null) ||
      null
    : null
  const closed = Boolean((data.status || {}).closed)
  const rootOwner = (data.root_swarm || data.swarm || {}).owner || (data.viewer || {}).session || ''
  const detailMember = isWide ? selectedMember || teamRows[0] || retiredRows[0] || members[0] || null : selectedMember
  const highlightedSession = detailMember ? detailMember.session : cursorSession

  if (!isWide && selectedMember) {
    return jsx(
      'div',
      {
        ref: membersRootRef,
        className: 'hsw-members-root',
        children: jsx(LaneDetail, {
          t,
          ctx,
          viewer,
          scopeId,
          member: selectedMember,
          telemetry: telFor[selectedMember.session],
          closed,
          isRootOwner: Boolean(rootOwner && selectedMember.session === rootOwner),
          boardMessages: data.messages || [],
          allMembers: members,
          artifacts: data.artifacts || [],
          wsLive,
          showBack: true,
          onSelectScope,
          onBack: () => onSelect(null),
          onAsk,
          onOpenSession,
          onMutate
        })
      }
    )
  }

  const listPane = jsxs('div', {
    className: cn('hsw-members-wrap', isWide && detailMember && 'hsw-members-master'),
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-toolbar',
          children: [
            jsx(
              'div',
              {
                ref: searchWrapRef,
                className: 'hsw-search-wrap',
                children: jsx(SearchField, {
                  value: query,
                  onChange: setQuery,
                  variant: 'box',
                  placeholder: t('agents.search'),
                  'aria-label': t('agents.search'),
                  containerClassName: 'hsw-search'
                })
              },
              'search'
            ),
            jsx(
              'div',
              {
                className: 'hsw-triage-bar',
                role: 'group',
                'aria-label': t('members.triageLabel'),
                children: [
                  {
                    id: 'attention',
                    label: t('members.triageAttention'),
                    count: triageCounts.attention,
                    cls: 'is-attn',
                    gainTone: 'attention',
                    dropTone: 'activated'
                  },
                  {
                    id: 'active',
                    label: t('members.triageActive'),
                    count: triageCounts.active,
                    cls: 'is-act',
                    gainTone: 'activated',
                    dropTone: 'standby'
                  },
                  {
                    id: 'standby',
                    label: t('members.triageStandby'),
                    count: triageCounts.standby,
                    cls: 'is-std',
                    gainTone: 'standby',
                    dropTone: 'activated'
                  }
                ].map(tier =>
                  jsxs(
                    'button',
                    {
                      type: 'button',
                      className: cn('hsw-triage-pill', tier.cls, triageFilter === tier.id && 'is-on'),
                      'aria-pressed': triageFilter === tier.id,
                      onClick: () => setTriageFilter(cur => (cur === tier.id ? 'all' : tier.id)),
                      children: [
                        jsx('span', { children: tier.label }, 'lbl'),
                        jsx(
                          AbsorbMetric,
                          {
                            rawValue: tier.count,
                            format: v => String(Math.round(v)),
                            deltaFormat: d => Math.round(d),
                            tone: 'dim',
                            gainTone: tier.gainTone,
                            dropTone: tier.dropTone,
                            bidirectional: true,
                            placement: 'compact',
                            metricKey: scopeMetricKey(data, `triage-${tier.id}`),
                            className: 'hsw-triage-cnt hsw-mono'
                          },
                          'cnt'
                        )
                      ]
                    },
                    tier.id
                  )
                )
              },
              'triage'
            )
          ]
        },
        'toolbar'
      ),
      jsx(WorkstreamFilterBar, { t, wsIndex, value: effWsFilter, onChange: onWorkstreamFilter }, 'ws-filter'),
      jsx(
        'div',
        {
          className: 'hsw-rows',
          children: !filtered.length
            ? jsx(PanelEmpty, { icon: 'search', title: t('agents.noMatch'), description: t('agents.noMatchHint') }, 'empty')
            : [
                teamRows.length
                  ? jsxs(
                      'section',
                      {
                        className: cn('hsw-section', denseMode && 'is-dense'),
                        children: [
                          jsxs(
                            'div',
                            {
                              className: 'hsw-group-head',
                              children: [
                                jsx('span', { className: 'hsw-section-label-inline', children: t('members.team') }, 'lbl'),
                                jsx(
                                  AbsorbMetric,
                                  {
                                    rawValue: teamRows.length,
                                    format: v => String(Math.round(v)),
                                    deltaFormat: d => Math.round(d),
                                    tone: 'dim',
                                    gainTone: 'activated',
                                    dropTone: 'retiring',
                                    bidirectional: true,
                                    placement: 'below',
                                    metricKey: scopeMetricKey(data, 'team-cnt'),
                                    className: 'hsw-mono hsw-dim'
                                  },
                                  'cnt'
                                )
                              ]
                            },
                            'head'
                          ),
                          ...teamRows.map(m =>
                            jsx(
                              MemberCard,
                              {
                                t,
                                m,
                                tel: telFor[m.session],
                                isAllView,
                                active: m.session === highlightedSession,
                                compact: denseMode,
                                onSelect,
                                onSelectScope
                              },
                              m.session
                            )
                          )
                        ]
                      },
                      'team-sec'
                    )
                  : null,
                retiredRows.length
                  ? jsxs(
                      'section',
                      {
                        className: cn('hsw-section', denseMode && 'is-dense'),
                        children: [
                          jsxs(
                            'button',
                            {
                              type: 'button',
                              className: 'hsw-group-toggle',
                              'aria-expanded': showRetired,
                              onClick: () => setRetiredOpen(!showRetired),
                              children: [
                                jsx('span', { className: 'hsw-section-label-inline', children: t('members.retired') }, 'lbl'),
                                jsx(
                                  AbsorbMetric,
                                  {
                                    rawValue: retiredRows.length,
                                    format: v => String(Math.round(v)),
                                    deltaFormat: d => Math.round(d),
                                    tone: 'dim',
                                    gainTone: 'retiring',
                                    placement: 'compact',
                                    metricKey: scopeMetricKey(data, 'retired-cnt'),
                                    className: 'hsw-mono hsw-dim'
                                  },
                                  'cnt'
                                ),
                                jsx('span', { className: 'hsw-spacer' }, 'sp'),
                                jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: showRetired ? '⌄' : '›' }, 'chv')
                              ]
                            },
                            'tgl'
                          ),
                          showRetired
                            ? retiredRows.map(m =>
                                jsx(
                                  MemberCard,
                                  {
                                    t,
                                    m,
                                    tel: telFor[m.session],
                                    isAllView,
                                    active: m.session === highlightedSession,
                                    onSelect,
                                    onSelectScope
                                  },
                                  m.session
                                )
                              )
                            : null
                        ]
                      },
                      'retired-sec'
                    )
                  : null
              ]
        },
        'rows'
      )
    ]
  })

  if (isWide && detailMember) {
    return jsxs('div', {
      ref: membersRootRef,
      className: 'hsw-members-root hsw-members-split',
      children: [
        listPane,
        jsx(
          'div',
          {
            className: 'hsw-members-detail',
            children: jsx(LaneDetail, {
              t,
              ctx,
              viewer,
              scopeId,
              member: detailMember,
              telemetry: telFor[detailMember.session],
              closed,
              isRootOwner: Boolean(rootOwner && detailMember.session === rootOwner),
              boardMessages: data.messages || [],
              allMembers: members,
              artifacts: data.artifacts || [],
              wsLive,
              showBack: false,
              onSelectScope,
              onBack: () => onSelect(null),
              onAsk,
              onOpenSession,
              onMutate
            })
          },
          'detail'
        )
      ]
    })
  }

  return jsx('div', {
    ref: membersRootRef,
    className: 'hsw-members-root',
    children: listPane
  })
})

// ── GRAPH_TAB_START ───────────────────────────────────────────────────────
const HEX_ANGLES = [0, 60, 120, 180, 240, 300]

function hexPath(cx, cy, r, corner = 6) {
  const pts = HEX_ANGLES.map(deg => {
    const rad = (deg * Math.PI) / 180
    return [cx + r * Math.cos(rad), cy + r * Math.sin(rad)]
  })
  if (corner <= 0) {
    return pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ') + ' Z'
  }
  const cmds = []
  for (let i = 0; i < pts.length; i++) {
    const prev = pts[(i + pts.length - 1) % pts.length]
    const curr = pts[i]
    const next = pts[(i + 1) % pts.length]
    const v1x = prev[0] - curr[0]
    const v1y = prev[1] - curr[1]
    const v2x = next[0] - curr[0]
    const v2y = next[1] - curr[1]
    const l1 = Math.hypot(v1x, v1y) || 1
    const l2 = Math.hypot(v2x, v2y) || 1
    const c = Math.min(corner, l1 * 0.28, l2 * 0.28)
    const p1x = curr[0] + (v1x / l1) * c
    const p1y = curr[1] + (v1y / l1) * c
    const p2x = curr[0] + (v2x / l2) * c
    const p2y = curr[1] + (v2y / l2) * c
    cmds.push(`${i === 0 ? 'M' : 'L'}${p1x.toFixed(1)},${p1y.toFixed(1)}`)
    cmds.push(`Q${curr[0].toFixed(1)},${curr[1].toFixed(1)} ${p2x.toFixed(1)},${p2y.toFixed(1)}`)
  }
  return cmds.join(' ') + ' Z'
}

function formatSpan(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0))
  if (!s) return ''
  if (s < 60) return `${s}s`
  const m = Math.round(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  const rem = m % 60
  return rem ? `${h}h ${rem}m` : `${h}h`
}

function inferGraphAvatarRole(profile, name) {
  return normalizeAvatarRole('', profile, name)
}

function normalizeGraphData(state) {
  if (!state || typeof state !== 'object') return null
  const scopeCancelled = isSwarmCancelled(state)
  const rawSteps = Array.isArray(state.steps) ? state.steps : []
  const fallbackCancelled =
    Number(state.overview && state.overview.summary_progress && (state.overview.summary_progress.cancelled ?? state.overview.summary_progress.skipped)) ||
    rawSteps.filter(s => isCancelledState(s && (s.status || s.state))).length
  if (state.graph && typeof state.graph === 'object') {
    const g = state.graph
    const gCenter = g.center || { id: 'primary', label: 'Primary', avatar_role: 'primary', done: 0, total: 0, state: 'idle' }
    const gClusters = (Array.isArray(g.clusters) ? g.clusters : []).map(c => ({
      ...c,
      cancelled: Number(c && (c.cancelled ?? c.skipped)) || 0
    }))
    const clusterCancelledSum = gClusters.reduce((acc, c) => acc + (Number(c.cancelled) || 0), 0)
    const centerCancelled = Number(gCenter.cancelled ?? gCenter.skipped) || clusterCancelledSum || fallbackCancelled || 0
    const centerDone = Number(gCenter.done) || 0
    const centerTotal = centerCancelled > 0 ? Math.max(Number(gCenter.total) || 0, centerDone + centerCancelled) : Number(gCenter.total) || 0
    const rawCenterState = String(gCenter.state || 'idle').toLowerCase()
    const centerState =
      (centerCancelled > 0 && centerDone < centerTotal && (rawCenterState === 'done' || rawCenterState === 'idle' || rawCenterState === 'queued')) ||
      (scopeCancelled && rawCenterState === 'done')
        ? 'cancelled'
        : gCenter.state || 'idle'
    return {
      center: { ...gCenter, done: centerDone, total: centerTotal, cancelled: centerCancelled, state: centerState },
      clusters: gClusters,
      nodes: Array.isArray(g.nodes) ? g.nodes : [],
      edges: Array.isArray(g.edges) ? g.edges : [],
      dep_edges: Array.isArray(g.dep_edges) ? g.dep_edges : [],
      scope_cancelled: Boolean(g.scope_cancelled || scopeCancelled),
      timeline: g.timeline || { total_posts: 0, start_ts: 0, end_ts: 0, span_seconds: 0, events: [] }
    }
  }

  // Graceful fallback when viewing legacy/fixture state without precomputed `state.graph`
  const members = Array.isArray(state.members) ? state.members : []
  const steps = rawSteps
  const messages = Array.isArray(state.messages) ? state.messages : []
  if (!members.length && !steps.length && !messages.length) return null

  const doneCount = steps.filter(s => String(s.status || '').toLowerCase() === 'done').length
  const cancelledCount = steps.filter(s => isCancelledState(s.status || s.state)).length
  const centerNode = members.find(m => (m.role_profile || m.kind || m.role) === 'coordinator')
  const centerId = centerNode ? centerNode.session : 'primary'
  const nodes = members
    .filter(m => m.session !== centerId)
    .map(m => ({
      id: m.session,
      session: m.session,
      label: m.name || m.role || m.child || 'agent',
      role_profile: m.role_profile || m.kind || 'coder',
      avatar_role: m.avatar_role || inferGraphAvatarRole(m.role_profile || m.kind, m.name || m.role),
      cluster_id: m.scope_id || 'other',
      state: m.state || m.status || 'active',
      final_step_state: m.status || 'done',
      retired: m.state === 'retired' || m.status === 'departed',
      started_ts: m.started_ts || 0,
      ended_ts: m.stopped_ts || 0,
      last_seq: m.last_seq || null
    }))

  const byScope = new Map()
  for (const n of nodes) {
    const cid = n.cluster_id || 'other'
    if (!byScope.has(cid)) byScope.set(cid, [])
    byScope.get(cid).push(n)
  }
  const clusters = [...byScope.entries()].slice(0, 8).map(([cid, list]) => {
    const scopeSteps = steps.filter(s => (s.scope_id || 'other') === cid)
    const cDone = scopeSteps.length
      ? scopeSteps.filter(s => String(s.status || '').toLowerCase() === 'done').length
      : list.filter(x => x.retired || x.state === 'done').length
    const cCancelled = scopeSteps.length
      ? scopeSteps.filter(s => isCancelledState(s.status || s.state)).length
      : 0
    const cTotal = scopeSteps.length || list.length
    const hasWait = scopeSteps.some(s => s.status === 'waiting' || s.status === 'failed')
    const hasActive = scopeSteps.some(s => s.status === 'active') || list.some(x => x.state === 'active')
    const cAllStopped = !hasActive && !hasWait && cCancelled > 0 && cDone + cCancelled >= cTotal
    return {
      id: cid,
      title: (members.find(m => (m.scope_id || 'other') === cid) || {}).scope_label || 'Workstream',
      state: hasActive ? 'active' : hasWait ? 'waiting' : cAllStopped ? 'cancelled' : cTotal && cDone >= cTotal ? 'done' : 'queued',
      done: cDone,
      cancelled: cCancelled,
      total: cTotal,
      scope_id: cid,
      member_ids: list.map(x => x.id),
      step_ids: scopeSteps.map(s => s.id)
    }
  })

  const stepOwnerById = new Map()
  for (const s of steps) {
    const sid = Number(s.id || s.step_id)
    const owner = s.owner_session || s.assigned_to || ''
    if (sid && owner) stepOwnerById.set(sid, owner)
  }
  const dep_edges = []
  for (const s of steps) {
    const toId = s.owner_session || s.assigned_to || ''
    const deps = Array.isArray(s.depends_on) ? s.depends_on : []
    if (!toId || !deps.length) continue
    for (const depStepId of deps) {
      const fromId = stepOwnerById.get(Number(depStepId))
      if (fromId && fromId !== toId) {
        dep_edges.push({ from_id: fromId, to_id: toId, step_id: s.id || s.step_id, status: s.status || 'pending' })
      }
    }
  }

  const events = messages.map(m => ({
    seq: m.seq,
    ts: m.ts || 0,
    from_id: m.sender_session || centerId,
    from_label: m.sender_label || m.sender_name || m.sender_role || 'agent',
    to_id: m.to_session || centerId,
    to_label: m.to_label || 'coordinator',
    kind: m.kind === 'verdict' ? (/^fail/i.test(m.body || '') ? 'verdict_fail' : 'verdict_pass') : (m.kind || 'info'),
    step_id: m.verdict_of_step || 0,
    summary: String(m.body || '').replace(/\s+/g, ' ').slice(0, 120)
  }))
  const tsList = events.map(e => e.ts).filter(Boolean)
  const startTs = tsList.length ? Math.min(...tsList) : 0
  const endTs = tsList.length ? Math.max(...tsList) : 0

  return {
    center: {
      id: centerId,
      session: centerNode ? centerNode.session : '',
      label: centerNode ? (centerNode.name || 'Coordinator') : 'Primary',
      avatar_role: centerNode ? 'coordinator' : 'primary',
      done: doneCount,
      cancelled: cancelledCount,
      total: steps.length,
      state:
        cancelledCount > 0 && doneCount + cancelledCount >= steps.length
          ? 'cancelled'
          : steps.length && doneCount >= steps.length
            ? (scopeCancelled ? 'cancelled' : 'done')
            : scopeCancelled
              ? 'cancelled'
              : 'active'
    },
    clusters,
    nodes,
    edges: [],
    dep_edges,
    scope_cancelled: scopeCancelled,
    timeline: {
      total_posts: events.length,
      start_ts: startTs,
      end_ts: endTs,
      span_seconds: Math.max(0, endTs - startTs),
      events
    }
  }
}

function clusterTone(state) {
  const s = String(state || '').toLowerCase()
  if (s === 'done') return 'done'
  if (isCancelledState(s)) return 'cancelled'
  if (s === 'waiting' || s === 'failed' || s === 'blocked' || s === 'review') return 'wait'
  if (s === 'active') return 'active'
  return 'muted'
}

function nodeDotKind(state, retired, waitingOn) {
  const s = String(state || '').toLowerCase()
  if (retired || s === 'retired' || s === 'departed') return 'retired'
  if (s === 'active' || s === 'working') return 'working'
  if (waitingOn || s === 'waiting_escalation' || s === 'failed' || s === 'blocked' || s === 'error') return 'wait'
  if (s === 'waiting' || s === 'idle' || s === 'sleeping' || s === 'done') return 'parked'
  return 'retired'
}

function eventTargets(ev) {
  if (!ev) return []
  if (Array.isArray(ev.to_ids) && ev.to_ids.length) return ev.to_ids.filter(Boolean)
  return ev.to_id ? [ev.to_id] : []
}

function formatEventTargetsLabel(ev) {
  if (!ev) return ''
  if (Array.isArray(ev.to_labels) && ev.to_labels.length > 1) {
    return ev.to_labels.filter(Boolean).map(l => `@${l}`).join(', ')
  }
  return `@${ev.to_label || 'coordinator'}`
}

function edgeTone(kind) {
  if (kind === 'verdict_pass') return 'pass'
  if (kind === 'need_decision' || kind === 'verdict_fail') return 'wait'
  return 'info'
}

function useGraphStageWidth(ref, initialWidth = 0) {
  const [width, setWidth] = useState(() => (initialWidth > 0 ? initialWidth : 620))

  useEffect(() => {
    if (initialWidth > 0) {
      setWidth(initialWidth)
      return undefined
    }
    const el = ref.current
    if (!el || typeof ResizeObserver === 'undefined') return undefined
    let rafId = 0
    const commit = nextW => {
      const w = Math.round(Number(nextW) || 0)
      if (!w) return
      setWidth(prev => {
        if (prev >= 460 && w < 456) return w
        if (prev < 460 && w >= 468) return w
        return Math.abs(prev - w) >= 24 ? w : prev
      })
    }
    if (el.getBoundingClientRect) commit(el.getBoundingClientRect().width)
    const ro = new ResizeObserver(entries => {
      const rectW = entries[0] && entries[0].contentRect ? entries[0].contentRect.width : 0
      if (!rectW) return
      if (typeof requestAnimationFrame === 'function') {
        if (rafId) cancelAnimationFrame(rafId)
        rafId = requestAnimationFrame(() => {
          rafId = 0
          commit(rectW)
        })
      } else {
        commit(rectW)
      }
    })
    ro.observe(el)
    return () => {
      ro.disconnect()
      if (rafId && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(rafId)
    }
  }, [ref, initialWidth])

  return width
}

function computeHiveLayout(clusterCount) {
  const R = 112
  const H = R * Math.sqrt(3)
  const gap = 14
  const dxDiag = 1.5 * R + gap * 0.866
  const dyDiag = H / 2 + gap * 0.5
  const dyVert = H + gap

  if (clusterCount <= 4) {
    const cx = 360
    const cy = 230
    const slots = [
      [cx - dxDiag, cy - dyDiag],
      [cx + dxDiag, cy - dyDiag],
      [cx - dxDiag, cy + dyDiag],
      [cx + dxDiag, cy + dyDiag]
    ]
    return { viewW: 720, viewH: 460, cx, cy, R, slots }
  }
  if (clusterCount <= 6) {
    const cx = 360
    const cy = 330
    const slots = [
      [cx, cy - dyVert],
      [cx + dxDiag, cy - dyDiag],
      [cx + dxDiag, cy + dyDiag],
      [cx, cy + dyVert],
      [cx - dxDiag, cy + dyDiag],
      [cx - dxDiag, cy - dyDiag]
    ]
    return { viewW: 720, viewH: 660, cx, cy, R, slots }
  }
  const smallR = 100
  const cx = 400
  const cy = 390
  const orbit = 276
  const slots = []
  for (let i = 0; i < 8; i++) {
    const theta = -Math.PI / 2 + (i * Math.PI) / 4
    slots.push([cx + orbit * Math.cos(theta), cy + orbit * Math.sin(theta)])
  }
  return { viewW: 800, viewH: 780, cx, cy, R: smallR, slots }
}

function computeZoomedViewBox(viewW, viewH, zoom, focusX, focusY) {
  const z = Number(zoom) || 1
  if (z <= 1.01) return `0 0 ${viewW} ${viewH}`
  const zw = viewW / z
  const zh = viewH / z
  const fx = Number.isFinite(focusX) ? focusX : viewW / 2
  const fy = Number.isFinite(focusY) ? focusY : viewH / 2
  const vx = Math.max(0, Math.min(viewW - zw, fx - zw / 2))
  const vy = Math.max(0, Math.min(viewH - zh, fy - zh / 2))
  return `${vx.toFixed(1)} ${vy.toFixed(1)} ${zw.toFixed(1)} ${zh.toFixed(1)}`
}

const GraphHoverInspector = memo(function GraphHoverInspector({ node, liveMeta, offsetBottom = false, t }) {
  if (!node) return null
  const dotKind = nodeDotKind(node.replayState, node.replayRetired, node.waiting_on)
  const working = dotKind === 'working'
  const parked = dotKind === 'parked'
  const liveAct = working && liveMeta && liveMeta.live_activity && liveMeta.live_activity.label ? liveMeta.live_activity : null
  const tel = (liveMeta && liveMeta.telemetry) || {}
  const tools = Number(tel.tool_calls || tel.calls) || 0
  const statusTxt = node.waiting_on
    ? t('overview.waitingOn', cleanHandle(node.waiting_on))
    : stateWord(t, { state: node.replayState, display_state: node.replayState })

  return jsxs('div', {
    className: cn('hsw-graph-inspector', offsetBottom && 'is-above-callout'),
    role: 'status',
    'aria-live': 'polite',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-inspector-head',
          children: [
            jsx(
              RoleAvatar,
              {
                role: node.avatar_role || 'coder',
                size: 26,
                retired: Boolean(node.replayRetired),
                state: node.replayState || (liveMeta && (liveMeta.display_state || liveMeta.state)) || node.state || '',
                phase: (liveMeta && liveMeta.live_stream && liveMeta.live_stream.phase) || '',
                activityKind: (liveMeta && liveMeta.live_activity && liveMeta.live_activity.kind) || '',
                seed: node.session || node.id || node.label
              },
              'av'
            ),
            jsx('span', { className: 'hsw-inspector-name', children: `@${node.label}` }, 'nm'),
            jsx('span', { className: cn('hsw-inspector-state', `is-${dotKind}`), children: statusTxt }, 'st'),
            tools > 0
              ? jsx(
                  AbsorbMetric,
                  {
                    rawValue: tools,
                    format: v => t('panel.callsCompact', num(Math.round(v))),
                    deltaFormat: d => num(Math.round(d)),
                    tone: 'muted',
                    gainTone: 'tools',
                    placement: 'compact',
                    metricKey: `inspector:${node.session || node.id || node.label}:tools`,
                    className: 'hsw-mono hsw-inspector-meta'
                  },
                  'tl'
                )
              : null,
            node.last_seq
              ? jsx(
                  AbsorbMetric,
                  {
                    rawValue: Number(node.last_seq) || 0,
                    format: v => `#${Math.round(v)}`,
                    deltaFormat: d => String(Math.round(d)),
                    tone: 'muted',
                    gainTone: 'posts',
                    placement: 'compact',
                    metricKey: `inspector:${node.session || node.id || node.label}:seq`,
                    className: 'hsw-mono hsw-inspector-meta'
                  },
                  'ps'
                )
              : null
          ]
        },
        'head'
      ),
      liveAct
        ? jsx(LiveActivityPill, { activity: liveAct, working: true }, 'act')
        : parked
          ? jsx('span', { className: 'hsw-parked-chip', children: t('members.parkedBadge') }, 'pk')
          : null
    ]
  })
})

const HiveCanvas = memo(function HiveCanvas({
  graph,
  replay,
  selectedClusterId,
  onSelectCluster,
  onSelectMember,
  onHoverNode,
  zoom = 1,
  isNarrow = false,
  t,
  isLive = true
}) {
  const nonEmptyClusters = useMemo(() => {
    const centerId = graph.center && graph.center.id
    const base = (graph.clusters || []).filter(c => {
      const ids = Array.isArray(c.member_ids) ? c.member_ids : []
      return ids.some(id => id !== centerId)
    })
    const assigned = new Set()
    for (const c of base) {
      for (const id of c.member_ids || []) assigned.add(id)
    }
    const orphanGroups = new Map()
    for (const n of replay.nodes || []) {
      if (!n || !n.id || n.id === centerId || n.is_authority || n.cluster_id === '__authority__' || assigned.has(n.id)) continue
      const cid = String(n.cluster_id || '__other__')
      if (!orphanGroups.has(cid)) orphanGroups.set(cid, [])
      orphanGroups.get(cid).push(n)
    }
    if (!orphanGroups.size) return base
    const out = base.slice()
    const fallbackTitle = (typeof t === 'function' && t('graph.otherLane')) || 'Team'
    for (const [cid, list] of orphanGroups.entries()) {
      const done = list.filter(n => n.replayRetired || n.replayState === 'done' || n.replayState === 'waiting').length
      const hasWait = list.some(n => n.replayState === 'waiting_escalation' || n.replayState === 'failed')
      const hasActive = list.some(n => n.replayState === 'working' || n.replayState === 'active')
      out.push({
        id: cid,
        title: cid === '__other__' || cid === 'other' ? fallbackTitle : cid,
        state: list.length && done >= list.length && !hasActive && !hasWait ? 'done' : hasWait ? 'waiting' : hasActive ? 'active' : 'queued',
        done,
        total: list.length,
        member_ids: list.map(n => n.id),
        step_ids: []
      })
    }
    return out
  }, [graph.clusters, graph.center, replay.nodes, t])
  const clusters = useMemo(() => nonEmptyClusters.slice(0, 8), [nonEmptyClusters])

  const clusterDepLinks = useMemo(() => {
    const deps = Array.isArray(graph.dep_edges) ? graph.dep_edges : []
    if (!deps.length) return []
    const nodeCluster = new Map()
    for (const c of clusters) {
      for (const mid of c.member_ids || []) nodeCluster.set(mid, c.id)
    }
    const seen = new Set()
    const links = []
    for (const de of deps) {
      const c1 = nodeCluster.get(de.from_id)
      const c2 = nodeCluster.get(de.to_id)
      if (!c1 || !c2 || c1 === c2) continue
      const key = `${c1}->${c2}`
      if (seen.has(key)) continue
      seen.add(key)
      links.push({ key, fromCluster: c1, toCluster: c2 })
    }
    return links
  }, [graph.dep_edges, clusters])

  const staticGeo = useMemo(() => {
    const layout = computeHiveLayout(clusters.length)
    const { viewW, viewH, cx, cy, R, slots } = layout
    const boxW = Math.round(R * 1.58)
    const boxH = Math.round(R * 1.50)
    const cBoxW = Math.round(R * 1.50)
    const cBoxH = Math.round(R * 1.40)
    const centerPath = hexPath(cx, cy, R, 7)
    const clusterGeos = clusters.map((c, idx) => {
      const pos = slots[idx]
      if (!pos) return null
      return {
        id: c.id,
        hx: pos[0],
        hy: pos[1],
        path: hexPath(pos[0], pos[1], R, 7),
        boxW,
        boxH
      }
    })
    return { viewW, viewH, cx, cy, R, centerPath, cBoxW, cBoxH, clusterGeos }
  }, [clusters])

  const { viewW, viewH, cx, cy, R, centerPath, cBoxW, cBoxH, clusterGeos } = staticGeo

  const nodeById = useMemo(() => {
    const map = new Map()
    for (const n of replay.nodes) map.set(n.id, n)
    return map
  }, [replay.nodes])

  const activeEvent = replay.activeEvent
  const activeTargets = useMemo(() => new Set(eventTargets(activeEvent)), [activeEvent])
  const pulseCenter =
    activeEvent && (activeEvent.from_id === graph.center.id || activeTargets.has(graph.center.id))
  const centerTone = clusterTone(replay.centerState)

  const focusGeo = useMemo(() => {
    if (!selectedClusterId) return null
    return clusterGeos.find(g => g && g.id === selectedClusterId) || null
  }, [clusterGeos, selectedClusterId])

  const svgViewBox = useMemo(
    () => computeZoomedViewBox(viewW, viewH, zoom, focusGeo ? focusGeo.hx : cx, focusGeo ? focusGeo.hy : cy),
    [viewW, viewH, zoom, focusGeo, cx, cy]
  )

  if (isNarrow) {
    return jsxs('div', {
      className: 'hsw-graph-stage hsw-hive-compact',
      children: [
        jsxs(
          'button',
          {
            type: 'button',
            className: cn('hsw-hive-hero', `is-${centerTone}`, pulseCenter && 'is-sent'),
            disabled: !graph.center.session,
            title: graph.center.session ? t('graph.openMember', graph.center.label) : graph.center.label,
            onMouseEnter: () => onHoverNode && onHoverNode(graph.center.id),
            onMouseLeave: () => onHoverNode && onHoverNode(null),
            onClick: () => graph.center.session && onSelectMember && onSelectMember(graph.center.session),
            children: [
              jsx(
                RoleAvatar,
                {
                  role: graph.center.avatar_role || 'coordinator',
                  size: 40,
                  retired: replay.centerState === 'retired' || graph.center.state === 'retired',
                  state: replay.centerState || graph.center.state || '',
                  seed: graph.center.session || graph.center.id || 'coordinator'
                },
                'av'
              ),
              jsxs(
                'div',
                {
                  className: 'hsw-hive-hero-info',
                  children: [
                    jsx('span', { className: 'hsw-hive-hero-name', children: graph.center.label || t('graph.primary') }, 'nm'),
                    jsx(
                      DualAbsorbMetric,
                      {
                        primary: replay.centerDone,
                        secondary: replay.centerTotal,
                        format: (d, tot) =>
                          replay.centerCancelled > 0
                            ? t('graph.doneStopped', Math.round(d), Math.round(tot), replay.centerCancelled)
                            : t('graph.doneOf', Math.round(d), Math.round(tot)),
                        tone: 'muted',
                        primaryGainTone: 'good',
                        secondaryGainTone: 'info',
                        placement: 'compact',
                        animate: isLive,
                        className: 'hsw-hive-hero-sub'
                      },
                      'sub'
                    )
                  ]
                },
                'info'
              )
            ]
          },
          'hero'
        ),
        jsx(
          'div',
          {
            className: 'hsw-hive-compact-grid',
            children: clusters.map(c => {
              const cInfo = replay.clusterMap.get(c.id) || c
              const cNodes = (c.member_ids || []).map(id => nodeById.get(id)).filter(Boolean)
              const hasEsc = cNodes.some(n => nodeDotKind(n.replayState, n.replayRetired, n.waiting_on) === 'wait')
              const hasWorking = cNodes.some(n => nodeDotKind(n.replayState, n.replayRetired, n.waiting_on) === 'working')
              const cCancelled = Number(cInfo.cancelled ?? c.cancelled) || 0
              const rawTone = clusterTone(cInfo.state)
              const tone = rawTone === 'done' ? 'done' : rawTone === 'cancelled' ? 'cancelled' : hasEsc ? 'wait' : hasWorking ? 'active' : rawTone
              const cNodeIds = new Set(c.member_ids || [])
              const isSentPulse =
                activeEvent &&
                (cNodeIds.has(activeEvent.from_id) || [...activeTargets].some(tid => cNodeIds.has(tid)))
              const isSelected = selectedClusterId === c.id
              const isDimmed = Boolean(selectedClusterId && !isSelected)
              const visibleNodes = isSelected ? cNodes : cNodes.slice(0, 12)
              const overflow = Math.max(0, cNodes.length - visibleNodes.length)

              return jsxs(
                'div',
                {
                  className: cn('hsw-hive-cell', `is-${tone}`, isSentPulse && 'is-sent', isSelected && 'is-selected', isDimmed && 'is-dimmed'),
                  children: [
                    jsxs(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-hive-cell-head',
                        onClick: () => onSelectCluster && onSelectCluster(c),
                        title: `${c.title} · ${cCancelled > 0 ? t('graph.doneStopped', cInfo.done, cInfo.total, cCancelled) : t('graph.doneOf', cInfo.done, cInfo.total)}`,
                        children: [
                          jsx('span', { className: 'hsw-hive-cell-title', children: c.title }, 'ttl'),
                          jsx(
                            DualAbsorbMetric,
                            {
                              primary: cInfo.done,
                              secondary: cInfo.total,
                              format: (d, tot) => `${Math.round(d)}/${Math.round(tot)}`,
                              tone: 'muted',
                              primaryGainTone: 'good',
                              secondaryGainTone: 'info',
                              placement: 'compact',
                              animate: isLive,
                              className: 'hsw-hive-cell-count'
                            },
                            'cnt'
                          )
                        ]
                      },
                      'head'
                    ),
                    jsxs(
                      'div',
                      {
                        className: 'hsw-hive-cell-members',
                        children: [
                          ...visibleNodes.map(n => {
                            const isHot = activeEvent && (activeEvent.from_id === n.id || activeTargets.has(n.id))
                            const dotKind = nodeDotKind(n.replayState, n.replayRetired, n.waiting_on)
                            const wakeCount = Number(n.wake_count) || 0
                            const clickable = Boolean(n.session)
                            const statusTxt = n.waiting_on
                              ? t('overview.waitingOn', n.waiting_on)
                              : stateWord(t, { state: n.replayState, display_state: n.replayState })
                            const wakeTxt = wakeCount > 1 ? ` · ${t('members.wakeCount', wakeCount)}` : ''
                            return jsxs(
                              'button',
                              {
                                type: 'button',
                                className: cn(
                                  'hsw-hive-cell-member',
                                  n.replayRetired && 'is-retired',
                                  n.replayQueued && 'is-queued',
                                  dotKind === 'working' && 'is-working',
                                  isHot && 'is-hot'
                                ),
                                disabled: !clickable,
                                title: `@${n.label} · ${n.role_profile || n.avatar_role} · ${statusTxt}${wakeTxt}`,
                                'aria-label': t('graph.openMember', n.label),
                                onMouseEnter: () => onHoverNode && onHoverNode(n.id),
                                onMouseLeave: () => onHoverNode && onHoverNode(null),
                                onClick: e => {
                                  e.stopPropagation()
                                  if (clickable && onSelectMember) onSelectMember(n.session)
                                },
                                children: [
                                  jsxs(
                                    'span',
                                    {
                                      className: 'hsw-hex-av-wrap',
                                      children: [
                                        jsx(
                                          RoleAvatar,
                                          {
                                            role: n.avatar_role,
                                            size: 30,
                                            retired: n.replayRetired,
                                            state: n.replayState || n.state || '',
                                            seed: n.session || n.id || n.label
                                          },
                                          'av'
                                        ),
                                        jsx('span', { className: cn('hsw-hex-dot', `is-${dotKind}`) }, 'dot')
                                      ]
                                    },
                                    'avw'
                                  ),
                                  jsx('span', { className: 'hsw-hive-cell-mname', children: n.label }, 'nm'),
                                  wakeCount > 1
                                    ? jsx('span', { className: 'hsw-mono hsw-dim', children: `×${wakeCount}` }, 'wk')
                                    : null
                                ]
                              },
                              n.id
                            )
                          }),
                          overflow > 0
                            ? jsx('span', { className: 'hsw-hex-more', children: `+${overflow}` }, 'more')
                            : null
                        ]
                      },
                      'members'
                    )
                  ]
                },
                c.id
              )
            })
          },
          'grid'
        )
      ]
    })
  }

  return jsxs('div', {
    className: 'hsw-graph-stage',
    children: [
      jsxs(
        'svg',
        {
          className: 'hsw-hive-svg',
          viewBox: svgViewBox,
          preserveAspectRatio: 'xMidYMid meet',
          role: 'img',
          'aria-label': t('graph.hive'),
          children: [
            ...clusterDepLinks.map(dl => {
              const g1 = clusterGeos.find(g => g && g.id === dl.fromCluster)
              const g2 = clusterGeos.find(g => g && g.id === dl.toCluster)
              if (!g1 || !g2) return null
              return jsx(
                'line',
                {
                  x1: g1.hx,
                  y1: g1.hy,
                  x2: g2.hx,
                  y2: g2.hy,
                  className: 'hsw-hex-dep-link'
                },
                `cdep-${dl.key}`
              )
            }),
            ...clusters.map((c, idx) => {
              const geo = clusterGeos[idx]
              if (!geo) return null
              const cNodeIds = new Set(c.member_ids || [])
              const isSentPulse =
                activeEvent &&
                (cNodeIds.has(activeEvent.from_id) || [...activeTargets].some(tid => cNodeIds.has(tid)))
              const cNodes = (c.member_ids || []).map(id => nodeById.get(id)).filter(Boolean)
              const cState = replay.clusterMap.get(c.id)?.state
              const isWaitingEsc =
                cState === 'blocked' ||
                cNodes.some(n => nodeDotKind(n.replayState, n.replayRetired, n.waiting_on) === 'wait')
              return jsx(
                'line',
                {
                  x1: cx,
                  y1: cy,
                  x2: geo.hx,
                  y2: geo.hy,
                  className: cn(
                    'hsw-hex-link',
                    isSentPulse && 'is-pulse',
                    isWaitingEsc && 'is-wait'
                  )
                },
                `link-${c.id}`
              )
            }),

            ...clusters.map((c, idx) => {
              const geo = clusterGeos[idx]
              if (!geo) return null
              const { hx, hy, path, boxW, boxH } = geo
              const cInfo = replay.clusterMap.get(c.id) || c
              const cNodes = (c.member_ids || []).map(id => nodeById.get(id)).filter(Boolean)
              const hasEsc = cNodes.some(n => nodeDotKind(n.replayState, n.replayRetired, n.waiting_on) === 'wait')
              const hasWorking = cNodes.some(n => nodeDotKind(n.replayState, n.replayRetired, n.waiting_on) === 'working')
              const cCancelled = Number(cInfo.cancelled ?? c.cancelled) || 0
              const rawTone = clusterTone(cInfo.state)
              const tone = rawTone === 'done' ? 'done' : rawTone === 'cancelled' ? 'cancelled' : hasEsc ? 'wait' : hasWorking ? 'active' : rawTone
              const cNodeIds = new Set(c.member_ids || [])
              const isSentPulse =
                activeEvent &&
                (cNodeIds.has(activeEvent.from_id) || [...activeTargets].some(tid => cNodeIds.has(tid)))
              const isSelected = selectedClusterId === c.id
              const isDimmed = Boolean(selectedClusterId && !isSelected)
              const visibleNodes = cNodes.slice(0, isSelected ? 12 : 8)
              const overflow = Math.max(0, cNodes.length - visibleNodes.length)

              return jsxs(
                'g',
                {
                  className: cn('hsw-hex-group', isSelected && 'is-selected', isDimmed && 'is-dimmed'),
                  children: [
                    jsx(
                      'path',
                      {
                        d: path,
                        className: cn('hsw-hex', `is-${tone}`, isSentPulse && 'is-sent', isSelected && 'is-selected'),
                        onClick: () => onSelectCluster && onSelectCluster(c)
                      },
                      'path'
                    ),
                    isSentPulse && isLive && activeEvent
                      ? jsx(
                          'path',
                          {
                            d: path,
                            className: 'hsw-hex-pulse-ring'
                          },
                          `pulse-${activeEvent.seq}`
                        )
                      : null,
                    jsx(
                      'foreignObject',
                      {
                        x: hx - boxW / 2,
                        y: hy - boxH / 2,
                        width: boxW,
                        height: boxH,
                        className: 'hsw-hex-fo',
                        children: jsxs('div', {
                          className: 'hsw-hex-inner',
                          children: [
                            jsxs(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-hex-head',
                                onClick: () => onSelectCluster && onSelectCluster(c),
                                title: `${c.title} · ${cCancelled > 0 ? t('graph.doneStopped', cInfo.done, cInfo.total, cCancelled) : t('graph.doneOf', cInfo.done, cInfo.total)}`,
                                children: [
                                  jsx('span', { className: 'hsw-hex-title', children: c.title }, 'ttl'),
                                  jsx(
                                    DualAbsorbMetric,
                                    {
                                      primary: cInfo.done,
                                      secondary: cInfo.total,
                                      format: (d, tot) => `${Math.round(d)}/${Math.round(tot)}`,
                                      tone: 'muted',
                                      primaryGainTone: 'good',
                                      secondaryGainTone: 'info',
                                      placement: 'compact',
                                      animate: isLive,
                                      className: 'hsw-hex-count'
                                    },
                                    'cnt'
                                  )
                                ]
                              },
                              'head'
                            ),
                            jsxs(
                              'div',
                              {
                                className: cn('hsw-hex-members', visibleNodes.length <= 2 && 'is-few', visibleNodes.length > 4 && 'is-dense'),
                                children: [
                                  ...visibleNodes.map(n => {
                                    const isHot =
                                      activeEvent && (activeEvent.from_id === n.id || activeTargets.has(n.id))
                                    const dotKind = nodeDotKind(n.replayState, n.replayRetired, n.waiting_on)
                                    const wakeCount = Number(n.wake_count) || 0
                                    const clickable = Boolean(n.session)
                                    const waitLabel = n.waiting_on ? ` · ${t('overview.waitingOn', n.waiting_on)}` : ''
                                    const wakeLabel = wakeCount > 1 ? ` · ${t('members.wakeCount', wakeCount)}` : ''
                                    const statusTxt = stateWord(t, { state: n.replayState, display_state: n.replayState })
                                    return jsxs(
                                      'button',
                                      {
                                        type: 'button',
                                        className: cn(
                                          'hsw-hex-member',
                                          n.replayRetired && 'is-retired',
                                          n.replayQueued && 'is-queued',
                                          dotKind === 'working' && 'is-working',
                                          isHot && 'is-hot'
                                        ),
                                        disabled: !clickable,
                                        title: `@${n.label} · ${n.role_profile || n.avatar_role} · ${statusTxt}${waitLabel}${wakeLabel}`,
                                        'aria-label': t('graph.openMember', n.label),
                                        onMouseEnter: () => onHoverNode && onHoverNode(n.id),
                                        onMouseLeave: () => onHoverNode && onHoverNode(null),
                                        onClick: e => {
                                          e.stopPropagation()
                                          if (clickable && onSelectMember) onSelectMember(n.session)
                                        },
                                        children: [
                                          jsxs(
                                            'span',
                                            {
                                              className: 'hsw-hex-av-wrap',
                                              children: [
                                                jsx(
                                                  RoleAvatar,
                                                  {
                                                    role: n.avatar_role,
                                                    size: 34,
                                                    retired: n.replayRetired,
                                                    state: n.replayState || n.state || '',
                                                    seed: n.session || n.id || n.label
                                                  },
                                                  'av'
                                                ),
                                                jsx('span', { className: cn('hsw-hex-dot', `is-${dotKind}`) }, 'dot'),
                                                wakeCount > 1
                                                  ? jsx(
                                                      AbsorbMetric,
                                                      {
                                                        rawValue: wakeCount,
                                                        format: v => `×${Math.round(v)}`,
                                                        deltaFormat: d => `${Math.round(d)}×`,
                                                        tone: 'muted',
                                                        gainTone: 'activated',
                                                        placement: 'compact',
                                                        animate: isLive,
                                                        className: 'hsw-hex-wake'
                                                      },
                                                      'wake'
                                                    )
                                                  : null
                                              ]
                                            },
                                            'avw'
                                          ),
                                          jsx('span', { className: 'hsw-hex-mname', children: n.label }, 'nm')
                                        ]
                                      },
                                      n.id
                                    )
                                  }),
                                  overflow > 0
                                    ? jsx('span', { className: 'hsw-hex-more', children: `+${overflow}` }, 'more')
                                    : null
                                ]
                              },
                              'members'
                            )
                          ]
                        })
                      },
                      'fo'
                    )
                  ]
                },
                c.id
              )
            }),

            jsxs(
              'g',
              {
                className: 'hsw-hex-group is-center',
                children: [
                  jsx(
                    'path',
                    {
                      d: centerPath,
                      className: cn('hsw-hex is-center-hex', `is-${centerTone}`, pulseCenter && 'is-sent')
                    },
                    'path'
                  ),
                  pulseCenter && isLive && activeEvent
                    ? jsx(
                        'path',
                        {
                          d: centerPath,
                          className: 'hsw-hex-pulse-ring'
                        },
                        `cpulse-${activeEvent.seq}`
                      )
                    : null,
                  jsx(
                    'foreignObject',
                    {
                      x: cx - cBoxW / 2,
                      y: cy - cBoxH / 2,
                      width: cBoxW,
                      height: cBoxH,
                      className: 'hsw-hex-fo',
                      children: jsxs('button', {
                        type: 'button',
                        className: 'hsw-hex-center-btn',
                        disabled: !graph.center.session,
                        title: graph.center.session ? t('graph.openMember', graph.center.label) : graph.center.label,
                        onMouseEnter: () => onHoverNode && onHoverNode(graph.center.id),
                        onMouseLeave: () => onHoverNode && onHoverNode(null),
                        onClick: () => graph.center.session && onSelectMember && onSelectMember(graph.center.session),
                        children: [
                          jsx(
                            RoleAvatar,
                            {
                              role: graph.center.avatar_role || 'coordinator',
                              size: 48,
                              retired: replay.centerState === 'retired' || graph.center.state === 'retired',
                              state: replay.centerState || graph.center.state || '',
                              seed: graph.center.session || graph.center.id || 'coordinator'
                            },
                            'av'
                          ),
                          jsx('span', { className: 'hsw-hex-center-name', children: graph.center.label || t('graph.primary') }, 'nm'),
                          jsx(
                            DualAbsorbMetric,
                            {
                              primary: replay.centerDone,
                              secondary: replay.centerTotal,
                              format: (d, tot) =>
                                replay.centerCancelled > 0
                                  ? t('graph.doneStopped', Math.round(d), Math.round(tot), replay.centerCancelled)
                                  : t('graph.doneOf', Math.round(d), Math.round(tot)),
                              tone: 'muted',
                              primaryGainTone: 'good',
                              secondaryGainTone: 'info',
                              placement: 'compact',
                              animate: isLive,
                              className: 'hsw-hex-center-sub'
                            },
                            'sub'
                          )
                        ]
                      })
                    },
                    'fo'
                  )
                ]
              },
              'center-hex'
            )
          ]
        },
        'svg'
      )
    ]
  })
})

const MentionsSvgDefs = memo(function MentionsSvgDefs() {
  return jsxs('defs', {
    children: [
      jsx(
        'marker',
        {
          id: 'hsw-arr-info',
          viewBox: '0 0 10 10',
          refX: '8',
          refY: '5',
          markerWidth: '5',
          markerHeight: '5',
          orient: 'auto-start-reverse',
          children: jsx('path', { d: 'M0,1 L9,5 L0,9 z', className: 'hsw-arr is-info' })
        },
        'info'
      ),
      jsx(
        'marker',
        {
          id: 'hsw-arr-pass',
          viewBox: '0 0 10 10',
          refX: '8',
          refY: '5',
          markerWidth: '5.5',
          markerHeight: '5.5',
          orient: 'auto-start-reverse',
          children: jsx('path', { d: 'M0,1 L9,5 L0,9 z', className: 'hsw-arr is-pass' })
        },
        'pass'
      ),
      jsx(
        'marker',
        {
          id: 'hsw-arr-wait',
          viewBox: '0 0 10 10',
          refX: '8',
          refY: '5',
          markerWidth: '5.5',
          markerHeight: '5.5',
          orient: 'auto-start-reverse',
          children: jsx('path', { d: 'M0,1 L9,5 L0,9 z', className: 'hsw-arr is-wait' })
        },
        'wait'
      ),
      jsx(
        'marker',
        {
          id: 'hsw-arr-hot',
          viewBox: '0 0 10 10',
          refX: '8',
          refY: '5',
          markerWidth: '6',
          markerHeight: '6',
          orient: 'auto-start-reverse',
          children: jsx('path', { d: 'M0,1 L9,5 L0,9 z', className: 'hsw-arr is-hot' })
        },
        'hot'
      ),
      jsx(
        'marker',
        {
          id: 'hsw-arr-dep',
          viewBox: '0 0 10 10',
          refX: '8',
          refY: '5',
          markerWidth: '5',
          markerHeight: '5',
          orient: 'auto-start-reverse',
          children: jsx('path', { d: 'M0,1 L9,5 L0,9 z', className: 'hsw-arr is-dep' })
        },
        'dep'
      )
    ]
  })
})

function computeEdgeCurve(p1, p2, maxBend = 34) {
  const mx = (p1.x + p2.x) / 2
  const my = (p1.y + p2.y) / 2
  const dx = p2.x - p1.x
  const dy = p2.y - p1.y
  const len = Math.hypot(dx, dy) || 1
  const padStart = p1.isCenter ? 28 : 20
  const padEnd = p2.isCenter ? 32 : 23
  const sx = p1.x + (dx / len) * padStart
  const sy = p1.y + (dy / len) * padStart
  const ex = p2.x - (dx / len) * padEnd
  const ey = p2.y - (dy / len) * padEnd
  const curve = Math.min(maxBend, len * 0.16)
  const qx = mx - (dy / len) * curve
  const qy = my + (dx / len) * curve
  return {
    d: `M${sx.toFixed(1)},${sy.toFixed(1)} Q${qx.toFixed(1)},${qy.toFixed(1)} ${ex.toFixed(1)},${ey.toFixed(1)}`,
    midX: 0.25 * sx + 0.5 * qx + 0.25 * ex,
    midY: 0.25 * sy + 0.5 * qy + 0.25 * ey
  }
}

const MentionsCanvas = memo(function MentionsCanvas({
  graph,
  replay,
  selectedClusterId,
  onSelectCluster,
  onSelectMember,
  onOpenBoardSeq,
  hoverId = null,
  onHoverNode,
  zoom = 1,
  isNarrow = false,
  t
}) {
  const selectedMemberSet = useMemo(() => {
    if (!selectedClusterId) return null
    const cl = (graph.clusters || []).find(c => c.id === selectedClusterId)
    return cl ? new Set(cl.member_ids || []) : null
  }, [graph.clusters, selectedClusterId])

  const { nodePos, placedNodes, authorityNodes, ringGuides, stageW, stageH, stageCx, ringCy, isDenseRing } = useMemo(() => {
    const pos = new Map()
    const auth = replay.nodes.filter(
      n => n.id !== graph.center.id && (n.is_authority || n.cluster_id === '__authority__')
    )
    const hasAuth = auth.length > 0
    const clusterOrder = new Map(graph.clusters.map((c, idx) => [c.id, idx]))
    const ringNodes = replay.nodes
      .filter(n => n.id !== graph.center.id && !n.is_authority && n.cluster_id !== '__authority__')
      .slice()
      .sort((a, b) => {
        const ca = clusterOrder.get(a.cluster_id) ?? 99
        const cb = clusterOrder.get(b.cluster_id) ?? 99
        if (ca !== cb) return ca - cb
        return (a.started_ts || 0) - (b.started_ts || 0)
      })
      .slice(0, 36)

    const dense = ringNodes.length > 16
    const vW = dense ? 740 : 680
    const vH = dense ? (hasAuth ? 496 : 464) : 420
    const cx = vW / 2
    const rCy = dense ? (hasAuth ? 280 : 238) : hasAuth ? 236 : vH / 2 - 4

    pos.set(graph.center.id, { x: cx, y: rCy, isCenter: true, isAuthority: false, data: graph.center })

    if (hasAuth) {
      const span = Math.min(240, (auth.length - 1) * 124)
      auth.forEach((an, idx) => {
        const ax = auth.length === 1 ? cx : cx - span / 2 + (idx * span) / (auth.length - 1)
        pos.set(an.id, { x: ax, y: 44, isCenter: false, isAuthority: true, data: an })
      })
    }

    const guides = []
    if (dense) {
      const innerCount = Math.min(14, ringNodes.length)
      const innerNodes = ringNodes.slice(0, innerCount)
      const outerNodes = ringNodes.slice(innerCount)
      const rx1 = 168
      const ry1 = hasAuth ? 96 : 108
      const rx2 = 304
      const ry2 = hasAuth ? 168 : 186
      guides.push({ rx: rx1, ry: ry1 }, { rx: rx2, ry: ry2 })
      innerNodes.forEach((n, idx) => {
        const theta = -Math.PI / 2 + (idx * 2 * Math.PI) / Math.max(1, innerNodes.length)
        pos.set(n.id, {
          x: cx + rx1 * Math.cos(theta),
          y: rCy + ry1 * Math.sin(theta),
          isCenter: false,
          isAuthority: false,
          data: n
        })
      })
      const outerTotal = Math.max(1, outerNodes.length)
      outerNodes.forEach((n, idx) => {
        const theta = -Math.PI / 2 + Math.PI / outerTotal + (idx * 2 * Math.PI) / outerTotal
        pos.set(n.id, {
          x: cx + rx2 * Math.cos(theta),
          y: rCy + ry2 * Math.sin(theta),
          isCenter: false,
          isAuthority: false,
          data: n
        })
      })
    } else {
      const rRx = 250
      const rRy = hasAuth ? 130 : 154
      guides.push({ rx: rRx, ry: rRy })
      const count = Math.max(1, ringNodes.length)
      ringNodes.forEach((n, idx) => {
        const theta = (hasAuth ? -Math.PI * 0.36 : -Math.PI / 2) + (idx * 2 * Math.PI) / count
        pos.set(n.id, {
          x: cx + rRx * Math.cos(theta),
          y: rCy + rRy * Math.sin(theta),
          isCenter: false,
          isAuthority: false,
          data: n
        })
      })
    }

    return {
      nodePos: pos,
      placedNodes: ringNodes,
      authorityNodes: auth,
      ringGuides: guides,
      stageW: vW,
      stageH: vH,
      stageCx: cx,
      ringCy: rCy,
      isDenseRing: dense
    }
  }, [graph.center, graph.clusters, replay.nodes])

  const activeEvent = replay.activeEvent
  const activeTargets = useMemo(() => new Set(eventTargets(activeEvent)), [activeEvent])

  const edgePaths = useMemo(() => {
    const out = []
    for (const e of replay.edges) {
      const p1 = nodePos.get(e.from_id)
      const p2 = nodePos.get(e.to_id)
      if (!p1 || !p2 || e.from_id === e.to_id) continue
      const geo = computeEdgeCurve(p1, p2, 34)
      const isHot =
        activeEvent &&
        activeEvent.from_id === e.from_id &&
        activeTargets.has(e.to_id) &&
        activeEvent.kind === e.kind
      const isHoverRelated = !hoverId || e.from_id === hoverId || e.to_id === hoverId
      const isClusterRelated = !selectedMemberSet || selectedMemberSet.has(e.from_id) || selectedMemberSet.has(e.to_id)
      out.push({
        key: `${e.from_id}->${e.to_id}:${e.kind}`,
        d: geo.d,
        midX: geo.midX,
        midY: geo.midY,
        tone: edgeTone(e.kind),
        isHot,
        dimmed: Boolean((hoverId && !isHoverRelated && !isHot) || (!hoverId && selectedMemberSet && !isClusterRelated && !isHot)),
        count: Number(e.count) || 1
      })
    }
    return out
  }, [replay.edges, nodePos, activeEvent, activeTargets, hoverId, selectedMemberSet])

  const depEdgePaths = useMemo(() => {
    const out = []
    const deps = Array.isArray(graph.dep_edges) ? graph.dep_edges : []
    for (let idx = 0; idx < deps.length; idx++) {
      const de = deps[idx]
      const p1 = nodePos.get(de.from_id)
      const p2 = nodePos.get(de.to_id)
      if (!p1 || !p2 || de.from_id === de.to_id) continue
      const geo = computeEdgeCurve(p1, p2, -22)
      const isHoverRelated = !hoverId || de.from_id === hoverId || de.to_id === hoverId
      out.push({
        key: `dep-${de.from_id}->${de.to_id}-${de.step_id || idx}`,
        d: geo.d,
        dimmed: Boolean(hoverId && !isHoverRelated)
      })
    }
    return out
  }, [graph.dep_edges, nodePos, hoverId])

  const allRenderNodes = useMemo(() => [...authorityNodes, ...placedNodes], [authorityNodes, placedNodes])

  const svgViewBox = useMemo(
    () => computeZoomedViewBox(stageW, stageH, zoom, stageCx, ringCy),
    [stageW, stageH, zoom, stageCx, ringCy]
  )

  const clusterGroups = useMemo(() => {
    const byId = new Map(replay.nodes.map(n => [n.id, n]))
    const used = new Set()
    const out = []
    for (const c of graph.clusters || []) {
      const list = (c.member_ids || [])
        .map(id => byId.get(id))
        .filter(n => n && n.id !== graph.center.id && !n.is_authority && n.cluster_id !== '__authority__')
      if (!list.length) continue
      list.forEach(n => used.add(n.id))
      out.push({ id: c.id, title: c.title, cluster: c, members: list })
    }
    const rest = placedNodes.filter(n => !used.has(n.id))
    if (rest.length) out.push({ id: 'other', title: t('graph.otherLane'), cluster: null, members: rest })
    return out
  }, [graph.clusters, graph.center.id, replay.nodes, placedNodes, t])

  const edgeStatsFor = useMemo(() => {
    const map = new Map()
    for (const e of replay.edges) {
      if (e.from_id === e.to_id) continue
      const cur = map.get(e.from_id) || { sent: 0, recv: 0, wait: false, pass: false }
      cur.sent += Number(e.count) || 1
      if (e.kind === 'need_decision' || e.kind === 'verdict_fail') cur.wait = true
      if (e.kind === 'verdict_pass') cur.pass = true
      map.set(e.from_id, cur)
      const curTo = map.get(e.to_id) || { sent: 0, recv: 0, wait: false, pass: false }
      curTo.recv += Number(e.count) || 1
      map.set(e.to_id, curTo)
    }
    return map
  }, [replay.edges])

  const calloutNode = activeEvent
    ? jsxs(
        'button',
        {
          type: 'button',
          className: 'hsw-event-callout',
          title: t('graph.openPost', activeEvent.seq),
          onClick: () => onOpenBoardSeq && onOpenBoardSeq(activeEvent.seq),
          children: [
            jsx('span', { className: 'hsw-mono hsw-callout-seq', children: t('feed.postTag', activeEvent.seq) }, 'seq'),
            jsx(
              'span',
              {
                className: 'hsw-callout-route',
                children: `@${activeEvent.from_label} → ${formatEventTargetsLabel(activeEvent)}`
              },
              'route'
            ),
            jsx(
              'span',
              {
                className: cn('hsw-callout-kind', `is-${edgeTone(activeEvent.kind)}`),
                children: kindLabel(t, activeEvent.kind)
              },
              'kind'
            ),
            jsx('span', { className: 'hsw-callout-text', children: activeEvent.summary }, 'txt')
          ]
        },
        'callout'
      )
    : jsx('div', { className: 'hsw-event-callout is-empty', children: t('graph.noEvents') }, 'callout-empty')

  const renderFlowPill = (n, { isCenter = false, isAuthority = false } = {}) => {
    const isHot = activeEvent && (activeEvent.from_id === n.id || activeTargets.has(n.id))
    const dotKind = nodeDotKind(n.replayState, n.replayRetired, n.waiting_on)
    const wakeCount = Number(n.wake_count) || 0
    const statusTxt = n.waiting_on
      ? t('overview.waitingOn', n.waiting_on)
      : stateWord(t, { state: n.replayState, display_state: n.replayState })
    const wakeTxt = wakeCount > 1 ? ` · ${t('members.wakeCount', wakeCount)}` : ''
    const eStat = edgeStatsFor.get(n.id)
    const edgeTotal = eStat ? eStat.sent + eStat.recv : 0
    const isDimmed = Boolean(
      !isCenter && !isAuthority && selectedMemberSet && !selectedMemberSet.has(n.id) && !isHot
    )

    return jsxs(
      'button',
      {
        type: 'button',
        className: cn(
          'hsw-mnode hsw-mflow-pill',
          isCenter && 'is-center',
          isAuthority && 'is-authority',
          n.replayRetired && 'is-retired',
          n.replayQueued && 'is-queued',
          dotKind === 'working' && 'is-working',
          isHot && 'is-hot',
          isDimmed && 'is-dimmed'
        ),
        disabled: !n.session,
        title: `@${n.label} · ${n.role_profile || n.avatar_role} · ${statusTxt}${wakeTxt}`,
        onMouseEnter: () => onHoverNode && onHoverNode(n.id),
        onMouseLeave: () => onHoverNode && onHoverNode(null),
        onClick: () => n.session && onSelectMember && onSelectMember(n.session),
        children: [
          jsxs(
            'span',
            {
              className: 'hsw-hex-av-wrap',
              children: [
                jsx(
                  RoleAvatar,
                  {
                    role: n.avatar_role || 'coder',
                    size: isCenter ? 28 : 26,
                    retired: Boolean(n.replayRetired),
                    state: n.replayState || n.state || '',
                    seed: n.session || n.id || n.label
                  },
                  'av'
                ),
                !isCenter ? jsx('span', { className: cn('hsw-hex-dot', `is-${dotKind}`) }, 'dot') : null
              ]
            },
            'avw'
          ),
          jsx('span', { className: 'hsw-mnode-label', children: n.label }, 'lbl'),
          edgeTotal > 0 ? jsx('span', { className: 'hsw-mono hsw-dim hsw-mflow-cnt', children: `⇄${edgeTotal}` }, 'ec') : null
        ]
      },
      n.id
    )
  }

  if (isNarrow) {
    return jsxs('div', {
      className: 'hsw-graph-stage hsw-mentions-stage hsw-mentions-compact',
      children: [
        jsxs(
          'div',
          {
            className: 'hsw-mflow-scroll',
            children: [
              authorityNodes.length
                ? jsxs(
                    'div',
                    {
                      className: 'hsw-mflow-tier',
                      children: [
                        jsx('span', { className: 'hsw-mflow-tier-lbl', children: t('graph.primary') }, 'lbl'),
                        jsx(
                          'div',
                          {
                            className: 'hsw-mflow-row',
                            children: authorityNodes.map(an => renderFlowPill(an, { isAuthority: true }))
                          },
                          'row'
                        )
                      ]
                    },
                    'auth-tier'
                  )
                : null,
              authorityNodes.length
                ? jsx('div', { className: 'hsw-mflow-arrow', 'aria-hidden': 'true', children: '↓' }, 'arr-1')
                : null,
              jsxs(
                'div',
                {
                  className: 'hsw-mflow-tier',
                  children: [
                    jsx('span', { className: 'hsw-mflow-tier-lbl', children: t('graph.coordinator') }, 'lbl'),
                    jsx(
                      'div',
                      {
                        className: 'hsw-mflow-row',
                        children: renderFlowPill(
                          { ...graph.center, replayState: replay.centerState, replayRetired: false, replayQueued: false },
                          { isCenter: true }
                        )
                      },
                      'row'
                    )
                  ]
                },
                'center-tier'
              ),
              clusterGroups.length
                ? jsx('div', { className: 'hsw-mflow-arrow', 'aria-hidden': 'true', children: '↓' }, 'arr-2')
                : null,
              jsxs(
                'div',
                {
                  className: 'hsw-mflow-lanes',
                  children: clusterGroups.map(grp =>
                    jsxs(
                      'div',
                      {
                        className: cn('hsw-mflow-lane', selectedClusterId === grp.id && 'is-selected'),
                        children: [
                          jsx(
                            'button',
                            {
                              type: 'button',
                              className: 'hsw-mflow-lane-head',
                              onClick: () => grp.cluster && onSelectCluster && onSelectCluster(grp.cluster),
                              children: grp.title
                            },
                            'head'
                          ),
                          jsx(
                            'div',
                            {
                              className: 'hsw-mflow-lane-nodes',
                              children: grp.members.map(n => renderFlowPill(n))
                            },
                            'nodes'
                          )
                        ]
                      },
                      grp.id
                    )
                  )
                },
                'lanes'
              )
            ]
          },
          'flow-scroll'
        ),
        calloutNode
      ]
    })
  }

  return jsxs('div', {
    className: 'hsw-graph-stage hsw-mentions-stage',
    children: [
      jsxs(
        'svg',
        {
          className: 'hsw-mentions-svg',
          viewBox: svgViewBox,
          preserveAspectRatio: 'xMidYMid meet',
          role: 'img',
          'aria-label': t('graph.mentions'),
          children: [
            jsx(MentionsSvgDefs, {}, 'defs'),
            ...ringGuides.map((g, gi) =>
              jsx('ellipse', { cx: stageCx, cy: ringCy, rx: g.rx, ry: g.ry, className: 'hsw-mentions-ring' }, `ring-${gi}`)
            ),
            ...depEdgePaths.map(dp =>
              jsx(
                'path',
                {
                  d: dp.d,
                  className: cn('hsw-dep-edge', dp.dimmed && 'is-dimmed'),
                  markerEnd: 'url(#hsw-arr-dep)'
                },
                dp.key
              )
            ),
            ...edgePaths.map(ep =>
              jsx(
                'path',
                {
                  d: ep.d,
                  className: cn(
                    'hsw-edge',
                    `is-${ep.tone}`,
                    ep.isHot && 'is-hot',
                    ep.dimmed && 'is-dimmed'
                  ),
                  markerEnd: `url(#hsw-arr-${ep.isHot ? 'hot' : ep.tone})`
                },
                ep.key
              )
            ),
            ...edgePaths.map(ep => {
              if (ep.count <= 1 || ep.dimmed) return null
              return jsxs(
                'g',
                {
                  className: cn('hsw-edge-badge', ep.isHot && 'is-hot'),
                  transform: `translate(${ep.midX.toFixed(1)}, ${ep.midY.toFixed(1)})`,
                  children: [
                    jsx(
                      'rect',
                      {
                        x: -11,
                        y: -7,
                        width: 22,
                        height: 14,
                        rx: 7,
                        className: 'hsw-edge-badge-bg'
                      },
                      'bg'
                    ),
                    jsx(
                      'text',
                      {
                        x: 0,
                        y: 3,
                        textAnchor: 'middle',
                        className: 'hsw-edge-badge-txt',
                        children: `×${ep.count}`
                      },
                      'txt'
                    )
                  ]
                },
                `cnt-${ep.key}`
              )
            }),
            jsx(
              'foreignObject',
              {
                x: stageCx - 61,
                y: ringCy - 30,
                width: 122,
                height: 60,
                className: 'hsw-hex-fo',
                children: jsxs('button', {
                  type: 'button',
                  className: cn(
                    'hsw-mnode is-center',
                    activeEvent && (activeEvent.from_id === graph.center.id || activeTargets.has(graph.center.id)) && 'is-hot'
                  ),
                  disabled: !graph.center.session,
                  onMouseEnter: () => onHoverNode && onHoverNode(graph.center.id),
                  onMouseLeave: () => onHoverNode && onHoverNode(null),
                  onClick: () => graph.center.session && onSelectMember && onSelectMember(graph.center.session),
                  children: [
                    jsx(
                      RoleAvatar,
                      {
                        role: graph.center.avatar_role || 'coordinator',
                        size: 30,
                        retired: replay.centerState === 'retired' || graph.center.state === 'retired',
                        state: replay.centerState || graph.center.state || '',
                        seed: graph.center.session || graph.center.id || 'coordinator'
                      },
                      'av'
                    ),
                    jsx('span', { className: 'hsw-mnode-label', children: graph.center.label || t('graph.coordinator') }, 'lbl')
                  ]
                })
              },
              'center-node'
            ),
            ...allRenderNodes.map(n => {
              const p = nodePos.get(n.id)
              if (!p) return null
              const isHot = activeEvent && (activeEvent.from_id === n.id || activeTargets.has(n.id))
              const dotKind = nodeDotKind(n.replayState, n.replayRetired, n.waiting_on)
              const wakeCount = Number(n.wake_count) || 0
              const isDimmed = Boolean(selectedMemberSet && !p.isAuthority && !selectedMemberSet.has(n.id) && !isHot)
              const statusTxt = n.waiting_on
                ? t('overview.waitingOn', n.waiting_on)
                : stateWord(t, { state: n.replayState, display_state: n.replayState })
              const wakeTxt = wakeCount > 1 ? ` · ${t('members.wakeCount', wakeCount)}` : ''
              const foW = isDenseRing && !p.isAuthority ? 94 : 110
              const foH = isDenseRing && !p.isAuthority ? 40 : 48
              return jsx(
                'foreignObject',
                {
                  x: p.x - foW / 2,
                  y: p.y - foH / 2,
                  width: foW,
                  height: foH,
                  className: 'hsw-hex-fo',
                  children: jsxs('button', {
                    type: 'button',
                    className: cn(
                      'hsw-mnode',
                      isDenseRing && !p.isAuthority && 'is-dense',
                      p.isAuthority && 'is-authority',
                      n.replayRetired && 'is-retired',
                      n.replayQueued && 'is-queued',
                      dotKind === 'working' && 'is-working',
                      isHot && 'is-hot',
                      isDimmed && 'is-dimmed'
                    ),
                    disabled: !n.session,
                    title: `@${n.label} · ${n.role_profile || n.avatar_role} · ${statusTxt}${wakeTxt}`,
                    onMouseEnter: () => onHoverNode && onHoverNode(n.id),
                    onMouseLeave: () => onHoverNode && onHoverNode(null),
                    onClick: () => n.session && onSelectMember && onSelectMember(n.session),
                    children: [
                      jsxs(
                        'span',
                        {
                          className: 'hsw-hex-av-wrap',
                          children: [
                            jsx(
                              RoleAvatar,
                              {
                                role: n.avatar_role,
                                size: 26,
                                retired: n.replayRetired,
                                state: n.replayState || n.state || '',
                                seed: n.session || n.id || n.label
                              },
                              'av'
                            ),
                            jsx('span', { className: cn('hsw-hex-dot', `is-${dotKind}`) }, 'dot')
                          ]
                        },
                        'avw'
                      ),
                      jsx('span', { className: 'hsw-mnode-label', children: n.label }, 'lbl')
                    ]
                  })
                },
                n.id
              )
            })
          ]
        },
        'svg'
      ),
      calloutNode
    ]
  })
})

function ScrubberTrack({ events, cursor, onScrub }) {
  const trackRef = useRef(null)
  const count = events.length

  const seekFromClientX = useCallback(
    clientX => {
      const node = trackRef.current
      if (!node || count <= 1) return
      const rect = node.getBoundingClientRect()
      if (!rect.width) return
      const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width))
      onScrub(Math.round(ratio * (count - 1)))
    },
    [count, onScrub]
  )

  const onPointerDown = useCallback(
    e => {
      if (count <= 1) return
      e.preventDefault()
      seekFromClientX(e.clientX)
      const onMove = ev => seekFromClientX(ev.clientX)
      const onUp = () => {
        window.removeEventListener('pointermove', onMove)
        window.removeEventListener('pointerup', onUp)
      }
      window.addEventListener('pointermove', onMove)
      window.addEventListener('pointerup', onUp)
    },
    [count, seekFromClientX]
  )

  const ratio = count > 1 ? Math.max(0, Math.min(1, cursor / (count - 1))) : 1
  const pct = ratio * 100

  return jsxs('div', {
    ref: trackRef,
    role: 'slider',
    tabIndex: count > 1 ? 0 : -1,
    className: cn('hsw-scrubber-track', count <= 1 && 'is-disabled'),
    'aria-label': 'Timeline position',
    'aria-valuemin': 0,
    'aria-valuemax': Math.max(0, count - 1),
    'aria-valuenow': Math.max(0, cursor),
    onPointerDown,
    onKeyDown: e => {
      if (count <= 1) return
      if (e.key === 'ArrowLeft') {
        e.preventDefault()
        onScrub(Math.max(0, cursor - 1))
      } else if (e.key === 'ArrowRight') {
        e.preventDefault()
        onScrub(Math.min(count - 1, cursor + 1))
      } else if (e.key === 'Home') {
        e.preventDefault()
        onScrub(0)
      } else if (e.key === 'End') {
        e.preventDefault()
        onScrub(count - 1)
      }
    },
    children: [
      jsx('div', { className: 'hsw-scrubber-rail' }, 'rail'),
      jsx('div', { className: 'hsw-scrubber-fill', style: { transform: `scaleX(${ratio.toFixed(4)})` } }, 'fill'),
      ...events.map((ev, idx) => {
        if (count <= 1) return null
        if (ev.kind !== 'need_decision' && ev.kind !== 'verdict_fail') return null
        const tickPct = (idx / (count - 1)) * 100
        const left = `clamp(3px, ${tickPct.toFixed(3)}%, calc(100% - 3px))`
        return jsx('span', { className: 'hsw-scrubber-tick', style: { left } }, `tk-${ev.seq}`)
      }),
      jsx(
        'div',
        {
          className: 'hsw-scrubber-thumb-pos',
          style: { left: `clamp(5px, ${pct.toFixed(3)}%, calc(100% - 5px))`, transform: 'translate3d(0, 0, 0)' },
          children: jsx('span', { className: 'hsw-scrubber-thumb' })
        },
        'thumb'
      )
    ]
  })
}

function buildTimelineModel(graph, state, replay, criticalOnly, t) {
  const d = state || {}
  const g = graph || {}
  const tl = (g && g.timeline) || {}
  const atLiveHead = Boolean(!replay || replay.activeEvent == null || (Array.isArray(tl.events) && tl.events.length && replay.activeEvent === tl.events[tl.events.length - 1]))
  const cutoffTs = !atLiveHead && replay && replay.activeEvent && Number(replay.activeEvent.ts) > 0 ? Number(replay.activeEvent.ts) : Infinity

  const criticalSteps = new Set(Array.isArray(tl.critical_path_steps) ? tl.critical_path_steps.map(s => String(s)) : [])
  const rawLanes = Array.isArray(tl.lanes) && tl.lanes.length ? tl.lanes : null
  const nodeById = new Map()
  for (const n of (replay && replay.nodes) || g.nodes || []) {
    if (n && n.id) nodeById.set(String(n.id), n)
  }

  let lanes = []
  if (rawLanes) {
    lanes = rawLanes.map((ln, idx) => {
      const spans = Array.isArray(ln.spans) ? ln.spans : []
      const handoffs = Array.isArray(ln.handoffs) ? ln.handoffs : []
      const nodeMatch = nodeById.get(String(ln.id || ln.session || ln.label)) || null
      const normSpans = spans
        .map((sp, sIdx) => ({
          id: String(sp.id || `${sp.step_id || idx}-${sIdx}`),
          step_id: sp.step_id != null ? String(sp.step_id) : '',
          start_ts: Number(sp.start_ts ?? sp.started_ts ?? 0),
          end_ts: Number(sp.end_ts ?? sp.ended_ts ?? sp.finished_ts ?? sp.start_ts ?? 0),
          state: String(sp.state || sp.status || sp.kind || ln.display_state || ln.state || 'done').toLowerCase(),
          label: String(sp.label || sp.title || ln.role_profile || ''),
          handoff_seq: Number(sp.handoff_seq || 0),
          critical: Boolean(sp.critical || (sp.step_id != null && criticalSteps.has(String(sp.step_id))))
        }))
        .filter(sp => sp.start_ts <= cutoffTs)
      const mergedHandoffs = []
      const seenHandoffSeq = new Set()
      for (const hf of handoffs) {
        const seq = Number(hf.seq || hf.board_seq || 0)
        const ts = Number(hf.ts || 0)
        if (!seq || ts > cutoffTs || seenHandoffSeq.has(seq)) continue
        seenHandoffSeq.add(seq)
        mergedHandoffs.push({
          seq,
          ts,
          to_label: cleanHandle(hf.to_label || hf.to_id || ''),
          summary: cleanUiText(hf.summary || '')
        })
      }
      for (const sp of normSpans) {
        if (!sp.handoff_seq || sp.end_ts > cutoffTs || seenHandoffSeq.has(sp.handoff_seq)) continue
        seenHandoffSeq.add(sp.handoff_seq)
        mergedHandoffs.push({
          seq: sp.handoff_seq,
          ts: sp.end_ts,
          to_label: '',
          summary: cleanUiText(sp.label || '')
        })
      }
      return {
        id: String(ln.id || ln.session || ln.label || `lane-${idx}`),
        label: cleanHandle(ln.label || ln.name || (nodeMatch && nodeMatch.label) || `agent-${idx + 1}`),
        avatar_role: ln.avatar_role || (nodeMatch && nodeMatch.avatar_role) || normalizeAvatarRole('', ln.role_profile || '', ln.label),
        role_profile: friendlyRoleLabel(ln.role_profile || (nodeMatch && nodeMatch.role_profile) || ''),
        session: ln.session || (nodeMatch && nodeMatch.session) || '',
        state: ln.display_state || ln.state || (nodeMatch && (nodeMatch.replayState || nodeMatch.state)) || 'idle',
        spans: normSpans,
        handoffs: mergedHandoffs
      }
    })
  } else {
    const events = Array.isArray(tl.events) ? tl.events.filter(ev => (Number(ev.ts) || 0) <= cutoffTs) : []
    const actorIds = []
    const actorMeta = new Map()
    const pushActor = (id, meta) => {
      if (!id) return
      const key = String(id)
      if (!actorMeta.has(key)) {
        actorIds.push(key)
        actorMeta.set(key, meta)
      }
    }
    if (g.center && g.center.id) {
      pushActor(g.center.id, {
        id: g.center.id,
        label: g.center.label || 'primary',
        avatar_role: g.center.avatar_role || 'primary',
        role_profile: friendlyRoleLabel(g.center.avatar_role || g.center.label || 'primary'),
        session: g.center.session || '',
        state: (replay && replay.centerState) || g.center.state || 'active',
        started_ts: g.center.started_ts || 0
      })
    }
    for (const n of (replay && replay.nodes) || g.nodes || []) {
      pushActor(n.id, {
        id: n.id,
        label: n.label,
        avatar_role: n.avatar_role || 'coder',
        role_profile: friendlyRoleLabel(n.role_profile || ''),
        session: n.session || '',
        state: n.replayState || n.state || 'idle',
        started_ts: n.started_ts || 0
      })
    }
    const baseMaxTs = events.reduce((mx, ev) => Math.max(mx, Number(ev.ts) || 0), 0) || Math.round(Date.now() / 1000)
    const baseMinTs = events.reduce((mn, ev) => (Number(ev.ts) > 0 ? Math.min(mn, Number(ev.ts)) : mn), Infinity)
    const fallbackStart = Number.isFinite(baseMinTs) ? baseMinTs : baseMaxTs - 60

    lanes = actorIds.map((id, idx) => {
      const m = actorMeta.get(id)
      const myEvents = events.filter(ev => String(ev.from_id || '') === id || (Array.isArray(ev.targets) && ev.targets.map(String).includes(id)))
      const firstTs = Number(m.started_ts) > 0 ? Number(m.started_ts) : myEvents.length ? Number(myEvents[0].ts) || fallbackStart : fallbackStart + idx * 4
      const lastTs = myEvents.length ? Number(myEvents[myEvents.length - 1].ts) || baseMaxTs : firstTs + (isWorkingState(m.state) ? 18 : 8)
      const stLower = String(m.state || '').toLowerCase()
      const crit = criticalSteps.has(id) || isWorkingState(stLower) || stLower === 'blocked' || stLower === 'error'
      return {
        id,
        label: cleanHandle(m.label || id),
        avatar_role: m.avatar_role || 'coder',
        role_profile: m.role_profile || '',
        session: m.session || '',
        state: stLower,
        spans: [
          {
            id: `${id}-span`,
            step_id: '',
            start_ts: firstTs,
            end_ts: Math.max(firstTs + 2, lastTs),
            state: stLower,
            label: m.role_profile || stateWord(typeof t === 'function' ? t : k => k, { state: stLower }),
            critical: crit
          }
        ],
        handoffs: myEvents
          .filter(ev => String(ev.from_id || '') === id)
          .map(ev => ({
            seq: Number(ev.seq || 0),
            ts: Number(ev.ts) || firstTs,
            to_label: cleanHandle((Array.isArray(ev.to_labels) && ev.to_labels[0]) || ev.to_label || (ev.targets && ev.targets[0]) || ''),
            summary: cleanUiText(ev.summary || '')
          }))
      }
    })
  }

  let minTs = Infinity
  let maxTs = -Infinity
  for (const ln of lanes) {
    for (const sp of ln.spans) {
      if (sp.start_ts > 0) minTs = Math.min(minTs, sp.start_ts)
      if (sp.end_ts > 0) maxTs = Math.max(maxTs, sp.end_ts)
      if (sp.end_ts > 0) minTs = Math.min(minTs, sp.end_ts)
    }
    for (const hf of ln.handoffs) {
      if (hf.ts > 0) {
        minTs = Math.min(minTs, hf.ts)
        maxTs = Math.max(maxTs, hf.ts)
      }
    }
  }
  if (!Number.isFinite(minTs) || !Number.isFinite(maxTs)) {
    minTs = 0
    maxTs = Math.max(10, lanes.length * 10)
    lanes.forEach((ln, idx) => {
      if (!ln.spans.length) {
        ln.spans.push({
          id: `${ln.id}-default`,
          step_id: '',
          start_ts: idx * 6,
          end_ts: idx * 6 + 8,
          state: ln.state || 'idle',
          label: ln.role_profile || '',
          critical: criticalOnly ? false : true
        })
      }
    })
  }
  const totalSpan = Math.max(1, maxTs - minTs)
  const hasAnyCritical = lanes.some(ln => ln.spans.some(sp => sp.critical))
  return { lanes, minTs, maxTs, totalSpan, hasAnyCritical }
}

const TimelineCanvas = memo(function TimelineCanvas({
  graph,
  state,
  replay,
  criticalOnly = false,
  onSelectMember,
  onOpenBoardSeq,
  onHoverNode,
  t
}) {
  const model = useMemo(() => buildTimelineModel(graph, state, replay, criticalOnly, t), [graph, state, replay, criticalOnly, t])
  const { lanes, minTs, totalSpan, hasAnyCritical } = model

  if (!lanes.length) {
    return jsx(
      'div',
      {
        className: 'hsw-graph-stage hsw-timeline-stage',
        children: jsx(PanelEmpty, { icon: 'graph', title: t('graph.timeline'), description: t('timeline.empty') }, 'empty')
      },
      'tl-empty'
    )
  }

  return jsxs('div', {
    className: 'hsw-graph-stage hsw-timeline-stage',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-tl-axis hsw-mono',
          children: [
            jsx('span', { children: '0s' }, 's'),
            jsx('span', { children: t('timeline.duration', Math.max(1, Math.round(totalSpan))) }, 'e')
          ]
        },
        'axis'
      ),
      jsx(
        'div',
        {
          className: 'hsw-tl-list',
          children: lanes.map(ln => {
            const st = String(ln.state || 'idle').toLowerCase()
            const stCls = isWorkingState(st)
              ? 'is-working'
              : isCancelledState(st)
                ? 'is-cancelled'
                : st === 'blocked' || st === 'error' || st === 'failed'
                  ? 'is-blocked'
                  : st === 'done' || st === 'retired'
                    ? 'is-done'
                    : 'is-waiting'
            const laneCrit = ln.spans.some(sp => sp.critical)
            const laneDimmed = Boolean(criticalOnly && hasAnyCritical && !laneCrit)
            return jsxs(
              'div',
              {
                className: cn('hsw-tl-row', laneDimmed && 'is-dimmed'),
                children: [
                  jsxs(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-tl-actor',
                      disabled: !ln.session,
                      title: ln.session ? t('graph.openMember', ln.label) : ln.label,
                      onMouseEnter: () => onHoverNode && onHoverNode(ln.id),
                      onMouseLeave: () => onHoverNode && onHoverNode(null),
                      onClick: () => ln.session && onSelectMember && onSelectMember(ln.session),
                      children: [
                        jsx(
                          RoleAvatar,
                          {
                            role: ln.avatar_role || 'coder',
                            size: 28,
                            retired: st === 'retired',
                            state: ln.state || '',
                            seed: ln.session || ln.id || ln.label
                          },
                          'av'
                        ),
                        jsxs(
                          'span',
                          {
                            className: 'hsw-tl-actor-meta',
                            children: [
                              jsx('span', { className: 'hsw-tl-name', children: `@${ln.label}` }, 'nm'),
                              ln.role_profile ? jsx('span', { className: 'hsw-tl-role', children: ln.role_profile }, 'rl') : null
                            ]
                          },
                          'meta'
                        )
                      ]
                    },
                    'actor'
                  ),
                  jsxs(
                    'div',
                    {
                      className: 'hsw-tl-track',
                      children: [
                        ...(ln.spans.length
                          ? ln.spans.map((sp, i) => {
                              const leftPct = Math.max(0, Math.min(96, ((sp.start_ts - minTs) / totalSpan) * 100))
                              const endTs = Math.max(sp.start_ts, sp.end_ts)
                              const rawW = ((endTs - sp.start_ts) / totalSpan) * 100
                              const widthPct = Math.max(3.5, Math.min(100 - leftPct, rawW))
                              const spState = String(sp.state || st).toLowerCase()
                              const spCls = isWorkingState(spState)
                                ? 'is-working'
                                : isCancelledState(spState)
                                  ? 'is-cancelled'
                                  : spState === 'blocked' || spState === 'error' || spState === 'failed'
                                    ? 'is-blocked'
                                    : spState === 'done' || spState === 'retired'
                                      ? 'is-done'
                                      : stCls
                              const dimBar = Boolean(criticalOnly && hasAnyCritical && !sp.critical)
                              const durSec = Math.max(1, Math.round(endTs - sp.start_ts))
                              return jsx(
                                'span',
                                {
                                  className: cn('hsw-tl-bar', spCls, sp.critical && 'is-critical', dimBar && 'is-dimmed'),
                                  style: { left: `${leftPct.toFixed(2)}%`, width: `${widthPct.toFixed(2)}%` },
                                  title: `${sp.label || ln.label} · ${t('timeline.duration', durSec)}`,
                                  children: widthPct >= 14 && sp.label ? jsx('span', { className: 'hsw-tl-bar-lbl', children: sp.label }, 'l') : null
                                },
                                sp.id || `sp-${i}`
                              )
                            })
                          : [
                              jsx(
                                'span',
                                {
                                  className: cn('hsw-tl-bar', stCls),
                                  style: { left: '0%', width: '12%' }
                                },
                                'empty-bar'
                              )
                            ]),
                        ...ln.handoffs.map((hf, hi) => {
                          if (!hf.seq) return null
                          const dotPct = Math.max(1.5, Math.min(97.5, ((hf.ts - minTs) / totalSpan) * 100))
                          return jsx(
                            'button',
                            {
                              type: 'button',
                              className: 'hsw-tl-dot hsw-mono',
                              style: { left: `${dotPct.toFixed(2)}%` },
                              title: `${t('graph.openPost', hf.seq)}${hf.summary ? ` — ${hf.summary}` : ''}`,
                              onClick: () => onOpenBoardSeq && onOpenBoardSeq(hf.seq),
                              children: t('timeline.handoff', hf.seq)
                            },
                            `hf-${hf.seq}-${hi}`
                          )
                        })
                      ]
                    },
                    'track'
                  )
                ]
              },
              ln.id
            )
          })
        },
        'list'
      )
    ]
  })
})

export const GraphTab = memo(function GraphTab({
  state,
  onSelectMember,
  onOpenBoardSeq,
  onSelectWorkstream,
  t,
  initialMode = 'hive',
  modeNonce = 0,
  initialWidth = 0
}) {
  const hasGraphSliceRev = Boolean(state && state.slice_revs && state.slice_revs.graph)
  const graphRev = hasGraphSliceRev ? state.slice_revs.graph : ''
  const graphClosed = Boolean(state && state.status && state.status.closed)
  const graphReopened = Boolean(state && state.status && state.status.reopened)
  const graphRunStatus = String((state && state.status && state.status.run_status) || '')
  const graph = useMemo(
    () => normalizeGraphData(state),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [hasGraphSliceRev ? graphRev : state, state && state.graph, graphClosed, graphReopened, graphRunStatus]
  )
  const events = (graph && graph.timeline && graph.timeline.events) || []

  const memberLiveMap = useMemo(() => {
    const map = new Map()
    const list = (state && Array.isArray(state.members) ? state.members : [])
    for (const m of list) {
      if (m && m.session) map.set(m.session, m)
    }
    return map
  }, [state && state.members])

  const graphRef = useRef(null)
  const stageWidth = useGraphStageWidth(graphRef, initialWidth)
  const isNarrow = stageWidth > 0 && stageWidth < 460

  const [mode, setMode] = useState(initialMode)
  const [criticalPath, setCriticalPath] = useState(false)
  const [isLive, setIsLive] = useState(true)
  const [cursorSeq, setCursorSeq] = useState(null)
  const [playing, setPlaying] = useState(false)
  const [speed, setSpeed] = useState(1)
  const [pacing, setPacing] = useState('even')
  const [selectedClusterId, setSelectedClusterId] = useState(null)
  const [hoverId, setHoverId] = useState(null)
  const [zoom, setZoom] = useState(1)
  const prevGraphClosedRef = useRef(graphClosed)

  useEffect(() => {
    if (prevGraphClosedRef.current && !graphClosed) {
      setPlaying(false)
      setIsLive(true)
    }
    prevGraphClosedRef.current = graphClosed
  }, [graphClosed])

  useEffect(() => {
    if (modeNonce > 0 && initialMode) setMode(initialMode)
  }, [modeNonce, initialMode])

  useEffect(() => {
    if (isNarrow && zoom !== 1) setZoom(1)
  }, [isNarrow, zoom])

  const effCursor = useMemo(() => {
    if (isLive || events.length === 0) return Math.max(0, events.length - 1)
    if (cursorSeq != null) {
      const exact = events.findIndex(e => Number(e.seq) === Number(cursorSeq))
      if (exact >= 0) return exact
      const after = events.findIndex(e => Number(e.seq) >= Number(cursorSeq))
      if (after >= 0) return after
    }
    return Math.max(0, events.length - 1)
  }, [isLive, events, cursorSeq])

  useEffect(() => {
    if (!playing || events.length <= 1) return undefined
    const nextIdx = effCursor + 1
    if (nextIdx >= events.length) {
      setPlaying(false)
      setIsLive(true)
      setCursorSeq(events[events.length - 1]?.seq ?? null)
      return undefined
    }
    let delay = Math.round(900 / speed)
    if (pacing === 'realtime') {
      const dtMs = Math.max(0, ((events[nextIdx].ts || 0) - (events[effCursor].ts || 0)) * 1000)
      delay = Math.max(180, Math.min(2200, Math.round(dtMs / speed)))
    }
    const timer = setTimeout(() => {
      if (nextIdx >= events.length - 1) {
        setCursorSeq(events[events.length - 1]?.seq ?? null)
        setPlaying(false)
        setIsLive(true)
      } else {
        setIsLive(false)
        setCursorSeq(events[nextIdx]?.seq ?? null)
      }
    }, delay)
    return () => clearTimeout(timer)
  }, [playing, effCursor, events, speed, pacing])

  const replay = useMemo(() => {
    if (!graph) {
      return {
        nodes: [],
        clusterMap: new Map(),
        edges: [],
        activeEvent: null,
        centerDone: 0,
        centerCancelled: 0,
        centerTotal: 0,
        centerState: 'idle'
      }
    }
    const atLiveHead = isLive || events.length === 0 || effCursor >= events.length - 1
    const activeEvent = events.length ? events[effCursor] : null

    if (atLiveHead) {
      const clusterMap = new Map(graph.clusters.map(c => [c.id, c]))
      const centerCancelled = Number(graph.center.cancelled) || 0
      const centerDone = Number(graph.center.done) || 0
      const centerTotal = Number(graph.center.total) || 0
      const rawCenterState = String(graph.center.state || 'idle').toLowerCase()
      const centerState =
        (centerCancelled > 0 && centerDone < centerTotal && (rawCenterState === 'done' || rawCenterState === 'idle')) ||
        (graph.scope_cancelled && rawCenterState === 'done')
          ? 'cancelled'
          : graph.center.state || 'idle'
      return {
        nodes: graph.nodes.map(n => ({
          ...n,
          replayState: n.state,
          replayRetired: Boolean(n.retired),
          replayQueued: false
        })),
        clusterMap,
        edges: graph.edges,
        activeEvent,
        centerDone,
        centerCancelled,
        centerTotal,
        centerState
      }
    }

    const slice = events.slice(0, effCursor + 1)
    const cutTs = activeEvent ? Number(activeEvent.ts) || 0 : 0
    const lastByNode = new Map()
    const edgeAgg = new Map()

    for (const ev of slice) {
      const targets = eventTargets(ev)
      if (ev.from_id) lastByNode.set(ev.from_id, { role: 'from', ev })
      for (const tid of targets) {
        lastByNode.set(tid, { role: 'to', ev })
        if (ev.from_id && ev.from_id !== tid) {
          const key = `${ev.from_id}->${tid}:${ev.kind}`
          const prev = edgeAgg.get(key)
          if (prev) {
            prev.count += 1
            prev.last_seq = ev.seq
          } else {
            edgeAgg.set(key, {
              from_id: ev.from_id,
              to_id: tid,
              kind: ev.kind,
              count: 1,
              last_seq: ev.seq
            })
          }
        }
      }
    }

    const nodes = graph.nodes.map(n => {
      const started = Number(n.started_ts) || 0
      const retiredAt = n.retired_ts ? Number(n.retired_ts) : (n.retired ? Number(n.ended_ts) || 0 : 0)
      if (started && cutTs && started > cutTs) {
        return { ...n, replayState: 'queued', replayRetired: false, replayQueued: true }
      }
      if (retiredAt && cutTs && retiredAt <= cutTs) {
        return {
          ...n,
          replayState: n.final_step_state === 'failed' ? 'failed' : 'retired',
          replayRetired: Boolean(n.retired),
          replayQueued: false
        }
      }
      const touch = lastByNode.get(n.id)
      let st = 'working'
      if (touch) {
        const k = touch.ev.kind
        if ((touch.role === 'from' && k === 'need_decision') || (touch.role === 'to' && k === 'verdict_fail')) {
          st = 'waiting_escalation'
        } else if (touch.role === 'to') {
          st = k === 'verdict_pass' ? 'waiting' : 'working'
        } else if (touch.role === 'from') {
          st = 'waiting'
        }
      }
      return { ...n, replayState: st, replayRetired: false, replayQueued: false }
    })

    const nodeLookup = new Map(nodes.map(n => [n.id, n]))
    const clusterMap = new Map()
    let totalDone = 0
    let totalSteps = 0

    for (const c of graph.clusters) {
      const cNodes = (c.member_ids || []).map(id => nodeLookup.get(id)).filter(Boolean)
      const cTotal = Number(c.total) || cNodes.length
      const doneMembers = cNodes.filter(n => n.replayState === 'done' || n.replayState === 'waiting' || n.replayRetired).length
      const ratioDone = cNodes.length ? Math.round((doneMembers / cNodes.length) * cTotal) : 0
      const cDone = Math.min(cTotal, ratioDone)
      const hasWait = cNodes.some(n => n.replayState === 'waiting_escalation' || n.replayState === 'failed')
      const hasActive = cNodes.some(n => n.replayState === 'working' || n.replayState === 'active')
      const cState =
        cTotal > 0 && cDone >= cTotal && !hasActive && !hasWait
          ? 'done'
          : hasWait
            ? 'blocked'
            : hasActive
              ? 'active'
              : 'waiting'
      clusterMap.set(c.id, { ...c, done: cDone, total: cTotal, state: cState })
      totalDone += cDone
      totalSteps += cTotal
    }

    const centerState =
      totalSteps > 0 && totalDone >= totalSteps
        ? 'done'
        : activeEvent && activeEvent.kind === 'need_decision'
          ? 'waiting'
          : 'active'

    return {
      nodes,
      clusterMap,
      edges: [...edgeAgg.values()],
      activeEvent,
      centerDone: totalDone,
      centerCancelled: 0,
      centerTotal: graph.center.total || totalSteps,
      centerState
    }
  }, [graph, events, isLive, effCursor])

  const scrubTo = useCallback(
    idx => {
      const max = Math.max(0, events.length - 1)
      const clamped = Math.max(0, Math.min(max, idx))
      setPlaying(false)
      setCursorSeq(events[clamped]?.seq ?? null)
      setIsLive(clamped >= max)
    },
    [events]
  )

  const togglePlay = useCallback(() => {
    if (events.length <= 1) return
    if (playing) {
      setPlaying(false)
      return
    }
    if (isLive || effCursor >= events.length - 1) {
      setIsLive(false)
      setCursorSeq(events[0]?.seq ?? null)
    }
    setPlaying(true)
  }, [events, playing, isLive, effCursor])

  const jumpLive = useCallback(() => {
    setPlaying(false)
    setIsLive(true)
    setCursorSeq(events[events.length - 1]?.seq ?? null)
  }, [events])

  const handleSelectCluster = useCallback(cluster => {
    setSelectedClusterId(prev => (prev === cluster.id ? null : cluster.id))
  }, [])

  const selectedCluster = useMemo(() => {
    if (!graph || !selectedClusterId) return null
    return replay.clusterMap.get(selectedClusterId) || (graph.clusters || []).find(c => c.id === selectedClusterId) || null
  }, [graph, replay.clusterMap, selectedClusterId])

  const selectedClusterNodes = useMemo(() => {
    if (!selectedCluster) return []
    const byId = new Map(replay.nodes.map(n => [n.id, n]))
    return (selectedCluster.member_ids || []).map(id => byId.get(id)).filter(Boolean)
  }, [selectedCluster, replay.nodes])

  const hoveredNode = useMemo(() => {
    if (!hoverId || !graph) return null
    if (graph.center && graph.center.id === hoverId) {
      return {
        ...graph.center,
        replayState: replay.centerState,
        replayRetired: false,
        waiting_on: ''
      }
    }
    return replay.nodes.find(n => n.id === hoverId) || null
  }, [hoverId, graph, replay])

  const hoveredLiveMeta = hoveredNode ? memberLiveMap.get(hoveredNode.session || hoveredNode.id) || null : null

  if (!graph) {
    return jsx('div', {
      ref: graphRef,
      className: 'hsw-graph',
      children: jsx(PanelEmpty, { icon: 'graph', title: t('tab.graph'), description: t('graph.empty') }, 'empty')
    })
  }

  const totalPosts = Number(graph.timeline?.total_posts ?? events.length) || 0
  const spanStr = formatSpan(graph.timeline?.span_seconds)
  const canStep = events.length > 1

  return jsxs('div', {
    ref: graphRef,
    className: cn('hsw-graph', isNarrow && 'is-narrow'),
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-graph-scrubber',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-scrub-btns',
                children: [
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-scrub-btn',
                      disabled: !canStep || effCursor === 0,
                      title: t('graph.first'),
                      'aria-label': t('graph.first'),
                      onClick: () => scrubTo(0),
                      children: '|<'
                    },
                    'first'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-scrub-btn',
                      disabled: !canStep || effCursor === 0,
                      title: t('graph.prev'),
                      'aria-label': t('graph.prev'),
                      onClick: () => scrubTo(effCursor - 1),
                      children: '<'
                    },
                    'prev'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: cn('hsw-scrub-btn is-play', playing && 'is-on'),
                      disabled: !canStep,
                      title: t(playing ? 'graph.pause' : 'graph.play'),
                      'aria-label': t(playing ? 'graph.pause' : 'graph.play'),
                      onClick: togglePlay,
                      children: playing ? '||' : '▶'
                    },
                    'play'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-scrub-btn',
                      disabled: !canStep || effCursor >= events.length - 1,
                      title: t('graph.next'),
                      'aria-label': t('graph.next'),
                      onClick: () => scrubTo(effCursor + 1),
                      children: '>'
                    },
                    'next'
                  )
                ]
              },
              'btns'
            ),
            jsx(ScrubberTrack, { events, cursor: effCursor, onScrub: scrubTo }, 'track'),
            jsxs(
              'button',
              {
                type: 'button',
                className: cn('hsw-live-btn', isLive && 'is-live'),
                title: isLive ? t('graph.goLive') : `${t('graph.postOf', effCursor + 1, Math.max(1, events.length))} — ${t('graph.goLive')}`,
                onClick: jumpLive,
                children: [
                  jsx('span', { className: 'hsw-live-dot', 'aria-hidden': 'true' }, 'dot'),
                  jsx(
                    'span',
                    {
                      children: isLive
                        ? t('graph.live')
                        : t('graph.postOf', effCursor + 1, Math.max(1, events.length))
                    },
                    'lbl'
                  )
                ]
              },
              'live'
            )
          ]
        },
        'scrubber'
      ),

      jsxs(
        'div',
        {
          className: 'hsw-graph-bar',
          children: [
            jsx(
              AbsorbMetric,
              {
                rawValue: totalPosts,
                format: v => t('graph.postsOver', Math.round(v), spanStr),
                deltaFormat: d => Math.round(d),
                tone: 'muted',
                gainTone: 'posts',
                placement: 'compact',
                animate: isLive,
                metricKey: `graph:${((state && (state.root_swarm || state.swarm)) || {}).scope_id || 'room'}:posts`,
                className: 'hsw-graph-stats'
              },
              'stats'
            ),
            jsxs(
              'div',
              {
                className: 'hsw-graph-controls',
                children: [
                  jsxs(
                    'div',
                    {
                      className: 'hsw-seg',
                      role: 'group',
                      'aria-label': t('graph.viewMode'),
                      children: [
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: cn('hsw-seg-btn', mode === 'hive' && 'is-on'),
                            'aria-pressed': mode === 'hive',
                            onClick: () => setMode('hive'),
                            children: t('graph.hive')
                          },
                          'hive'
                        ),
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: cn('hsw-seg-btn', mode === 'mentions' && 'is-on'),
                            'aria-pressed': mode === 'mentions',
                            onClick: () => setMode('mentions'),
                            children: t('graph.mentions')
                          },
                          'mentions'
                        ),
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: cn('hsw-seg-btn', mode === 'timeline' && 'is-on'),
                            'aria-pressed': mode === 'timeline',
                            onClick: () => setMode('timeline'),
                            children: t('graph.timeline')
                          },
                          'timeline'
                        )
                      ]
                    },
                    'seg'
                  ),
                  mode === 'timeline'
                    ? jsx(
                        'button',
                        {
                          type: 'button',
                          className: cn('hsw-graph-pill', criticalPath && 'is-on'),
                          'aria-pressed': criticalPath,
                          onClick: () => setCriticalPath(v => !v),
                          children: t('timeline.criticalPath')
                        },
                        'crit'
                      )
                    : !isNarrow
                      ? jsxs(
                          'div',
                          {
                            className: 'hsw-zoom-group',
                          role: 'group',
                          'aria-label': t('graph.zoomLabel'),
                          children: [
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-graph-pill hsw-zoom-btn',
                                disabled: zoom <= 1.01,
                                title: t('graph.zoomOut'),
                                'aria-label': t('graph.zoomOut'),
                                onClick: () => setZoom(z => Math.max(1, Number((z - 0.25).toFixed(2)))),
                                children: '−'
                              },
                              'zout'
                            ),
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: cn('hsw-graph-pill hsw-zoom-fit', zoom <= 1.01 && 'is-on'),
                                title: t('graph.zoomFit'),
                                onClick: () => setZoom(1),
                                children: t('graph.zoomFit')
                              },
                              'zfit'
                            ),
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-graph-pill hsw-zoom-btn',
                                disabled: zoom >= 1.75,
                                title: t('graph.zoomIn'),
                                'aria-label': t('graph.zoomIn'),
                                onClick: () => setZoom(z => Math.min(1.75, Number((z + 0.25).toFixed(2)))),
                                children: '+'
                              },
                              'zin'
                            )
                          ]
                        },
                        'zoom'
                      )
                    : null,
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-graph-pill',
                      onClick: () => setPacing(p => (p === 'even' ? 'realtime' : 'even')),
                      children: t(pacing === 'even' ? 'graph.evenPacing' : 'graph.realTime')
                    },
                    'pace'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-graph-pill hsw-mono',
                      onClick: () => setSpeed(s => (s === 1 ? 2 : s === 2 ? 4 : 1)),
                      children: `${speed}x`
                    },
                    'spd'
                  )
                ]
              },
              'ctrls'
            )
          ]
        },
        'bar'
      ),

      selectedCluster
        ? jsxs(
            'div',
            {
              className: 'hsw-graph-cluster-bar',
              children: [
                jsx('span', { className: 'hsw-cluster-bar-title', children: selectedCluster.title }, 'ttl'),
                jsx(
                  DualAbsorbMetric,
                  {
                    primary: selectedCluster.done,
                    secondary: selectedCluster.total,
                    format: (d, tot) => `${Math.round(d)}/${Math.round(tot)}`,
                    tone: 'dim',
                    primaryGainTone: 'good',
                    secondaryGainTone: 'info',
                    placement: 'compact',
                    animate: isLive,
                    className: 'hsw-mono hsw-dim'
                  },
                  'cnt'
                ),
                Number(selectedCluster.cancelled) > 0
                  ? jsx('span', { className: 'hsw-stopped-pill hsw-mono', children: t('overview.stoppedTag', Number(selectedCluster.cancelled)) }, 'stp')
                  : isCancelledState(selectedCluster.state)
                    ? jsx('span', { className: 'hsw-ws-state is-cancelled', children: t('state.cancelled') }, 'canc')
                    : null,
                selectedClusterNodes.length
                  ? jsx(
                      'div',
                      {
                        className: 'hsw-cluster-bar-members',
                        children: selectedClusterNodes.slice(0, 6).map(n =>
                          jsx(
                            'button',
                            {
                              type: 'button',
                              className: cn('hsw-ws-chip', `is-${wsChipTone(n)}`),
                              onClick: () => n.session && onSelectMember && onSelectMember(n.session),
                              children: `@${n.label}`
                            },
                            n.id
                          )
                        )
                      },
                      'mems'
                    )
                  : null,
                !isNarrow && mode === 'hive'
                  ? jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-cluster-bar-btn hsw-cluster-zoom-btn',
                        onClick: () => setZoom(z => (z > 1.05 ? 1 : 1.5)),
                        children: zoom > 1.05 ? t('graph.zoomFit') : t('graph.zoomCluster')
                      },
                      'zoom'
                    )
                  : null,
                onSelectWorkstream
                  ? jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-cluster-bar-btn',
                        onClick: () => onSelectWorkstream(selectedCluster.id),
                        children: t('graph.openOverview')
                      },
                      'open'
                    )
                  : null,
                jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-cluster-bar-close',
                    'aria-label': t('feed.collapse'),
                    onClick: () => setSelectedClusterId(null),
                    children: '✕'
                  },
                  'x'
                )
              ]
            },
            'cluster-bar'
          )
        : null,

      jsxs(
        'div',
        {
          className: 'hsw-graph-stage-wrap',
          children: [
            mode === 'hive'
              ? jsx(
                  HiveCanvas,
                  {
                    graph,
                    replay,
                    selectedClusterId,
                    onSelectCluster: handleSelectCluster,
                    onSelectMember,
                    onHoverNode: setHoverId,
                    zoom,
                    isNarrow,
                    t,
                    isLive
                  },
                  'hive-canvas'
                )
              : mode === 'timeline'
                ? jsx(
                    TimelineCanvas,
                    {
                      graph,
                      state,
                      replay,
                      criticalOnly: criticalPath,
                      onSelectMember,
                      onOpenBoardSeq,
                      onHoverNode: setHoverId,
                      t
                    },
                    'timeline-canvas'
                  )
                : jsx(
                    MentionsCanvas,
                    {
                      graph,
                      replay,
                      selectedClusterId,
                      onSelectCluster: handleSelectCluster,
                      onSelectMember,
                      onOpenBoardSeq,
                      hoverId,
                      onHoverNode: setHoverId,
                      zoom,
                      isNarrow,
                      t
                    },
                    'mentions-canvas'
                  ),
            hoveredNode
              ? jsx(
                  GraphHoverInspector,
                  {
                    node: hoveredNode,
                    liveMeta: hoveredLiveMeta,
                    offsetBottom: mode === 'mentions',
                    t
                  },
                  'inspector'
                )
              : null
          ]
        },
        'stage-wrap'
      ),

      jsxs(
        'div',
        {
          className: 'hsw-graph-legend',
          children: [
            jsxs(
              'span',
              {
                className: 'hsw-leg-item',
                children: [jsx('span', { className: 'hsw-leg-line is-done' }, 'l'), jsx('span', { children: t('graph.tasksDone') }, 't')]
              },
              'done'
            ),
            jsxs(
              'span',
              {
                className: 'hsw-leg-item',
                children: [jsx('span', { className: 'hsw-leg-line is-sent' }, 'l'), jsx('span', { children: t('graph.msgSent') }, 't')]
              },
              'sent'
            ),
            jsxs(
              'span',
              {
                className: 'hsw-leg-item',
                children: [jsx('span', { className: 'hsw-leg-dash' }, 'l'), jsx('span', { children: `▸ ${t('graph.waitingOn')}` }, 't')]
              },
              'wait'
            )
          ]
        },
        'legend'
      )
    ]
  })
})
// ── GRAPH_TAB_END ─────────────────────────────────────────────────────────

// ── files cockpit & command palette ──────────────────────────────────────

const FilesTab = memo(function FilesTab({ t, ctx, scopeId, data, onSelectMember, onOpenBoardSeq, onSelectScope }) {
  const [filter, setFilter] = useState('all')
  const [query, setQuery] = useState('')
  const [openKey, setOpenKey] = useState('')

  const files = useMemo(() => normalizeFilesData(data), [data])
  const members = data.members || []
  const isAllView = (data.scopes_tree || []).length > 1
  const q = query.trim().toLowerCase()

  const resolveProducerSession = item => {
    if (!item) return ''
    if (item.producer_session) return String(item.producer_session)
    const target = cleanHandle(item.producer_label || '').toLowerCase()
    if (!target) return ''
    const hit = members.find(m => cleanHandle(m.name || m.role || '').toLowerCase() === target)
    return hit && hit.session ? String(hit.session) : ''
  }

  const matchesQuery = item => {
    if (!q) return true
    return [item.name, item.path, item.producer_label, item.type, item.kind, item.summary, item.scope_label]
      .some(v => String(v || '').toLowerCase().includes(q))
  }

  const filteredImages = useMemo(() => {
    if (filter !== 'all' && filter !== 'images') return []
    return files.images.filter(matchesQuery)
  }, [files.images, filter, q])

  const filteredList = useMemo(() => {
    const src = filter === 'images' ? [] : filter === 'diffs' ? files.diffs : filter === 'checks' ? files.checks : [...files.diffs, ...files.checks]
    return src.filter(matchesQuery)
  }, [files.diffs, files.checks, filter, q])

  if (!files.all.length && !files.locks.length) {
    return jsx(PanelEmpty, {
      icon: 'file',
      title: t('files.empty'),
      description: t('files.emptyHint')
    })
  }

  const filterOptions = [
    { id: 'all', label: t('files.filterAll'), count: files.all.length },
    { id: 'images', label: t('files.filterImages'), count: files.images.length },
    { id: 'diffs', label: t('files.filterDiffs'), count: files.diffs.length },
    { id: 'checks', label: t('files.filterChecks'), count: files.checks.length }
  ]

  const shownAny = filteredImages.length > 0 || filteredList.length > 0 || (filter === 'all' && files.locks.length > 0 && !q)

  return jsxs('div', {
    className: 'hsw-files',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-toolbar',
          children: [
            jsx(
              'div',
              {
                className: 'hsw-search-wrap',
                children: jsx(SearchField, {
                  value: query,
                  onChange: setQuery,
                  variant: 'box',
                  placeholder: t('files.search'),
                  'aria-label': t('files.search'),
                  containerClassName: 'hsw-search'
                })
              },
              'search'
            ),
            jsx(
              'div',
              {
                className: 'hsw-triage-bar',
                role: 'tablist',
                'aria-label': t('files.title'),
                children: filterOptions.map(opt =>
                  jsxs(
                    'button',
                    {
                      type: 'button',
                      role: 'tab',
                      'aria-selected': filter === opt.id,
                      className: cn('hsw-filter-pill', filter === opt.id && 'is-on'),
                      onClick: () => setFilter(opt.id),
                      children: [
                        jsx('span', { children: opt.label }, 'l'),
                        opt.count > 0 ? jsx('span', { className: 'hsw-mono hsw-dim', children: ` ${opt.count}` }, 'c') : null
                      ]
                    },
                    opt.id
                  )
                )
              },
              'filters'
            )
          ]
        },
        'bar'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-files-scroll',
          children: [
            files.locks.length > 0 && filter === 'all' && !q
              ? jsxs(
                  'div',
                  {
                    className: 'hsw-locks-strip hsw-card',
                    children: [
                      jsx('span', { className: 'hsw-section-label-inline', children: t('files.locksTitle', files.locks.length) }, 'lbl'),
                      ...files.locks.map((lk, idx) => {
                        const holder = cleanHandle(lk.holder_label || lk.owner_label || '')
                        const sid = resolveProducerSession({ producer_session: lk.holder_session, producer_label: holder })
                        return jsxs(
                          'span',
                          {
                            className: 'hsw-lock-pill',
                            children: [
                              jsx('span', { 'aria-hidden': 'true', children: '🔒' }, 'ico'),
                              jsx('span', { className: 'hsw-mono', children: shortPath(lk.item || lk.path || '') }, 'it'),
                              holder
                                ? sid && onSelectMember
                                  ? jsx(
                                      'button',
                                      {
                                        type: 'button',
                                        className: 'hsw-link hsw-mono',
                                        onClick: () => onSelectMember(sid),
                                        children: `@${holder}`
                                      },
                                      'hl'
                                    )
                                  : jsx('span', { className: 'hsw-muted', children: `@${holder}` }, 'hl')
                                : null
                            ]
                          },
                          `lk-${lk.item || idx}`
                        )
                      })
                    ]
                  },
                  'locks'
                )
              : null,
            filteredImages.length > 0
              ? jsxs(
                  'section',
                  {
                    className: 'hsw-section',
                    children: [
                      jsx('div', { className: 'hsw-section-label', children: t('files.filterImages') }, 'lbl'),
                      jsx(
                        'div',
                        {
                          className: 'hsw-files-gallery',
                          children: filteredImages.map((img, idx) => {
                            const key = String(img.sha256 || img.artifact_id || img.id || img.name || idx)
                            const artScope = img.scope_id || (scopeId === 'all' ? '' : scopeId || '')
                            const sid = resolveProducerSession(img)
                            return jsxs(
                              'div',
                              {
                                className: 'hsw-card hsw-file-thumb-card',
                                children: [
                                  jsx(AttachmentThumb, { t, ctx, scopeId: artScope, att: img }, 'th'),
                                  jsxs(
                                    'div',
                                    {
                                      className: 'hsw-file-thumb-meta',
                                      children: [
                                        jsx('span', { className: 'hsw-file-thumb-name hsw-mono', title: img.name || '', children: shortPath(img.name || img.caption || t('attachments.image')) }, 'nm'),
                                        img.producer_label
                                          ? sid && onSelectMember
                                            ? jsx(
                                                'button',
                                                {
                                                  type: 'button',
                                                  className: 'hsw-link hsw-mono',
                                                  onClick: () => onSelectMember(sid),
                                                  children: `@${cleanHandle(img.producer_label)}`
                                                },
                                                'pr'
                                              )
                                            : jsx('span', { className: 'hsw-muted hsw-mono', children: `@${cleanHandle(img.producer_label)}` }, 'pr')
                                          : null
                                      ]
                                    },
                                    'mt'
                                  )
                                ]
                              },
                              `img-${key}`
                            )
                          })
                        },
                        'gal'
                      )
                    ]
                  },
                  'img-sec'
                )
              : null,
            filteredList.length > 0
              ? jsx(
                  'div',
                  {
                    className: 'hsw-files-list',
                    children: filteredList.map((item, idx) => {
                      const key = String(item.sha256 || item.artifact_id || item.id || `${item.name || 'f'}-${idx}`)
                      const artScope = item.scope_id || (scopeId === 'all' ? '' : scopeId || '')
                      const canOpen = Boolean(item.sha256 || item.artifact_id || item.id || item.text || item.body)
                      const isOpen = openKey === key
                      const sid = resolveProducerSession(item)
                      return jsxs(
                        'div',
                        {
                          className: 'hsw-card hsw-file-card',
                          children: [
                            jsxs(
                              'div',
                              {
                                className: 'hsw-file-card-top',
                                children: [
                                  jsx('span', { className: 'hsw-chip', children: item.friendly_kind || friendlyArtifactType(t, item.type || item.kind) }, 'tp'),
                                  jsx(
                                    FileChip,
                                    {
                                      t,
                                      ctx,
                                      scopeId: artScope,
                                      att: item,
                                      expanded: isOpen,
                                      onToggle: canOpen ? () => setOpenKey(cur => (cur === key ? '' : key)) : undefined
                                    },
                                    'fc'
                                  ),
                                  item.lock_holder
                                    ? jsx('span', { className: 'hsw-chip', title: `Locked by @${cleanHandle(item.lock_holder)}`, children: `🔒 @${cleanHandle(item.lock_holder)}` }, 'lk')
                                    : null,
                                  Number(item.annotations_count) > 0
                                    ? jsx('span', { className: 'hsw-chip hsw-mono', title: t('files.annotations'), children: `💬 ${Number(item.annotations_count)}` }, 'ac')
                                    : null,
                                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                                  isAllView && item.scope_label && item.scope_id && onSelectScope
                                    ? jsx(
                                        'button',
                                        {
                                          type: 'button',
                                          className: 'hsw-chip hsw-scope-chip',
                                          onClick: () => onSelectScope(item.scope_id),
                                          children: item.scope_label
                                        },
                                        'sc'
                                      )
                                    : null,
                                  item.board_seq && onOpenBoardSeq
                                    ? jsx(
                                        'button',
                                        {
                                          type: 'button',
                                          className: 'hsw-esc-chip hsw-mono',
                                          onClick: () => onOpenBoardSeq(item.board_seq),
                                          children: `#${item.board_seq}`
                                        },
                                        'seq'
                                      )
                                    : null,
                                  item.producer_label
                                    ? sid && onSelectMember
                                      ? jsx(
                                          'button',
                                          {
                                            type: 'button',
                                            className: 'hsw-link hsw-mono',
                                            onClick: () => onSelectMember(sid),
                                            children: `@${cleanHandle(item.producer_label)}`
                                          },
                                          'pr'
                                        )
                                      : jsx('span', { className: 'hsw-muted hsw-mono', children: `@${cleanHandle(item.producer_label)}` }, 'pr')
                                    : null
                                ]
                              },
                              'top'
                            ),
                            isOpen && canOpen
                              ? jsx(
                                  FilePreviewDrawer,
                                  {
                                    t,
                                    ctx,
                                    scopeId: artScope,
                                    att: item,
                                    onClose: () => setOpenKey('')
                                  },
                                  'pv'
                                )
                              : null
                          ]
                        },
                        `fl-${key}`
                      )
                    })
                  },
                  'list-sec'
                )
              : null,
            !shownAny
              ? jsx(PanelEmpty, {
                  icon: 'search',
                  title: t('files.noMatch'),
                  description: t('files.emptyHint')
                }, 'nomatch')
              : null
          ]
        },
        'scroll'
      )
    ]
  })
})

const CommandPalette = memo(function CommandPalette({
  t,
  open,
  data,
  onClose,
  onSelectTab,
  onSelectGraphMode,
  onSelectMember,
  onSelectWorkstream,
  onToggleFx,
  onExportBundle
}) {
  const [query, setQuery] = useState('')
  const [activeIdx, setActiveIdx] = useState(0)
  const inputRef = useRef(null)

  const allItems = useMemo(() => {
    const d = data || {}
    const out = []
    for (const tb of TABS) {
      out.push({
        id: `tab:${tb}`,
        section: t('palette.sectionNav'),
        label: t(`tab.${tb}`),
        meta: tb === 'graph' ? t('graph.hive') : '',
        run: () => onSelectTab(tb)
      })
    }
    out.push({
      id: 'graph:mentions',
      section: t('palette.sectionNav'),
      label: `${t('tab.graph')} · ${t('graph.mentions')}`,
      meta: '',
      run: () => onSelectGraphMode('mentions')
    })
    out.push({
      id: 'graph:timeline',
      section: t('palette.sectionNav'),
      label: `${t('tab.graph')} · ${t('graph.timeline')}`,
      meta: '',
      run: () => onSelectGraphMode('timeline')
    })
    out.push({
      id: 'act:fx',
      section: t('palette.sectionActions'),
      label: t('palette.actionMotion'),
      meta: '',
      run: onToggleFx
    })
    out.push({
      id: 'act:export',
      section: t('palette.sectionActions'),
      label: t('palette.actionExport'),
      meta: 'JSON',
      run: onExportBundle
    })
    for (const ws of deriveWorkstreamsFallback(d)) {
      out.push({
        id: `ws:${ws.id}`,
        section: t('palette.sectionThreads'),
        label: String(ws.title || ws.id),
        meta: stateWord(t, { state: (ws.status || (ws.disp && ws.disp.state) || '') }),
        run: () => onSelectWorkstream(ws.id)
      })
    }
    for (const m of d.members || []) {
      const nm = cleanHandle(label(m))
      if (!nm || !m.session) continue
      out.push({
        id: `mem:${m.session}`,
        section: t('palette.sectionMembers'),
        label: `@${nm}`,
        meta: friendlyRoleLabel(m.role_profile || m.kind || ''),
        run: () => onSelectMember(m.session)
      })
    }
    return out
  }, [data, t, onSelectTab, onSelectGraphMode, onSelectMember, onSelectWorkstream, onToggleFx, onExportBundle])

  const q = query.trim().toLowerCase()
  const filtered = useMemo(() => {
    if (!q) return allItems
    return allItems.filter(it => `${it.section} ${it.label} ${it.meta}`.toLowerCase().includes(q))
  }, [allItems, q])

  useEffect(() => {
    if (!open) return undefined
    setQuery('')
    setActiveIdx(0)
    const id = typeof requestAnimationFrame === 'function' ? requestAnimationFrame(() => inputRef.current && inputRef.current.focus()) : null
    return () => {
      if (id && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(id)
    }
  }, [open])

  useEffect(() => {
    if (activeIdx >= filtered.length) setActiveIdx(Math.max(0, filtered.length - 1))
  }, [filtered.length, activeIdx])

  if (!open) return null

  const runItem = item => {
    if (!item) return
    onClose()
    item.run()
  }

  return jsx('div', {
    className: 'hsw-palette-backdrop',
    role: 'presentation',
    onClick: e => {
      if (e.target === e.currentTarget) onClose()
    },
    children: jsxs('div', {
      className: 'hsw-palette-dialog',
      role: 'dialog',
      'aria-modal': 'true',
      'aria-label': t('palette.label'),
      onKeyDown: ev => {
        if (ev.key === 'Escape') {
          ev.stopPropagation()
          onClose()
          return
        }
        if (ev.key === 'ArrowDown') {
          ev.preventDefault()
          if (filtered.length) setActiveIdx(i => (i + 1) % filtered.length)
          return
        }
        if (ev.key === 'ArrowUp') {
          ev.preventDefault()
          if (filtered.length) setActiveIdx(i => (i - 1 + filtered.length) % filtered.length)
          return
        }
        if (ev.key === 'Enter' && filtered[activeIdx]) {
          ev.preventDefault()
          runItem(filtered[activeIdx])
        }
      },
      children: [
        jsxs(
          'div',
          {
            className: 'hsw-palette-input-wrap',
            children: [
              jsx('span', { className: 'hsw-dim hsw-mono', 'aria-hidden': 'true', children: '⌘K' }, 'ico'),
              jsx(
                'input',
                {
                  ref: inputRef,
                  type: 'text',
                  className: 'hsw-palette-input',
                  value: query,
                  placeholder: t('palette.placeholder'),
                  'aria-label': t('palette.placeholder'),
                  onChange: ev => {
                    setQuery(ev.target.value)
                    setActiveIdx(0)
                  }
                },
                'inp'
              )
            ]
          },
          'top'
        ),
        jsx(
          'div',
          {
            className: 'hsw-palette-list',
            role: 'listbox',
            children: filtered.length
              ? filtered.map((it, idx) =>
                  jsxs(
                    'button',
                    {
                      type: 'button',
                      role: 'option',
                      'aria-selected': idx === activeIdx,
                      className: cn('hsw-palette-item', idx === activeIdx && 'is-active'),
                      onMouseEnter: () => setActiveIdx(idx),
                      onClick: () => runItem(it),
                      children: [
                        jsx('span', { className: 'hsw-palette-sec', children: it.section }, 'sc'),
                        jsx('span', { className: 'hsw-palette-lbl', children: it.label }, 'lb'),
                        it.meta ? jsx('span', { className: 'hsw-palette-meta hsw-mono', children: it.meta }, 'mt') : null
                      ]
                    },
                    it.id
                  )
                )
              : jsx('div', { className: 'hsw-palette-empty hsw-dim', children: t('palette.empty') }, 'emp')
          },
          'list'
        ),
        jsx('div', { className: 'hsw-palette-foot hsw-dim', children: t('palette.hint') }, 'foot')
      ]
    })
  })
})

// ── the panel ─────────────────────────────────────────────────────────────

const Panel = memo(function Panel({
  t,
  ctx,
  viewer,
  scopeId,
  data,
  ui,
  uiKey,
  tab,
  height,
  wsLive,
  selectedMember,
  onSelectMember,
  onTab,
  onSelectScope,
  onClose,
  onAsk,
  onOpenSession,
  onMutate,
  onLoadOlderBoard,
  telemetry
}) {
  const [activeWorkstreamId, setActiveWorkstreamId] = useState(null)
  const [workstreamFilter, setWorkstreamFilter] = useState('all')
  const [highlightSeq, setHighlightSeq] = useState(null)
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [graphLaunch, setGraphLaunch] = useState({ mode: 'hive', nonce: 0 })
  const [lastSyncMs, setLastSyncMs] = useState(0)
  const ref = useRef(null)
  const dragRef = useRef(null)

  useEffect(() => {
    setWorkstreamFilter('all')
  }, [scopeId])

  useEffect(() => {
    setActiveWorkstreamId(null)
    setWorkstreamFilter('all')
    setHighlightSeq(null)
    setPaletteOpen(false)
  }, [viewer])

  useEffect(() => {
    setLastSyncMs(Date.now())
  }, [data, telemetry])

  useEffect(() => {
    if (tab !== 'members') onSelectMember(null)
    if (tab !== 'overview') setActiveWorkstreamId(null)
  }, [tab, onSelectMember])

  useEffect(() => {
    const onGlobalKey = event => {
      if ((event.ctrlKey || event.metaKey) && String(event.key || '').toLowerCase() === 'k') {
        event.preventDefault()
        event.stopPropagation()
        setPaletteOpen(v => !v)
        return
      }
      if (event.key === 'Escape' && paletteOpen) {
        event.preventDefault()
        event.stopPropagation()
        setPaletteOpen(false)
      }
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('keydown', onGlobalKey)
      return () => window.removeEventListener('keydown', onGlobalKey)
    }
    return undefined
  }, [paletteOpen])

  useEffect(() => {
    const onKey = event => {
      if (event.key !== 'Escape') return
      if (paletteOpen) {
        event.stopPropagation()
        setPaletteOpen(false)
        return
      }
      if ($lightbox.get()) {
        event.stopPropagation()
        closeLightbox()
        return
      }
      if (selectedMember) {
        event.stopPropagation()
        onSelectMember(null)
        return
      }
      if (activeWorkstreamId) {
        event.stopPropagation()
        setActiveWorkstreamId(null)
        return
      }
      onClose()
    }
    const node = ref.current
    if (!node) return undefined
    node.addEventListener('keydown', onKey)
    return () => node.removeEventListener('keydown', onKey)
  }, [paletteOpen, selectedMember, activeWorkstreamId, onClose, onSelectMember])

  const onPointerDown = useCallback(
    event => {
      event.preventDefault()
      const startY = event.clientY
      const startH = ref.current ? ref.current.getBoundingClientRect().height : Number(height) || DEFAULT_H
      dragRef.current = { startY, startH }
      const move = e => {
        const delta = dragRef.current.startY - e.clientY
        const next = Math.max(MIN_H, Math.min(window.innerHeight * MAX_FRACTION, dragRef.current.startH + delta))
        if (uiKey) setHeight(uiKey, Math.round(next))
      }
      const up = () => {
        window.removeEventListener('pointermove', move)
        window.removeEventListener('pointerup', up)
      }
      window.addEventListener('pointermove', move)
      window.addEventListener('pointerup', up)
    },
    [height, uiKey]
  )

  const openMemberDrawer = useCallback(
    session => {
      if (!session) return
      onTab('members')
      onSelectMember(session)
    },
    [onTab, onSelectMember]
  )

  const openBoardSeq = useCallback(
    seq => {
      onTab('board')
      if (seq) setHighlightSeq(Number(seq))
    },
    [onTab]
  )

  const openWorkstream = useCallback(
    wsId => {
      onTab('overview')
      setActiveWorkstreamId(wsId || null)
    },
    [onTab]
  )

  const filterWorkstreamTab = useCallback(
    (wsId, targetTab) => {
      setWorkstreamFilter(wsId || 'all')
      if (targetTab === 'members') onSelectMember(null)
      if (targetTab) onTab(targetTab)
    },
    [onTab, onSelectMember]
  )

  const handleToggleFx = useCallback(() => {
    setFxMode($fxMode.get() === 'lite' ? 'full' : 'lite')
  }, [])

  const handleExportBundle = useCallback(() => {
    exportSwarmBundle(data, telemetry)
  }, [data, telemetry])

  const handleSelectGraphMode = useCallback(
    modeName => {
      setGraphLaunch(prev => ({ mode: modeName || 'hive', nonce: prev.nonce + 1 }))
      onTab('graph')
    },
    [onTab]
  )

  const body =
    tab === 'overview'
      ? jsx(Overview, {
          t,
          ctx,
          viewer,
          scopeId,
          data,
          telemetry,
          activeWorkstreamId,
          onSelectWorkstream: setActiveWorkstreamId,
          onSelectScope,
          onSelectMember: openMemberDrawer,
          onOpenBoardSeq: openBoardSeq,
          onFilterBoard: wsId => filterWorkstreamTab(wsId, 'board'),
          onFilterMembers: wsId => filterWorkstreamTab(wsId, 'members'),
          onOpenFiles: () => onTab('files'),
          onMutate
        })
      : tab === 'board'
        ? jsx(Board, {
            t,
            ctx,
            scopeId,
            data,
            onAsk,
            onSelectScope,
            highlightSeq,
            onClearHighlight: () => setHighlightSeq(null),
            onLoadOlderBoard,
            workstreamFilter,
            onWorkstreamFilter: setWorkstreamFilter
          })
        : tab === 'members'
          ? jsx(Members, {
              t,
              ctx,
              viewer,
              scopeId,
              data,
              telemetry,
              wsLive,
              selected: selectedMember,
              onSelect: m => onSelectMember(m ? m.session : null),
              onSelectScope,
              onAsk,
              onOpenSession,
              onMutate,
              workstreamFilter,
              onWorkstreamFilter: setWorkstreamFilter
            })
          : tab === 'files'
            ? jsx(FilesTab, {
                t,
                ctx,
                scopeId,
                data,
                onSelectMember: openMemberDrawer,
                onOpenBoardSeq: openBoardSeq,
                onSelectScope
              })
            : jsx(GraphTab, {
                state: data,
                onSelectMember: openMemberDrawer,
                onOpenBoardSeq: openBoardSeq,
                onSelectWorkstream: openWorkstream,
                initialMode: graphLaunch.mode,
                modeNonce: graphLaunch.nonce,
                t
              })

  const swarmShort = ((data.root_swarm || data.swarm || {}).short) || 'room'
  const panelHeight = height ? `${height}px` : `${DEFAULT_H}px`

  return jsxs('section', {
    ref,
    id: `hsw-panel-${swarmShort}`,
    className: 'hsw-panel',
    role: 'region',
    'aria-label': t('panel.label'),
    style: { height: panelHeight },
    children: [
      jsx(
        'div',
        {
          className: 'hsw-resize',
          role: 'separator',
          'aria-orientation': 'horizontal',
          'aria-label': t('panel.resize'),
          onPointerDown
        },
        'resize'
      ),
      jsx(
        Head,
        {
          t,
          data,
          tab,
          onTab,
          onClose,
          onOpenPalette: () => setPaletteOpen(true),
          onExportBundle: handleExportBundle
        },
        'head'
      ),
      jsx(Breadcrumbs, { t, data, onSelectScope }, 'crumbs'),
      jsx('div', { className: 'hsw-body', children: body }, 'body'),
      jsx(Foot, { t, data, telemetry, now: 0, lastSyncMs }, 'foot'),
      jsx(MediaLightbox, { t, ctx }, 'lightbox'),
      jsx(
        CommandPalette,
        {
          t,
          open: paletteOpen,
          data,
          onClose: () => setPaletteOpen(false),
          onSelectTab: onTab,
          onSelectGraphMode: handleSelectGraphMode,
          onSelectMember: openMemberDrawer,
          onSelectWorkstream: openWorkstream,
          onToggleFx: handleToggleFx,
          onExportBundle: handleExportBundle
        },
        'palette'
      )
    ]
  })
})

// ── surface ───────────────────────────────────────────────────────────────

function SwarmSurface({ ctx }) {
  const t = usePluginI18n(ID)
  const { sessionId, storedSessionId } = useComposerSession()
  const viewer = sessionId || ''
  const effStoredSession = storedSessionId || ''
  const uiKey = effStoredSession || viewer
  const ui = useValue($ui)
  const fxMode = useFxMode()
  const expanded = Boolean(uiKey && uiAt(ui, uiKey, 'expanded'))
  const rawTab = uiAt(ui, uiKey, 'tab')
  const tab = TABS.includes(rawTab) ? rawTab : 'overview'
  const rawScopeId = uiKey ? uiAt(ui, uiKey, 'scopeId') : undefined
  const scopeId = rawScopeId !== undefined ? String(rawScopeId || '') : 'all'
  const height = uiKey ? uiAt(ui, uiKey, 'height') || 0 : 0
  const scopeKey = `${viewer}|${scopeId || 'all'}`
  const [selectedMember, setSelectedMember] = useState(null)
  const [pushedState, setPushedState] = useState(null)
  const [pushedTele, setPushedTele] = useState(null)
  const committedRef = useRef({ key: '', rootId: '', headSeq: -1, liveRev: -1, rev: '', data: null })
  const refetchRef = useRef(null)
  const mountIdRef = useRef(null)
  if (mountIdRef.current === null) mountIdRef.current = `hsw-m-${++_mountSeq}`

  useEffect(() => {
    setPushedState(null)
    setPushedTele(null)
  }, [scopeKey])

  useEffect(() => {
    setSelectedMember(null)
    committedRef.current = { key: '', rootId: '', headSeq: -1, liveRev: -1, rev: '', data: null }
    setPushedState(null)
    setPushedTele(null)
  }, [viewer])

  const onStateHint = useCallback(msg => {
    if (msg && (msg.type === 'heartbeat' || msg.type === 'ping')) return
    const force = Boolean(msg && (msg.forceRefresh || isScopeLifecycleEvent(msg.type)))
    if (!force && msg && msg.rev && committedRef.current.rev && String(msg.rev) === committedRef.current.rev) {
      return
    }
    if (typeof refetchRef.current === 'function') refetchRef.current()
  }, [])

  const onScopeReopened = useCallback(
    payload => {
      const stateKey = [ID, 'state', viewer, scopeId || '']
      committedRef.current = { ...committedRef.current, liveRev: -1, rev: '' }
      if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
        SdkQueryClient.setQueryData(stateKey, prev => applyOptimisticReopenState(prev, payload))
      } else {
        setPushedState(prev =>
          prev && prev.key === scopeKey && prev.data ? { key: scopeKey, data: applyOptimisticReopenState(prev.data, payload) } : prev
        )
      }
      if (viewer || effStoredSession) {
        const cur = $swarmStatus.get()
        const keys = [viewer, effStoredSession].filter(Boolean)
        let changed = false
        const next = { ...cur }
        for (const k of keys) {
          if (!cur[k] || cur[k].known !== true || cur[k].open !== true) {
            next[k] = { known: true, open: true }
            changed = true
          }
        }
        if (changed) $swarmStatus.set(next)
      }
    },
    [viewer, effStoredSession, scopeId, scopeKey]
  )

  const onPushPatch = useCallback(
    msg => {
      if (!msg || typeof msg !== 'object') return
      const stateKey = [ID, 'state', viewer, scopeId || '']
      const teleKey = [ID, 'telemetry', viewer, scopeId || '']
      if (msg.type === 'hello') {
        const nextSt = msg.state
        if (nextSt && typeof nextSt === 'object') {
          if (nextSt.ok) syncLiveStreamsFromMembers(nextSt.members)
          if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
            SdkQueryClient.setQueryData(stateKey, prev => reconcileStateData(prev, nextSt))
          } else {
            setPushedState(prev => ({ key: scopeKey, data: reconcileStateData(prev && prev.key === scopeKey ? prev.data : null, nextSt) }))
          }
        }
        if (msg.telemetry && msg.telemetry.ok) {
          if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
            SdkQueryClient.setQueryData(teleKey, msg.telemetry)
          } else {
            setPushedTele({ key: scopeKey, data: msg.telemetry })
          }
        }
        return
      }
      if (msg.type === 'patch') {
        const curBase =
          (SdkQueryClient && typeof SdkQueryClient.getQueryData === 'function' ? SdkQueryClient.getQueryData(stateKey) : null) ||
          (committedRef.current.key === scopeKey ? committedRef.current.data : null)
        const merged = mergeStatePatch(curBase, msg)
        if (merged) {
          if (Array.isArray(merged.members)) syncLiveStreamsFromMembers(merged.members)
          if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
            SdkQueryClient.setQueryData(stateKey, merged)
          } else {
            setPushedState({ key: scopeKey, data: merged })
          }
        } else if (typeof refetchRef.current === 'function') {
          refetchRef.current()
        }
        if (msg.telemetry && msg.telemetry.ok) {
          if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
            SdkQueryClient.setQueryData(teleKey, msg.telemetry)
          } else {
            setPushedTele({ key: scopeKey, data: msg.telemetry })
          }
        }
      }
    },
    [viewer, scopeId, scopeKey]
  )

  const onLaneDelta = useCallback(
    msg => {
      if (!msg || !msg.session_id) return
      const sid = String(msg.session_id)
      const tail = Array.isArray(msg.transcript_tail) ? msg.transcript_tail : []
      const newHead = Number(msg.head) || 0
      const targetScope = scopeId === 'all' ? '' : scopeId || ''
      const memMatch =
        committedRef.current.data && Array.isArray(committedRef.current.data.members)
          ? committedRef.current.data.members.find(m => m && (m.session === sid || m.tip_session_id === sid))
          : null
      const effScope = (memMatch && memMatch.scope_id) || targetScope
      const cacheKey = `${viewer || ''}|${(memMatch && memMatch.session) || sid}|${effScope || ''}`
      const cached = txCacheByKey.get(cacheKey)
      const prevHead = Number((cached && cached.head) || 0)

      const mergedOk = tail.length > 0 && Boolean(cached && cached.ok)
      if (mergedOk) {
        const merged = mergeTranscriptData(cached, { ok: true, items: tail, head: newHead }, cacheKey, { isIncremental: true })
        if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
          SdkQueryClient.setQueryData([ID, 'lane', viewer, (memMatch && memMatch.session) || sid, effScope || ''], merged)
        }
      }
      const lastTailId = tail.length ? Number((tail[tail.length - 1] && tail[tail.length - 1].id) || 0) : 0
      const hasHiddenToolRow = newHead > lastTailId && tail.some(it => Array.isArray(it.tool_calls) && it.tool_calls.length > 0)
      const needsToolSync = !mergedOk ? newHead > prevHead : hasHiddenToolRow
      if (needsToolSync) {
        const notify = laneSyncListeners.get((memMatch && memMatch.session) || sid) || laneSyncListeners.get(sid)
        if (notify) notify()
      }
    },
    [viewer, scopeId]
  )

  const curCommitted = committedRef.current.key === scopeKey ? committedRef.current.data : null
  const activeBindingMeta = useMemo(() => collectBindingScopeAndMembers(curCommitted), [curCommitted])
  const activeRootId = getRootSwarmId(curCommitted)

  const events = useSwarmEvents(ctx, viewer, Boolean(viewer), onStateHint, {
    scopeId,
    storedSessionId: effStoredSession,
    mountId: mountIdRef.current,
    rootSwarmId: activeRootId,
    scopeIds: activeBindingMeta.scopeIds,
    onPushPatch,
    onLaneDelta,
    onScopeReopened
  })
  const query = useSwarm(ctx, viewer, scopeId, expanded, events.live, effStoredSession)
  const rawQueryData = query.data && query.data.ok === true ? query.data : null
  const rawData = pushedState && pushedState.key === scopeKey && pushedState.data && pushedState.data.ok === true ? pushedState.data : rawQueryData

  const [olderBoard, setOlderBoard] = useState({ key: '', items: [], hasOlder: undefined, loading: false })
  const olderBoardKeyRef = useRef(scopeKey)
  olderBoardKeyRef.current = scopeKey
  useEffect(() => {
    setOlderBoard({ key: scopeKey, items: [], hasOlder: undefined, loading: false })
  }, [scopeKey])

  const loadOlderBoard = useCallback(async () => {
    const curData = committedRef.current.key === scopeKey ? committedRef.current.data : null
    if (!curData || !viewer || !ctx || typeof ctx.rest !== 'function') return null
    const ob = olderBoard.key === scopeKey ? olderBoard : { items: [], hasOlder: undefined, loading: false }
    if (ob.loading) return null
    const hasMore = ob.hasOlder !== undefined ? ob.hasOlder : Boolean(curData.board_has_older)
    if (!hasMore) return null
    const curList = ob.items.length ? ob.items : Array.isArray(curData.messages) ? curData.messages : []
    const firstMsg = curList[0]
    const beforeId = Number(
      (ob.items.length
        ? firstMsg && (firstMsg.db_id || firstMsg.board_seq || firstMsg.seq)
        : curData.board_oldest_id || (firstMsg && (firstMsg.db_id || firstMsg.board_seq || firstMsg.seq))) || 0
    )
    if (!beforeId) return null
    const reqKey = scopeKey
    const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
    const storedParam = storedSessionQueryParam(viewer, effStoredSession)
    setOlderBoard(prev => ({
      ...(prev.key === reqKey ? prev : { items: [], hasOlder: undefined }),
      key: reqKey,
      loading: true
    }))
    try {
      const res = await ctx.rest(
        `/state?viewer=${encodeURIComponent(viewer)}${scopeParam}${storedParam}&board_before=${beforeId}&board_limit=100`
      )
      if (olderBoardKeyRef.current !== reqKey) return null
      const fetched = res && Array.isArray(res.messages) ? res.messages : []
      setOlderBoard(prev => {
        const base = prev.key === reqKey && prev.items.length ? prev.items : []
        const byId = new Map()
        for (const m of fetched) if (m) byId.set(String(m.db_id || m.board_seq || m.seq), m)
        for (const m of base) if (m) byId.set(String(m.db_id || m.board_seq || m.seq), m)
        const combined = [...byId.values()].sort(
          (a, b) => (Number(a.board_seq ?? a.seq ?? a.db_id) || 0) - (Number(b.board_seq ?? b.seq ?? b.db_id) || 0)
        )
        return {
          key: reqKey,
          items: combined,
          hasOlder: Boolean(res && res.board_has_older),
          loading: false
        }
      })
      return res
    } catch {
      if (olderBoardKeyRef.current === reqKey) {
        setOlderBoard(prev => ({
          ...(prev.key === reqKey ? prev : { items: [], hasOlder: undefined }),
          key: reqKey,
          loading: false
        }))
      }
      return null
    }
  }, [viewer, effStoredSession, scopeId, scopeKey, ctx, olderBoard])

  const baseData = useMemo(() => {
    if (!rawData) return committedRef.current.key === scopeKey ? committedRef.current.data : null
    const headSeq = Number(rawData.board_head_seq ?? rawData.head_seq ?? 0) || 0
    const liveRev = Number(rawData.live_rev ?? 0) || 0
    const rev = String(rawData.rev || '')
    const nextRootId = getRootSwarmId(rawData)
    const prev = committedRef.current
    const prevRootId = prev.rootId || getRootSwarmId(prev.data)
    const sameSwarm = Boolean(nextRootId && prevRootId ? nextRootId === prevRootId : !nextRootId && !prevRootId)
    const reopenedTransition = Boolean(
      prev.data &&
        (((prev.data.status || {}).closed && !(rawData.status || {}).closed) ||
          (prev.data._optimisticReopen && !rawData._optimisticReopen))
    )
    if (prev.key === scopeKey && prev.data && sameSwarm && !reopenedTransition) {
      if (headSeq < prev.headSeq || (headSeq === prev.headSeq && liveRev < prev.liveRev)) {
        return prev.data
      }
      if (rev && prev.rev && rev === prev.rev) {
        return prev.data
      }
    }
    const reconciled = reconcileStateData(prev.key === scopeKey && sameSwarm && !reopenedTransition ? prev.data : null, rawData)
    committedRef.current = { key: scopeKey, rootId: nextRootId, headSeq, liveRev, rev, data: reconciled }
    return reconciled
  }, [rawData, scopeKey])

  const data = useMemo(() => {
    if (!baseData) return baseData
    const ob = olderBoard.key === scopeKey ? olderBoard : null
    if (!ob || (!ob.items.length && ob.hasOlder === undefined && !ob.loading)) return baseData
    const liveMsgs = Array.isArray(baseData.messages) ? baseData.messages : []
    if (!ob.items.length) {
      return {
        ...baseData,
        board_has_older: ob.hasOlder !== undefined ? ob.hasOlder : Boolean(baseData.board_has_older),
        board_loading_older: Boolean(ob.loading)
      }
    }
    const byId = new Map()
    for (const m of ob.items) if (m) byId.set(String(m.db_id || m.board_seq || m.seq), m)
    for (const m of liveMsgs) if (m) byId.set(String(m.db_id || m.board_seq || m.seq), m)
    const mergedMsgs = [...byId.values()].sort(
      (a, b) => (Number(a.board_seq ?? a.seq ?? a.db_id) || 0) - (Number(b.board_seq ?? b.seq ?? b.db_id) || 0)
    )
    return {
      ...baseData,
      messages: mergedMsgs,
      board_has_older: ob.hasOlder !== undefined ? ob.hasOlder : Boolean(baseData.board_has_older),
      board_loading_older: Boolean(ob.loading)
    }
  }, [baseData, olderBoard, scopeKey])

  useEffect(() => {
    const mid = mountIdRef.current
    const meta = collectBindingScopeAndMembers(data)
    const rootId = getRootSwarmId(data)
    if (viewer) {
      mountedSessions.set(mid, {
        viewer,
        storedSessionId: effStoredSession,
        rootSwarmId: rootId,
        scopeIds: meta.scopeIds,
        memberSessions: meta.memberSessions
      })
    } else {
      mountedSessions.delete(mid)
    }
    pruneLiveStreamsToMounted()
    return undefined
  }, [viewer, effStoredSession, data])

  useEffect(() => {
    const mid = mountIdRef.current
    return () => {
      mountedSessions.delete(mid)
      pruneLiveStreamsToMounted()
    }
  }, [])

  useEffect(() => {
    if (!viewer && !effStoredSession) return
    const ok = Boolean(data && data.ok === true)
    const resolvedKnown = ok || Boolean(query.data && query.data.ok === false)
    if (!resolvedKnown) return
    const open = Boolean(ok && !(data.status || {}).closed)
    const cur = $swarmStatus.get()
    const keys = [viewer, effStoredSession].filter(Boolean)
    let changed = false
    const next = { ...cur }
    for (const k of keys) {
      const prev = cur[k]
      if (!prev || prev.known !== true || prev.open !== open) {
        next[k] = { known: true, open }
        changed = true
      }
    }
    if (changed) $swarmStatus.set(next)
  }, [viewer, effStoredSession, data, query.data])

  const telemetry = useTelemetry(ctx, viewer, scopeId, Boolean(data), events.live, effStoredSession)
  const tele =
    pushedTele && pushedTele.key === scopeKey && pushedTele.data && pushedTele.data.ok === true
      ? pushedTele.data
      : telemetry.data && telemetry.data.ok === true
        ? telemetry.data
        : null

  refetchRef.current = () => {
    if (typeof query.refetch === 'function') query.refetch()
    if (typeof telemetry.refetch === 'function') telemetry.refetch()
  }

  const onMutate = useCallback(() => {
    if (typeof refetchRef.current === 'function') refetchRef.current()
  }, [])

  const onToggle = useCallback(() => {
    if (!uiKey) return
    setExpanded(uiKey, !expanded)
  }, [uiKey, expanded])

  const onClose = useCallback(() => {
    if (!uiKey) return
    setExpanded(uiKey, false)
  }, [uiKey])

  const onSelectScope = useCallback(
    nextScopeId => {
      if (!uiKey) return
      setScopeId(uiKey, String(nextScopeId || ''))
    },
    [uiKey]
  )

  const onTabChange = useCallback(
    name => {
      if (!uiKey) return
      setTab(uiKey, name)
    },
    [uiKey]
  )

  const onAsk = useCallback(
    member => {
      if (!viewer) return
      const name = String(member.name || member.role || '').trim()
      if (!name) return
      host.composer.insertText(viewer, `@${name} `, { mode: 'prefix' })
      host.composer.focus(viewer)
    },
    [viewer]
  )

  const onOpenSession = useCallback(member => {
    const sid = String((member && (member.tip_session_id || member.session)) || '')
    if (!sid) return
    host.openSession(sid, { intent: 'tab' })
  }, [])

  useEffect(() => retainFxLayer(), [])

  if (!viewer || !data) return null

  return jsxs('div', {
    className: 'hsw-root',
    'data-swarm-surface': (data.root_swarm || data.swarm || {}).short || '',
    'data-hsw-fx': fxMode === 'lite' ? 'lite' : 'full',
    children: [
      expanded
        ? jsx(
            Panel,
            {
              t,
              ctx,
              viewer,
              scopeId,
              data,
              ui,
              uiKey,
              tab,
              height,
              wsLive: events.live,
              selectedMember,
              onSelectMember: setSelectedMember,
              onTab: onTabChange,
              onSelectScope,
              onClose,
              onAsk,
              onOpenSession,
              onMutate,
              onLoadOlderBoard: loadOlderBoard,
              telemetry: tele
            },
            'panel'
          )
        : null,
      jsx(Band, { t, data, telemetry: tele, expanded, onToggle, offline: Boolean(query.isError) }, 'band')
    ]
  })
}

function SwarmActionButton({ ctx }) {
  const t = usePluginI18n(ID)
  const composerSess = useComposerSession() || {}
  const focusedSid = useSafeAtomValue(host?.state?.focusedSessionId)
  const focusedStored = useSafeAtomValue(host?.state?.focusedStoredSessionId)
  const activeSid = useSafeAtomValue(host?.state?.activeSessionId)
  const viewer = composerSess.sessionId || focusedSid || activeSid || composerSess.storedSessionId || focusedStored || ''
  const storedSid = composerSess.storedSessionId || focusedStored || ''
  const storedParam = storedSessionQueryParam(viewer, storedSid)
  const swarmStatus = useSyncExternalStore($swarmStatus.subscribe, $swarmStatus.get, $swarmStatus.get)
  const known = (viewer && swarmStatus[viewer]) || (storedSid && swarmStatus[storedSid]) || null
  const cachedState =
    !known && viewer && SdkQueryClient && typeof SdkQueryClient.getQueryData === 'function'
      ? SdkQueryClient.getQueryData([ID, 'state', viewer, 'all']) || SdkQueryClient.getQueryData([ID, 'state', viewer, ''])
      : null
  const query = useQuery({
    queryKey: [ID, 'state', viewer, 'all'],
    queryFn: () => ctx.rest(`/state?viewer=${encodeURIComponent(viewer)}&scope_id=all${storedParam}`),
    enabled: Boolean(viewer) && !known && !cachedState,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    staleTime: 30000,
    retry: 0
  })
  const effState = cachedState && cachedState.ok === true ? cachedState : query.data && query.data.ok === true ? query.data : null
  const hasOpenSwarm = known ? known.open : Boolean(effState && !(effState.status || {}).closed)

  const onClick = useCallback(async () => {
    const target = composerSess.sessionId || focusedSid || activeSid || viewer || null
    try {
      if (typeof host?.composer?.getDraft === 'function') {
        const cur = await host.composer.getDraft(target)
        if (typeof cur === 'string' && /^\s*\/swarm\b/i.test(cur)) {
          host.composer.focus?.(target)
          return
        }
      }
      await host?.composer?.insertText?.(target, '/swarm ', { mode: 'prefix' })
      host?.composer?.focus?.(target)
    } catch {
      /* host composer unavailable in stub/test */
    }
  }, [composerSess.sessionId, focusedSid, activeSid, viewer])

  if (hasOpenSwarm) return null

  return jsxs('button', {
    type: 'button',
    className: 'hsw-composer-btn',
    onClick,
    title: t('composer.swarmTitle'),
    'aria-label': t('composer.swarmTitle'),
    children: [
      jsxs(
        'svg',
        {
          viewBox: '0 0 16 16',
          width: '13',
          height: '13',
          fill: 'none',
          stroke: 'currentColor',
          strokeWidth: '1.4',
          strokeLinejoin: 'round',
          'aria-hidden': 'true',
          children: [
            jsx('polygon', { points: '8,1.5 13.5,4.7 13.5,11.3 8,14.5 2.5,11.3 2.5,4.7' }, 'poly'),
            jsx('circle', { cx: '8', cy: '8', r: '1.6', fill: 'currentColor', stroke: 'none' }, 'dot')
          ]
        },
        'ico'
      ),
      jsx('span', { children: t('composer.swarm') }, 'lbl')
    ]
  })
}

// ── styles (pure dark-mode surfaces; zero --ui-bg-input / native <select>) ──

const CSS = `
.hsw-root,.hsw-root *{box-sizing:border-box}
.hsw-root{display:flex;flex-direction:column;gap:6px;width:100%;min-width:0;max-width:100%;container:hsw-root / inline-size}
.hsw-mono{font-family:var(--dt-font-mono,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:.71rem;color:var(--ui-text-tertiary)}
.hsw-muted{color:var(--ui-text-tertiary)}
.hsw-dim{color:var(--ui-text-quaternary)}
.hsw-sep{color:var(--ui-text-quaternary)}
.hsw-spacer{flex:1 1 auto;min-width:0}
.hsw-ellipsis{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-sr{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}

.hsw-band{display:flex;align-items:center;gap:8px;width:100%;min-width:0;max-width:100%;height:26px;padding:0 8px;border:1px solid transparent;border-radius:8px;background:transparent;color:var(--ui-text-tertiary);font-size:.72rem;line-height:1;text-align:left;cursor:pointer;overflow-x:clip;overflow-y:visible;transition:background-color .1s ease,color .1s ease,border-color .1s ease}
.hsw-band:hover{background:var(--ui-row-hover-background);color:var(--ui-text-secondary)}
.hsw-band:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-band[data-state="open"]{background:var(--ui-bg-elevated);border-color:var(--ui-stroke-tertiary);color:var(--ui-text-primary)}
.hsw-band-title{font-weight:600;letter-spacing:.01em;color:var(--ui-text-secondary);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-band[data-state="open"] .hsw-band-title{color:var(--ui-text-primary)}
.hsw-band-count{flex:0 1 auto;min-width:0}
.hsw-band-tele{display:inline-flex;align-items:center;gap:6px;min-width:0;overflow:visible;flex:0 1 auto}
.hsw-band-m{font-size:.64rem;color:var(--ui-text-tertiary);white-space:nowrap;flex:none}
.hsw-band-offline{color:var(--ui-yellow,#d9a441)}
.hsw-band-caret{margin-left:auto;color:var(--ui-text-quaternary);font-size:.8rem}
.hsw-fx-btn,.hsw-head-btn{display:inline-flex;align-items:center;justify-content:center;flex:none;height:18px;padding:0 6px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);color:var(--ui-text-tertiary);font-size:.6rem;font-weight:650;letter-spacing:.02em;cursor:pointer;transition:background-color .12s ease,color .12s ease,border-color .12s ease}
.hsw-fx-btn:hover,.hsw-head-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-fx-btn.is-on{color:var(--ui-green,rgb(31,138,101));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 42%,transparent);background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 12%,transparent)}
.hsw-fx-btn:focus-visible,.hsw-head-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-fx-layer{position:fixed;inset:0;width:100vw;height:100vh;margin:0;padding:0;border:0;background:transparent;pointer-events:none;overflow:visible;z-index:2147483000}
.hsw-fx-layer:popover-open{position:fixed;inset:0;width:100vw;height:100vh;margin:0;padding:0;border:0;background:transparent;overflow:visible}
.hsw-fx-ring{position:fixed;left:0;top:0;border-radius:999px;border:1.5px solid transparent;background:transparent;pointer-events:none;z-index:2147483000;will-change:transform,opacity}
.hsw-pill{display:inline-flex;align-items:center;justify-content:center;min-width:1.1rem;height:1.1rem;padding:0 .35rem;border-radius:999px;background:var(--ui-accent);color:var(--ui-bg-base,#0b0b0c);font-size:.62rem;font-weight:700;line-height:1}
.hsw-pill-wait{background:var(--ui-yellow,#d9a441);color:#0b0b0c;font-weight:700}

.hsw-panel{position:relative;display:flex;flex-direction:column;min-height:180px;max-height:72vh;min-width:0;max-width:100%;border:1px solid var(--ui-stroke-secondary);border-radius:12px;background:color-mix(in srgb,var(--ui-bg-chrome) 88%,#0b0b0c);box-shadow:0 16px 40px rgba(0,0,0,.38);overflow:visible;container:hsw-panel / inline-size}
.hsw-resize{position:absolute;inset:0 0 auto 0;height:7px;cursor:ns-resize;background:transparent;z-index:3}
.hsw-resize:hover{background:linear-gradient(to bottom,var(--ui-accent) 0 1px,transparent 1px)}

.hsw-head-wrap{display:flex;flex-direction:column;border-radius:11px 11px 0 0;background:color-mix(in srgb,var(--ui-bg-elevated) 70%,#0b0b0c);border-bottom:1px solid var(--ui-stroke-tertiary);overflow:visible;min-width:0}
.hsw-head{display:flex;align-items:center;gap:8px;min-height:36px;min-width:0;padding:6px 10px 2px 14px}
.hsw-head-title{font-size:.84rem;font-weight:650;color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-head-scope{flex:0 1 auto;max-width:160px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:1px 7px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);font-size:.64rem;color:var(--ui-text-secondary)}
.hsw-live-badge{display:inline-flex;align-items:center;gap:5px;flex:none;font-size:.7rem;font-weight:550;color:var(--ui-text-tertiary);margin-right:4px}
.hsw-live-dot{width:6px;height:6px;border-radius:50%;background:var(--ui-text-quaternary)}
.hsw-live-badge.is-live{color:var(--ui-text-secondary)}
.hsw-live-badge.is-live .hsw-live-dot{background:var(--ui-green,rgb(31,138,101));box-shadow:0 0 6px color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 65%,transparent)}
.hsw-live-badge.is-idle .hsw-live-dot{background:var(--ui-green,rgb(31,138,101));opacity:.75}
.hsw-live-badge.is-cancelled{color:var(--ui-yellow,#d9a441)}
.hsw-live-badge.is-cancelled .hsw-live-dot{background:var(--ui-yellow,#d9a441)}
.hsw-band-count.is-cancelled{color:var(--ui-yellow,#d9a441)}
.hsw-icon-btn{display:inline-flex;align-items:center;justify-content:center;width:24px;height:24px;border:0;border-radius:6px;background:transparent;color:var(--ui-text-tertiary);font-size:.75rem;cursor:pointer}
.hsw-icon-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-icon-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}

.hsw-tabs{display:flex;align-items:center;gap:14px;padding:0 14px;overflow:visible;min-width:0}
.hsw-tab{position:relative;display:inline-flex;align-items:center;gap:6px;height:30px;padding:0 2px;border:0;border-bottom:2px solid transparent;background:transparent;color:var(--ui-text-tertiary);font-size:.76rem;font-weight:550;cursor:pointer;overflow:visible;transition:color .12s ease,border-color .12s ease}
.hsw-tab:hover{color:var(--ui-text-secondary)}
.hsw-tab.is-on{color:var(--ui-text-primary);border-bottom-color:var(--ui-text-primary)}
.hsw-tab:focus-visible{outline:2px solid var(--ui-accent);outline-offset:-2px;border-radius:4px}
.hsw-tab-n{font-size:.7rem;font-weight:500;color:var(--ui-text-quaternary)}
.hsw-tab.is-on .hsw-tab-n{color:var(--ui-text-secondary)}
.hsw-tab-alert{display:inline-flex;align-items:center;justify-content:center;width:14px;height:14px;border-radius:999px;background:var(--ui-yellow,#d9a441);color:#0b0b0c;font-size:.62rem;font-weight:700}

.hsw-breadcrumbs{display:flex;align-items:center;flex-wrap:wrap;gap:4px;min-height:26px;min-width:0;max-width:100%;padding:3px 14px;border-bottom:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.35);font-size:.68rem}
.hsw-crumb-group{display:inline-flex;align-items:center;gap:4px;min-width:0;max-width:100%}
.hsw-crumb-sep{color:var(--ui-text-quaternary);flex:none}
.hsw-crumb{display:inline-flex;align-items:center;gap:4px;min-width:0;max-width:100%;padding:2px 7px;border:0;border-radius:5px;background:transparent;color:var(--ui-text-tertiary);font-size:.68rem;cursor:pointer}
.hsw-crumb:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-crumb.is-active{background:var(--ui-bg-tertiary);color:var(--ui-text-primary);font-weight:600}
.hsw-crumb-lbl{flex:0 1 auto;min-width:0;max-width:min(190px,60cqi);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-crumb-iter,.hsw-crumb-count{font-family:var(--dt-font-mono,monospace);font-size:.62rem;color:var(--ui-text-quaternary);flex:none;white-space:nowrap}
.hsw-scope-chip{border:0;cursor:pointer;text-transform:none}
.hsw-scope-chip:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}

.hsw-body{display:flex;min-width:0;min-height:0;flex:1;overflow:visible}
.hsw-rows{display:flex;min-width:0;min-height:0;flex:1;flex-direction:column;gap:8px;overflow-y:auto;overscroll-behavior:contain;padding:22px 14px 12px}
.hsw-overview{gap:10px}
.hsw-section{display:flex;flex-direction:column;gap:6px;min-width:0}
.hsw-ws-grid,.hsw-team-grid{display:flex;flex-direction:column;gap:6px;overflow:visible;min-width:0}
.hsw-section-label{font-size:.72rem;font-weight:600;color:var(--ui-text-primary);padding:2px 2px 0}
.hsw-section-label-inline{font-size:.62rem;font-weight:650;letter-spacing:.07em;text-transform:uppercase;color:var(--ui-text-quaternary)}

.hsw-card{min-width:0;max-width:100%;border:1px solid var(--ui-stroke-tertiary);border-radius:10px;background:color-mix(in srgb,var(--ui-bg-secondary) 72%,rgba(11,11,12,.55));padding:10px 12px;text-align:left;color:var(--ui-text-primary)}
.hsw-needs-you{display:flex;align-items:center;gap:10px;padding:9px 12px;border:1px solid color-mix(in srgb,var(--ui-yellow,#d9a441) 55%,transparent);border-radius:10px;background:color-mix(in srgb,var(--ui-yellow,#d9a441) 10%,transparent);font-size:.74rem;color:var(--ui-text-primary)}
.hsw-needs-you-body{display:flex;flex-direction:column;gap:4px;flex:1;min-width:0}
.hsw-needs-you-list{display:flex;flex-wrap:wrap;gap:6px}
.hsw-esc-chip{display:inline-flex;align-items:center;gap:5px;padding:2px 7px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:rgba(11,11,12,.45);color:var(--ui-text-secondary);font-size:.68rem;cursor:pointer}
.hsw-esc-chip:hover{border-color:var(--ui-stroke-primary);color:var(--ui-text-primary)}
.hsw-link-btn{flex:none;border:1px solid var(--ui-stroke-secondary);border-radius:6px;background:var(--ui-bg-tertiary);color:var(--ui-text-primary);font-size:.68rem;font-weight:550;padding:3px 9px;cursor:pointer}
.hsw-link-btn:hover{background:var(--ui-row-hover-background)}

.hsw-goal-card{display:flex;flex-direction:column;gap:5px}
.hsw-goal-head{display:flex;align-items:center;justify-content:space-between;gap:8px}
.hsw-vision-chip{padding:1px 7px;border-radius:999px;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary);font-size:.62rem;color:var(--ui-text-tertiary);max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-goal-title{font-size:.82rem;font-weight:650;line-height:1.35;color:var(--ui-text-primary)}
.hsw-goal-sub{font-size:.74rem;line-height:1.45;color:var(--ui-text-tertiary)}
.hsw-inline-toggle{border:0;background:transparent;color:var(--ui-accent);font-size:.7rem;cursor:pointer;padding:0 0 0 6px}

.hsw-tasks-bar{padding:0;overflow:visible}
.hsw-tasks-bar>.hsw-accordion-btn{border-radius:10px}
.hsw-accordion-btn{display:flex;align-items:center;gap:8px;width:100%;padding:9px 12px;border:0;background:transparent;color:var(--ui-text-primary);font-size:.76rem;text-align:left;cursor:pointer}
.hsw-accordion-btn:hover{background:var(--ui-row-hover-background)}
.hsw-check-ring{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;border-radius:50%;background:var(--ui-bg-tertiary);color:var(--ui-text-tertiary);font-size:.66rem;font-weight:700;flex:none}
.hsw-check-ring.is-done{background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 20%,transparent);color:var(--ui-green,rgb(31,138,101))}
.hsw-check-ring.is-cancelled{background:color-mix(in srgb,var(--ui-yellow,#d9a441) 18%,transparent);color:var(--ui-yellow,#d9a441)}
.hsw-tasks-summary{font-weight:550}
.hsw-accordion-body{display:flex;flex-direction:column;gap:4px;padding:6px 12px 10px;border-top:1px solid var(--ui-stroke-tertiary)}
.hsw-task-row{display:flex;align-items:center;gap:8px;min-height:24px;padding:2px 4px;border-radius:6px;font-size:.73rem;color:var(--ui-text-secondary)}
.hsw-task-row:hover{background:var(--ui-row-hover-background)}
.hsw-task-name{color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-task-state{flex:none;font-size:.68rem;color:var(--ui-text-tertiary)}
.hsw-locks-strip{display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin-top:4px;padding-top:6px;border-top:1px solid var(--ui-stroke-tertiary)}
.hsw-lock-pill{display:inline-flex;align-items:center;gap:4px;max-width:100%;min-width:0;overflow:hidden;padding:1px 6px;border-radius:5px;border:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.45);font-size:.64rem;color:var(--ui-text-secondary)}
.hsw-lock-pill>*{flex:none}
.hsw-lock-pill>.hsw-mono{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

.hsw-ws-card{display:flex;flex-direction:column;gap:5px;width:100%;min-width:0;max-width:100%;text-align:left;cursor:pointer;container:hsw-card / inline-size;overflow-x:clip;overflow-y:visible;transition:background-color .12s ease,border-color .12s ease}
.hsw-ws-card:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary)}
.hsw-ws-card.is-live{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 36%,var(--ui-stroke-tertiary))}
.hsw-ws-top{display:flex;align-items:center;flex-wrap:wrap;row-gap:4px;gap:8px;width:100%;min-width:0;overflow:visible}
.hsw-ws-title{flex:1 1 130px;min-width:0;font-size:.78rem;font-weight:600;color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-ws-state{font-size:.7rem;color:var(--ui-text-tertiary);flex:none}
.hsw-ws-state.is-good{color:var(--ui-text-tertiary)}
.hsw-ws-state.is-active{color:var(--ui-green,rgb(31,138,101))}
.hsw-ws-state.is-review{color:var(--ui-cyan,rgb(76,127,140))}
.hsw-ws-state.is-warn{color:var(--ui-yellow,#d9a441)}
.hsw-ws-state.is-cancelled{color:var(--ui-yellow,#d9a441);padding:1px 6px;border-radius:999px;background:color-mix(in srgb,var(--ui-yellow,#d9a441) 12%,transparent);border:1px solid color-mix(in srgb,var(--ui-yellow,#d9a441) 34%,transparent)}
.hsw-ws-state.is-bad{color:var(--ui-red,rgb(207,45,86))}
.hsw-stopped-pill{font-size:.64rem;color:var(--ui-yellow,#d9a441);flex:none}
.hsw-ws-tele{font-size:.66rem;color:var(--ui-text-tertiary);font-variant-numeric:tabular-nums;flex:0 1 auto;min-width:0;max-width:100%;display:inline-flex;flex-wrap:wrap;align-items:center;gap:2px}
.hsw-ws-members{display:flex;flex-wrap:wrap;align-items:center;gap:4px;padding-left:15px}
.hsw-ws-chip{display:inline-flex;align-items:center;gap:4px;padding:1px 6px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.45);font-size:.64rem;line-height:1.35;color:var(--ui-text-secondary);cursor:pointer;transition:border-color .12s ease,background-color .12s ease}
.hsw-ws-chip:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary)}
.hsw-ws-chip.is-working{color:var(--ui-green,rgb(31,138,101));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 38%,transparent);background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 9%,transparent)}
.hsw-ws-chip.is-review{color:var(--ui-cyan,rgb(76,127,140));border-color:color-mix(in srgb,var(--ui-cyan,rgb(76,127,140)) 38%,transparent)}
.hsw-ws-chip.is-warn{color:var(--ui-yellow,#d9a441);border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 40%,transparent)}
.hsw-ws-chip.is-bad{color:var(--ui-red,rgb(207,45,86));border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 40%,transparent)}
.hsw-ws-chip.is-parked{color:var(--ui-text-secondary)}
.hsw-ws-chip.is-retired{color:var(--ui-text-quaternary);opacity:.65}
.hsw-ws-chip-dot{width:5px;height:5px;border-radius:50%;background:var(--ui-text-quaternary);flex:none}
.hsw-ws-chip-dot.is-working{background:var(--ui-green,rgb(31,138,101));animation:hsw-pulse 2s ease-in-out infinite}
.hsw-ws-chip-dot.is-review{background:var(--ui-cyan,rgb(76,127,140))}
.hsw-ws-chip-dot.is-warn{background:var(--ui-yellow,#d9a441)}
.hsw-ws-chip-dot.is-bad{background:var(--ui-red,rgb(207,45,86))}
.hsw-ws-chip-dot.is-parked{border:1px solid color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 60%,var(--ui-text-quaternary));background:transparent;box-sizing:border-box}
.hsw-ws-chip-more{font-size:.62rem;color:var(--ui-text-quaternary);padding:0 3px}
.hsw-ws-whisper{display:flex;align-items:center;gap:5px;padding-left:15px;font-size:.69rem;color:var(--ui-text-secondary);min-width:0}
.hsw-ws-desc{font-size:.72rem;line-height:1.4;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding-left:15px}
.hsw-prog-wrap{display:inline-flex;align-items:center;gap:8px;flex:none;max-width:100%;min-width:0}
.hsw-prog-track{width:46px;height:4px;border-radius:999px;background:var(--ui-bg-quaternary);overflow:hidden}
.hsw-prog-fill{width:100%;height:100%;border-radius:999px;background:var(--ui-text-tertiary);transform-origin:left center;transition:transform .25s ease}
.hsw-prog-fill.is-good,.hsw-prog-fill.is-active{background:var(--ui-green,rgb(31,138,101))}
.hsw-prog-fill.is-review{background:var(--ui-cyan,rgb(76,127,140))}
.hsw-prog-fill.is-warn{background:var(--ui-yellow,#d9a441)}
.hsw-prog-fill.is-cancelled{background:color-mix(in srgb,var(--ui-yellow,#d9a441) 72%,var(--ui-text-tertiary))}
.hsw-prog-fill.is-bad{background:var(--ui-red,rgb(207,45,86))}

.hsw-dot-parked{display:inline-block;width:7px;height:7px;border-radius:50%;border:1.5px solid color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 55%,var(--ui-text-quaternary));background:transparent;box-sizing:border-box;flex:none}
.hsw-dot-review{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--ui-cyan,rgb(76,127,140));flex:none}
.hsw-dot-pulse{animation:hsw-pulse 2s ease-in-out infinite}
@keyframes hsw-pulse{0%,100%{box-shadow:0 0 0 0 color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 45%,transparent)}50%{box-shadow:0 0 0 3px transparent}}

.hsw-handoff-strip{display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:6px 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:rgba(11,11,12,.35)}
.hsw-handoff-chip{display:inline-flex;align-items:center;gap:4px;max-width:100%;padding:2px 8px;border:1px solid color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent);border-radius:999px;background:color-mix(in srgb,var(--ui-yellow,#d9a441) 10%,transparent);color:var(--ui-yellow,#d9a441);font-size:.66rem;cursor:pointer;transition:opacity .18s cubic-bezier(.22,1,.36,1),transform .18s cubic-bezier(.22,1,.36,1),background-color .12s ease}
.hsw-handoff-txt{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:340px}
.hsw-handoff-chip:hover{background:color-mix(in srgb,var(--ui-yellow,#d9a441) 18%,transparent)}

.hsw-drill-head{display:flex;align-items:center;flex-wrap:wrap;gap:6px 8px}
.hsw-back-btn{display:inline-flex;align-items:center;gap:4px;padding:3px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.7rem;font-weight:550;cursor:pointer}
.hsw-back-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-drill-summary{display:flex;flex-direction:column;gap:6px}
.hsw-evidence-collapse{border:1px solid var(--ui-stroke-tertiary);border-radius:8px;overflow:visible}
.hsw-issue-pill{padding:0 5px;border-radius:999px;border:1px solid rgba(245,158,11,.42);background:rgba(245,158,11,.12);color:rgb(251,191,36);font-size:.61rem;font-weight:600;white-space:nowrap;flex:none}
.hsw-ws-jump{display:inline-flex;align-items:center;padding:1px 6px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:rgba(11,11,12,.45);color:var(--ui-text-tertiary);font-size:.61rem;cursor:pointer}
.hsw-ws-jump:hover{border-color:var(--ui-accent);color:var(--ui-accent)}
.hsw-ws-jump-btn{font-size:.67rem;white-space:nowrap}
.hsw-ws-filter-bar{display:flex;align-items:center;flex-wrap:wrap;gap:4px;padding:4px 14px 6px;border-bottom:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.22);min-width:0}
.hsw-ws-filter-pill{display:inline-flex;align-items:center;gap:4px;max-width:100%;min-width:0;padding:2px 7px;font-size:.66rem}
.hsw-ws-filter-txt{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}

.hsw-team-card{display:flex;align-items:center;gap:10px;width:100%;min-width:0;max-width:100%;cursor:pointer;container:hsw-card / inline-size;overflow-x:clip;overflow-y:visible;transition:background-color .12s ease,border-color .12s ease}
.hsw-team-card:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary)}
.hsw-team-card.is-live,.hsw-member-card.is-live{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 28%,var(--ui-stroke-tertiary))}
.hsw-team-info{display:flex;flex-direction:column;gap:3px;min-width:0;flex:1;overflow:visible}
.hsw-team-top{display:flex;align-items:center;flex-wrap:wrap;row-gap:3px;gap:6px;min-width:0;overflow:visible}
.hsw-team-name{font-size:.78rem;font-weight:600;color:var(--ui-text-primary);min-width:0;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-team-preview{font-size:.72rem;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-parked-chip{display:inline-flex;align-items:center;padding:1px 6px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.4);font-size:.6rem;color:var(--ui-text-tertiary);flex:none}
.hsw-activity-pill{display:inline-flex;align-items:center;gap:5px;min-width:0;max-width:100%;overflow:hidden;padding:2px 7px;border-radius:6px;border:1px solid color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 28%,var(--ui-stroke-tertiary));background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 8%,rgba(11,11,12,.5));color:var(--ui-text-primary);font-size:.67rem;line-height:1.25;align-self:flex-start}
.hsw-activity-pill.is-escalate,.hsw-activity-pill.is-wait{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 8%,rgba(11,11,12,.5))}
.hsw-act-ico{flex:none;opacity:.9;color:var(--ui-green,rgb(31,138,101))}
.hsw-activity-pill.is-escalate .hsw-act-ico,.hsw-activity-pill.is-wait .hsw-act-ico{color:var(--ui-yellow,#d9a441)}
.hsw-activity-label{flex:1 1 auto;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-eq-bars{display:inline-flex;align-items:flex-end;gap:1.5px;height:10px;flex:none}
.hsw-eq-bar{width:2px;height:10px;border-radius:1px;background:var(--ui-green,rgb(31,138,101));transform-origin:bottom center;animation:hsw-eq .9s ease-in-out infinite}
.hsw-eq-bar:nth-child(2){animation-delay:.2s}
.hsw-eq-bar:nth-child(3){animation-delay:.4s}
@keyframes hsw-eq{0%,100%{transform:scaleY(.32)}50%{transform:scaleY(1)}}

.hsw-avatar{position:relative;display:inline-flex;align-items:center;justify-content:center;padding:0;border-radius:8px;border:1px solid var(--ui-stroke-tertiary);overflow:hidden;flex:none;isolation:isolate}
.hsw-avatar-svg{position:relative;z-index:2;width:100%;height:100%;display:block;overflow:visible;image-rendering:pixelated}
.hsw-av-aura{position:absolute;inset:-2px;z-index:1;pointer-events:none;border-radius:inherit;opacity:0;background:radial-gradient(circle at 58% 62%,color-mix(in srgb,currentColor 38%,transparent) 0%,transparent 72%)}
.hsw-avatar[data-av-live="1"] .hsw-av-aura,.hsw-avatar[data-av-live="1"] [data-px-layer="body-rig"],.hsw-avatar[data-av-live="1"] [data-px-layer="screen-glow"]{will-change:transform,opacity}
.hsw-avatar [data-px-layer="body-rig"]{transform-box:view-box;transform-origin:24px 31px}
.hsw-avatar [data-px-layer="fx-sparkle"],.hsw-avatar [data-px-layer="fx-alert"],.hsw-avatar [data-px-layer="fx-check"]{transform-box:fill-box;transform-origin:center center;opacity:0}
.hsw-avatar [data-px-layer="pose-b"],.hsw-avatar [data-px-layer="pose-blink"]{opacity:0}
.hsw-avatar[data-av-state="working"] [data-px-layer="screen-glow"]{opacity:.88}
.hsw-avatar[data-av-state="working"] .hsw-av-aura{opacity:.52}
.hsw-avatar[data-av-state="thinking"] [data-px-layer="screen-glow"]{opacity:.72}
.hsw-avatar[data-av-state="thinking"] [data-px-layer="fx-sparkle"]{opacity:.92}
.hsw-avatar[data-av-state="thinking"] .hsw-av-aura{opacity:.42}
.hsw-avatar[data-av-state="idle"] [data-px-layer="screen-glow"]{opacity:.30}
.hsw-avatar[data-av-state="idle"] [data-px-layer="face-light"]{opacity:.15}
.hsw-avatar[data-av-state="idle"] .hsw-av-aura{opacity:.16}
.hsw-avatar[data-av-state="blocked"]{border-color:rgba(249,115,22,.58)}
.hsw-avatar[data-av-state="blocked"] [data-px-layer="screen-glow"]{opacity:.35}
.hsw-avatar[data-av-state="blocked"] [data-px-layer="fx-alert"]{opacity:1}
.hsw-avatar[data-av-state="blocked"] .hsw-av-aura{opacity:.68;background:radial-gradient(circle at 50% 50%,rgba(239,68,68,.42) 0%,rgba(245,158,11,.26) 46%,transparent 76%)}
.hsw-avatar[data-av-state="done"] [data-px-layer="screen-glow"]{opacity:.22}
.hsw-avatar[data-av-state="done"] [data-px-layer="face-light"]{opacity:.08}
.hsw-avatar[data-av-state="done"] [data-px-layer="fx-check"]{opacity:.90}
.hsw-avatar[data-av-state="done"] .hsw-av-aura{opacity:.14}
.hsw-avatar.is-retired{opacity:.58;filter:saturate(.45)}

.hsw-feed,.hsw-members-root,.hsw-members-wrap{display:flex;min-width:0;min-height:0;flex:1;flex-direction:column}
.hsw-toolbar{display:flex;align-items:center;flex-wrap:wrap;gap:6px 8px;padding:10px 14px 6px}
.hsw-search-wrap{flex:1 1 160px;min-width:0}
.hsw-search{width:100%;background:rgba(11,11,12,.55);border:1px solid var(--ui-stroke-tertiary);border-radius:8px;padding:4px 10px}
.hsw-search input{background:transparent;border:0;color:var(--ui-text-primary);font-size:.74rem;outline:none}
.hsw-filter-btn{position:relative;display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:rgba(11,11,12,.55);color:var(--ui-text-secondary);font-size:.9rem;cursor:pointer;flex:none}
.hsw-filter-btn:hover,.hsw-filter-btn.is-on{background:var(--ui-bg-tertiary);border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary)}
.hsw-filter-dot{position:absolute;top:5px;right:5px;width:5px;height:5px;border-radius:50%;background:var(--ui-accent)}
.hsw-filter-bar{display:flex;flex-direction:column;gap:6px;padding:6px 14px 8px;border-bottom:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.35)}
.hsw-filter-group{display:flex;align-items:center;flex-wrap:wrap;gap:5px}
.hsw-filter-label{font-size:.64rem;text-transform:uppercase;letter-spacing:.05em;color:var(--ui-text-quaternary);margin-right:4px}
.hsw-filter-pill{padding:2px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.68rem;cursor:pointer}
.hsw-filter-pill:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-filter-pill.is-on{background:var(--ui-accent);border-color:var(--ui-accent);color:var(--ui-bg-base,#0b0b0c);font-weight:600}

.hsw-feed-body{display:flex;min-height:0;flex:1;flex-direction:column;gap:10px;overflow-y:auto;overscroll-behavior:contain;overflow-anchor:none;padding:8px 14px 12px}
.hsw-feed-content{display:flex;flex-direction:column;gap:10px;min-width:0}
.hsw-lane-content{display:flex;flex-direction:column;gap:8px;min-width:0}
.hsw-load-older-wrap{display:flex;justify-content:center;padding:2px 0 4px}
.hsw-load-older{height:22px;padding:0 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:rgba(11,11,12,.45);color:var(--ui-text-tertiary);font-size:.65rem;cursor:pointer}
.hsw-load-older:hover:not(:disabled){border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary)}
.hsw-load-older:disabled{opacity:.6;cursor:default}
.hsw-board-card{display:flex;align-items:flex-start;gap:10px;min-width:0;max-width:100%;overflow-x:clip;overflow-y:visible;padding:8px 10px;border-radius:10px;border:1px solid transparent;content-visibility:auto;contain-intrinsic-size:auto 76px;transition:opacity .18s cubic-bezier(.22,1,.36,1),transform .18s cubic-bezier(.22,1,.36,1),background-color .1s ease,border-color .1s ease}
.hsw-board-card:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-tertiary)}
.hsw-board-card.is-need_decision{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 5%,transparent)}
.hsw-board-card.is-highlighted{border-color:var(--ui-accent);background:color-mix(in srgb,var(--ui-accent) 10%,transparent)}
.hsw-board-main{display:flex;flex-direction:column;gap:4px;flex:1;min-width:0}
.hsw-feed-meta{display:flex;align-items:center;flex-wrap:wrap;gap:6px;font-size:.74rem}
.hsw-feed-from{font-weight:650;color:var(--ui-text-primary)}
.hsw-feed-to{font-size:.7rem;color:var(--ui-text-tertiary)}
.hsw-chip{max-width:100%;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:1px 6px;border-radius:4px;background:var(--ui-bg-quaternary);border:1px solid var(--ui-stroke-tertiary);font-size:.6rem;letter-spacing:.02em;text-transform:uppercase;color:var(--ui-text-tertiary)}
.hsw-chip.is-kind-need_decision{color:var(--ui-yellow,#d9a441);border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent)}
.hsw-chip.is-kind-steer{color:var(--ui-accent)}
.hsw-chip.is-kind-verdict{color:var(--ui-green,rgb(31,138,101))}
.hsw-chip.is-kind-fail{color:var(--ui-red,rgb(207,45,86));border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 40%,transparent)}
.hsw-chip.is-kind-woke{color:var(--ui-green,rgb(31,138,101));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 32%,transparent)}
.hsw-feed-time{font-size:.68rem;color:var(--ui-text-quaternary)}
.hsw-feed-body-text{font-size:.75rem;line-height:1.48;color:var(--ui-text-secondary);word-break:break-word}
.hsw-board-actions{display:flex;align-items:center;gap:12px;margin-top:4px}
.hsw-link{border:0;background:transparent;color:var(--ui-accent);font-size:.68rem;cursor:pointer;padding:0}
.hsw-link:hover{text-decoration:underline}

.hsw-md{display:flex;flex-direction:column;gap:4px}
.hsw-md-p{margin:0}
.hsw-md-h{font-weight:650;color:var(--ui-text-primary);margin:2px 0 0}
.hsw-md-bold{font-weight:650;color:var(--ui-text-primary)}
.hsw-md-code{font-family:var(--dt-font-mono,monospace);font-size:.69rem;padding:1px 5px;border-radius:4px;background:var(--ui-bg-quaternary);border:1px solid var(--ui-stroke-tertiary);color:var(--ui-text-primary)}
.hsw-md-pre{margin:2px 0;padding:6px 8px;border-radius:6px;background:rgba(11,11,12,.55);border:1px solid var(--ui-stroke-tertiary);font-family:var(--dt-font-mono,monospace);font-size:.69rem;max-width:100%;overflow-x:auto;color:var(--ui-text-secondary)}
.hsw-md-list{margin:2px 0;padding-left:16px;display:flex;flex-direction:column;gap:2px}
.hsw-md-mention{color:var(--ui-text-primary);font-weight:550}
.hsw-md-seq{font-family:var(--dt-font-mono,monospace);font-size:.69rem;color:var(--ui-text-secondary)}

.hsw-group-head{display:flex;align-items:center;gap:6px;padding:2px 2px 4px}
.hsw-group-toggle{display:flex;align-items:center;gap:6px;width:100%;padding:4px 2px;border:0;background:transparent;cursor:pointer;text-align:left}
.hsw-group-toggle:hover .hsw-section-label-inline{color:var(--ui-text-secondary)}
.hsw-member-card{display:flex;align-items:flex-start;gap:10px;width:100%;min-width:0;max-width:100%;padding:9px 10px;border:1px solid transparent;border-radius:10px;background:transparent;text-align:left;cursor:pointer;container:hsw-card / inline-size;overflow-x:clip;overflow-y:visible;transition:background-color .1s ease,border-color .1s ease}
.hsw-member-card:hover,.hsw-member-card.is-selected{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-tertiary)}
.hsw-member-card.is-retired{opacity:.78}
.hsw-member-body{display:flex;flex-direction:column;gap:3px;flex:1;min-width:0;overflow:visible}
.hsw-member-top{display:flex;align-items:baseline;gap:8px;min-width:0;flex-wrap:wrap;overflow:visible}
.hsw-member-name{font-size:.78rem;font-weight:650;color:var(--ui-text-primary);white-space:nowrap;flex:0 1 auto;min-width:0;max-width:100%;overflow:hidden;text-overflow:ellipsis}
.hsw-member-state{display:inline-flex;align-items:center;gap:5px;padding:1px 7px;border-radius:999px;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary);font-size:.64rem;font-weight:550;color:var(--ui-text-tertiary);white-space:nowrap;flex:0 1 auto;min-width:0;max-width:100%;overflow:hidden;text-overflow:ellipsis}
.hsw-member-state.is-good{color:var(--ui-green,rgb(31,138,101));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 32%,transparent)}
.hsw-member-state.is-review{color:var(--ui-cyan,rgb(76,127,140));border-color:color-mix(in srgb,var(--ui-cyan,rgb(76,127,140)) 35%,transparent)}
.hsw-member-state.is-parked{color:var(--ui-text-secondary)}
.hsw-member-state.is-warn{color:var(--ui-yellow,#d9a441);border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent)}
.hsw-member-state.is-bad{color:var(--ui-red,rgb(207,45,86));border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 35%,transparent)}
.hsw-member-state.is-muted{color:var(--ui-text-quaternary)}
.hsw-member-obj{font-size:.73rem;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;flex:1 1 140px}
.hsw-member-meta{display:inline-flex;align-items:center;flex-wrap:wrap;gap:2px;flex:0 1 auto;min-width:0;max-width:100%;font-size:.68rem;color:var(--ui-text-quaternary);overflow:visible}
.hsw-member-preview{font-size:.72rem;line-height:1.35;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

.hsw-drawer{display:flex;min-width:0;max-width:100%;min-height:0;flex:1;flex-direction:column;background:color-mix(in srgb,var(--ui-bg-chrome) 92%,#0b0b0c);container:hsw-drawer / inline-size;overflow:visible}
.hsw-drawer-head{display:flex;align-items:center;gap:8px;min-width:0;max-width:100%;padding:8px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.35);overflow:visible}
.hsw-drawer-ident{display:flex;flex-direction:column;min-width:0;flex:1}
.hsw-drawer-title-row{display:flex;align-items:center;gap:7px;min-width:0;flex-wrap:wrap}
.hsw-drawer-meta{display:inline-flex;align-items:center;flex-wrap:wrap;gap:8px;flex:0 1 auto;min-width:0;max-width:100%;overflow:visible}
.hsw-drawer-actions{display:inline-flex;align-items:center;gap:4px;flex:none}
.hsw-lane-name{font-size:.8rem;font-weight:650;color:var(--ui-text-primary);min-width:0;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-drawer-obj{font-size:.7rem;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-retire-btn{flex:none;height:22px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--ui-bg-tertiary);color:var(--ui-text-tertiary);font-size:.66rem;font-weight:550;cursor:pointer}
.hsw-retire-btn:hover:not(:disabled){border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 45%,transparent);color:var(--ui-red,rgb(207,45,86));background:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 10%,transparent)}
.hsw-retire-btn:disabled{opacity:.45;cursor:default}
.hsw-lane-bar{display:flex;align-items:center;gap:8px;padding:5px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.22)}
.hsw-lane-tab-cnt{margin-left:5px;font-family:var(--dt-font-mono,monospace);font-size:.62rem;color:var(--ui-text-tertiary)}
.hsw-lane-toggles{display:inline-flex;align-items:center;gap:4px}
.hsw-drawer-tasks{display:flex;flex-direction:column;gap:5px;padding:5px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.2)}
.hsw-drawer-tasks-toggle{display:flex;align-items:center;flex-wrap:wrap;gap:6px;min-width:0;max-width:100%;border:0;background:transparent;padding:0;cursor:pointer;text-align:left}
.hsw-drawer-tasks-list{display:flex;flex-wrap:wrap;gap:5px}
.hsw-task-pill{display:inline-flex;align-items:center;gap:5px;padding:2px 7px;border-radius:6px;border:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.45);font-size:.66rem;color:var(--ui-text-secondary)}
.hsw-drawer-claims{display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:6px 12px;border-bottom:1px solid var(--ui-stroke-tertiary)}
.hsw-say{display:flex;align-items:center;gap:6px;padding:7px 12px;border-top:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.36)}
.hsw-say.is-archived{justify-content:center;padding:6px 12px}
.hsw-say-archived{font-size:.69rem;color:var(--ui-text-quaternary)}
.hsw-say-input{flex:1;min-width:0;height:26px;padding:0 9px;border:1px solid var(--ui-stroke-secondary);border-radius:6px;background:rgba(11,11,12,.6);color:var(--ui-text-primary);font-size:.72rem}
.hsw-say-input:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-say-send{flex:none;height:26px;padding:0 11px;border:0;border-radius:6px;background:var(--ui-accent);color:var(--ui-bg-base,#0b0b0c);font-size:.7rem;font-weight:650;cursor:pointer}
.hsw-say-send.is-wake{background:var(--ui-green,rgb(31,138,101));color:var(--ui-text-primary)}
.hsw-say-send:disabled{opacity:.45;cursor:default}
.hsw-say-state{flex:none;font-size:.68rem;color:var(--ui-text-tertiary)}
.hsw-lane-scroll-wrap{position:relative;display:flex;flex:1;min-height:0;flex-direction:column}
.hsw-lane-body{display:flex;min-height:0;flex:1;flex-direction:column;gap:8px;overflow-y:auto;overscroll-behavior:contain;overflow-anchor:none;padding:10px 14px}
.hsw-lane-sentinel{height:1px;width:100%;flex:none;pointer-events:none}
.hsw-lane-loading{padding:18px 12px;text-align:center;font-size:.73rem;color:var(--ui-text-tertiary)}
.hsw-lane-footer{display:flex;justify-content:center;align-items:center;padding:5px 12px;border-top:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.38);flex:none}
.hsw-jump-latest{height:24px;padding:0 12px;border:1px solid var(--ui-stroke-secondary);border-radius:999px;background:color-mix(in srgb,var(--ui-bg-elevated) 92%,#0b0b0c);color:var(--ui-text-primary);font-size:.68rem;font-weight:600;cursor:pointer;box-shadow:0 2px 10px rgba(0,0,0,.35)}
.hsw-jump-latest:hover{border-color:var(--ui-accent);color:var(--ui-accent)}
.hsw-commentary{display:flex;flex-direction:column;min-width:0;max-width:100%;border-left:2px solid var(--ui-stroke-tertiary);padding-left:8px;opacity:.78;transition:opacity .15s ease,border-color .15s ease}
.hsw-commentary:hover,.hsw-commentary.is-open{opacity:1;border-left-color:var(--ui-stroke-secondary)}
.hsw-commentary-head{display:flex;align-items:center;gap:6px;width:100%;min-width:0;padding:3px 4px;border:0;border-radius:6px;background:transparent;color:var(--ui-text-secondary);font-size:.7rem;text-align:left;cursor:pointer}
.hsw-commentary-head:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-commentary-tag{flex:none;padding:0 5px;border-radius:4px;border:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.45);font-size:.59rem;font-weight:600;color:var(--ui-text-tertiary);text-transform:uppercase;letter-spacing:.03em}
.hsw-commentary-preview{flex:1 1 80px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-quaternary);font-size:.69rem}
.hsw-commentary-ts{flex:none;font-size:.63rem}
.hsw-commentary-body{display:flex;flex-direction:column;gap:4px;margin-top:4px;padding:6px 8px;border-radius:6px;background:rgba(11,11,12,.42);border:1px solid var(--ui-stroke-tertiary);font-size:.72rem;color:var(--ui-text-secondary)}
.hsw-commentary-text{min-width:0;word-break:break-word}
.hsw-drawer-artifacts{display:flex;flex-direction:column;gap:5px;padding:5px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.22)}
.hsw-unit-controls{display:inline-flex;align-items:center;flex-wrap:wrap;gap:4px}
.hsw-unit-btn{flex:none;height:22px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.66rem;font-weight:550;cursor:pointer}
.hsw-unit-btn:hover:not(:disabled){border-color:var(--ui-accent);color:var(--ui-accent)}
.hsw-unit-btn.is-resume{border-color:rgba(34,197,94,.45);color:rgb(74,222,128)}
.hsw-unit-btn:disabled{opacity:.45;cursor:default}
.hsw-unit-feedback{font-size:.64rem;color:var(--ui-accent);white-space:nowrap}
.hsw-triage-bar{display:inline-flex;align-items:center;flex-wrap:wrap;gap:4px;min-width:0;max-width:100%}
.hsw-triage-pill{display:inline-flex;align-items:center;gap:4px;height:23px;padding:0 7px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:rgba(11,11,12,.42);color:var(--ui-text-tertiary);font-size:.66rem;font-weight:550;cursor:pointer;min-width:0}
.hsw-triage-pill:hover{border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary)}
.hsw-triage-pill.is-on{border-color:var(--ui-accent);color:var(--ui-text-primary);background:color-mix(in srgb,var(--ui-accent) 12%,rgba(11,11,12,.5))}
.hsw-triage-pill.is-attn.is-on{border-color:rgb(245,158,11);color:rgb(251,191,36)}
.hsw-triage-pill.is-act.is-on{border-color:rgb(34,197,94);color:rgb(74,222,128)}
.hsw-triage-cnt{font-size:.62rem;opacity:.85}
.hsw-spark-wrap{display:inline-flex;align-items:center;flex:none;width:36px;height:12px;color:var(--ui-accent);opacity:.88}
.hsw-spark-wrap.is-good{color:rgb(74,222,128)}
.hsw-spark-wrap.is-warn{color:rgb(251,191,36)}
.hsw-spark-wrap.is-bad{color:rgb(248,113,113)}
.hsw-section.is-dense{gap:4px}
.hsw-member-card.is-compact{padding:6px 8px;gap:7px}
.hsw-esc-card{display:flex;flex-direction:column;gap:5px;min-width:0;max-width:100%;padding:5px 7px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:rgba(11,11,12,.35)}
.hsw-esc-row{display:flex;align-items:center;flex-wrap:wrap;gap:6px;min-width:0}
.hsw-esc-actions{display:inline-flex;align-items:center;flex-wrap:wrap;gap:4px;flex:0 1 auto;margin-left:auto}
.hsw-esc-btn{height:21px;padding:0 8px;border:1px solid var(--ui-stroke-secondary);border-radius:5px;background:var(--ui-bg-tertiary);color:var(--ui-text-primary);font-size:.65rem;font-weight:600;cursor:pointer}
.hsw-esc-btn.is-approve:hover:not(:disabled){border-color:rgba(34,197,94,.6);color:rgb(74,222,128)}
.hsw-esc-btn.is-dismiss:hover:not(:disabled){border-color:rgba(245,158,11,.6);color:rgb(251,191,36)}
.hsw-esc-btn.is-cancel:hover:not(:disabled){border-color:rgba(239,68,68,.62);color:rgb(248,113,113)}
.hsw-esc-btn.is-done{opacity:.68;cursor:default}
.hsw-esc-reply-row{display:flex;align-items:center;gap:5px;min-width:0}
.hsw-diff-block{margin:4px 0;padding:5px 0;overflow-x:auto;max-width:100%;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:rgba(11,11,12,.68);font-family:var(--dt-font-mono,monospace);font-size:.68rem;line-height:1.42}
.hsw-diff-code{display:flex;flex-direction:column;min-width:max-content}
.hsw-diff-line{display:block;padding:0 9px;white-space:pre;color:var(--ui-text-secondary)}
.hsw-diff-line.is-add{color:rgb(74,222,128);background:rgba(34,197,94,.12)}
.hsw-diff-line.is-del{color:rgb(248,113,113);background:rgba(239,68,68,.12)}
.hsw-diff-line.is-hunk{color:rgb(56,189,248);background:rgba(56,189,248,.1)}
.hsw-diff-line.is-meta{color:var(--ui-text-tertiary)}
.hsw-attach-strip-wrap{display:flex;flex-direction:column;gap:6px;margin-top:6px;min-width:0;max-width:100%}
.hsw-attach-strip{display:flex;align-items:stretch;flex-wrap:wrap;gap:6px;min-width:0;max-width:100%}
.hsw-attach-thumb{display:flex;flex-direction:column;width:112px;max-width:100%;flex:0 1 auto;padding:3px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:rgba(11,11,12,.52);cursor:pointer;text-align:left;min-width:0}
.hsw-attach-thumb:hover{border-color:var(--ui-accent)}
.hsw-attach-frame{width:100%;aspect-ratio:16/10;border-radius:4px;overflow:hidden;background:rgba(255,255,255,.04);display:flex;align-items:center;justify-content:center}
.hsw-attach-img{width:100%;height:100%;object-fit:cover;display:block}
.hsw-attach-placeholder{font-size:.82rem;color:var(--ui-text-quaternary)}
.hsw-attach-cap{display:flex;align-items:center;gap:4px;margin-top:3px;font-size:.63rem;color:var(--ui-text-secondary);min-width:0}
.hsw-file-chip{display:inline-flex;align-items:center;gap:5px;max-width:100%;min-width:0;height:24px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:rgba(11,11,12,.5);color:var(--ui-text-secondary);font-size:.67rem;cursor:pointer}
.hsw-file-chip:hover,.hsw-file-chip.is-open{border-color:var(--ui-accent);color:var(--ui-text-primary)}
.hsw-file-chip.is-diff{border-color:rgba(56,189,248,.35)}
.hsw-file-ico,.hsw-file-bytes,.hsw-file-caret{flex:none}
.hsw-file-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-file-preview{display:flex;flex-direction:column;gap:5px;padding:7px 9px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:rgba(11,11,12,.58);min-width:0;max-width:100%}
.hsw-file-preview-head{display:flex;align-items:center;gap:6px;font-size:.68rem;min-width:0}
.hsw-file-preview-msg{font-size:.68rem;padding:4px 0}
.hsw-attach-pre{margin:0;max-height:220px;overflow:auto;white-space:pre-wrap;word-break:break-word;font-family:var(--dt-font-mono,monospace);font-size:.68rem;line-height:1.4;color:var(--ui-text-secondary)}
.hsw-lightbox{position:fixed;inset:0;z-index:9999;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(0,0,0,.78);backdrop-filter:blur(4px)}
.hsw-lightbox-card{display:flex;flex-direction:column;max-width:min(92vw,880px);max-height:88vh;min-width:0;border:1px solid var(--ui-stroke-secondary);border-radius:10px;background:color-mix(in srgb,var(--ui-bg-elevated) 94%,#0b0b0c);overflow:hidden;box-shadow:0 16px 48px rgba(0,0,0,.65)}
.hsw-lightbox-head{display:flex;align-items:center;gap:8px;padding:8px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);font-size:.73rem;min-width:0}
.hsw-lightbox-body{display:flex;align-items:center;justify-content:center;flex:1;min-height:120px;overflow:auto;padding:12px;background:rgba(11,11,12,.6)}
.hsw-lightbox-img{max-width:100%;max-height:72vh;object-fit:contain;border-radius:6px;display:block}
.hsw-lightbox-cap{padding:7px 12px;border-top:1px solid var(--ui-stroke-tertiary);font-size:.7rem;color:var(--ui-text-secondary)}
.hsw-composer-btn{display:inline-flex;align-items:center;gap:5px;height:26px;padding:0 9px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.71rem;font-weight:550;cursor:pointer;transition:background-color .12s ease,color .12s ease,border-color .12s ease}
.hsw-composer-btn:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary)}
.hsw-composer-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}

.hsw-elapsed{flex:none;font-family:var(--dt-font-mono,monospace);font-variant-numeric:tabular-nums;font-size:.66rem;color:var(--ui-text-tertiary)}
.hsw-act-elapsed{opacity:.9}
.hsw-thinking-block{display:flex;flex-direction:column;min-width:0;max-width:100%;border-left:2px solid var(--ui-stroke-secondary);padding-left:8px;opacity:.67;transition:opacity .15s ease,border-color .15s ease}
.hsw-thinking-block:hover,.hsw-thinking-block.is-open,.hsw-thinking-block.is-streaming{opacity:1}
.hsw-thinking-block.is-streaming{border-left-color:var(--ui-accent)}
.hsw-thinking-head{display:flex;align-items:center;flex-wrap:wrap;gap:6px;width:100%;min-width:0;padding:3px 4px;border:0;border-radius:6px;background:transparent;color:var(--ui-text-secondary);font-size:.71rem;text-align:left;cursor:pointer}
.hsw-thinking-head:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-thinking-ico{font-size:.7rem;color:var(--ui-accent);flex:none}
.hsw-thinking-title{font-weight:600;flex:0 1 auto;min-width:0}
.hsw-think-shimmer{animation:hsw-pulse 1.5s ease-in-out infinite}
.hsw-thinking-preview{flex:1 1 100px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-quaternary);font-size:.69rem}
.hsw-thinking-body{display:flex;flex-direction:column;gap:4px;margin-top:4px;padding:6px 8px;border-radius:6px;background:rgba(11,11,12,.45);border:1px solid var(--ui-stroke-tertiary);font-size:.72rem;color:var(--ui-text-secondary)}
.hsw-thinking-foot{display:flex;justify-content:flex-end}

.hsw-tool-run{display:flex;flex-direction:column;gap:4px;padding:4px 0;min-width:0}
.hsw-tool-card{display:flex;flex-direction:column;min-width:0;max-width:100%;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:rgba(11,11,12,.42);overflow:hidden;content-visibility:auto;contain-intrinsic-size:auto 32px;transition:opacity .18s cubic-bezier(.22,1,.36,1),transform .18s cubic-bezier(.22,1,.36,1)}
.hsw-tool-card.is-running{border-color:color-mix(in srgb,var(--ui-accent) 45%,var(--ui-stroke-tertiary));background:color-mix(in srgb,var(--ui-accent) 5%,rgba(11,11,12,.55))}
.hsw-tool-card.is-err{border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 40%,var(--ui-stroke-tertiary))}
.hsw-tool-card-head{display:flex;align-items:center;gap:6px;width:100%;min-width:0;padding:5px 8px;border:0;background:transparent;color:var(--ui-text-secondary);font-size:.71rem;text-align:left;cursor:pointer}
.hsw-tool-card-head:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-tool-spin{flex:none;color:var(--ui-accent)}
.hsw-tool-status{flex:none;font-size:.68rem;font-weight:700}
.hsw-tool-status.is-ok{color:var(--ui-green,rgb(31,138,101))}
.hsw-tool-status.is-err{color:var(--ui-red,rgb(207,45,86))}
.hsw-tool-title{font-weight:600;color:var(--ui-text-primary);flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-tool-preview{flex:1 1 60px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-tertiary);font-size:.68rem}
.hsw-tool-badge{flex:none;padding:0 5px;border-radius:4px;font-size:.61rem;font-weight:600}
.hsw-tool-badge.is-write{color:rgb(74,222,128);border:1px solid rgba(34,197,94,.36);background:rgba(34,197,94,.12)}
.hsw-tool-exit{flex:none;padding:0 5px;border-radius:4px;font-size:.62rem;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary)}
.hsw-tool-exit.is-err{color:var(--ui-red,rgb(207,45,86))}
.hsw-tool-dur,.hsw-tool-caret{flex:none}
.hsw-tool-card-body{display:flex;flex-direction:column;gap:6px;padding:6px 8px;border-top:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.55)}
.hsw-tool-sec{display:flex;flex-direction:column;gap:3px}
.hsw-tool-sec-head{display:flex;align-items:center;justify-content:space-between}
.hsw-tool-sec-lbl{font-size:.6rem;font-weight:650;letter-spacing:.06em;text-transform:uppercase;color:var(--ui-text-quaternary)}
.hsw-tool-sec-lbl.is-err{color:var(--ui-red,rgb(207,45,86))}
.hsw-tool-pre{margin:0;padding:6px 8px;max-height:220px;overflow:auto;white-space:pre-wrap;word-break:break-word;font-family:var(--dt-font-mono,monospace);font-size:.69rem;line-height:1.4;color:var(--ui-text-secondary);background:rgba(11,11,12,.55);border:1px solid var(--ui-stroke-tertiary);border-radius:6px}
.hsw-tool-pre.is-err{border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 35%,var(--ui-stroke-tertiary))}

.hsw-turn-sys{display:flex;flex-direction:column;gap:4px}
.hsw-turn-sys-head{display:flex;align-items:center;gap:6px;width:100%;padding:3px 6px;border:0;border-radius:6px;background:transparent;color:var(--ui-text-tertiary);font-size:.69rem;text-align:left;cursor:pointer}
.hsw-turn-sys-head:hover{background:var(--ui-row-hover-background)}
.hsw-turn-user{display:flex;flex-direction:column;gap:4px;padding:7px 10px;border-radius:9px;background:color-mix(in srgb,var(--ui-accent) 9%,var(--ui-bg-tertiary));border:1px solid color-mix(in srgb,var(--ui-accent) 24%,var(--ui-stroke-tertiary));transition:opacity .18s cubic-bezier(.22,1,.36,1),transform .18s cubic-bezier(.22,1,.36,1)}
.hsw-turn-user-meta{display:flex;align-items:center;gap:6px;font-size:.65rem}
.hsw-turn-user-tag{font-weight:650;color:var(--ui-accent);text-transform:uppercase;letter-spacing:.04em}
.hsw-turn-user-body{font-size:.74rem;line-height:1.45;color:var(--ui-text-primary);word-break:break-word}
.hsw-turn-prose{display:flex;flex-direction:column;gap:3px;padding:2px 2px;transition:opacity .18s cubic-bezier(.22,1,.36,1),transform .18s cubic-bezier(.22,1,.36,1)}
.hsw-turn-prose-body{font-size:.76rem;line-height:1.5;color:var(--ui-text-primary);word-break:break-word}
.hsw-stream-pre{white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;font:inherit;line-height:inherit;color:inherit}
.hsw-turn-prose-meta{display:flex;align-items:center;justify-content:flex-end;gap:8px;opacity:.6;transition:opacity .15s ease}
.hsw-turn-prose:hover .hsw-turn-prose-meta{opacity:1}
.hsw-copy-fallback{border:0;background:transparent;color:var(--ui-text-tertiary);font-size:.68rem;cursor:pointer;padding:0 4px;border-radius:4px}
.hsw-copy-fallback:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-dither-dot{display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--ui-accent);animation:hsw-pulse 1.2s ease-in-out infinite;vertical-align:middle}
.hsw-dither-dot.is-inline{margin-left:5px}

.hsw-item-caret{flex:none;opacity:.5}
.hsw-deliv-list{display:flex;flex-direction:column;gap:4px}
.hsw-deliv-row{display:flex;flex-direction:column;gap:4px}
.hsw-ws-files-link{margin-left:auto}

.hsw-freeze-badge{padding:1px 6px;border-radius:4px;background:var(--ui-yellow,#d9a441);color:#0b0b0c;font-size:.6rem;font-weight:700;text-transform:uppercase}

.hsw-graph{display:flex;flex-direction:column;min-width:0;min-height:0;flex:1;padding:8px 12px 6px;gap:6px;overflow:visible}
.hsw-graph-scrubber{display:flex;align-items:center;gap:8px;min-height:26px;min-width:0}
.hsw-scrub-btns{display:inline-flex;align-items:center;gap:2px;flex:none}
.hsw-scrub-btn{display:inline-flex;align-items:center;justify-content:center;min-width:22px;height:22px;padding:0 5px;border:1px solid transparent;border-radius:6px;background:transparent;color:var(--ui-text-secondary);font-size:.66rem;font-weight:600;cursor:pointer}
.hsw-scrub-btn:hover:not(:disabled){background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-scrub-btn.is-play{background:var(--ui-bg-tertiary);border-color:var(--ui-stroke-tertiary)}
.hsw-scrub-btn.is-play.is-on{background:color-mix(in srgb,var(--ui-accent) 22%,var(--ui-bg-tertiary));color:var(--ui-accent)}
.hsw-scrub-btn:disabled{opacity:.35;cursor:default}
.hsw-scrub-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}

.hsw-scrubber-track{position:relative;flex:1;min-width:0;height:20px;display:flex;align-items:center;cursor:pointer;touch-action:none;overflow:hidden}
.hsw-scrubber-track.is-disabled{opacity:.45;cursor:default}
.hsw-scrubber-track:focus-visible{outline:2px solid var(--ui-accent);border-radius:4px}
.hsw-scrubber-rail{width:100%;height:3px;border-radius:999px;background:var(--ui-bg-quaternary)}
.hsw-scrubber-fill{position:absolute;left:0;width:100%;height:3px;border-radius:999px;background:var(--ui-text-primary);transform-origin:left center;pointer-events:none}
.hsw-scrubber-tick{position:absolute;top:50%;width:5px;height:5px;border-radius:50%;background:var(--ui-yellow,#d9a441);transform:translate(-50%,-50%);pointer-events:none;opacity:.85}
.hsw-scrubber-thumb-pos{position:absolute;top:50%;left:0;width:0;height:0;pointer-events:none}
.hsw-scrubber-thumb{position:absolute;top:0;left:0;width:10px;height:10px;border-radius:50%;background:var(--ui-text-primary);border:2px solid var(--ui-bg-elevated);transform:translate(-50%,-50%);box-shadow:0 0 0 1px var(--ui-stroke-primary);pointer-events:none}

.hsw-live-btn{display:inline-flex;align-items:center;gap:5px;height:22px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-secondary);color:var(--ui-text-tertiary);font-size:.66rem;font-weight:550;cursor:pointer;flex:none}
.hsw-live-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-live-btn.is-live{color:var(--ui-green);border-color:color-mix(in srgb,var(--ui-green) 35%,transparent)}
.hsw-live-dot{width:6px;height:6px;border-radius:50%;background:var(--ui-text-quaternary)}
.hsw-live-btn.is-live .hsw-live-dot{background:var(--ui-green)}

.hsw-graph-bar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;overflow:visible}
.hsw-graph-stats{font-size:.68rem;color:var(--ui-text-tertiary)}
.hsw-graph-controls{display:inline-flex;align-items:center;gap:6px;margin-left:auto}
.hsw-seg{display:inline-flex;align-items:center;padding:2px;border-radius:7px;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary)}
.hsw-seg-btn{height:20px;padding:0 9px;border:0;border-radius:5px;background:transparent;color:var(--ui-text-tertiary);font-size:.66rem;font-weight:550;cursor:pointer}
.hsw-seg-btn:hover{color:var(--ui-text-secondary)}
.hsw-seg-btn.is-on{background:var(--ui-bg-elevated);color:var(--ui-text-primary);box-shadow:0 1px 2px rgba(0,0,0,.22)}
.hsw-graph-pill{height:24px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--ui-bg-secondary);color:var(--ui-text-secondary);font-size:.66rem;cursor:pointer}
.hsw-graph-pill:hover:not(:disabled){background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-graph-pill:disabled{opacity:.38;cursor:default}
.hsw-zoom-group{display:inline-flex;align-items:center;gap:2px}
.hsw-zoom-btn{min-width:22px;padding:0 5px;font-weight:700}
.hsw-zoom-fit.is-on{background:var(--ui-bg-tertiary);border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary)}

.hsw-graph-stage-wrap{position:relative;display:flex;flex-direction:column;min-height:0;flex:1}
.hsw-graph-stage{position:relative;display:flex;flex-direction:column;min-height:0;flex:1;align-items:center;justify-content:center;overflow:hidden}
.hsw-hive-svg,.hsw-mentions-svg{width:100%;height:100%;max-height:100%;display:block}
.hsw-hex{fill:color-mix(in srgb,var(--ui-bg-card) 82%,var(--ui-bg-elevated));stroke:var(--ui-stroke-secondary);stroke-width:1.75;stroke-linejoin:round;cursor:pointer;transition:stroke .15s ease,fill .15s ease}
.hsw-hex.is-center-hex{cursor:default;fill:color-mix(in srgb,var(--ui-bg-secondary) 90%,var(--ui-bg-elevated))}
.hsw-hex.is-done{stroke:color-mix(in srgb,var(--ui-green) 78%,transparent)}
.hsw-hex.is-active{stroke:color-mix(in srgb,var(--ui-accent) 75%,transparent)}
.hsw-hex.is-wait{stroke:color-mix(in srgb,var(--ui-yellow,#d9a441) 82%,transparent)}
.hsw-hex.is-cancelled{stroke:color-mix(in srgb,var(--ui-yellow,#d9a441) 68%,var(--ui-stroke-secondary))}
.hsw-hex.is-muted{stroke:var(--ui-stroke-secondary)}
.hsw-hex.is-sent{stroke:var(--ui-blue,var(--ui-accent));stroke-width:2.3}
.hsw-hex.is-selected{fill:color-mix(in srgb,var(--ui-bg-tertiary) 92%,var(--ui-bg-elevated));stroke-width:2.4}
.hsw-hex-pulse-ring{fill:none;stroke:var(--ui-blue,var(--ui-accent));stroke-linejoin:round;pointer-events:none;animation:hsw-ring-pulse .95s ease-out forwards}
@keyframes hsw-ring-pulse{0%{opacity:.85;stroke-width:2.2}100%{opacity:0;stroke-width:7}}
@keyframes hsw-flow-dash{to{stroke-dashoffset:-22}}
.hsw-hex-link{stroke:var(--ui-stroke-tertiary);stroke-width:1;opacity:.45}
.hsw-hex-link.is-pulse{stroke:var(--ui-blue,var(--ui-accent));stroke-width:2;opacity:.95;stroke-dasharray:6 5;animation:hsw-flow-dash .9s linear infinite}
.hsw-hex-link.is-wait{stroke:var(--ui-yellow,#d9a441);stroke-dasharray:4 3;opacity:.75}
.hsw-hex-fo{overflow:visible}

.hsw-hive-compact{justify-content:flex-start;align-items:stretch;gap:7px;overflow-y:auto;overscroll-behavior:contain;padding:22px 1px 4px}
.hsw-hive-hero{display:flex;align-items:center;gap:8px;width:100%;padding:6px 10px;border:1px solid var(--ui-stroke-secondary);border-radius:10px;background:var(--ui-bg-secondary);color:var(--ui-text-primary);text-align:left;cursor:pointer;flex:none}
.hsw-hive-hero:hover:not(:disabled){background:var(--ui-row-hover-background)}
.hsw-hive-hero:disabled{cursor:default}
.hsw-hive-hero.is-done{border-color:color-mix(in srgb,var(--ui-green) 55%,var(--ui-stroke-secondary))}
.hsw-hive-hero.is-active{border-color:color-mix(in srgb,var(--ui-accent) 55%,var(--ui-stroke-secondary))}
.hsw-hive-hero.is-wait{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 60%,var(--ui-stroke-secondary))}
.hsw-hive-hero.is-cancelled{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 55%,var(--ui-stroke-secondary))}
.hsw-hive-hero.is-sent{border-color:var(--ui-blue,var(--ui-accent));box-shadow:0 0 0 1px color-mix(in srgb,var(--ui-blue,var(--ui-accent)) 35%,transparent)}
.hsw-hive-hero-info{display:flex;flex-direction:column;gap:1px;min-width:0;flex:1}
.hsw-hive-hero-name{font-size:.76rem;font-weight:650;color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-hive-hero-sub{font-size:.66rem;color:var(--ui-text-tertiary)}
.hsw-hive-compact-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px;width:100%;overflow:visible}
.hsw-hive-cell{display:flex;flex-direction:column;gap:5px;padding:7px 8px;border:1px solid var(--ui-stroke-secondary);border-radius:10px;background:color-mix(in srgb,var(--ui-bg-card) 85%,var(--ui-bg-elevated));min-width:0;overflow:visible}
.hsw-hive-cell.is-done{border-color:color-mix(in srgb,var(--ui-green) 55%,transparent)}
.hsw-hive-cell.is-active{border-color:color-mix(in srgb,var(--ui-accent) 55%,transparent)}
.hsw-hive-cell.is-wait{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 65%,transparent)}
.hsw-hive-cell.is-cancelled{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 58%,transparent)}
.hsw-hive-cell.is-sent{border-color:var(--ui-blue,var(--ui-accent))}
.hsw-hive-cell.is-selected{background:color-mix(in srgb,var(--ui-bg-tertiary) 92%,var(--ui-bg-elevated));border-width:1.5px}
.hsw-hive-cell.is-dimmed{opacity:.42}
.hsw-hive-cell-head{display:flex;align-items:flex-start;justify-content:space-between;gap:5px;border:0;background:transparent;padding:0;color:inherit;text-align:left;cursor:pointer;width:100%}
.hsw-hive-cell-title{font-size:10.5px;line-height:1.22;font-weight:650;color:var(--ui-text-primary);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.hsw-hive-cell-count{font-size:10px;font-family:var(--dt-font-mono,monospace);color:var(--ui-text-tertiary);flex:none}
.hsw-hive-cell-members{display:flex;flex-wrap:wrap;gap:4px}
.hsw-hive-cell-member{display:inline-flex;align-items:center;gap:4px;max-width:100%;padding:2px 6px 2px 3px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:rgba(11,11,12,.45);color:var(--ui-text-secondary);font-size:10px;cursor:pointer}
.hsw-hive-cell-member:hover:not(:disabled){background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary)}
.hsw-hive-cell-member:disabled{cursor:default}
.hsw-hive-cell-member.is-retired{opacity:.45}
.hsw-hive-cell-member.is-queued{opacity:.32}
.hsw-hive-cell-member.is-working{border-color:color-mix(in srgb,var(--ui-green) 42%,transparent);color:var(--ui-text-primary)}
.hsw-hive-cell-member.is-hot{border-color:var(--ui-blue,var(--ui-accent));background:color-mix(in srgb,var(--ui-blue,var(--ui-accent)) 16%,transparent)}
.hsw-hive-cell-mname{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:86px;font-size:10px}

.hsw-mentions-compact{justify-content:space-between;align-items:stretch}
.hsw-mflow-scroll{display:flex;flex-direction:column;gap:5px;min-height:0;flex:1;overflow-y:auto;overscroll-behavior:contain;padding:2px 1px}
.hsw-mflow-tier{display:flex;flex-direction:column;align-items:center;gap:3px}
.hsw-mflow-tier-lbl{font-size:.58rem;text-transform:uppercase;letter-spacing:.05em;color:var(--ui-text-quaternary)}
.hsw-mflow-row{display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:5px}
.hsw-mflow-arrow{text-align:center;font-size:.72rem;line-height:1;color:var(--ui-text-quaternary)}
.hsw-mflow-lanes{display:flex;flex-direction:column;gap:6px}
.hsw-mflow-lane{display:flex;flex-direction:column;gap:5px;padding:6px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:9px;background:rgba(11,11,12,.38)}
.hsw-mflow-lane.is-selected{border-color:var(--ui-accent);background:var(--ui-bg-secondary)}
.hsw-mflow-lane-head{border:0;background:transparent;padding:0;text-align:left;font-size:.68rem;font-weight:650;color:var(--ui-text-secondary);cursor:pointer}
.hsw-mflow-lane-head:hover{color:var(--ui-text-primary)}
.hsw-mflow-lane-nodes{display:flex;flex-wrap:wrap;gap:5px}
.hsw-mflow-pill{width:auto;height:auto;min-height:30px;padding:2px 8px 2px 5px;font-size:10px}
.hsw-mflow-cnt{font-size:.6rem}

.hsw-graph-inspector{position:absolute;left:8px;bottom:8px;z-index:20;pointer-events:none;display:flex;flex-direction:column;gap:3px;max-width:calc(100% - 16px);padding:6px 9px;border:1px solid var(--ui-stroke-secondary);border-radius:8px;background:color-mix(in srgb,var(--ui-bg-elevated) 94%,#0b0b0c);box-shadow:0 8px 22px rgba(0,0,0,.48)}
.hsw-graph-inspector.is-above-callout{bottom:38px}
.hsw-inspector-head{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:.68rem}
.hsw-inspector-name{font-weight:650;color:var(--ui-text-primary)}
.hsw-inspector-state{padding:0 5px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);font-size:.6rem;color:var(--ui-text-tertiary)}
.hsw-inspector-state.is-working{color:var(--ui-green,rgb(31,138,101));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 38%,transparent)}
.hsw-inspector-state.is-wait{color:var(--ui-yellow,#d9a441);border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 40%,transparent)}
.hsw-inspector-meta{font-size:.64rem;color:var(--ui-text-tertiary)}

.hsw-hex-inner{display:flex;flex-direction:column;align-items:center;justify-content:space-between;width:100%;height:100%;padding:4px 2px;box-sizing:border-box}
.hsw-hex-head{display:flex;flex-direction:column;align-items:center;gap:1px;border:0;background:transparent;padding:0;cursor:pointer;width:100%;color:inherit}
.hsw-hex-title{font-size:10px;line-height:1.18;font-weight:600;color:var(--ui-text-primary);text-align:center;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;max-width:126px}
.hsw-hex-count{font-size:9px;font-family:var(--dt-font-mono,monospace);color:var(--ui-text-tertiary)}
.hsw-hex-members{display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:4px 5px;width:100%;margin:auto 0}
.hsw-hex-member{display:flex;flex-direction:column;align-items:center;gap:2px;width:48px;padding:2px 1px;border:0;border-radius:6px;background:transparent;cursor:pointer;color:var(--ui-text-secondary)}
.hsw-hex-member:hover:not(:disabled){background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-hex-member:disabled{cursor:default}
.hsw-hex-member.is-retired{opacity:.42}
.hsw-hex-member.is-queued{opacity:.28}
.hsw-hex-member.is-working .hsw-hex-mname{color:var(--ui-text-primary);font-weight:600}
.hsw-hex-member.is-hot{background:color-mix(in srgb,var(--ui-blue,var(--ui-accent)) 18%,transparent);box-shadow:0 0 0 1px color-mix(in srgb,var(--ui-blue,var(--ui-accent)) 60%,transparent)}
.hsw-hex-av-wrap{position:relative;display:inline-flex}
.hsw-hex-dot{position:absolute;top:-2px;right:-3px;width:6px;height:6px;border-radius:50%;border:1px solid var(--ui-bg-elevated);background:var(--ui-text-quaternary);box-sizing:border-box}
.hsw-hex-dot.is-working{background:var(--ui-green);animation:hsw-pulse 2s ease-in-out infinite}
.hsw-hex-dot.is-parked{border-width:1.5px;border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 65%,var(--ui-text-quaternary));background:var(--ui-bg-elevated)}
.hsw-hex-dot.is-wait{background:var(--ui-yellow,#d9a441)}
.hsw-hex-dot.is-retired{background:var(--ui-text-quaternary)}
.hsw-hex-wake{position:absolute;bottom:-3px;right:-5px;padding:0 3px;border-radius:999px;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary);font-size:7px;line-height:1.25;font-family:var(--dt-font-mono,monospace);color:var(--ui-text-secondary)}
.hsw-hex-mname{font-size:8.2px;line-height:1.1;max-width:46px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-tertiary)}
.hsw-hex-more{padding:1px 5px;border-radius:999px;background:var(--ui-bg-tertiary);font-size:8.5px;color:var(--ui-text-tertiary)}

.hsw-hex-center-btn{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:4px;width:100%;height:100%;border:0;background:transparent;color:var(--ui-text-primary);cursor:pointer;padding:4px}
.hsw-hex-center-btn:disabled{cursor:default}
.hsw-hex-center-name{font-size:11.5px;font-weight:650;color:var(--ui-text-primary)}
.hsw-hex-center-sub{font-size:9.5px;color:var(--ui-text-tertiary)}

.hsw-mentions-ring{fill:none;stroke:var(--ui-stroke-tertiary);stroke-dasharray:3 5;opacity:.45}
.hsw-edge{fill:none;stroke:var(--ui-text-quaternary);stroke-width:1.3;opacity:.42;transition:opacity .15s ease,stroke-width .15s ease}
.hsw-edge.is-pass{stroke:var(--ui-green);opacity:.72}
.hsw-edge.is-wait{stroke:var(--ui-yellow,#d9a441);stroke-dasharray:4 3;opacity:.82}
.hsw-edge.is-hot{stroke:var(--ui-blue,var(--ui-accent));stroke-width:2.5;opacity:1;stroke-dasharray:6 5;animation:hsw-flow-dash .9s linear infinite}
.hsw-edge.is-dimmed{opacity:.12}
.hsw-dep-edge{fill:none;stroke:rgba(148,163,184,.38);stroke-width:1.15;stroke-dasharray:4 3;transition:opacity .16s ease}
.hsw-dep-edge.is-dimmed{opacity:.14}
.hsw-hex-dep-link{stroke:rgba(148,163,184,.3);stroke-width:1.1;stroke-dasharray:4 3}
.hsw-arr.is-info{fill:var(--ui-text-quaternary)}
.hsw-arr.is-pass{fill:var(--ui-green)}
.hsw-arr.is-wait{fill:var(--ui-yellow,#d9a441)}
.hsw-arr.is-hot{fill:var(--ui-blue,var(--ui-accent))}
.hsw-arr.is-dep{fill:rgba(148,163,184,.58)}
.hsw-hex-members.is-dense{gap:2px 3px}
.hsw-hex-members.is-dense .hsw-hex-member{width:40px;padding:1px}
.hsw-hex-members.is-dense .hsw-hex-mname{max-width:38px;font-size:7.6px}
.hsw-mnode.is-dense{padding:0 5px;font-size:8.4px}

.hsw-mnode{display:flex;align-items:center;justify-content:center;gap:5px;width:100%;height:100%;padding:0 7px;border:1px solid var(--ui-stroke-secondary);border-radius:999px;background:var(--ui-bg-secondary);color:var(--ui-text-primary);font-size:9.5px;font-weight:550;cursor:pointer;box-sizing:border-box}
.hsw-mnode:hover:not(:disabled){background:var(--ui-row-hover-background);border-color:var(--ui-stroke-primary)}
.hsw-mnode.is-center{border-color:color-mix(in srgb,var(--ui-green) 50%,var(--ui-stroke-secondary));background:var(--ui-bg-elevated);font-weight:650}
.hsw-mnode.is-authority{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 52%,var(--ui-stroke-secondary));background:var(--ui-bg-elevated);font-weight:650}
.hsw-mnode.is-working{border-color:color-mix(in srgb,var(--ui-green) 42%,var(--ui-stroke-secondary))}
.hsw-mnode.is-retired{opacity:.42}
.hsw-mnode.is-queued{opacity:.28}
.hsw-mnode.is-hot{border-color:var(--ui-blue,var(--ui-accent));box-shadow:0 0 0 1px color-mix(in srgb,var(--ui-blue,var(--ui-accent)) 45%,transparent)}
.hsw-mnode-label{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-edge-badge{pointer-events:none}
.hsw-edge-badge-bg{fill:var(--ui-bg-elevated);stroke:var(--ui-stroke-secondary);stroke-width:1}
.hsw-edge-badge.is-hot .hsw-edge-badge-bg{stroke:var(--ui-blue,var(--ui-accent))}
.hsw-edge-badge-txt{fill:var(--ui-text-secondary);font-size:8px;font-family:var(--dt-font-mono,monospace);font-weight:600}

.hsw-event-callout{display:flex;align-items:center;gap:7px;width:100%;height:26px;padding:0 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:var(--ui-bg-secondary);color:var(--ui-text-secondary);font-size:.66rem;text-align:left;cursor:pointer;flex:none;margin-top:4px}
.hsw-event-callout:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary)}
.hsw-event-callout.is-empty{cursor:default;color:var(--ui-text-quaternary)}
.hsw-callout-seq{color:var(--ui-text-tertiary);flex:none}
.hsw-callout-route{font-weight:600;color:var(--ui-text-primary);white-space:nowrap;flex:none}
.hsw-callout-kind{padding:1px 5px;border-radius:4px;background:var(--ui-bg-quaternary);font-size:.58rem;text-transform:uppercase;flex:none}
.hsw-callout-kind.is-pass{color:var(--ui-green)}
.hsw-callout-kind.is-wait{color:var(--ui-yellow,#d9a441)}
.hsw-callout-text{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-tertiary);min-width:0}

.hsw-hex-group.is-dimmed{opacity:.38}
.hsw-mnode.is-dimmed{opacity:.3}
.hsw-graph-cluster-bar{display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:5px 9px;border:1px solid color-mix(in srgb,var(--ui-accent) 40%,var(--ui-stroke-tertiary));border-radius:8px;background:var(--ui-bg-secondary);flex:none}
.hsw-cluster-bar-title{font-size:.71rem;font-weight:650;color:var(--ui-text-primary)}
.hsw-cluster-bar-members{display:inline-flex;align-items:center;flex-wrap:wrap;gap:4px}
.hsw-cluster-bar-btn{margin-left:auto;border:0;background:transparent;color:var(--ui-accent);font-size:.67rem;font-weight:600;cursor:pointer;padding:0}
.hsw-cluster-bar-btn:hover{text-decoration:underline}
.hsw-cluster-bar-close{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;border:0;border-radius:4px;background:transparent;color:var(--ui-text-tertiary);font-size:.66rem;cursor:pointer}
.hsw-cluster-bar-close:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}

.hsw-graph-legend{display:flex;align-items:center;gap:14px;flex-wrap:wrap;padding:2px 2px 0;font-size:.64rem;color:var(--ui-text-tertiary);flex:none}
.hsw-leg-item{display:inline-flex;align-items:center;gap:5px}
.hsw-leg-line{display:inline-block;width:14px;height:2px;border-radius:1px}
.hsw-leg-line.is-done{background:var(--ui-green)}
.hsw-leg-line.is-sent{background:var(--ui-blue,var(--ui-accent))}
.hsw-leg-dash{display:inline-block;width:14px;height:0;border-top:2px dashed var(--ui-yellow,#d9a441)}

.hsw-foot{display:flex;align-items:center;flex-wrap:wrap;gap:4px 6px;min-height:24px;padding:4px 14px;border-radius:0 0 11px 11px;border-top:1px solid var(--ui-stroke-tertiary);font-size:.64rem;color:var(--ui-text-quaternary);background:rgba(11,11,12,.35);overflow:visible}
.hsw-foot-right{margin-left:auto}
.hsw-stat-wrap,.hsw-absorb{position:relative;display:inline-flex;align-items:center;font-variant-numeric:tabular-nums;border-radius:4px;padding:0 2px;z-index:2;overflow:visible}
.hsw-pill.hsw-absorb{padding:0 .35rem;border-radius:999px}
.hsw-chip.hsw-absorb{padding:1px 6px;border-radius:4px}
.hsw-hex-wake.hsw-absorb{position:absolute;bottom:-3px;right:-5px;padding:0 3px;border-radius:999px}
.hsw-stat-wrap.is-zero{opacity:.65}
.hsw-absorb.is-impact-a,.hsw-absorb.is-impact-b{z-index:12}
.hsw-stat-val,.hsw-absorb-val{display:inline-block;transform-origin:center center;border-radius:4px;padding:0 3px;margin:0 -3px;transition:color .18s ease,text-shadow .18s ease}
.hsw-absorb.is-impact-a .hsw-absorb-val,.hsw-absorb.is-impact-b .hsw-absorb-val{will-change:transform}
.hsw-absorb.is-impact-a .hsw-absorb-val{animation:hsw-impact-pop-a .42s ease-out both;animation-timing-function:linear(0,0.28 16%,0.72 36%,0.96 58%,1.08 76%,1)}
.hsw-absorb.is-impact-b .hsw-absorb-val{animation:hsw-impact-pop-b .42s ease-out both;animation-timing-function:linear(0,0.28 16%,0.72 36%,0.96 58%,1.08 76%,1)}
.hsw-absorb.is-imp-tokens .hsw-absorb-val{color:rgb(252,211,77);text-shadow:0 0 8px rgba(245,158,11,.45)}
.hsw-absorb.is-imp-tools .hsw-absorb-val{color:rgb(56,218,255);text-shadow:0 0 8px rgba(6,182,212,.48)}
.hsw-absorb.is-imp-posts .hsw-absorb-val{color:rgb(196,155,255);text-shadow:0 0 8px rgba(168,85,247,.45)}
.hsw-absorb.is-imp-activated .hsw-absorb-val{color:rgb(52,232,166);text-shadow:0 0 8px rgba(16,185,129,.48)}
.hsw-absorb.is-imp-standby .hsw-absorb-val{color:rgb(147,197,253);text-shadow:0 0 8px rgba(100,149,237,.4)}
.hsw-absorb.is-imp-retiring .hsw-absorb-val{color:rgb(253,164,175);text-shadow:0 0 8px rgba(244,114,146,.42)}
.hsw-absorb.is-imp-attention .hsw-absorb-val{color:rgb(255,122,92);text-shadow:0 0 8px rgba(239,68,68,.5)}
.hsw-absorb.is-imp-good .hsw-absorb-val{color:var(--ui-green,rgb(31,138,101));text-shadow:0 0 10px color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 55%,transparent)}
.hsw-absorb.is-imp-cyan .hsw-absorb-val{color:var(--ui-cyan,rgb(76,127,140));text-shadow:0 0 10px color-mix(in srgb,var(--ui-cyan,rgb(76,127,140)) 60%,transparent)}
.hsw-absorb.is-imp-info .hsw-absorb-val{color:var(--ui-accent);text-shadow:0 0 10px color-mix(in srgb,var(--ui-accent) 55%,transparent)}
.hsw-absorb.is-imp-warn .hsw-absorb-val{color:var(--ui-yellow,#d9a441);text-shadow:0 0 10px color-mix(in srgb,var(--ui-yellow,#d9a441) 55%,transparent)}
.hsw-absorb.is-imp-bad .hsw-absorb-val{color:var(--ui-red,rgb(207,45,86));text-shadow:0 0 10px color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 55%,transparent)}
.hsw-stat-delta,.hsw-absorb-chip{position:absolute;left:50%;top:0;pointer-events:none;z-index:30;padding:1px 6px;border-radius:999px;font-size:.63rem;font-weight:750;line-height:1.35;white-space:nowrap;border:1px solid transparent;box-shadow:0 3px 10px rgba(0,0,0,.45);will-change:transform,opacity;--hsw-spawn-y:-26px;animation:hsw-absorb-dive .68s ease-out both}
.hsw-absorb-chip.is-fx-overlay{position:fixed;left:0;top:0;z-index:2147483001;font-size:9px;font-weight:700;line-height:1.15;letter-spacing:.015em;font-variant-numeric:tabular-nums;padding:1px 5px;border-radius:999px;border:1px solid transparent;background:rgba(16,18,24,.56);backdrop-filter:blur(6px) saturate(1.35);-webkit-backdrop-filter:blur(6px) saturate(1.35);box-shadow:inset 0 .5px 0 rgba(255,255,255,.16),0 2px 8px rgba(0,0,0,.34);animation:none!important}
.hsw-fx-ring{position:fixed;left:0;top:0;border-radius:999px;border:1px solid transparent;background:transparent;pointer-events:none;z-index:2147483000;will-change:transform,opacity}
.hsw-foot-now-wrap{display:inline-flex;align-items:center;gap:4px}
.hsw-absorb.is-place-compact .hsw-absorb-chip{--hsw-spawn-y:-20px;font-size:.59rem}
.hsw-absorb.is-place-below .hsw-absorb-chip{--hsw-spawn-y:20px}
.hsw-absorb-chip.is-tone-tokens{color:rgb(252,211,77);background:rgba(42,30,10,.58);border-color:rgba(251,191,36,.48)}
.hsw-absorb-chip.is-tone-tools{color:rgb(56,218,255);background:rgba(10,32,42,.58);border-color:rgba(56,218,255,.5)}
.hsw-absorb-chip.is-tone-posts{color:rgb(196,155,255);background:rgba(30,18,48,.58);border-color:rgba(192,132,252,.5)}
.hsw-absorb-chip.is-tone-activated{color:rgb(52,232,166);background:rgba(10,36,28,.58);border-color:rgba(52,211,153,.52)}
.hsw-absorb-chip.is-tone-standby{color:rgb(147,197,253);background:rgba(20,29,44,.58);border-color:rgba(148,184,235,.44)}
.hsw-absorb-chip.is-tone-retiring{color:rgb(253,164,175);background:rgba(44,20,28,.58);border-color:rgba(251,133,152,.48)}
.hsw-absorb-chip.is-tone-attention{color:rgb(255,122,92);background:rgba(48,16,16,.62);border-color:rgba(249,115,86,.56)}
.hsw-absorb-chip.is-tone-good{color:var(--ui-green,rgb(31,138,101));background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 18%,#0b0b0c);border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 48%,transparent)}
.hsw-absorb-chip.is-tone-cyan{color:var(--ui-cyan,rgb(76,127,140));background:color-mix(in srgb,var(--ui-cyan,rgb(76,127,140)) 20%,#0b0b0c);border-color:color-mix(in srgb,var(--ui-cyan,rgb(76,127,140)) 50%,transparent)}
.hsw-absorb-chip.is-tone-info{color:var(--ui-accent);background:color-mix(in srgb,var(--ui-accent) 18%,#0b0b0c);border-color:color-mix(in srgb,var(--ui-accent) 48%,transparent)}
.hsw-absorb-chip.is-tone-warn{color:var(--ui-yellow,#d9a441);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 18%,#0b0b0c);border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 48%,transparent)}
.hsw-absorb-chip.is-tone-bad{color:var(--ui-red,rgb(207,45,86));background:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 18%,#0b0b0c);border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 48%,transparent)}
@keyframes hsw-absorb-dive{0%{opacity:0;transform:translate3d(calc(-50% + var(--hsw-dx,0px)),calc(var(--hsw-spawn-y) * .35),0) scale(.65);animation-timing-function:ease-out}22%{opacity:1;transform:translate3d(calc(-50% + var(--hsw-dx,0px)),var(--hsw-spawn-y),0) scale(1.18);animation-timing-function:ease-in-out}34%{opacity:1;transform:translate3d(calc(-50% + var(--hsw-dx,0px)),calc(var(--hsw-spawn-y) + 2px),0) scale(1.12);animation-timing-function:ease-in-out}46%{opacity:1;transform:translate3d(calc(-50% + var(--hsw-dx,0px)),var(--hsw-spawn-y),0) scale(1.16);animation-timing-function:cubic-bezier(.55,.04,.85,.45)}74%{opacity:.95;transform:translate3d(-50%,-1px,0) scale(.42);animation-timing-function:ease-out}100%{opacity:0;transform:translate3d(-50%,2px,0) scale(.28)}}
@keyframes hsw-impact-pop-a{0%{transform:scale(1)}28%{transform:scale(1.18)}64%{transform:scale(.96)}84%{transform:scale(1.03)}100%{transform:scale(1)}}
@keyframes hsw-impact-pop-b{0%{transform:scale(1)}28%{transform:scale(1.18)}64%{transform:scale(.96)}84%{transform:scale(1.03)}100%{transform:scale(1)}}
.hsw-foot-status.is-running{color:var(--ui-green,rgb(31,138,101))}
.hsw-foot-status.is-cancelled{color:var(--ui-yellow,#d9a441)}

@starting-style{
  .hsw-board-card,.hsw-tool-card,.hsw-turn-prose,.hsw-turn-user{opacity:0}
  .hsw-handoff-chip{opacity:0;transform:translate3d(0,4px,0)}
}

@container hsw-root (max-width: 560px){
  .hsw-band-m-cache{display:none}
}

@container hsw-root (max-width: 480px){
  .hsw-band-m-posts{display:none}
}

@container hsw-root (max-width: 420px){
  .hsw-band{padding:0 6px;gap:6px}
  .hsw-band-title{white-space:nowrap;flex:none}
  .hsw-band-room{min-width:0;max-width:86px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:0 1 auto}
  .hsw-band-count{font-size:.66rem}
  .hsw-band-m-calls{display:none}
}

@container hsw-root (max-width: 340px){
  .hsw-band-room{max-width:56px}
  .hsw-band-tele{display:none}
}

@container hsw-card (max-width: 420px){
  .hsw-ws-top{flex-wrap:wrap;row-gap:4px;column-gap:6px}
  .hsw-ws-title{flex:1 1 110px;min-width:0}
  .hsw-ws-top>.hsw-spacer{display:none}
  .hsw-ws-tele{font-size:.64rem}
  .hsw-prog-wrap{margin-left:auto;gap:6px}
  .hsw-ws-members,.hsw-ws-whisper,.hsw-ws-desc{padding-left:0}
  .hsw-team-card{align-items:flex-start;gap:8px;padding:9px 10px}
  .hsw-team-top{flex-wrap:wrap;row-gap:3px}
  .hsw-team-top>.hsw-spacer{display:none}
  .hsw-member-card{gap:8px;padding:8px 9px}
  .hsw-member-obj{display:none}
  .hsw-member-top>.hsw-spacer{display:none}
  .hsw-member-meta{flex:1 1 100%;flex-wrap:wrap;justify-content:flex-start}
}

@container hsw-card (max-width: 340px){
  .hsw-prog-track{width:34px}
}

.hsw-head-tool-btn{display:inline-flex;align-items:center;gap:4px}
.hsw-kbd{font-family:var(--dt-font-mono,monospace);font-size:.58rem;opacity:.75;padding:0 3px;border-radius:3px;border:1px solid var(--ui-stroke-tertiary)}
.hsw-bb-card{display:flex;flex-direction:column;gap:8px}
.hsw-bb-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.hsw-bb-tabs{align-self:flex-start;max-width:100%;overflow-x:auto}
.hsw-bb-sub{font-size:.67rem;color:var(--ui-text-tertiary);line-height:1.35;padding:0 2px}
.hsw-bb-title{font-size:.73rem;font-weight:600;color:var(--ui-text-primary);min-width:0;word-break:break-word}
.hsw-bb-list{display:flex;flex-direction:column;gap:6px;max-height:240px;overflow-y:auto;overscroll-behavior:contain}
.hsw-bb-row{display:flex;flex-direction:column;gap:5px;padding:6px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:rgba(11,11,12,.38)}
.hsw-bb-row-top{display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-width:0}
.hsw-bb-text{font-size:.73rem;color:var(--ui-text-secondary);min-width:0;word-break:break-word}
.hsw-bb-empty{font-size:.72rem;padding:6px 2px}
.hsw-bb-board-pill{flex:none}
.hsw-files{display:flex;flex-direction:column;min-width:0;min-height:0;flex:1}
.hsw-files-scroll{display:flex;flex-direction:column;gap:10px;padding:4px 14px 12px;overflow-y:auto;overscroll-behavior:contain;min-height:0;flex:1}
.hsw-files-gallery{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(132px,100%),1fr));gap:8px}
.hsw-file-thumb-card{display:flex;flex-direction:column;gap:5px;padding:6px}
.hsw-file-thumb-meta{display:flex;align-items:center;justify-content:space-between;gap:6px;min-width:0}
.hsw-file-thumb-name{font-size:.66rem;color:var(--ui-text-secondary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-files-list{display:flex;flex-direction:column;gap:6px}
.hsw-file-card{display:flex;flex-direction:column;gap:6px;padding:7px 9px}
.hsw-file-card-top{display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-width:0}
.hsw-annotations{display:flex;flex-direction:column;gap:4px;padding:6px 8px;margin-bottom:6px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:color-mix(in srgb,var(--ui-accent) 8%,transparent)}
.hsw-ann-row{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:.69rem;color:var(--ui-text-secondary)}
.hsw-timeline-stage{display:flex;flex-direction:column;gap:6px;padding:8px 10px;overflow-y:auto;overscroll-behavior:contain;align-items:stretch;justify-content:flex-start}
.hsw-tl-axis{display:flex;align-items:center;justify-content:space-between;font-size:.6rem;color:var(--ui-text-tertiary);padding:0 4px 2px;border-bottom:1px solid var(--ui-stroke-tertiary)}
.hsw-tl-list{display:flex;flex-direction:column;gap:6px}
.hsw-tl-row{display:flex;align-items:center;gap:10px;min-width:0;padding:4px 6px;border-radius:7px;border:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.34)}
.hsw-tl-row.is-dimmed{opacity:.36}
.hsw-tl-actor{display:flex;align-items:center;gap:7px;flex:0 0 132px;min-width:0;border:0;background:transparent;padding:0;text-align:left;cursor:pointer;color:var(--ui-text-primary)}
.hsw-tl-actor:disabled{cursor:default}
.hsw-tl-actor-meta{display:flex;flex-direction:column;min-width:0;gap:1px}
.hsw-tl-name{font-size:.69rem;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-tl-role{font-size:.59rem;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-tl-track{position:relative;flex:1;min-width:0;height:22px;border-radius:5px;background:var(--ui-bg-secondary);overflow:visible}
.hsw-tl-bar{position:absolute;top:4px;height:14px;border-radius:4px;display:inline-flex;align-items:center;padding:0 5px;box-sizing:border-box;font-size:.58rem;font-weight:600;color:var(--ui-text-primary);background:color-mix(in srgb,var(--ui-accent) 34%,var(--ui-bg-tertiary));border:1px solid color-mix(in srgb,var(--ui-accent) 52%,transparent);overflow:hidden;white-space:nowrap}
.hsw-tl-bar.is-working{background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 34%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 65%,transparent)}
.hsw-tl-bar.is-done{background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 22%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 45%,transparent)}
.hsw-tl-bar.is-blocked{background:color-mix(in srgb,var(--ui-yellow,#d9a441) 30%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 60%,transparent)}
.hsw-tl-bar.is-cancelled{background:color-mix(in srgb,var(--ui-yellow,#d9a441) 20%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 52%,transparent);color:var(--ui-text-secondary)}
.hsw-tl-bar.is-waiting{background:var(--ui-bg-tertiary);border-color:var(--ui-stroke-tertiary);color:var(--ui-text-tertiary)}
.hsw-tl-bar.is-critical{box-shadow:0 0 0 1px var(--ui-accent),0 0 10px color-mix(in srgb,var(--ui-accent) 45%,transparent)}
.hsw-tl-bar.is-dimmed{opacity:.3}
.hsw-tl-bar-lbl{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-tl-dot{position:absolute;top:-3px;transform:translateX(-50%);z-index:3;padding:0 4px;height:14px;border-radius:999px;border:1px solid var(--ui-stroke-secondary);background:var(--ui-bg-elevated);color:var(--ui-text-secondary);font-size:.55rem;line-height:12px;cursor:pointer}
.hsw-tl-dot:hover{border-color:var(--ui-accent);color:var(--ui-text-primary)}
.hsw-palette-backdrop{position:fixed;inset:0;z-index:2147482900;display:flex;align-items:flex-start;justify-content:center;padding:64px 10px 16px;background:rgba(0,0,0,.55);backdrop-filter:blur(4px)}
.hsw-palette-dialog{display:flex;flex-direction:column;width:100%;max-width:560px;max-height:min(420px,calc(100vh - 96px));border:1px solid var(--ui-stroke-primary);border-radius:11px;background:var(--ui-bg-elevated);box-shadow:0 18px 42px rgba(0,0,0,.62);overflow:hidden}
.hsw-palette-input-wrap{display:flex;align-items:center;gap:8px;padding:10px 12px;border-bottom:1px solid var(--ui-stroke-tertiary)}
.hsw-palette-input{flex:1;min-width:0;border:0;outline:0;background:transparent;color:var(--ui-text-primary);font:inherit;font-size:.82rem}
.hsw-palette-list{display:flex;flex-direction:column;gap:2px;padding:6px;overflow-y:auto;overscroll-behavior:contain;max-height:300px}
.hsw-palette-item{display:flex;align-items:center;gap:8px;width:100%;padding:7px 9px;border:0;border-radius:7px;background:transparent;color:var(--ui-text-secondary);font:inherit;font-size:.75rem;text-align:left;cursor:pointer}
.hsw-palette-item.is-active,.hsw-palette-item:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-palette-sec{font-size:.63rem;text-transform:uppercase;letter-spacing:.04em;color:var(--ui-text-tertiary);min-width:64px;flex:none}
.hsw-palette-lbl{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:550}
.hsw-palette-meta{font-size:.66rem;color:var(--ui-text-tertiary);flex:none}
.hsw-palette-empty{padding:18px 12px;text-align:center;font-size:.75rem}
.hsw-palette-foot{padding:6px 12px;border-top:1px solid var(--ui-stroke-tertiary);font-size:.63rem}

@container hsw-panel (max-width: 559px){
  .hsw-tl-row{flex-direction:column;align-items:stretch;gap:5px}
  .hsw-tl-actor{flex:none;width:100%}
  .hsw-files-scroll{padding:4px 10px 10px}
}

@container hsw-panel (max-width: 540px){
  .hsw-head{padding:6px 8px 2px 10px;gap:6px}
  .hsw-tabs{gap:10px;padding:0 10px}
  .hsw-breadcrumbs{padding:3px 10px}
  .hsw-rows{padding:22px 10px 10px;gap:8px}
  .hsw-toolbar{padding:8px 10px 6px}
  .hsw-ws-filter-bar{padding:4px 10px 6px}
  .hsw-feed-body{padding:8px 10px 10px}
  .hsw-needs-you{flex-wrap:wrap;gap:8px;padding:8px 10px}
  .hsw-needs-you .hsw-link-btn{margin-left:auto}
  .hsw-ws-members,.hsw-ws-whisper,.hsw-ws-desc{padding-left:0}
  .hsw-handoff-txt{max-width:200px}
  .hsw-board-card{gap:8px;padding:7px 8px}
  .hsw-graph{padding:6px 8px 6px}
  .hsw-graph-bar{gap:6px}
  .hsw-event-callout{height:auto;min-height:26px;padding:4px 8px}
  .hsw-callout-text{white-space:normal;display:-webkit-box;-webkit-line-clamp:1;-webkit-box-orient:vertical}
  .hsw-foot{padding:5px 10px;gap:4px 6px;min-height:24px}
  .hsw-foot-right{margin-left:0}
}

@container hsw-panel (max-width: 380px){
  .hsw-head-title{font-size:.78rem}
  .hsw-live-label,.hsw-export-btn,.hsw-head-tool-lbl{display:none}
  .hsw-tabs{gap:8px}
  .hsw-tab{font-size:.72rem}
  .hsw-tab-n{display:none}
  .hsw-prog-track{width:36px}
  .hsw-foot-now-wrap,.hsw-foot-sep-now,.hsw-foot-updated{display:none}
}

@container hsw-panel (max-width: 460px){
  .hsw-graph-scrubber{flex-wrap:wrap;gap:5px 8px}
  .hsw-scrub-btns{order:0}
  .hsw-live-btn{order:1;margin-left:auto}
  .hsw-scrubber-track{order:2;flex:1 1 100%;width:100%}
  .hsw-graph-bar{gap:5px 8px}
  .hsw-graph-controls{margin-left:0;flex-wrap:wrap;width:100%;justify-content:space-between}
  .hsw-event-callout{flex-wrap:wrap;height:auto;min-height:26px;padding:5px 8px;gap:4px 6px}
  .hsw-callout-text{flex:1 1 100%;white-space:normal;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
  .hsw-graph-inspector.is-above-callout{bottom:48px}
}

@container hsw-panel (max-width: 340px){
  .hsw-head{gap:4px;padding:5px 6px 2px 8px}
  .hsw-live-badge{margin-right:0}
  .hsw-tabs{flex-wrap:wrap;gap:0 8px;padding:0 10px}
  .hsw-tab{height:26px;font-size:.7rem}
  .hsw-hive-compact-grid{grid-template-columns:minmax(0,1fr)}
}

@container hsw-drawer (max-width: 780px){
  .hsw-drawer-head{flex-wrap:wrap;align-items:flex-start;gap:6px 8px;padding:7px 10px}
  .hsw-drawer-head>.hsw-back-btn{order:0}
  .hsw-drawer-head>.hsw-avatar{order:1}
  .hsw-drawer-ident{order:2;flex:1 1 130px;min-width:0}
  .hsw-drawer-actions{order:3;margin-left:auto}
  .hsw-drawer-head>.hsw-spacer{display:none}
  .hsw-drawer-meta{order:4;flex:1 1 100%;padding-left:0;justify-content:flex-start}
}

@container hsw-drawer (max-width: 680px){
  .hsw-lane-bar{flex-wrap:wrap;padding:5px 10px;gap:6px}
  .hsw-say{flex-wrap:wrap;padding:6px 10px;gap:6px}
  .hsw-say-input{flex:1 1 180px}
}

@container hsw-drawer (max-width: 360px){
  .hsw-drawer-head>.hsw-avatar{width:44px!important;height:44px!important;min-width:44px!important}
  .hsw-drawer-ident{flex:1 1 80px}
  .hsw-drawer-meta{gap:6px}
  .hsw-lane-toggles{flex-wrap:wrap}
}

@container hsw-panel (min-width: 820px){
  .hsw-ws-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;overflow:visible}
  .hsw-team-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:8px;overflow:visible}
  .hsw-members-split{flex-direction:row;overflow:visible}
  .hsw-members-split>.hsw-members-master{flex:0 0 clamp(290px,36%,380px);border-right:1px solid var(--ui-stroke-tertiary);min-width:0;min-height:0}
  .hsw-members-split>.hsw-members-detail{display:flex;flex:1;min-width:0;min-height:0}
}

@media (prefers-reduced-motion: reduce){ .hsw-prog-fill{transition:none} .hsw-band,.hsw-ws-card,.hsw-ws-chip,.hsw-team-card,.hsw-member-card,.hsw-tab,.hsw-stat-wrap,.hsw-absorb-val,.hsw-thinking-block,.hsw-board-card,.hsw-handoff-chip,.hsw-tool-card,.hsw-turn-prose,.hsw-turn-user{transition:none;transform:none} .hsw-dot-pulse,.hsw-hex-dot.is-working,.hsw-ws-chip-dot.is-working,.hsw-eq-bar,.hsw-stat-delta,.hsw-absorb-chip,.hsw-absorb.is-impact-a .hsw-absorb-val,.hsw-absorb.is-impact-b .hsw-absorb-val,.hsw-think-shimmer,.hsw-dither-dot,.hsw-hex-link.is-pulse,.hsw-edge.is-hot,.hsw-hex-pulse-ring{animation:none!important} }
`

const STYLE_ID = 'hermes-swarm-surface'

function ensureStyle(onDispose) {
  if (typeof document === 'undefined') return
  if (document.getElementById(STYLE_ID)) return
  const el = document.createElement('style')
  el.id = STYLE_ID
  el.textContent = CSS
  document.head.appendChild(el)
  onDispose(() => el.remove())
}

// ── strings ───────────────────────────────────────────────────────────────

const EN = {
  band: {
    title: 'Swarm',
    label: (room, active, total) => `Swarm ${room}: ${active} of ${total} agents active. Open the swarm panel.`,
    active: (active, total) => `${active}/${total} active`,
    idle: total => `${total} standby`,
    closed: 'closed',
    cancelled: 'cancelled',
    unread: n => `${n} unread`,
    offline: 'offline'
  },
  common: {
    assistant: 'assistant'
  },
  panel: {
    title: 'Swarm',
    label: 'Swarm panel for this session',
    tabs: 'Swarm views',
    live: 'Live',
    counts: (active, total) => `${active}/${total} agents`,
    countsTitle: 'Active teammates out of total team members',
    calls: n => (String(n) === '1' ? '1 tool run' : `${n} tool runs`),
    callsTitle: 'Total tool actions run by teammates',
    callsCompact: n => (String(n) === '1' ? '1 call' : `${n} calls`),
    tokensCompact: n => `${n} tokens`,
    fxFull: 'Motion',
    fxLite: 'Minimal',
    fxTitle: 'Toggle full animations or minimal motion',
    paletteBtn: 'Palette',
    paletteHint: 'Command palette (Ctrl+K)',
    exportBtn: 'Export',
    exportHint: 'Export swarm bundle (JSON)',
    close: 'Close the swarm panel',
    resize: 'Resize the swarm panel'
  },
  tab: { overview: 'Overview', board: 'Board', members: 'Members', files: 'Files', graph: 'Graph' },
  scope: {
    all: 'All teams',
    breadcrumbs: 'Team hierarchy',
    open: 'Open team ↗',
    tryCount: (attempt, max) => `Try ${attempt}/${max}`
  },
  overview: {
    empty: 'No goal or active workstreams in this scope yet.',
    goal: 'GOAL',
    threads: 'Workstreams',
    tasks: 'Tasks',
    team: 'The team',
    back: 'Back to Overview',
    deliverables: 'Deliverables',
    openFiles: 'Open in Files →',
    tasksDone: (done, total) => `${done} of ${total} tasks done`,
    tasksDoneStopped: (done, total, stopped) => `${done} of ${total} done · ${stopped} stopped`,
    tasksSkipped: n => `· ${n} skipped`,
    stoppedTag: n => `· ${n} stopped`,
    locksBadge: n => (n === 1 ? '1 file lock' : `${n} file locks`),
    rawEvidence: n => (Number(n) === 1 ? '1 verification check' : `${n} verification checks`),
    needsYou: 'Needs your decision',
    needsYouBadge: 'Needs you',
    needsYouHint: 'Primary ended its last message with a question.',
    internalHandoffs: 'Pending handoffs',
    waitingOn: name => `Waiting on @${cleanHandle(name)}`,
    viewBoard: 'View in Board →',
    parkedZero: 'Standby',
    approve: 'Approve',
    approved: '✓ Approved',
    replied: '✓ Replied',
    dismissWatchdog: 'Dismiss alert',
    dismissed: '✓ Dismissed',
    cancelSwarm: 'Cancel Swarm',
    cancelled: '✓ Cancelled',
    filterBoard: 'Filter Board',
    filterMembers: 'Filter Members',
    issueCount: n => (Number(n) === 1 ? '· 1 issue' : `· ${n} issues`),
    approveBody: n => `Approved escalation #${n}`,
    replyPlaceholder: n => `Reply to #${n}…`
  },
  await: n => `${n} waiting on you`,
  steps: {
    freeze: 'Paused after 2 retries'
  },
  state: {
    active: 'Working',
    pending: 'Queued',
    queued: 'Queued',
    waiting: 'Standby',
    paused: 'Paused',
    needsReply: 'Needs reply',
    review: 'Review',
    blocked: 'Blocked',
    failed: 'Failed',
    error: 'Error',
    skipped: 'Skipped',
    cancelled: 'Cancelled',
    stopped: 'Stopped',
    idle: 'Standby',
    sleeping: 'Standby',
    done: 'Done',
    departed: 'Finished',
    unknown: 'Unknown'
  },
  agents: {
    search: 'Filter members — / to focus, j/k to move',
    noMatch: 'No member matches',
    noMatchHint: 'Clear the filter to see everyone in this swarm.'
  },
  members: {
    team: 'TEAM',
    retired: 'Completed & Archived',
    back: 'Back to Members',
    parkedBadge: 'Standby',
    parkedHint: 'Paused at zero token usage — wakes automatically when tagged or messaged',
    noPostsYet: 'No board posts yet',
    tasksShort: 'tasks',
    wakeCount: n => `Woke ${n}×`,
    tasksLabel: (done, total) => `Tasks (${done}/${total})`,
    triageLabel: 'Filter by status',
    triageAttention: 'Attention',
    triageActive: 'Active',
    triageStandby: 'Standby'
  },
  attachments: {
    image: 'Image',
    file: 'File',
    openMedia: 'Open media preview',
    loading: 'Loading preview…',
    unavailable: 'Preview unavailable',
    emptyPreview: 'No inline preview content',
    showAll: n => `Show all (${n})`,
    close: 'Close',
    memberArtifacts: 'Artifacts'
  },
  lane: {
    back: 'Back to Members',
    loading: 'Loading conversation…',
    empty: 'No activity from this teammate yet',
    emptyHint: 'This member has not written a message yet.',
    error: 'Could not load this conversation',
    errorHint: 'The transcript is read from the session store; try again in a moment.',
    ask: 'Mention @name in chat',
    open: 'Open this member as its own session',
    retire: 'Retire',
    retireHint: 'Retire this teammate (stops future wakes)',
    nudge: 'Nudge',
    nudgeHint: 'Nudge this teammate to advance its active turn',
    nudgedAck: 'Nudged',
    pause: 'Pause',
    pauseHint: 'Pause this teammate cleanly',
    pausedAck: 'Paused',
    resume: 'Resume',
    resumeHint: 'Resume this paused teammate',
    resumedAck: 'Resumed',
    commentary: 'Note',
    expand: 'Show the full text',
    collapse: 'Collapse',
    viewLabel: 'Member detail views',
    liveSession: 'Live Session',
    boardPosts: 'Board Posts',
    boardEmpty: 'No board posts yet',
    boardEmptyHint: 'Board posts from or mentioning this member appear here.',
    toggleThinking: 'Thinking',
    toggleTools: 'Tools',
    thinking: 'Thinking…',
    thought: 'Thought',
    copy: 'Copy',
    commandArgs: 'Command',
    arguments: 'Arguments',
    diff: 'Diff',
    writtenFile: 'New file',
    writeLines: n => `+${n} lines`,
    loadOlder: 'Load older',
    loadingOlder: 'Loading older…',
    stdout: 'Stdout',
    stderr: 'Stderr',
    result: 'Result',
    systemNote: 'System prompt',
    instruction: 'Instruction',
    jumpLatest: 'Jump to latest ↓',
    jumpLatestN: n => `Jump to latest (${n} new) ↓`
  },
  say: {
    placeholder: 'Message this member — lands in its next turn',
    wakePlaceholder: name => `Wake @${name} with a task or follow-up…`,
    steerPlaceholder: name => `Message @${name} — delivers mid-turn`,
    send: 'Send',
    steer: 'Send guidance',
    wakeSend: 'Wake & message',
    waking: name => `Waking @${name}…`,
    woke: 'Woke & sent',
    sent: 'sent',
    retiredNote: name => `@${name} finished — archived transcript`,
    closedNote: 'Swarm closed — read-only transcript',
    failed: 'could not send'
  },
  feed: {
    search: 'Search',
    filter: 'Filter messages',
    kind: 'Type',
    filterAll: 'All',
    filterDecisions: 'Decision needed',
    filterSteers: 'Guidance',
    filterVerdicts: 'Reviews',
    kindInfo: 'Update',
    kindSteer: 'Guidance',
    kindDecision: 'Decision needed',
    kindVerdict: 'Review',
    kindPass: 'Review: Pass',
    kindFail: 'Review: Needs fix',
    postTag: n => `Post #${n}`,
    sender: 'Sender',
    all: 'Everyone',
    empty: 'No messages',
    emptyHint: 'Agents report here as the swarm runs.',
    live: n => `${n} messages in view`,
    reply: 'Reply',
    woke: 'Woken',
    showMore: 'Show full message',
    collapse: 'Collapse'
  },
  graph: {
    empty: 'No graph data in this scope yet.',
    hive: 'Clusters',
    mentions: 'Message flow',
    timeline: 'Timeline',
    viewMode: 'Graph view mode',
    live: 'Live',
    paused: 'History',
    evenPacing: 'Step-by-step',
    realTime: 'Actual timing',
    postsOver: (n, span) => (span ? `${n} posts over ${span}` : `${n} posts`),
    postOf: (idx, total) => `${idx} / ${total}`,
    doneOf: (done, total) => `${done} of ${total} done`,
    doneStopped: (done, total, stopped) => `${done} of ${total} done · ${stopped} stopped`,
    tasksDone: 'Tasks done',
    msgSent: 'Active post',
    waitingOn: 'Waiting on',
    first: 'Jump to first post',
    prev: 'Previous post',
    play: 'Play timeline',
    pause: 'Pause timeline',
    next: 'Next post',
    goLive: 'Jump to live state',
    zoomLabel: 'Graph zoom controls',
    zoomIn: 'Zoom in',
    zoomOut: 'Zoom out',
    zoomFit: 'Fit',
    zoomCluster: 'Zoom',
    otherLane: 'General',
    openMember: name => `Open @${name} conversation`,
    openPost: n => `Open Post #${n} in Board`,
    openOverview: 'Open in Overview →',
    coordinator: 'Coordinator',
    primary: 'Primary',
    noEvents: 'No board messages yet — showing current team layout.'
  },
  files: {
    title: 'Files & Outputs',
    search: 'Search files, patches, images, checks…',
    filterAll: 'All',
    filterImages: 'Images',
    filterDiffs: 'Diffs & Files',
    filterChecks: 'Checks',
    locksTitle: n => (n === 1 ? '1 active file lock' : `${n} active file locks`),
    typeDiff: 'Changes',
    typeSummary: 'Summary',
    typeNotes: 'Notes',
    typeCheck: 'Check',
    typeLog: 'Log',
    annotations: 'Annotations',
    empty: 'No files or outputs yet',
    emptyHint: 'Screenshots, patches, reports, and verification checks appear here.',
    noMatch: 'No files match this filter'
  },
  blackboard: {
    title: 'Blackboard',
    tabOpen: 'Open',
    tabResolved: 'Resolved',
    tabFacts: 'Facts & Contracts',
    tabChecks: 'Checks',
    subOpen: 'Pending decisions and alerts awaiting action.',
    subResolved: 'Completed decisions and archived escalations.',
    subFacts: 'Shared contracts and verified facts stored in swarm memory.',
    subChecks: 'Automated verification runs and reviews — separate from Board messages.',
    checkFallback: 'Verification check',
    checkFailed: 'Failed',
    empty: 'No items in this view yet.',
    viewAll: 'Open in Board →',
    filterChip: 'Open decisions'
  },
  timeline: {
    criticalPath: 'Critical path',
    empty: 'No timeline spans yet.',
    duration: s => `${s}s`,
    handoff: n => `#${n}`,
    statusActive: 'Active',
    statusBlocked: 'Blocked',
    statusWaiting: 'Standby',
    statusDone: 'Done'
  },
  palette: {
    placeholder: 'Jump to view, teammate, workstream, or action…',
    label: 'Command palette',
    empty: 'No matching commands',
    sectionNav: 'Views',
    sectionMembers: 'Teammates',
    sectionThreads: 'Workstreams',
    sectionActions: 'Actions',
    actionMotion: 'Toggle motion mode (Full / Minimal)',
    actionExport: 'Export swarm bundle (JSON)',
    hint: '↑↓ navigate · Enter select · Esc close'
  },
  foot: {
    head: n => (Number(n) === 1 ? '1 post' : `${n} posts`),
    posts: n => (Number(n) === 1 ? '1 post' : `${n} posts`),
    postsTitle: "Total messages posted on this swarm's board",
    tokens: n => `${n} tokens`,
    tokensTitle: 'Total tokens processed (input + cached + output)',
    costTitle: 'Estimated model cost across active and archived teammates',
    updated: ago => `updated ${ago}s ago`,
    cache: pct => `${pct}% cache saved`,
    cacheTitle: 'Prompt cache reuse rate (reduces token cost)',
    status: status => String(status),
    statusRunning: 'Active',
    statusIdle: 'Idle',
    statusDone: 'Completed',
    statusCancelled: 'Cancelled',
    statusStopped: 'Stopped',
    statusClosed: 'Closed',
    statusEmpty: 'Ready',
    statusTitle: 'Overall swarm execution state'
  },
  cmd: {
    toggle: 'Swarm: show or hide the panel',
    toggleKeywords: 'swarm overview board members graph panel'
  },
  composer: {
    swarm: 'Swarm',
    swarmTitle: 'Start a persistent multi-agent swarm (/swarm)'
  }
}

const AR = {
  band: {
    title: 'السرب',
    label: (room, active, total) => `السرب ${room}: ${active} من ${total} وكلاء نشطون. افتح لوحة السرب.`,
    active: (active, total) => `${active}/${total} نشط`,
    idle: total => `${total} خامل`,
    closed: 'مغلق',
    cancelled: 'ملغى',
    unread: n => `${n} غير مقروء`,
    offline: 'غير متصل'
  },
  common: {
    assistant: 'المساعد'
  },
  panel: {
    title: 'السرب',
    label: 'لوحة السرب لهذه الجلسة',
    tabs: 'عروض السرب',
    live: 'مباشر',
    counts: (active, total) => `${active}/${total} وكلاء`,
    countsTitle: 'الوكلاء النشطون من إجمالي الفريق',
    calls: n => `${n} أداة`,
    callsTitle: 'إجمالي تنفيذات الأدوات بواسطة الفريق',
    callsCompact: n => `${n} استدعاء`,
    tokensCompact: n => `${n} رمز`,
    fxFull: 'حركة',
    fxLite: 'هادئ',
    fxTitle: 'تبديل الرسوم المتحركة الكاملة أو الحركة البسيطة',
    paletteBtn: 'الأوامر',
    paletteHint: 'لوحة الأوامر (Ctrl+K)',
    exportBtn: 'تصدير',
    exportHint: 'تصدير حزمة السرب (JSON)',
    close: 'إغلاق لوحة السرب',
    resize: 'تغيير ارتفاع لوحة السرب'
  },
  tab: { overview: 'نظرة عامة', board: 'اللوحة', members: 'الأعضاء', files: 'الملفات', graph: 'الرسم' },
  scope: {
    all: 'كل الفرق',
    breadcrumbs: 'تسلسل الفرق',
    open: 'فتح الفريق ↗',
    tryCount: (attempt, max) => `محاولة ${attempt}/${max}`
  },
  overview: {
    empty: 'لا أهداف أو مسارات عمل في هذا النطاق بعد.',
    goal: 'الهدف',
    threads: 'مسارات العمل',
    tasks: 'المهام',
    team: 'الفريق',
    back: 'رجوع إلى النظرة العامة',
    deliverables: 'المخرجات',
    openFiles: 'فتح في الملفات ←',
    tasksDone: (done, total) => `أُنجزت ${done} من ${total} مهمة`,
    tasksDoneStopped: (done, total, stopped) => `أُنجز ${done} من ${total} · توقّف ${stopped}`,
    tasksSkipped: n => `· تخطّى ${n}`,
    stoppedTag: n => `· توقّف ${n}`,
    locksBadge: n => (n === 1 ? 'ملف محجوز واحد' : `${n} ملفات محجوزة`),
    rawEvidence: n => `${n} فحص تحقق`,
    needsYou: 'بانتظار قرارك',
    needsYouBadge: 'بانتظارك',
    needsYouHint: 'اختتم الرئيسي رسالته الأخيرة بسؤال.',
    internalHandoffs: 'تسليمات معلقة',
    waitingOn: name => `بانتظار @${cleanHandle(name)}`,
    viewBoard: 'عرض في اللوحة ←',
    parkedZero: 'استعداد',
    approve: 'موافقة',
    approved: '✓ تمت الموافقة',
    replied: '✓ تم الرد',
    dismissWatchdog: 'تجاهل التنبيه',
    dismissed: '✓ تم التجاهل',
    cancelSwarm: 'إلغاء السرب',
    cancelled: '✓ تم الإلغاء',
    filterBoard: 'تصفية اللوحة',
    filterMembers: 'تصفية الأعضاء',
    issueCount: n => (Number(n) === 1 ? '· مشكلة واحدة' : `· ${n} مشكلات`),
    approveBody: n => `موافقة على التصعيد #${n}`,
    replyPlaceholder: n => `رد على #${n}…`
  },
  await: n => `${n} بانتظارك`,
  steps: {
    freeze: 'متوقف بعد محاولتين'
  },
  state: {
    active: 'يعمل',
    pending: 'في الانتظار',
    queued: 'في الانتظار',
    waiting: 'استعداد',
    paused: 'متوقف مؤقتاً',
    needsReply: 'بانتظار رد',
    review: 'مراجعة',
    blocked: 'معلّق',
    failed: 'فشل',
    error: 'خطأ',
    skipped: 'تخطّى',
    cancelled: 'ملغى',
    stopped: 'متوقف',
    idle: 'استعداد',
    sleeping: 'استعداد',
    done: 'انتهى',
    departed: 'مكتمل',
    unknown: 'غير معروف'
  },
  agents: {
    search: 'تصفية الأعضاء — / للتركيز، j/k للتنقل',
    noMatch: 'لا عضو مطابق',
    noMatchHint: 'امسح التصفية لعرض جميع الأعضاء.'
  },
  members: {
    team: 'الفريق',
    retired: 'مكتمل ومؤرشف',
    back: 'رجوع إلى الأعضاء',
    parkedBadge: 'استعداد',
    parkedHint: 'متوقف مؤقتاً دون استهلاك للرموز — يستيقظ تلقائياً عند الإشارة أو الإرسال',
    noPostsYet: 'لا توجد منشورات على اللوحة بعد',
    tasksShort: 'مهام',
    wakeCount: n => `إيقاظ ${n}×`,
    tasksLabel: (done, total) => `المهام (${done}/${total})`,
    triageLabel: 'تصفية حسب الحالة',
    triageAttention: 'انتباه',
    triageActive: 'نشط',
    triageStandby: 'استعداد'
  },
  attachments: {
    image: 'صورة',
    file: 'ملف',
    openMedia: 'فتح معاينة الوسائط',
    loading: 'جارٍ تحميل المعاينة…',
    unavailable: 'المعاينة غير متاحة',
    emptyPreview: 'لا محتوى للمعاينة',
    showAll: n => `عرض الكل (${n})`,
    close: 'إغلاق',
    memberArtifacts: 'المخرجات'
  },
  lane: {
    back: 'رجوع إلى الأعضاء',
    loading: 'جارٍ تحميل المحادثة…',
    empty: 'لا يوجد نشاط من هذا العضو بعد',
    emptyHint: 'لم يكتب هذا العضو أي رسالة بعد.',
    error: 'تعذّر تحميل هذه المحادثة',
    errorHint: 'يُقرأ النص من مخزن الجلسات؛ حاول بعد لحظة.',
    ask: 'اذكر @الاسم في المحادثة',
    open: 'فتح هذا العضو كجلسة مستقلة',
    retire: 'تقاعد',
    retireHint: 'تقاعد هذا العضو (إيقاف الإيقاظات القادمة)',
    nudge: 'تنبيه',
    nudgeHint: 'تنبيه هذا العضو لمواصلة خطوته',
    nudgedAck: 'تم التنبيه',
    pause: 'إيقاف مؤقت',
    pauseHint: 'إيقاف هذا العضو مؤقتاً',
    pausedAck: 'تم الإيقاف مؤقتاً',
    resume: 'استئناف',
    resumeHint: 'استئناف عمل هذا العضو المتوقف مؤقتاً',
    resumedAck: 'تم الاستئناف',
    commentary: 'ملاحظة',
    expand: 'اعرض النص كاملاً',
    collapse: 'اطوِ',
    viewLabel: 'عروض تفاصيل العضو',
    liveSession: 'الجلسة المباشرة',
    boardPosts: 'منشورات اللوحة',
    boardEmpty: 'لا منشورات بعد',
    boardEmptyHint: 'تظهر هنا منشورات اللوحة من هذا العضو أو التي تذكره.',
    toggleThinking: 'التفكير',
    toggleTools: 'الأدوات',
    thinking: 'يفكّر…',
    thought: 'التفكير',
    copy: 'نسخ',
    commandArgs: 'الأمر',
    arguments: 'المعطيات',
    diff: 'الفروقات',
    writtenFile: 'ملف جديد',
    writeLines: n => `+${n} سطر`,
    loadOlder: 'تحميل الأقدم',
    loadingOlder: 'جارٍ تحميل الأقدم…',
    stdout: 'المخرجات',
    stderr: 'الأخطاء',
    result: 'النتيجة',
    systemNote: 'تعليمات النظام',
    instruction: 'التوجيه',
    jumpLatest: 'الانتقال للأحدث ↓',
    jumpLatestN: n => `الانتقال للأحدث (${n} جديد) ↓`
  },
  say: {
    placeholder: 'أرسل رسالة إلى هذا العضو — تصل في خطوته التالية',
    wakePlaceholder: name => `أيقظ @${name} بمهمة أو متابعة…`,
    steerPlaceholder: name => `أرسل توجيهاً إلى @${name} أثناء العمل`,
    send: 'إرسال',
    steer: 'إرسال توجيه',
    wakeSend: 'إيقاظ ومراسلة',
    waking: name => `جارٍ إيقاظ @${name}…`,
    woke: 'تم الإيقاظ والإرسال',
    sent: 'أُرسلت',
    retiredNote: name => `@${name} مكتمل — سجل محادثة للقراءة فقط`,
    closedNote: 'السرب مغلق — سجل محادثة للقراءة فقط',
    failed: 'تعذّر الإرسال'
  },
  feed: {
    search: 'بحث',
    filter: 'تصفية الرسائل',
    kind: 'النوع',
    filterAll: 'الكل',
    filterDecisions: 'قرارات',
    filterSteers: 'توجيهات',
    filterVerdicts: 'مراجعات',
    kindInfo: 'تحديث',
    kindSteer: 'توجيه',
    kindDecision: 'بحاجة لقرار',
    kindVerdict: 'مراجعة',
    kindPass: 'مراجعة: مقبول',
    kindFail: 'مراجعة: يحتاج تعديل',
    postTag: n => `منشور #${n}`,
    sender: 'المرسل',
    all: 'الجميع',
    empty: 'لا رسائل',
    emptyHint: 'يبلّغ الوكلاء هنا أثناء عمل السرب.',
    live: n => `${n} رسالة في العرض`,
    reply: 'رد',
    woke: 'أُوقظ',
    showMore: 'عرض الرسالة كاملة',
    collapse: 'طيّ'
  },
  graph: {
    empty: 'لا توجد بيانات رسم بياني في هذا النطاق بعد.',
    hive: 'المجموعات',
    mentions: 'تدفق الرسائل',
    timeline: 'الجدول الزمني',
    viewMode: 'وضع عرض الرسم',
    live: 'مباشر',
    paused: 'سجل',
    evenPacing: 'خطوة بخطوة',
    realTime: 'الوقت الفعلي',
    postsOver: (n, span) => (span ? `${n} منشوراً خلال ${span}` : `${n} منشوراً`),
    postOf: (idx, total) => `${idx} / ${total}`,
    doneOf: (done, total) => `أُنجز ${done} من ${total}`,
    doneStopped: (done, total, stopped) => `أُنجز ${done} من ${total} · توقّف ${stopped}`,
    tasksDone: 'المهام المنجزة',
    msgSent: 'منشور نشط',
    waitingOn: 'بانتظار',
    first: 'الانتقال لأول منشور',
    prev: 'المنشور السابق',
    play: 'تشغيل الخط الزمني',
    pause: 'إيقاف الخط الزمني',
    next: 'المنشور التالي',
    goLive: 'العودة للحالة المباشرة',
    zoomLabel: 'تكبير وتصغير الرسم',
    zoomIn: 'تكبير',
    zoomOut: 'تصغير',
    zoomFit: 'ملاءمة',
    zoomCluster: 'تكبير',
    otherLane: 'عام',
    openMember: name => `فتح محادثة @${name}`,
    openPost: n => `فتح المنشور #${n} في اللوحة`,
    openOverview: 'فتح في النظرة العامة ←',
    coordinator: 'المنسق',
    primary: 'الرئيسي',
    noEvents: 'لا توجد رسائل بعد — عرض تخطيط الفريق الحالي.'
  },
  files: {
    title: 'الملفات والمخرجات',
    search: 'تصفية الملفات، الفروقات، الصور، الفحوصات…',
    filterAll: 'الكل',
    filterImages: 'الصور',
    filterDiffs: 'الفروقات والملفات',
    filterChecks: 'الفحوصات',
    locksTitle: n => (n === 1 ? 'قفل ملف نشط واحد' : `${n} أقفال ملفات نشطة`),
    typeDiff: 'تغييرات',
    typeSummary: 'ملخص',
    typeNotes: 'ملاحظات',
    typeCheck: 'فحص',
    typeLog: 'سجل',
    annotations: 'التعليقات التوضيحية',
    empty: 'لا ملفات أو مخرجات بعد',
    emptyHint: 'تظهر هنا اللقطات والتعديلات والتقارير وفحوصات التحقق أثناء عمل السرب.',
    noMatch: 'لا توجد ملفات مطابقة'
  },
  blackboard: {
    title: 'السبورة المشتركة',
    tabOpen: 'مفتوحة',
    tabResolved: 'محسومة',
    tabFacts: 'الحقائق والعقود',
    tabChecks: 'الفحوصات',
    subOpen: 'قرارات وتنبيهات معلّقة بانتظار إجراء.',
    subResolved: 'قرارات محسومة وتصعيدات مؤرشفة.',
    subFacts: 'عقود مشتركة وحقائق موثّقة في ذاكرة السرب.',
    subChecks: 'فحوصات تحقق ومراجعات آلية — منفصلة عن رسائل اللوحة.',
    checkFallback: 'فحص تحقق',
    checkFailed: 'فشل',
    empty: 'لا توجد عناصر في هذا العرض بعد.',
    viewAll: 'فتح في اللوحة ←',
    filterChip: 'قرارات مفتوحة'
  },
  timeline: {
    criticalPath: 'المسار الحرج',
    empty: 'لا توجد فترات زمنية مسجلة بعد.',
    duration: s => `${s}ث`,
    handoff: n => `#${n}`,
    statusActive: 'نشط',
    statusBlocked: 'معلّق',
    statusWaiting: 'استعداد',
    statusDone: 'انتهى'
  },
  palette: {
    placeholder: 'انتقل إلى عرض، عضو، مسار عمل، أو إجراء…',
    label: 'لوحة الأوامر',
    empty: 'لا توجد أوامر مطابقة',
    sectionNav: 'العروض',
    sectionMembers: 'الأعضاء',
    sectionThreads: 'مسارات العمل',
    sectionActions: 'إجراءات',
    actionMotion: 'تبديل وضع الحركة (كامل / هادئ)',
    actionExport: 'تصدير حزمة السرب (JSON)',
    hint: '↑↓ للتنقل · Enter للاختيار · Esc للإغلاق'
  },
  foot: {
    head: n => `${n} منشوراً`,
    posts: n => `${n} منشوراً`,
    postsTitle: 'إجمالي المنشورات على لوحة هذا السرب',
    tokens: n => `${n} رمز`,
    tokensTitle: 'إجمالي الرموز المعالجة (إدخال + مخبأ + إخراج)',
    costTitle: 'التكلفة التقديرية للنموذج',
    updated: ago => `حُدّث قبل ${ago} ثانية`,
    cache: pct => `وفّر ${pct}%`,
    cacheTitle: 'نسبة إعادة استخدام ذاكرة التخزين المؤقت',
    status: status => String(status),
    statusRunning: 'نشط',
    statusIdle: 'خامل',
    statusDone: 'مكتمل',
    statusCancelled: 'ملغى',
    statusStopped: 'متوقف',
    statusClosed: 'مغلق',
    statusEmpty: 'جاهز',
    statusTitle: 'حالة تنفيذ السرب'
  },
  cmd: {
    toggle: 'السرب: إظهار أو إخفاء اللوحة',
    toggleKeywords: 'سرب نظرة عامة لوحة أعضاء رسم'
  },
  composer: {
    swarm: 'سرب',
    swarmTitle: 'ابدأ سرب وكلاء متواصلاً (/swarm)'
  }
}

// ── registration ──────────────────────────────────────────────────────────

export default {
  id: ID,
  name: 'Hermes Swarm',
  description:
    'In-session swarm cockpit above this session’s composer: Overview, Board, Members, and interactive Graph.',
  defaultEnabled: true,

  register(ctx) {
    ensureStyle(fn => ctx.onDispose(fn))
    ctx.onDispose(disposeFxLayer)
    ctx.onDispose(disposeAvatarFx)
    ctx.i18n.register({ en: EN, ar: AR })

    const saved = ctx.storage.get(UI_KEY, null)
    if (saved && typeof saved === 'object') $ui.set(prune(saved))
    const stopPersist = $ui.listen(state => ctx.storage.set(UI_KEY, state))
    ctx.onDispose(stopPersist)

    if (typeof ctx.onEvent === 'function') {
      const prefix = `plugin.${ID}.`
      const stopEvents = ctx.onEvent('*', ev => {
        const type = String((ev && ev.type) || '')
        if (!type.startsWith(prefix)) return
        const evtName = type.slice(prefix.length)
        const payload = ev && ev.payload && typeof ev.payload === 'object' ? ev.payload : ev || {}
        if (
          evtName === 'reasoning.delta' ||
          evtName === 'thinking.delta' ||
          evtName === 'stream.delta' ||
          evtName === 'tool.start' ||
          evtName === 'tool.complete' ||
          evtName === 'stream.settled' ||
          evtName === 'stream.clear'
        ) {
          if (!isStreamEventForMountedSurface(evtName, payload)) return
          applyLiveStreamEvent(evtName, payload)
          return
        }
        if (
          evtName.startsWith('board.') ||
          evtName.startsWith('lifecycle.') ||
          evtName.startsWith('scope.') ||
          evtName.startsWith('scope_') ||
          evtName.startsWith('telemetry.')
        ) {
          for (const fn of boardFallbackListeners) {
            try {
              fn(evtName, payload)
            } catch {
              /* isolate */
            }
          }
        }
      })
      if (typeof stopEvents === 'function') ctx.onDispose(stopEvents)
    }

    const toggleFocused = () => {
      const key = host.state.focusedStoredSessionId.get() || host.state.focusedSessionId.get()
      if (!key) return
      setExpanded(key, !$ui.get().expanded[key])
    }

    const labels = () =>
      ctx.registerMany([
        {
          id: 'toggle',
          area: PALETTE_AREA,
          data: {
            id: 'hermes-swarm.toggle',
            action: 'hermes-swarm.toggle',
            label: ctx.i18n.t('cmd.toggle'),
            keywords: ctx.i18n.t('cmd.toggleKeywords').split(' '),
            run: toggleFocused
          }
        },
        {
          id: 'toggle-key',
          area: KEYBINDS_AREA,
          data: {
            id: 'hermes-swarm.toggle',
            category: 'view',
            defaults: ['mod+alt+s'],
            label: ctx.i18n.t('cmd.toggle'),
            run: toggleFocused
          }
        }
      ])

    ctx.register({
      id: 'surface',
      area: 'composer.top',
      render: () => jsx(SwarmSurface, { ctx })
    })

    ctx.register({
      id: 'swarm-action',
      area: 'composer.actions',
      render: () => jsx(SwarmActionButton, { ctx })
    })

    ctx.register({
      id: 'swarm-middleware',
      area: 'composer.middleware',
      data: {
        handler: async draft => {
          const text = String((draft && draft.text) || '')
          const m = text.match(/^\s*\/swarm\s+(status|stop|sw-[a-z0-9_-]+)(\s[\s\S]*)?$/i)
          if (!m) return draft
          const rest = m[2] || ''
          return { ...draft, text: `/swarm-status ${m[1]}${rest}` }
        }
      }
    })

    let dispose = labels()
    ctx.i18n.onLocaleChange(() => {
      dispose()
      dispose = labels()
    })
    ctx.onDispose(() => dispose())
  }
}

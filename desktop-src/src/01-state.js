// ── state, normalization, display mode & reduced-motion guards (SDK-pure) ──

import * as SdkNs from '@hermes/plugin-sdk'
import {
  Component,
  createContext,
  createElement,
  memo,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore
} from 'react'

const ID = 'hermes-swarm'
const PLUGIN_VERSION_FALLBACK = '__HERMES_SWARM_PLUGIN_VERSION__'
const UI_STORAGE_KEY = 'hsw:ui:v1'
const GAMIFICATION_STORAGE_KEY = 'hsw:gamification:v1'
const WORKER_PAGE_SIZE = 12
const MAX_ANIMATED_MASCOTS = 12
const DISPLAY_MODES = ['Full', 'Compact', 'Minimal']
const UI_LOCALES = ['auto', 'en', 'ar']

const h = createElement

const jsx = (type, props, key) => {
  if (!props) return key !== undefined ? h(type, { key }) : h(type)
  const { children, ...rest } = props
  if (key !== undefined) rest.key = key
  return children === undefined ? h(type, rest) : h(type, rest, children)
}

const jsxs = (type, props, key) => {
  if (!props) return key !== undefined ? h(type, { key }) : h(type)
  const { children, ...rest } = props
  if (key !== undefined) rest.key = key
  if (Array.isArray(children)) return h(type, rest, ...children)
  return children === undefined ? h(type, rest) : h(type, rest, children)
}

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

const normalizeDisplayMode = raw => {
  const s = String(raw || '').trim().toLowerCase()
  if (s === 'compact') return 'Compact'
  if (s === 'minimal') return 'Minimal'
  return 'Full'
}

const normalizeUiLocale = raw => {
  const s = String(raw || '').trim().toLowerCase()
  if (s === 'en' || s.startsWith('en-')) return 'en'
  if (s === 'ar' || s.startsWith('ar-')) return 'ar'
  return 'auto'
}

const $ui = safeAtom({
  expanded: {},
  showAllWorkers: {},
  sidecarOpen: false,
  displayMode: 'Full',
  locale: 'auto'
})

const $studio = safeAtom(null)

const useAtomValue = store => {
  if (SdkNs && typeof SdkNs.useValue === 'function') return SdkNs.useValue(store)
  const [val, setVal] = useState(() => store.get())
  useEffect(() => (typeof store.listen === 'function' ? store.listen(setVal) : undefined), [store])
  return val
}

const prefersReducedMotion = () => {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false
  try {
    return Boolean(window.matchMedia('(prefers-reduced-motion: reduce)').matches)
  } catch {
    return false
  }
}

const useReducedMotion = () => {
  const [reduced, setReduced] = useState(() => prefersReducedMotion())
  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined
    let mq = null
    try {
      mq = window.matchMedia('(prefers-reduced-motion: reduce)')
    } catch {
      return undefined
    }
    if (!mq) return undefined
    const onChange = () => setReduced(Boolean(mq.matches))
    onChange()
    if (typeof mq.addEventListener === 'function') {
      mq.addEventListener('change', onChange)
      return () => mq.removeEventListener('change', onChange)
    }
    if (typeof mq.addListener === 'function') {
      mq.addListener(onChange)
      return () => mq.removeListener(onChange)
    }
    return undefined
  }, [])
  return reduced
}

const CockpitContext = createContext({
  displayMode: 'Full',
  reducedMotion: false
})

const pruneUiState = raw => {
  const src = raw && typeof raw === 'object' ? raw : {}
  const expanded = src.expanded && typeof src.expanded === 'object' ? { ...src.expanded } : {}
  const showAllWorkers =
    src.showAllWorkers && typeof src.showAllWorkers === 'object' ? { ...src.showAllWorkers } : {}
  const keys = Object.keys(expanded)
  if (keys.length > 32) {
    for (const k of keys.slice(0, keys.length - 32)) delete expanded[k]
  }
  return {
    expanded,
    showAllWorkers,
    sidecarOpen: Boolean(src.sidecarOpen),
    displayMode: normalizeDisplayMode(src.displayMode),
    locale: normalizeUiLocale(src.locale)
  }
}

const setExpanded = (sessionKey, nextOpen) => {
  const key = String(sessionKey || 'default')
  const cur = $ui.get()
  $ui.set({
    ...cur,
    expanded: { ...cur.expanded, [key]: Boolean(nextOpen) }
  })
}

const toggleShowAllWorkers = sessionKey => {
  const key = String(sessionKey || 'default')
  const cur = $ui.get()
  $ui.set({
    ...cur,
    showAllWorkers: { ...cur.showAllWorkers, [key]: !cur.showAllWorkers[key] }
  })
}

const setSidecarOpen = open => {
  const cur = $ui.get()
  $ui.set({ ...cur, sidecarOpen: Boolean(open) })
}

const setDisplayMode = mode => {
  const next = normalizeDisplayMode(mode)
  const cur = $ui.get()
  if (cur.displayMode === next) return
  $ui.set({ ...cur, displayMode: next })
}

const setUiLocale = locale => {
  const next = normalizeUiLocale(locale)
  const cur = $ui.get()
  if (cur.locale === next) return
  $ui.set({ ...cur, locale: next })
}

const openMascotStudio = item => $studio.set(item || null)
const closeMascotStudio = () => $studio.set(null)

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

const clipText = (text, maxLen = 44) => {
  const s = String(text || '').trim()
  if (s.length <= maxLen) return s
  return `${s.slice(0, Math.max(1, maxLen - 1)).trimEnd()}…`
}

const normalizeRoute = rawRoute => {
  if (!rawRoute) return { label: '', backend: '', provider: '', model: '', fallback: false, refused: false }
  if (typeof rawRoute === 'string') {
    const trimmed = rawRoute.trim()
    return {
      label: trimmed.toLowerCase() === 'default' ? '' : trimmed,
      backend: '',
      provider: '',
      model: '',
      fallback: false,
      refused: false
    }
  }
  if (typeof rawRoute === 'object') {
    const label = String(rawRoute.label || rawRoute.name || rawRoute.option || rawRoute.profile || '').trim()
    return {
      label: label.toLowerCase() === 'default' ? '' : label,
      backend: String(rawRoute.backend || '').trim(),
      provider: String(rawRoute.provider || '').trim(),
      model: String(rawRoute.model || '').trim(),
      fallback: Boolean(rawRoute.fallback_activated || rawRoute.fallback),
      refused: Boolean(rawRoute.refused)
    }
  }
  return { label: '', backend: '', provider: '', model: '', fallback: false, refused: false }
}

const WORKER_STATUS_RANK = {
  failed: 0,
  error: 0,
  refused: 0,
  blocked: 1,
  running: 2,
  active: 2,
  dispatched: 2,
  queued: 3,
  paused: 4,
  completed: 5,
  done: 5,
  integrated: 5,
  stopped: 6
}

const isLeadWorker = worker => {
  if (!worker) return false
  const tier = String(worker.tier || '').toLowerCase()
  if (tier === 'lead' || tier === 'coordinator') return true
  const role = String(worker.role || '').toLowerCase()
  const id = String(worker.id || '').toLowerCase()
  return (
    role === 'lead' ||
    role === 'coordinator' ||
    role === 'primary' ||
    role === 'orchestrator' ||
    role.startsWith('lead-') ||
    id.startsWith('lead-') ||
    id === 'coordinator'
  )
}

const isActiveWorkerStatus = status => {
  const st = String(status || '').toLowerCase()
  return st === 'running' || st === 'active' || st === 'dispatched' || st === 'working'
}

const isErrorWorkerStatus = status => {
  const st = String(status || '').toLowerCase()
  return st === 'failed' || st === 'error' || st === 'refused' || st === 'blocked'
}

const normalizeWorker = (item, idx) => {
  const w = item && typeof item === 'object' ? item : {}
  const routeInfo = normalizeRoute(w.route)
  const status = String(w.status || 'queued').trim().toLowerCase()
  const role = String(w.role || 'worker').trim()
  const id = String(w.id || `worker-${idx + 1}`)
  const tierRaw = String(w.tier || '').trim().toLowerCase()
  const tier = tierRaw || (isLeadWorker({ role, id }) ? 'lead' : 'worker')
  return {
    id,
    packetId: String(w.packet_id || w.packetId || '').trim(),
    name: String(w.name || id).trim(),
    role,
    tier,
    pod: String(w.pod || w.parent_id || w.lead_id || '').trim(),
    status,
    activity: String(w.activity || w.activity_kind || w.phase || '').trim().toLowerCase(),
    detail: String(w.detail || w.current_task || '').trim(),
    steps: Math.max(0, Number(w.steps || w.tool_calls || 0) || 0),
    durationMs: Math.max(0, Number(w.duration_ms || w.durationMs || 0) || 0),
    wave: Math.max(0, Number(w.wave || 0) || 0),
    dependsOn: Array.isArray(w.depends_on) ? w.depends_on.map(String) : [],
    packetKind: String(w.packet_kind || 'work').trim().toLowerCase(),
    startedAt: Math.max(0, Number(w.started_at || 0) || 0),
    finishedAt: Math.max(0, Number(w.finished_at || 0) || 0),
    branch: String(w.branch || '').trim(),
    route: routeInfo.label,
    routeBackend: String(w.backend || routeInfo.backend || '').trim(),
    routeFallback: Boolean(w.fallback_activated || w.fallback || routeInfo.fallback),
    routeRefused: Boolean(w.refused || routeInfo.refused),
    model: String(w.model || routeInfo.model || '').trim(),
    provider: String(w.provider || routeInfo.provider || '').trim(),
    tokensSaved: Math.max(0, Number(w.tokens_saved || w.tokensSaved || 0) || 0),
    rank: Object.prototype.hasOwnProperty.call(WORKER_STATUS_RANK, status) ? WORKER_STATUS_RANK[status] : 4
  }
}

const partitionPyramidWorkers = workers => {
  const list = Array.isArray(workers) ? workers : []
  const leads = []
  const leaves = []
  for (const w of list) {
    if (isLeadWorker(w)) leads.push(w)
    else leaves.push(w)
  }
  return { leads, leaves }
}

const selectAnimatedWorkerIds = (workers, cap = MAX_ANIMATED_MASCOTS) => {
  const list = Array.isArray(workers) ? workers : []
  const maxCap = Math.max(0, Number(cap) || 0)
  if (list.length <= maxCap) return new Set(list.map(w => w.id))
  const chosen = new Set()
  const addFrom = pred => {
    for (const w of list) {
      if (chosen.size >= maxCap) break
      if (!chosen.has(w.id) && pred(w)) chosen.add(w.id)
    }
  }
  addFrom(w => isLeadWorker(w))
  addFrom(w => isErrorWorkerStatus(w.status))
  addFrom(w => isActiveWorkerStatus(w.status))
  addFrom(() => true)
  return chosen
}

const normalizeSwarmState = raw => {
  if (!raw || typeof raw !== 'object' || raw.no_room === true) {
    return { hasRun: false, run: null, scaling: null, workspace: null, workers: [], telemetry: null, circuitBreaker: null }
  }
  const runObj = raw.run && typeof raw.run === 'object' ? raw.run : null
  const runId = String((runObj && (runObj.id || runObj.run_id)) || '').trim()
  const runStatus = String((runObj && runObj.status) || raw.status || 'idle').trim().toLowerCase()
  const workers = Array.isArray(raw.workers)
    ? raw.workers.map(normalizeWorker).sort((a, b) => a.rank - b.rank || a.id.localeCompare(b.id))
    : []
  const cbRaw = raw.circuit_breaker && typeof raw.circuit_breaker === 'object' ? raw.circuit_breaker : {}
  const cbTripped = Boolean(cbRaw.tripped)
  const hasRun = Boolean(
    (runObj && (runId || runObj.goal || (runStatus && runStatus !== 'idle' && runStatus !== 'no_room'))) ||
      workers.length > 0 ||
      cbTripped
  )

  const scalingRaw = raw.scaling && typeof raw.scaling === 'object' ? raw.scaling : {}
  const activeWorkers = Math.max(
    0,
    Number(
      scalingRaw.active_workers !== undefined
        ? scalingRaw.active_workers
        : workers.filter(w => isActiveWorkerStatus(w.status)).length
    ) || 0
  )
  const maxChildren = Math.max(0, Number(scalingRaw.max_concurrent_children || 0) || 0)
  const rawMode = String(scalingRaw.mode || (maxChildren > 12 ? 'pyramid' : 'flat')).trim().toLowerCase()
  const scalingMode = rawMode === 'pyramid' || rawMode === 'elastic' ? rawMode : 'flat'
  const leadsCount = Math.max(
    0,
    Number(scalingRaw.leads !== undefined ? scalingRaw.leads : workers.filter(isLeadWorker).length) || 0
  )
  const workersPerLead = Math.max(0, Number(scalingRaw.workers_per_lead || 0) || 0)
  const tierCount = Math.max(1, Number(scalingRaw.tier_count || (scalingMode === 'pyramid' ? 2 : 1)) || 1)

  const wsRaw = raw.workspace && typeof raw.workspace === 'object' ? raw.workspace : {}
  const rawWsMode = String(wsRaw.mode || 'non_git_workspace').trim().toLowerCase()
  const isGitWorktree = rawWsMode === 'git_worktree' || rawWsMode === 'worktree'
  const isRemoteScoped = rawWsMode === 'remote_scoped'
  const conflicts = Math.max(
    0,
    Array.isArray(wsRaw.conflicts) ? wsRaw.conflicts.length : Number(wsRaw.conflicts || 0) || 0
  )
  const scopeHealthy = wsRaw.scope_healthy !== undefined ? Boolean(wsRaw.scope_healthy) : conflicts === 0

  const telRaw = raw.telemetry && typeof raw.telemetry === 'object' ? raw.telemetry : {}
  const cacheHitPct = Math.max(0, Math.min(100, Number(telRaw.cache_hit_pct || 0) || 0))
  const yieldTokensSaved = Math.max(
    0,
    Number(
      telRaw.yield_tokens_saved !== undefined
        ? telRaw.yield_tokens_saved
        : workers.reduce((sum, w) => sum + w.tokensSaved, 0)
    ) || 0
  )
  const promptTokens = Math.max(0, Number(telRaw.prompt_tokens || 0) || 0)
  const cachedTokens = Math.max(0, Number(telRaw.cached_tokens || 0) || 0)
  const completionTokens = Math.max(0, Number(telRaw.completion_tokens || 0) || 0)
  const totalCostUsd = Math.max(0, Number(telRaw.total_cost_usd || 0) || 0)
  const workerStepsSum = workers.reduce((sum, w) => sum + w.steps, 0)
  const completedPackets = Math.max(0, Number((runObj && runObj.completed_packets) || 0) || 0)
  const failedPackets = Math.max(
    0,
    Number(
      runObj && runObj.failed_packets !== undefined
        ? runObj.failed_packets
        : workers.filter(w => isErrorWorkerStatus(w.status)).length
    ) || 0
  )
  const rawSteps =
    telRaw.steps !== undefined
      ? Number(telRaw.steps)
      : runObj && runObj.steps !== undefined
        ? Number(runObj.steps)
        : workerStepsSum > 0
          ? workerStepsSum
          : completedPackets
  const stepsCount = Math.max(0, Number(rawSteps) || 0)

  const rawTotalPackets =
    runObj && runObj.total_packets !== undefined && runObj.total_packets !== null
      ? runObj.total_packets
      : runObj && runObj.packet_count !== undefined && runObj.packet_count !== null
        ? runObj.packet_count
        : workers.length

  return {
    hasRun,
    run: {
      id: runId,
      goal: String((runObj && runObj.goal) || ''),
      status: runStatus || 'running',
      completedPackets,
      failedPackets,
      totalPackets: Math.max(0, Number(rawTotalPackets) || 0),
      posture: String((runObj && runObj.posture) || 'standard'),
      undoStatus: String((runObj && runObj.undo_status) || 'none'),
      outboxPendingCount: Math.max(0, Number((runObj && runObj.outbox_pending_count) || 0) || 0),
      outboxApprovedCount: Math.max(0, Number((runObj && runObj.outbox_approved_count) || 0) || 0)
    },
    outboxPending: Array.isArray(raw.outbox_pending) ? raw.outbox_pending : [],
    outboxRecent: Array.isArray(raw.outbox_recent) ? raw.outbox_recent : [],
    scaling: {
      activeWorkers,
      maxConcurrentChildren: maxChildren,
      mode: scalingMode,
      leads: leadsCount,
      workersPerLead,
      tierCount
    },
    workspace: {
      mode: rawWsMode,
      isGitWorktree,
      isRemoteScoped,
      conflicts,
      scopeHealthy
    },
    workers,
    telemetry: {
      cacheHitPct,
      yieldTokensSaved,
      promptTokens,
      cachedTokens,
      completionTokens,
      totalCostUsd,
      stepsCount
    },
    circuitBreaker: {
      tripped: cbTripped,
      category: String(cbRaw.category || '').trim().toLowerCase(),
      reason: String(cbRaw.reason || '').trim(),
      retryAfterS:
        cbRaw.retry_after_s !== undefined && cbRaw.retry_after_s !== null
          ? Math.max(0, Number(cbRaw.retry_after_s) || 0)
          : null
    }
  }
}

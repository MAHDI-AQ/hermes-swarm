// Auto-generated from desktop-src/src/*.js by desktop-src/build.mjs — do not edit by hand.
import * as SdkNs from '@hermes/plugin-sdk'
import { Component, createContext, createElement, memo, useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
const ID = 'hermes-swarm'
const PLUGIN_VERSION_FALLBACK = '1.0.4'
const UI_STORAGE_KEY = 'hsw:ui:v1'
const GAMIFICATION_STORAGE_KEY = 'hsw:gamification:v1'
const WORKER_PAGE_SIZE = 12
const MAX_ANIMATED_MASCOTS = 12
const DISPLAY_MODES = ['Full', 'Compact', 'Minimal']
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
const $ui = safeAtom({
expanded: {},
showAllWorkers: {},
sidecarOpen: false,
displayMode: 'Full'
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
displayMode: normalizeDisplayMode(src.displayMode)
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
const EN = {
panel: {
title: 'Hermes Swarm',
emptyTitle: 'No active swarm run',
emptyBody: 'Start a swarm with /swarm in chat to inspect concurrency, workspace isolation, routes, cache efficiency, living mascots, and XP telemetry here.',
expand: 'Expand swarm cockpit',
collapse: 'Collapse swarm cockpit',
openSidecar: 'Open panel',
pause: 'Pause',
resume: 'Resume',
resetBreaker: 'Reset Breaker',
stop: 'Stop',
undo: 'Undo',
cancel: 'Cancel',
confirmStopTitle: 'Stop active swarm run?',
confirmStopDesc: 'Stops remaining dispatched work while preserving completed packets and spilled artifacts.',
confirmUndoTitle: 'Undo integrated swarm changes?',
confirmUndoDesc: 'Rolls back the workspace changes applied by this swarm run using the saved undo backup.',
report: 'Report',
historyShow: 'History & Artifacts',
historyHide: 'Hide History & Artifacts',
handover: 'Handover',
proofCapsule: 'Proof Capsule',
proof: 'Proof',
outboxTitle: n => `Action Outbox (${n} pending)`,
approve: 'Approve',
dismiss: 'Dismiss',
approveAll: 'Approve All',
dismissAll: 'Dismiss All',
noPastRuns: 'No past runs recorded yet.',
decidedOutbox: list => `Decided outbox: ${list}`,
artifactMissing: (kind, id) => `Artifact (${kind}) not found for ${id}`,
errorBoundaryTitle: 'Cockpit panel crashed unexpectedly',
errorBoundaryRetry: 'Retry',
controlError: 'Control request failed.',
workersHeading: 'Workers',
leadsHeading: 'Pyramid Leads',
leavesHeading: 'Leaf Workers',
spotlightHint: (live, total) => `${live} animated · ${total - live} static 60 FPS`,
showMore: n => `Show all (${n})`,
showLess: 'Show fewer'
},
scaling: {
flat: 'Flat',
pyramid: 'Pyramid',
elastic: 'Elastic',
workers: (active, cap) => (cap > 0 ? `${active} / ${cap} workers` : `${active} active`),
title: 'Concurrency ceiling inherited from Hermes delegation.max_concurrent_children'
},
workspace: {
gitWorktree: 'Git Worktree',
nonGit: 'Non-Git Workspace',
remoteScoped: 'Remote Scoped',
healthy: 'Healthy',
scopeWarn: 'Scope warning',
conflicts: n => (n === 1 ? '1 conflict' : `${n} conflicts`)
},
route: {
defaultLabel: 'Default',
fallback: 'Fallback',
refused: 'Refused',
saved: tok => `${tok} saved`
},
telemetry: {
cacheHit: pct => `Cache ${pct}`,
yieldSaved: tok => `Yield saved ${tok} tok`,
steps: n => `${n} steps`,
tokensSaved: tok => `${tok} tok saved`
},
breaker: {
billing: 'Billing / Quota Halt (402)',
rateLimit: 'Rate Limit Backoff (429)',
conflict: 'Merge Conflict Halt',
generic: 'Circuit Breaker Tripped',
retryIn: s => `Retry in ${s}s`
},
mascot: {
state: {
thinking: 'Thinking',
writing: 'Writing',
reading: 'Reading',
searching: 'Searching',
running: 'Running',
waiting_tool: 'Waiting',
coordinating: 'Coordinating',
reviewing: 'Reviewing',
standby: 'Standby',
done: 'Done',
celebrating: 'Celebrating',
blocked: 'Blocked'
},
reaction: {
'402': '402 Quota Halt',
'429': '429 Backoff',
conflict: 'Merge Conflict',
error: 'Error'
},
idle: {
coffee: 'Sipping coffee',
phone: 'Checking updates',
music: 'Listening to music'
},
studioTitle: name => `Mascot Studio — ${name}`,
previewStates: 'Preview states',
idleVignette: 'Standby vignette',
persona: 'Persona',
telemetry: 'Telemetry',
liveMode: 'Live',
close: 'Close',
inspect: name => `Inspect ${name} mascot`
},
gamification: {
hudLabel: 'Swarm progression and gamification',
displayLabel: 'Mascot & Gamification',
levelShort: lvl => `Lv.${lvl}`,
xpProgress: (cur, next) => `${cur} / ${next} XP`,
streak: n => `${n} streak`,
waveCompleteTitle: 'Wave Complete!',
waveCompleteSub: (done, total, xp) => `${done}/${total} packets integrated · +${xp} XP earned`,
phase: {
launch: 'Launch',
plan: 'Plan',
build: 'Build',
verify: 'Verify',
shipped: 'Shipped'
},
badges: {
first_wave: { label: 'First Wave', proof: 'Completed first swarm work packet' },
cache_master: { label: 'Cache Whisperer', proof: 'Reached >= 80% prompt-cache hit rate' },
yield_saver: { label: 'Token Alchemist', proof: 'Saved >= 25k tokens via compact yields' },
clean_sweep: { label: 'Clean Sweep', proof: 'Completed run with zero failures and zero conflicts' },
pyramid_commander: { label: 'Pyramid Commander', proof: 'Orchestrated a multi-tier Pyramid swarm (> 12 workers)' },
streak_flame: { label: 'Hot Streak', proof: 'Reached a 5+ clean completion streak' },
conflict_resolver: { label: 'Zero-Conflict Merge', proof: 'Landed Git Worktree run with zero conflicts' },
resilient_recovery: { label: 'Breaker Survivor', proof: 'Preserved completed work across a provider halt' }
}
},
cmd: {
toggle: 'Toggle Hermes Swarm Cockpit',
keywords: 'swarm cockpit workers topology route cache mascot gamification'
},
settings: {
title: 'Hermes Swarm',
subtitle: 'Zero-config multi-agent orchestration built on hermes_sdk.',
ceilingNote: 'Concurrency ceiling M is inherited directly from Hermes delegation.max_concurrent_children (single source of truth).',
displayTitle: 'Mascot & Gamification Display',
displayDesc: 'Controls 64x64 crispEdges pixel-art mascots, WAAPI animations, delta pop-ups, XP progression, and achievement badges. Stored locally via plugin SDK ctx.storage.'
}
}
const AR = {
panel: {
title: 'سرب هيرميس',
emptyTitle: 'لا يوجد تشغيل سرب نشط',
emptyBody: 'ابدأ سرباً بأمر /swarm في الدردشة لعرض التوازي وعزل المساحة والمسارات وكفاءة الكاش والشخصيات المتحركة ونقاط الخبرة هنا.',
expand: 'توسيع لوحة السرب',
collapse: 'طي لوحة السرب',
openSidecar: 'فتح اللوحة الجانبية',
pause: 'إيقاف مؤقت',
resume: 'استئناف',
resetBreaker: 'إعادة ضبط القاطع',
stop: 'إيقاف',
undo: 'تراجع',
cancel: 'إلغاء',
confirmStopTitle: 'إيقاف تشغيل السرب النشط؟',
confirmStopDesc: 'يوقف المهام المتبقية مع الحفاظ على الحزم المكتملة والمخرجات المحفوظة.',
confirmUndoTitle: 'التراجع عن تغييرات السرب المدمجة؟',
confirmUndoDesc: 'يعيد مساحة العمل إلى حالتها السابقة باستخدام نسخة التراجع المحفوظة.',
report: 'التقرير',
historyShow: 'السجل والمخرجات',
historyHide: 'إخفاء السجل والمخرجات',
handover: 'التسليم',
proofCapsule: 'كبسولة الإثبات',
proof: 'إثبات',
outboxTitle: n => `صندوق الإجراءات (${n} معلّق)`,
approve: 'اعتماد',
dismiss: 'رفض',
approveAll: 'اعتماد الكل',
dismissAll: 'رفض الكل',
noPastRuns: 'لا توجد تشغيلات سابقة مسجلة بعد.',
decidedOutbox: list => `إجراءات محسومة: ${list}`,
artifactMissing: (kind, id) => `المخرج (${kind}) غير موجود للتشغيل ${id}`,
errorBoundaryTitle: 'حدث خطأ غير متوقع في لوحة السرب',
errorBoundaryRetry: 'إعادة المحاولة',
controlError: 'فشل تنفيذ أمر التحكم.',
workersHeading: 'العاملون',
leadsHeading: 'قادة الهرم',
leavesHeading: 'العاملون المنفذون',
spotlightHint: (live, total) => `${live} متحرك · ${total - live} ثابت 60 FPS`,
showMore: n => `عرض الكل (${n})`,
showLess: 'عرض أقل'
},
scaling: {
flat: 'مسطّح',
pyramid: 'هرمي',
elastic: 'مرن',
workers: (active, cap) => (cap > 0 ? `${active} / ${cap} عامل` : `${active} نشط`),
title: 'سقف التوازي موروث مباشرة من إعداد Hermes delegation.max_concurrent_children'
},
workspace: {
gitWorktree: 'فرع Git معزول',
nonGit: 'مجلد غير Git',
remoteScoped: 'نطاق عن بُعد',
healthy: 'سليم',
scopeWarn: 'تحذير نطاق',
conflicts: n => (n === 1 ? 'تعارض واحد' : `${n} تعارضات`)
},
route: {
defaultLabel: 'الافتراضي',
fallback: 'احتياطي',
refused: 'مرفوض',
saved: tok => `تم توفير ${tok}`
},
telemetry: {
cacheHit: pct => `كاش ${pct}`,
yieldSaved: tok => `توفير المخرجات ${tok} توكن`,
steps: n => `${n} خطوات`,
tokensSaved: tok => `تم توفير ${tok} توكن`
},
breaker: {
billing: 'توقف بسبب الفوترة أو الرصيد (402)',
rateLimit: 'انتظار بسبب حد المعدّل (429)',
conflict: 'توقف بسبب تعارض دمج',
generic: 'تم تفعيل قاطع الحماية',
retryIn: s => `إعادة المحاولة خلال ${s}ث`
},
mascot: {
state: {
thinking: 'يفكّر',
writing: 'يكتب',
reading: 'يقرأ',
searching: 'يبحث',
running: 'ينفّذ',
waiting_tool: 'ينتظر',
coordinating: 'ينسّق',
reviewing: 'يراجع',
standby: 'استعداد',
done: 'مكتمل',
celebrating: 'يحتفل',
blocked: 'محجوب'
},
reaction: {
'402': 'توقف الرصيد 402',
'429': 'انتظار 429',
conflict: 'تعارض دمج',
error: 'خطأ'
},
idle: {
coffee: 'يشرب القهوة',
phone: 'يتابع التحديثات',
music: 'يستمع للموسيقى'
},
studioTitle: name => `استوديو الشخصية — ${name}`,
previewStates: 'معاينة الحالات',
idleVignette: 'حالة الاستعداد',
persona: 'الشخصية',
telemetry: 'القياسات',
liveMode: 'مباشر',
close: 'إغلاق',
inspect: name => `فحص شخصية ${name}`
},
gamification: {
hudLabel: 'تقدّم السرب ونظام المكافآت',
displayLabel: 'الشخصيات والمكافآت',
levelShort: lvl => `مستوى ${lvl}`,
xpProgress: (cur, next) => `${cur} / ${next} XP`,
streak: n => `سلسلة ${n}`,
waveCompleteTitle: 'اكتملت الموجة!',
waveCompleteSub: (done, total, xp) => `تم دمج ${done}/${total} حزمة · +${xp} XP`,
phase: {
launch: 'إطلاق',
plan: 'تخطيط',
build: 'بناء',
verify: 'تحقق',
shipped: 'مكتمل'
},
badges: {
first_wave: { label: 'الموجة الأولى', proof: 'أكمل أول حزمة عمل في السرب' },
cache_master: { label: 'خبير الكاش', proof: 'وصل إلى نسبة إصابة كاش 80% أو أكثر' },
yield_saver: { label: 'موفّر التوكنات', proof: 'وفّر 25 ألف توكن أو أكثر عبر الملخصات المضغوطة' },
clean_sweep: { label: 'اجتياز نظيف', proof: 'أكمل التشغيل بدون أخطاء أو تعارضات' },
pyramid_commander: { label: 'قائد الهرم', proof: 'أدار سرباً هرمياً بأكثر من 12 عاملاً' },
streak_flame: { label: 'سلسلة مشتعلة', proof: 'وصل إلى 5 إكمالات متتالية نظيفة' },
conflict_resolver: { label: 'دمج بلا تعارض', proof: 'دمج تشغيل Git Worktree بدون أي تعارض' },
resilient_recovery: { label: 'ناجي القاطع', proof: 'حافظ على العمل المكتمل رغم توقف المزوّد' }
}
},
cmd: {
toggle: 'إظهار أو إخفاء لوحة سرب هيرميس',
keywords: 'سرب لوحة عمال هرم مسار كاش شخصية مكافآت'
},
settings: {
title: 'سرب هيرميس',
subtitle: 'تنسيق وكلاء متعددين بدون إعداد مسبق ومبني على hermes_sdk.',
ceilingNote: 'سقف التوازي M موروث مباشرة من إعداد Hermes delegation.max_concurrent_children (مصدر واحد للحقيقة).',
displayTitle: 'عرض الشخصيات والمكافآت',
displayDesc: 'يتحكم في شخصيات 64x64 البكسلية، وحركات WAAPI، وإشعارات الفروقات، ونقاط الخبرة، والشارات. يُحفظ محلياً عبر ctx.storage.'
}
}
const isRtlLocale = locale => String(locale || '').trim().toLowerCase().startsWith('ar')
const resolveHostLocale = explicitLocale => {
const explicit = String(explicitLocale || '').trim().toLowerCase()
if (explicit) return explicit
if (typeof document !== 'undefined' && document.documentElement) {
const lang = String(document.documentElement.lang || '').trim().toLowerCase()
if (lang) return lang
if (String(document.documentElement.dir || '').trim().toLowerCase() === 'rtl') return 'ar'
}
return 'en'
}
const useSwarmLocale = () => {
const hostI18n = SdkNs && typeof SdkNs.useI18n === 'function' ? SdkNs.useI18n() : null
const locale = resolveHostLocale(hostI18n && hostI18n.locale)
const isRtl = isRtlLocale(locale)
return { locale, isRtl, dir: isRtl ? 'rtl' : 'ltr' }
}
const lookupKey = (bundle, key) =>
String(key || '')
.split('.')
.reduce((acc, part) => (acc && typeof acc === 'object' ? acc[part] : undefined), bundle)
const translateFromBundle = (bundle, key, ...args) => {
const val = lookupKey(bundle, key)
if (typeof val === 'function') return String(val(...args))
if (typeof val === 'string') return val
return ''
}
const fallbackTranslate = (key, ...args) =>
translateFromBundle(EN, key, ...args) || String(key || '')
const useSwarmText = () => {
const { locale } = useSwarmLocale()
const localBundle = isRtlLocale(locale) ? AR : EN
const sdkT = SdkNs && typeof SdkNs.usePluginI18n === 'function' ? SdkNs.usePluginI18n(ID) : null
return useCallback(
(key, ...args) => {
if (typeof sdkT === 'function') {
try {
const out = sdkT(key, ...args)
if (out && out !== key) return out
} catch {
}
}
return translateFromBundle(localBundle, key, ...args) || fallbackTranslate(key, ...args)
},
[localBundle, sdkT]
)
}
const SWARM_QUERY_KEY_PREFIX = 'hermes-swarm:state'
const resolveSessionKey = () => {
try {
if (SdkNs && SdkNs.host && SdkNs.host.state) {
const stored =
SdkNs.host.state.focusedStoredSessionId &&
typeof SdkNs.host.state.focusedStoredSessionId.get === 'function'
? SdkNs.host.state.focusedStoredSessionId.get()
: ''
const focused =
SdkNs.host.state.focusedSessionId &&
typeof SdkNs.host.state.focusedSessionId.get === 'function'
? SdkNs.host.state.focusedSessionId.get()
: ''
return String(stored || focused || '').trim()
}
} catch {
}
return ''
}
const useActiveSessionKey = () => {
const composer =
SdkNs && typeof SdkNs.useComposerSession === 'function' ? SdkNs.useComposerSession() : null
const fromComposer =
composer && (composer.storedSessionId || composer.sessionId)
? String(composer.storedSessionId || composer.sessionId).trim()
: ''
return fromComposer || resolveSessionKey()
}
const fetchSwarmState = async (ctx, sessionKey) => {
if (!ctx || typeof ctx.rest !== 'function') return { no_room: true }
const suffix = sessionKey ? `/state?session_id=${encodeURIComponent(sessionKey)}` : '/state'
try {
const res = await ctx.rest(suffix)
return res && typeof res === 'object' ? res : { no_room: true }
} catch (err) {
const status = Number((err && (err.status || err.statusCode)) || 0)
if (status === 404 || status === 204) return { no_room: true }
throw err
}
}
const useSwarmState = (ctx, sessionKey) => {
const queryKey = useMemo(
() => [SWARM_QUERY_KEY_PREFIX, sessionKey || 'active'],
[sessionKey]
)
const query =
SdkNs && typeof SdkNs.useQuery === 'function'
? SdkNs.useQuery({
queryKey,
enabled: Boolean(ctx && typeof ctx.rest === 'function'),
queryFn: () => fetchSwarmState(ctx, sessionKey),
refetchInterval: q => {
const raw = q && q.state ? q.state.data : null
if (!raw || raw.no_room) return 10000
const st = String((raw.run && raw.run.status) || '').toLowerCase()
return st === 'running' || st === 'paused' ? 3000 : 12000
}
})
: { data: null, isError: false, isLoading: false, refetch: () => {} }
const state = useMemo(() => normalizeSwarmState(query && query.data), [query && query.data])
return {
state,
isLoading: Boolean(query && query.isLoading),
isError: Boolean(query && query.isError),
refetch: query && typeof query.refetch === 'function' ? query.refetch : () => {}
}
}
const extractControlError = errOrRes => {
if (!errOrRes) return 'Control request failed'
const tryErrorPage = input => {
if (!SdkNs || typeof SdkNs.errorPageText !== 'function' || !input) return null
try {
return SdkNs.errorPageText(input) || null
} catch {
return null
}
}
if (typeof errOrRes === 'string') return tryErrorPage(errOrRes) || errOrRes
const pageFromErr = tryErrorPage(errOrRes)
if (pageFromErr) return pageFromErr
const status = Number(errOrRes.status || errOrRes.statusCode || 0)
const detail =
errOrRes.detail ||
errOrRes.error ||
(errOrRes.body && (errOrRes.body.detail || errOrRes.body.error)) ||
(errOrRes.data && (errOrRes.data.detail || errOrRes.data.error)) ||
errOrRes.message ||
''
if (typeof detail === 'string') {
const pageFromDetail = tryErrorPage(status >= 400 ? `${status}: ${detail}` : detail)
if (pageFromDetail) return pageFromDetail
}
if (detail && status >= 400) return `HTTP ${status}: ${detail}`
if (detail) return String(detail)
if (status >= 400) return `Control request failed (HTTP ${status})`
return 'Control request failed'
}
const sendSwarmControl = async (ctx, action, runId, sessionId, extra = null) => {
if (!ctx || typeof ctx.rest !== 'function') {
return { ok: false, status: 0, error: 'Dashboard REST client unavailable' }
}
const payload = {
action,
run_id: runId || undefined,
session_id: sessionId || undefined
}
if (extra && typeof extra === 'object') {
if (Array.isArray(extra.itemIds) && extra.itemIds.length > 0) payload.item_ids = extra.itemIds
if (extra.note) payload.note = String(extra.note)
}
try {
const res = await ctx.rest('/control', {
method: 'POST',
body: payload
})
const status = Number((res && (res.status || res.statusCode)) || 0)
if (status >= 400 || (res && res.ok === false)) {
return { ok: false, status: status || 400, error: extractControlError(res), data: res }
}
if (SdkNs && SdkNs.queryClient && typeof SdkNs.queryClient.invalidateQueries === 'function') {
SdkNs.queryClient.invalidateQueries({ queryKey: [SWARM_QUERY_KEY_PREFIX] })
}
return { ok: true, status: status || 200, data: res }
} catch (err) {
const status = Number((err && (err.status || err.statusCode)) || 0)
return { ok: false, status, error: extractControlError(err) }
}
}
const fetchSwarmRuns = async (ctx, limit = 15, sessionId = '') => {
if (!ctx || typeof ctx.rest !== 'function') return []
const qs = [`limit=${encodeURIComponent(String(limit))}`]
if (sessionId) qs.push(`session_id=${encodeURIComponent(sessionId)}`)
try {
const res = await ctx.rest(`/runs?${qs.join('&')}`)
return res && Array.isArray(res.runs) ? res.runs : []
} catch {
return []
}
}
const fetchSwarmArtifact = async (ctx, runId, kind = 'handover', workerId = '') => {
if (!ctx || typeof ctx.rest !== 'function' || !runId) return null
const qs = [`run_id=${encodeURIComponent(runId)}`, `kind=${encodeURIComponent(kind)}`]
if (workerId) qs.push(`worker_id=${encodeURIComponent(workerId)}`)
try {
const res = await ctx.rest(`/artifact?${qs.join('&')}`)
return res && res.ok ? res : null
} catch {
return null
}
}
const PX_SIZE = 64
const MASCOT_VIEWBOX = '0 0 64 64'
const MASCOT_STATES = [
'thinking',
'writing',
'reading',
'searching',
'running',
'waiting_tool',
'coordinating',
'reviewing',
'standby',
'done',
'celebrating',
'blocked'
]
const IDLE_VARIANTS = ['coffee', 'phone', 'music']
const clampByte = (v, lo, hi) => (v < lo ? lo : v > hi ? hi : v)
const rgb = (c, a) =>
a != null
? `rgba(${clampByte(Math.round(c[0]), 0, 255)},${clampByte(Math.round(c[1]), 0, 255)},${clampByte(Math.round(c[2]), 0, 255)},${a})`
: `rgb(${clampByte(Math.round(c[0]), 0, 255)},${clampByte(Math.round(c[1]), 0, 255)},${clampByte(Math.round(c[2]), 0, 255)})`
const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]
const hi = (c, t, a) => rgb(mix(c, [255, 252, 240], t), a)
const lo = (c, t, a) => rgb(mix(c, [28, 17, 44], t), a)
const CORE_INK = {
masterInk: 'rgb(28,17,44)',
softLineInk: 'rgba(50,32,74,0.62)',
pupilInk: 'rgb(24,16,44)',
sclera: 'rgb(253,251,255)',
scleraShade: 'rgb(212,216,238)',
specPure: 'rgb(255,255,255)',
specWarm: 'rgb(255,250,236)',
mouthLine: 'rgb(148,66,90)',
mouthInner: 'rgb(212,92,120)',
mouthTongue: 'rgb(246,142,164)'
}
const WS = {
ink: CORE_INK.masterInk,
softInk: CORE_INK.softLineInk,
deskTop: 'rgb(22,25,40)',
deskRim: 'rgb(42,48,74)',
deskEdge: 'rgb(13,15,26)',
deskMat: 'rgb(30,35,56)',
deskMatRim: 'rgb(52,60,92)',
bezelDark: 'rgb(26,30,48)',
bezelMid: 'rgb(48,56,86)',
bezelHi: 'rgb(88,100,142)',
bezelRim: 'rgb(122,138,178)',
screenVoid: 'rgb(14,18,32)',
screenDeep: 'rgb(20,26,46)',
keyChassis: 'rgb(32,38,60)',
keyChassisHi: 'rgb(58,68,102)',
keyCap: 'rgb(76,88,124)',
keyCapHi: 'rgb(118,132,174)',
keyCapShade: 'rgb(44,52,80)',
mouseBody: 'rgb(60,70,102)',
mouseShade: 'rgb(38,44,68)',
mouseHi: 'rgb(112,126,170)',
shirtWhite: 'rgb(246,248,255)',
shirtShade: 'rgb(210,218,240)',
goldBright: 'rgb(255,218,104)',
goldMid: 'rgb(242,182,66)',
goldShade: 'rgb(192,132,42)',
emerald: 'rgb(64,226,156)',
emeraldHi: 'rgb(164,252,214)',
emeraldDark: 'rgb(34,154,108)',
amber: 'rgb(250,176,56)',
amberHi: 'rgb(255,230,148)',
coral: 'rgb(246,88,108)',
coralDark: 'rgb(168,42,64)',
cyanSoft: 'rgb(114,230,255)',
cyanDeep: 'rgb(46,136,184)',
violetSoft: 'rgb(194,148,255)',
violetDeep: 'rgb(112,72,186)',
whitePure: 'rgb(255,255,255)',
whiteSoft: 'rgb(232,240,255)',
ceramicHi: 'rgb(254,254,255)',
ceramicMug: 'rgb(244,244,252)',
ceramicShade: 'rgb(192,198,224)',
coffeeRich: 'rgb(104,60,44)',
coffeeCrema: 'rgb(168,112,78)',
steamHi: 'rgba(244,250,255,0.82)',
steamSoft: 'rgba(210,232,255,0.46)',
phoneShell: 'rgb(40,44,70)',
phoneRim: 'rgb(96,108,148)',
phoneScreen: 'rgb(218,240,255)',
phonePink: 'rgb(252,172,214)',
phoneMint: 'rgb(142,242,208)',
phoneLav: 'rgb(196,174,255)',
phoneGlow: 'rgba(182,226,255,0.34)',
phoneGlowSoft: 'rgba(222,196,255,0.18)',
sweatHi: 'rgb(236,252,255)',
sweatMid: 'rgb(116,208,255)',
sweatDeep: 'rgb(56,128,214)',
loupeRim: 'rgb(172,188,218)',
loupeShade: 'rgb(88,100,136)',
loupeWood: 'rgb(122,74,56)',
cardBgTop: 'rgb(22,20,38)',
cardBgMid: 'rgb(17,19,33)',
wallShelf: 'rgb(34,36,58)'
}
const mkSkin = (label, a, b, c, d, e, f, g, k) => ({
label,
highlight: `rgb(${a})`,
base: `rgb(${b})`,
softShade: `rgb(${c})`,
deepContour: `rgb(${d})`,
blush: `rgb(${e})`,
blushWarm: `rgb(${f})`,
selOut: `rgb(${g})`,
freckle: `rgb(${k})`
})
const SKIN_TONES = {
porcelain: mkSkin('Porcelain Ivory', '255,248,243', '255,236,226', '240,200,192', '214,156,158', '253,196,202', '251,164,180', '68,38,62', '220,174,172'),
warm_peach: mkSkin('Warm Studio Peach', '255,244,232', '252,224,204', '236,184,162', '206,136,124', '250,184,178', '246,152,158', '76,38,52', '214,156,142'),
golden_honey: mkSkin('Golden Sunlit Honey', '252,232,202', '242,202,158', '220,162,118', '184,116,84', '243,170,142', '239,140,124', '78,38,44', '192,134,104'),
olive_tan: mkSkin('Warm Olive Tan', '242,218,188', '222,186,144', '192,146,110', '154,102,78', '223,154,132', '219,128,118', '72,38,44', '168,122,94'),
caramel_bronze: mkSkin('Warm Caramel Bronze', '224,180,144', '196,142,102', '162,102,74', '122,66,54', '204,122,108', '202,102,102', '62,28,38', '138,84,66'),
deep_espresso: mkSkin('Luminous Deep Espresso', '168,118,90', '128,80,58', '96,52,44', '64,32,36', '154,78,80', '172,72,86', '40,18,28', '96,54,48')
}
const mkHair = (s, hiC, b, sh, ds, so) => ({
shineBand: `rgb(${s})`,
highlight: `rgb(${hiC})`,
base: `rgb(${b})`,
shadow: `rgb(${sh})`,
deepShadow: `rgb(${ds})`,
selOut: `rgb(${so})`
})
const HAIR_RAMPS = {
midnight_indigo: mkHair('142,162,244', '92,102,178', '56,58,116', '38,34,78', '26,20,54', '18,12,38'),
royal_gold: mkHair('255,246,188', '255,222,126', '242,188,82', '202,134,54', '146,84,44', '92,46,34'),
orchid_violet: mkHair('242,228,255', '218,194,252', '178,136,238', '126,84,196', '82,48,144', '48,26,92'),
electric_cyan: mkHair('214,252,255', '142,234,255', '74,196,238', '44,136,194', '28,88,146', '18,52,98'),
sakura_rose: mkHair('255,228,242', '254,182,216', '242,134,186', '198,84,148', '142,48,106', '86,26,68'),
mint_emerald: mkHair('220,255,240', '144,242,198', '82,214,162', '44,154,118', '28,104,88', '18,62,56'),
cobalt_blue: mkHair('208,234,255', '146,192,250', '96,144,234', '58,92,184', '38,58,132', '24,36,86'),
copper_ginger: mkHair('255,234,198', '254,194,136', '236,138,82', '184,86,56', '132,52,44', '78,28,32'),
crimson_berry: mkHair('255,214,224', '250,136,158', '224,78,108', '168,44,82', '112,26,62', '68,16,42'),
warm_chestnut: mkHair('236,198,170', '194,136,104', '144,88,66', '104,54,48', '72,32,38', '44,18,28'),
silver_frost: mkHair('252,254,255', '226,232,248', '182,192,222', '124,132,174', '82,86,132', '48,48,84'),
sunlit_amber: mkHair('255,250,206', '254,228,128', '244,192,72', '196,132,44', '142,84,36', '88,46,26'),
teal_lagoon: mkHair('214,254,250', '138,240,230', '74,202,196', '42,142,146', '26,92,106', '16,54,68'),
plum_ebony: mkHair('154,126,184', '104,76,136', '66,44,94', '44,28,68', '30,18,50', '20,10,36')
}
const mkRole = (hairstyle, hairRamp, wardrobe, outfitRgb, accentRgb, jewelRgb, accessory, skinTone, faceStyle, alias = '') => ({
hairstyle,
hairRamp,
wardrobe,
outfitRgb,
accentRgb,
jewelRgb,
accessory,
skinTone,
faceStyle,
alias
})
const ROLE_PERSONAS = {
coordinator: mkRole('hime_cut', 'midnight_indigo', 'coord_blazer', [182, 114, 42], [255, 194, 66], [244, 78, 118], 'crown', 'porcelain', 'bright_anime', 'orchestrator'),
primary: mkRole('half_up_ribbon', 'orchid_violet', 'coord_blazer', [116, 78, 196], [186, 128, 255], [116, 236, 255], 'star_halo', 'warm_peach', 'bright_anime', 'owner|authority'),
lead: mkRole('high_ponytail', 'cobalt_blue', 'rolled_vest_shirt', [52, 118, 196], [88, 194, 255], [255, 220, 98], 'captain_star', 'golden_honey', 'lively_wink', 'supervisor|sub coordinator|pod lead'),
architect: mkRole('shoulder_waves', 'cobalt_blue', 'rolled_vest_shirt', [58, 86, 178], [104, 164, 255], [255, 212, 108], 'thin_glasses', 'olive_tan', 'cool_sharp', '(?<!release )manager'),
strategist: mkRole('side_braid', 'orchid_violet', 'tactical_trench', [92, 62, 168], [164, 120, 252], [252, 206, 94], 'chess_pin', 'caramel_bronze', 'cool_sharp', 'strategy'),
planner: mkRole('wavy_bob', 'copper_ginger', 'cozy_cardigan', [212, 108, 68], [255, 152, 92], [255, 238, 142], 'dual_clips', 'warm_peach', 'cozy_gentle', 'plan|roadmap|pm'),
coder: mkRole('twin_tails', 'electric_cyan', 'cyber_hoodie', [38, 134, 192], [52, 214, 255], [164, 255, 250], 'code_clip', 'porcelain', 'lively_wink', 'builder|developer|engineer|worker'),
designer: mkRole('studio_bun', 'sakura_rose', 'knit_beret_sweater', [206, 74, 142], [255, 118, 196], [255, 226, 132], 'beret_stylus', 'golden_honey', 'bright_anime', 'design\\w*|ui|ux(?! critic)|pixel|artist'),
documenter: mkRole('side_braid', 'silver_frost', 'cozy_cardigan', [122, 92, 182], [182, 146, 252], [248, 234, 196], 'quill_pin', 'deep_espresso', 'cozy_gentle', 'docs?|readme|writer'),
verifier: mkRole('wavy_bob', 'mint_emerald', 'rolled_vest_shirt', [42, 150, 112], [68, 228, 156], [244, 255, 206], 'check_glasses', 'warm_peach', 'cool_sharp', 'verify|tester|qa|review\\w*|fact checker'),
auditor: mkRole('wavy_bob', 'silver_frost', 'tactical_trench', [74, 84, 148], [134, 150, 252], [252, 196, 94], 'rect_glasses', 'olive_tan', 'cool_sharp', 'audit|forensics|inspector|skeptic|a11y'),
breaker: mkRole('wolf_cut', 'crimson_berry', 'street_bomber', [184, 42, 68], [255, 76, 98], [255, 196, 86], 'cyber_horns', 'caramel_bronze', 'lively_wink', 'fuzzer|red team|adversarial'),
debugger: mkRole('pixie_ahoge', 'mint_emerald', 'ops_tech_vest', [92, 152, 44], [148, 236, 74], [255, 204, 82], 'loupe_clip', 'porcelain', 'cool_sharp', 'debug\\w*|triage|bisect|bug'),
security: mkRole('wolf_cut', 'plum_ebony', 'tactical_trench', [48, 96, 122], [82, 196, 220], [238, 78, 104], 'visor_shield', 'deep_espresso', 'cool_sharp', 'sec|infosec|appsec|secops|guard'),
perf: mkRole('pixie_ahoge', 'sunlit_amber', 'street_bomber', [196, 142, 28], [255, 220, 62], [116, 246, 255], 'bolt_pins', 'golden_honey', 'lively_wink', 'performance|bench\\w*|profil\\w*|optim\\w*'),
devops: mkRole('studio_bun', 'teal_lagoon', 'ops_tech_vest', [42, 114, 134], [68, 192, 212], [248, 146, 62], 'aviator_goggles', 'olive_tan', 'bright_anime', 'sre|infra|ci|cd|deploy\\w*|release'),
researcher: mkRole('half_up_ribbon', 'teal_lagoon', 'lab_turtleneck', [44, 144, 138], [76, 230, 220], [255, 226, 128], 'scholar_glasses', 'porcelain', 'cozy_gentle', 'research\\w*|investigator|scout|explorer'),
librarian: mkRole('studio_bun', 'warm_chestnut', 'cozy_cardigan', [142, 78, 134], [218, 134, 202], [244, 214, 132], 'round_glasses', 'caramel_bronze', 'cozy_gentle', 'curator|archivist'),
briefer: mkRole('wavy_bob', 'electric_cyan', 'coord_blazer', [58, 126, 188], [104, 204, 255], [255, 220, 124], 'comms_ear', 'warm_peach', 'bright_anime', 'brief'),
analyst: mkRole('shoulder_waves', 'midnight_indigo', 'lab_turtleneck', [46, 122, 176], [86, 204, 255], [255, 218, 96], 'hud_glasses', 'deep_espresso', 'cool_sharp', 'analytics|data|metrics'),
secretary: mkRole('half_up_ribbon', 'sakura_rose', 'cozy_cardigan', [192, 82, 138], [248, 138, 196], [255, 236, 188], 'satin_bow', 'porcelain', 'cozy_gentle', 'scribe|minutes'),
chore: mkRole('pixie_ahoge', 'warm_chestnut', 'studio_tee_phones', [62, 152, 102], [106, 228, 148], [255, 242, 138], 'leaf_pin', 'golden_honey', 'cozy_gentle', 'janitor|hygiene|cleanup|steward'),
editor: mkRole('shoulder_waves', 'crimson_berry', 'knit_beret_sweater', [156, 56, 98], [232, 106, 152], [255, 206, 94], 'pen_accent', 'olive_tan', 'cool_sharp', 'edit\\w*|copywriter|copy|proofread\\w*'),
critic: mkRole('hime_cut', 'plum_ebony', 'tactical_trench', [178, 52, 74], [248, 104, 124], [236, 244, 255], 'cat_glasses', 'warm_peach', 'cool_sharp', 'critique|ux critic'),
synthesizer: mkRole('twin_tails', 'orchid_violet', 'studio_tee_phones', [138, 74, 194], [196, 118, 255], [108, 238, 242], 'prism_rings', 'deep_espresso', 'bright_anime', 'synth\\w*|distill\\w*|summar\\w*'),
refinery: mkRole('high_ponytail', 'copper_ginger', 'ops_tech_vest', [192, 98, 44], [255, 148, 62], [116, 238, 255], 'foundry_goggles', 'caramel_bronze', 'lively_wink', 'merge|integrat\\w*')
}
const CODER_PERSONAS = [
{ id: 'coder_0_cyan_twin', ...mkRole('twin_tails', 'electric_cyan', 'cyber_hoodie', [38, 134, 192], [52, 214, 255], [164, 255, 250], 'code_clip', 'porcelain', 'lively_wink') },
{ id: 'coder_1_chestnut_ponytail', ...mkRole('high_ponytail', 'warm_chestnut', 'street_bomber', [68, 118, 176], [96, 204, 255], [255, 210, 96], 'dual_clips', 'caramel_bronze', 'bright_anime') },
{ id: 'coder_2_indigo_wolf', ...mkRole('wolf_cut', 'midnight_indigo', 'ops_tech_vest', [52, 92, 158], [78, 224, 218], [255, 176, 92], 'thin_glasses', 'olive_tan', 'cool_sharp') },
{ id: 'coder_3_ginger_pixie', ...mkRole('pixie_ahoge', 'copper_ginger', 'studio_tee_phones', [48, 144, 132], [116, 240, 186], [255, 222, 108], 'comms_ear', 'warm_peach', 'cozy_gentle') },
{ id: 'coder_4_ebony_bun', ...mkRole('studio_bun', 'plum_ebony', 'rolled_vest_shirt', [72, 94, 174], [132, 188, 255], [255, 204, 116], 'hud_glasses', 'deep_espresso', 'cool_sharp') },
{ id: 'coder_5_silver_bob', ...mkRole('wavy_bob', 'silver_frost', 'cozy_cardigan', [56, 128, 162], [108, 226, 255], [248, 144, 196], 'round_glasses', 'golden_honey', 'cozy_gentle') },
{ id: 'coder_6_teal_waves', ...mkRole('shoulder_waves', 'teal_lagoon', 'tactical_trench', [42, 108, 148], [84, 234, 214], [255, 214, 96], 'visor_shield', 'warm_peach', 'bright_anime') },
{ id: 'coder_7_violet_braid', ...mkRole('side_braid', 'orchid_violet', 'knit_beret_sweater', [86, 74, 172], [174, 142, 255], [114, 236, 255], 'bolt_pins', 'deep_espresso', 'lively_wink') }
]
const CODER_SLOT_HINTS = {
backend: 1,
engine: 2,
'frontend-core': 0,
'frontend-panels': 3,
bootstrap: 4,
cli: 5,
api: 6,
ui: 7
}
const MASCOT_ROLES = Object.keys(ROLE_PERSONAS)
const ROLE_MATCHERS = MASCOT_ROLES.filter(r => ROLE_PERSONAS[r].alias).map(r => [
r,
new RegExp(`\\b(${r === 'coordinator' ? '(?<!sub )coordinator' : r}|${ROLE_PERSONAS[r].alias})\\b`)
])
const hashSeed = str => {
const s = String(str || 'hermes')
let hv = 2166136261
for (let i = 0; i < s.length; i++) {
hv ^= s.charCodeAt(i)
hv = Math.imul(hv, 16777619)
}
return hv >>> 0
}
const normalizeAvatarRole = (explicit, roleProfile, name) => {
const r = String(explicit || '')
.toLowerCase()
.trim()
.replace(/[_-]+/g, ' ')
if (ROLE_PERSONAS[r]) return r
const combined = `${r} ${roleProfile || ''} ${name || ''}`.toLowerCase().replace(/[_-]+/g, ' ')
for (const [k, re] of ROLE_MATCHERS) {
if (re.test(combined)) return k
}
return 'coder'
}
const _PERSONA_INPUT_CACHE_CAP = 512
const _PAL_CACHE_CAP = 256
const _personaByVariant = new Map()
const _personaByInput = new Map()
const _palCache = new Map()
const _lruGet = (map, key) => {
if (!map.has(key)) return undefined
const val = map.get(key)
map.delete(key)
map.set(key, val)
return val
}
const _lruSet = (map, key, val, cap) => {
if (map.has(key)) map.delete(key)
else if (map.size >= cap) {
const oldest = map.keys().next().value
if (oldest !== undefined) map.delete(oldest)
}
map.set(key, val)
return val
}
const getMemberPersona = (role = 'coder', memberName = '', sessionId = '') => {
const inputKey = `${role == null ? '' : String(role)}\u0000${memberName == null ? '' : String(memberName)}\u0000${sessionId == null ? '' : String(sessionId)}`
const cachedInput = _lruGet(_personaByInput, inputKey)
if (cachedInput) return cachedInput
const norm = normalizeAvatarRole(role, '', memberName)
const cleanName = String(memberName || '').toLowerCase().replace(/^@+/, '').trim()
const seedKey = cleanName || String(sessionId || '').trim()
let spec = ROLE_PERSONAS[norm] || ROLE_PERSONAS.coder
let variantId = norm
if (norm === 'coder' && seedKey && seedKey !== 'coder') {
const hinted = CODER_SLOT_HINTS[cleanName]
const idx = hinted !== undefined ? hinted : hashSeed(seedKey) % CODER_PERSONAS.length
spec = CODER_PERSONAS[idx]
variantId = spec.id
}
let persona = _personaByVariant.get(variantId)
if (!persona) {
const skin = SKIN_TONES[spec.skinTone] || SKIN_TONES.porcelain
const hair = HAIR_RAMPS[spec.hairRamp] || HAIR_RAMPS.electric_cyan
const wardrobe = spec.wardrobe
const outfit = rgb(spec.outfitRgb)
const outfitHi = hi(spec.outfitRgb, 0.3)
const outfitLo = lo(spec.outfitRgb, 0.34)
const outfitDeep = lo(spec.outfitRgb, 0.54)
const sleeve =
wardrobe === 'lab_turtleneck' || wardrobe === 'rolled_vest_shirt'
? WS.shirtWhite
: wardrobe === 'ops_tech_vest'
? rgb(spec.accentRgb)
: wardrobe === 'street_bomber'
? outfitDeep
: outfit
const cuff =
wardrobe === 'lab_turtleneck' || wardrobe === 'rolled_vest_shirt'
? WS.shirtShade
: wardrobe === 'ops_tech_vest'
? hi(spec.accentRgb, 0.35)
: outfitHi
persona = Object.freeze({
role: norm,
variantId,
hairstyle: spec.hairstyle,
hairRamp: spec.hairRamp,
wardrobe,
accessory: spec.accessory,
skinTone: spec.skinTone,
faceStyle: spec.faceStyle,
skin,
hair,
wardrobeRamp: Object.freeze({ base: outfit, hi: outfitHi, lo: outfitLo, deep: outfitDeep, sleeve, cuff }),
outfitRgb: spec.outfitRgb,
accentRgb: spec.accentRgb,
jewelRgb: spec.jewelRgb
})
_personaByVariant.set(variantId, persona)
}
return _lruSet(_personaByInput, inputKey, persona, _PERSONA_INPUT_CACHE_CAP)
}
const getAvatarPalette = (role = 'coder', memberNameOrPersona = '', sessionId = '') => {
const persona =
memberNameOrPersona && typeof memberNameOrPersona === 'object' && memberNameOrPersona.skin && memberNameOrPersona.hair
? memberNameOrPersona
: getMemberPersona(role, typeof memberNameOrPersona === 'string' ? memberNameOrPersona : '', sessionId)
const variantKey = persona.variantId || persona.role || 'coder'
const cached = _lruGet(_palCache, variantKey)
if (cached && _personaByVariant.get(variantKey) === persona) return cached
const { outfitRgb, accentRgb, jewelRgb, skin, hair, wardrobeRamp } = persona
const pal = Object.freeze({
bg: rgb(accentRgb, 0.15),
bd: rgb(accentRgb, 0.42),
aura: rgb(accentRgb, 0.3),
fg: rgb(accentRgb),
skin,
hair,
wardrobe: wardrobeRamp,
outfit: wardrobeRamp.base,
outfitHi: wardrobeRamp.hi,
outfitLo: wardrobeRamp.lo,
outfitDeep: wardrobeRamp.deep,
sleeve: wardrobeRamp.sleeve,
cuff: wardrobeRamp.cuff,
accent: rgb(accentRgb),
accentHi: hi(accentRgb, 0.48),
accentSoft: rgb(accentRgb, 0.22),
accentGlow: rgb(accentRgb, 0.44),
accentLo: lo(accentRgb, 0.34),
eyeTop: lo(accentRgb, 0.5),
eyeMid: rgb(accentRgb),
eyeBot: hi(accentRgb, 0.64),
eyeRim: lo(accentRgb, 0.68),
jewel: rgb(jewelRgb),
jewelHi: hi(jewelRgb, 0.56),
jewelLo: lo(jewelRgb, 0.36)
})
return _lruSet(_palCache, variantKey, pal, _PAL_CACHE_CAP)
}
const resolveIdleVariant = (seed = '', role = 'coder', explicit = '') => {
const ex = String(explicit || '').toLowerCase().trim()
if (IDLE_VARIANTS.includes(ex)) return ex
return IDLE_VARIANTS[hashSeed(`${role}:${seed}`) % IDLE_VARIANTS.length]
}
const resolveMascotReaction = ({ reaction = '', state = '', activityKind = '', breakerCategory = '' } = {}) => {
const combined = `${reaction} ${breakerCategory} ${state} ${activityKind}`.toLowerCase()
if (
combined.includes('402') ||
combined.includes('401') ||
combined.includes('403') ||
combined.includes('billing') ||
combined.includes('quota')
) {
return '402'
}
if (
combined.includes('429') ||
combined.includes('529') ||
combined.includes('rate') ||
combined.includes('transient') ||
combined.includes('capacity')
) {
return '429'
}
if (combined.includes('conflict') || combined.includes('merge')) {
return 'conflict'
}
if (combined.includes('error') || combined.includes('failed') || combined.includes('refused')) {
return 'error'
}
return ''
}
const resolveAvatarAnimState = ({ state = '', phase = '', activityKind = '', role = '', retired = false, reaction = '' } = {}) => {
if (retired) return 'done'
const st = String(state || '').toLowerCase().trim()
const ph = String(phase || '').toLowerCase().trim()
const ak = String(activityKind || '').toLowerCase().trim()
if (ak === 'celebrating' || st === 'celebrating' || ph === 'celebrating') return 'celebrating'
if (resolveMascotReaction({ reaction, state: st, activityKind: ak })) return 'blocked'
if (['done', 'dormant', 'completed', 'integrated', 'retired', 'departed', 'closed', 'shipped'].includes(st) || ak === 'done') return 'done'
if (['blocked', 'failed', 'error', 'refused', 'waiting_escalation', 'attention'].includes(st) || ak === 'blocked') return 'blocked'
if (MASCOT_STATES.includes(ak)) return ak
if (MASCOT_STATES.includes(st)) return st
if (ak === 'think' || ph === 'thinking' || ph === 'reasoning') return 'thinking'
if (ak === 'edit' || ak === 'write' || ph === 'streaming') return 'writing'
if (ak === 'read') return 'reading'
if (ak === 'search') return 'searching'
if (ak === 'run' || ak === 'tool' || ph === 'tool_running') return 'running'
if (ak === 'coord' || ak === 'coordinate') return 'coordinating'
if (ak === 'review' || st === 'review') return 'reviewing'
if (ak === 'wait' || ph === 'awaiting_tool' || st === 'paused') return 'waiting_tool'
if (['active', 'working', 'running', 'dispatched'].includes(st)) {
const r = normalizeAvatarRole(role)
if (r === 'coordinator' || r === 'lead' || r === 'primary') return 'coordinating'
if (r === 'verifier' || r === 'auditor' || r === 'critic') return 'reviewing'
if (r === 'researcher' || r === 'analyst' || r === 'librarian') return 'searching'
if (r === 'planner' || r === 'architect' || r === 'strategist') return 'thinking'
if (r === 'debugger' || r === 'devops' || r === 'perf') return 'running'
return 'writing'
}
if (['idle', 'waiting', 'parked', 'standby', 'queued', 'pending', 'stopped'].includes(st)) return 'standby'
return 'standby'
}
const parseRgbTuple = (str, fallback = [96, 196, 255]) => {
if (Array.isArray(str) && str.length >= 3) return [str[0] | 0, str[1] | 0, str[2] | 0]
const m = String(str || '').match(/rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i)
if (!m) return fallback
return [+m[1], +m[2], +m[3]]
}
const STATE_EXPR = {
thinking: { eyes: 'open', gaze: [1, 0], brow: 'curious', mouth: 'curious', blush: 'soft' },
writing: { eyes: 'open', gaze: [-1, 0], brow: 'focused', mouth: 'focused', blush: 'soft' },
reading: { eyes: 'open', gaze: [-1, 0], brow: 'curious', mouth: 'focused', blush: 'soft' },
searching: { eyes: 'open', gaze: [-1, 0], brow: 'focused', mouth: 'curious', blush: 'soft' },
running: { eyes: 'open', gaze: [-1, 0], brow: 'focused', mouth: 'cheerful', blush: 'soft' },
waiting_tool: { eyes: 'open', gaze: [0, 0], brow: 'cheerful', mouth: 'sipping', blush: 'soft' },
coordinating: { eyes: 'open', gaze: [0, 0], brow: 'cheerful', mouth: 'cheerful', blush: 'warm' },
reviewing: { eyes: 'squint', gaze: [-1, 0], brow: 'skeptical', mouth: 'reviewing', blush: 'soft' },
standby: { eyes: 'open', gaze: [0, 0], brow: 'cheerful', mouth: 'cheerful', blush: 'soft' },
done: { eyes: 'happy', gaze: [0, 0], brow: 'triumphant', mouth: 'triumphant', blush: 'warm' },
celebrating: { eyes: 'happy', gaze: [0, 0], brow: 'triumphant', mouth: 'triumphant', blush: 'warm' },
blocked: { eyes: 'wide', gaze: [0, 0], brow: 'alert', mouth: 'surprised', blush: 'soft' }
}
const MASCOT_SPRITES = {
ch_01: ['oddddo', 'osddso', 'osppso', 'opppso', 'opppso', '.pppp.'],
ch_02: ['soo.', 'pdpo', 'pspo', 'pdpo', 'soo.'],
ch_03: ['O....O', '.OOOO.'],
ch_04: ['O.....OO', '.OOOOO..'],
ch_05: ['..OO..', '.O..O.', 'O....O'],
ch_06: ['..OOO..', '.O...O.', 'O.....O'],
ch_07: ['OOOOOO', 'W1PBTW', '.WBBW.'],
ch_08: ['OOOOOOO.', 'WW1PBMWO', '.WWBBW..'],
ch_09: ['..OO..', '.OWWO.', 'OW1PWO', 'OWMPWO', 'OWBBWO', '.OWWO.', '..aa..'],
ch_10: ['..OOO..', '.OWWWO.', 'OWW1PWO', 'OWWMPWO', 'OWWBBWO', '.OWWWO.', '..aaa..'],
ch_11: ['LWWL', 'LTTL', '.LL.'],
ch_12: ['L...L', '.LLL.'],
ch_13: ['.LL.', 'L..L'],
ch_14: ['LL', 'TT'],
ch_15: ['.L.', 'LIL', '.L.'],
ch_16: ['...L', 'LLL.'],
ch_17: ['LLL'],
ch_18: ['..OO..', '.OAAO.', 'OAaaAO', 'OajaaO', '.OaaO.', '..OaaO', '...OaO'],
ch_19: ['...oooo....', '..ohhhho...', '.OahSSbbo..', 'OajabShbbo.', '.Oaaobhbbo.', '..OO.obbbho', '.....obbbho', '.....obbbho', '.....odbbho', '.....odbbho', '.....odbbbo', '.....oddbbo', '....ooddbbo', '....odddbbo', '....odddbo.', '....oDddbo.', '...ooDdbo..', '...oDDbo...', '...oDdo....', '..ooDo.....', '..ooo......'],
ch_20: ['...OO..', '..OaaO.', '.obhbo.', 'obShbo.', 'obbddo.', 'obbddo.', 'obbddo.', 'obbddo.', 'obbddo.', 'odbddo.', 'odbddo.', 'oDbddo.', 'oDbddo.', '.oDddo.', '.oDdo..', '..ooo..'],
ch_21: ['.OO.......', 'OajO......', 'OaaOo.....', '.OOobbo...', '...obhbo..', '...obShbo.', '...obbhhbo', '...obbShbo', '...obbbhbo', '...obbbhbo', '...odbbbbo', '...odbbbbo', '...odddbbo', '...oDddbbo', '...oDddbo.', '...oDDdbo.', '..ooDDbo..', '..oDDoo...', '..ooo.....'],
ch_22: ['....ooooo...O..', '..oohhhhho.OjO.', '.ohSSbbbhhOjO..', '.ohbbbbbhhjO...', 'obbbbbbddjO....', 'obbbdddddO.....', 'ojbdddddo......', 'jOoooooo.......'],
ch_23: ['oo.', 'obo', '.oo'],
ch_24: ['.oo', 'obo', 'oo.'],
ch_25: ['.ooooo.', 'ohhbddo', 'obbhbdo', 'oddbhho', 'odbhhbo', 'ohhbddo', 'obbhbdo', 'oddbhho', 'odbhhbo', 'ohhbddo', '.OaaaO.', '..OajO.', '.OaooaO', '..obbo.', '...oo..'],
ch_26: ['...ooo', '..obbo', '.obdbo', 'obddo.', '.ooDo.', '..obbo', '.obdo.', '..oo..'],
ch_27: ['ooo...', 'obbo..', 'obhbo.', '.obhbo', '.odboo', 'obhbo.', '.odbo.', '..oo..'],
ch_28: ['....oooo.', '..oohhhho', '.ohSShoo.', '.ohho....', 'obho.....', 'obbo.....', '.oo......'],
ch_29: ['obbbbdbbbbbdbbbbbbdbbbbo', 'obbb.dbbbb.dbbbbb.dbbbbo', 'obb..oobb..oobbb..oobbbo'],
ch_30: ['obbbhbbbbbbbbbhbbbbbbbbo', 'obbb..bbbbhbb..hbbbbbbbo', 'obb....oo..bb....ooobbbo', 'ob.........o.........obo'],
ch_31: ['obbo', 'obbo', 'obdo', 'obdo', '.odo', '.odo', '..oo'],
ch_32: ['obho', 'obho', 'obho', 'obbo', 'obbo', 'odbo', '.odo', '..oo'],
ch_33: ['obbhbbhbbhbbhbbhbbhbbbbo', 'obb.bb.bb..bb.bb.bb.bbbo', 'ob..o..b....b..o..b..bbo', 'o......o....o.....o...oo'],
ch_34: ['obbo', 'obdo', 'obdo', '.obo', '.odo', '..oo'],
ch_35: ['obho', 'obho', 'obbo', 'obbo', 'odbo', '.oo.'],
ch_36: ['obho', 'obbo', 'odbo', '.oo.'],
ch_37: ['obbbhbbbbdbbbhbbbbdbbbbo', 'obbb.bbb.dbbb.bbb.dbbbbo', 'obb..oob..obb..oo..obbbo', 'ob.........o.........obo'],
ch_38: ['obbo', 'obbo', 'obdo', 'obdo', 'obdo', '.odo', '.odo', '..oo'],
ch_39: ['obho', 'obho', 'obho', 'obbo', 'obbo', 'odbo', 'odbo', '.oo.'],
ch_40: ['..OOOOOOOOOOOOO..', '.OUUUUUUUUUUUUUO.', 'OUUvvvvvvvvvvvUUO', '.OOUUUUUUUUUUUOO.', '...OwwOOOOOwwO...', '...OwO.....OwO...', '...OwO.....OwO...', '...OaO.....OaO...'],
ch_41: ['O.OwwwwwwwO.O', '.OWwwOawOwwWO', '..OWwaaaawWO.', '...OwwjwwO...', '...OvwwwvO...', '....OwwwO....', '....OvwwO....', '.....OwO.....'],
ch_42: ['OvvvvvvvvvvvO', 'OAAAAAAAAAAAO', '.OvvvvvvvvvO.', '......j......', '......j......', '......j......', '......j......', '......j......'],
ch_43: ['.OOOOOOOOO.', '.OVVVVVVVO.', 'OWOVVVVVOWO', 'OWOVVVVVOWO', '.OWOVVVOWO.', '.OWOVVVOWO.', '..OOVVVOO..', '..OOVVVOO..'],
ch_44: ['.OOOOOOOOOOOOO.', 'OUUUUUUUUUUUUUO', '.OjjjjjjjjjjjO.', '..OOOOOOOOOOO..'],
ch_45: ['OaaO.......OaaO', 'OajO.......OajO', 'OaaODDDDDDDOaaO', '.OO..OOOOO..OO.'],
ch_46: ['OwwwwwwwO', '.OwwawwO.', '..OwawO..', '...OaO...', '....j....', '....u....', '....j....'],
ch_47: ['OUUODDDDDOUUO', 'OUUUDDDDDUUUO', '.OUUODDDDUUO.', '..OUUODDUUO..', '...OOjOOjOO..', '.....uOOu....'],
ch_48: ['.fffff.', 'fw....f', 'f.....f', 'f.....f', 'f.....f', '.fffff.'],
ch_49: ['.ffffff.', 'fw.....f', 'f......f', 'f......f', 'f......f', '.ffffff.'],
ch_50: ['fffffff', 'fw....f', 'f.....f', 'f.....f', '.fffff.'],
ch_51: ['ffffffff', 'fw.....f', 'f......f', 'f......f', '.ffffff.'],
ch_54: ['.....O.....', '.O..OgO..O.', 'OgO.OgO.OgO', 'OggOgggOggO', 'OggGgjgGggO', 'OGGGGGGGGGO', '.OOOOOOOOO.'],
ch_55: ['...O...', '..OjO..', '.OjJjO.', 'OjjJjjO', '.OjJjO.', '..OjO..', '...O...'],
ch_56: ['..O..', '.OjO.', 'OjjjO', '.OjO.', 'O...O'],
ch_57: ['O.O.O', 'OjOjO', 'OjjjO', 'OaaaO', '.OOO.'],
ch_58: ['OAAAAAO', 'ODjDjDO', 'OAAAAAO'],
ch_59: ['......O.......', '...OOOOOOO....', '.OOuuuuuuOO...', 'OuuUuuuuuuuO..', 'OuuuuuuuuuuOO.', '.OOOOOOOOOO...'],
ch_60: ['...OO', '..Ojj', '.OjaO', 'OjaO.', 'OO...'],
ch_61: ['.OOO.', 'OeeeO', 'OeweO', 'OeeeO', '.OOO.'],
ch_62: ['.OO.', 'OaaO', 'OjaO', '.OaO', '..OO'],
ch_63: ['.OO.', 'OaaO', 'OajO', 'OaO.', 'OO..'],
ch_64: ['.OOO.', 'OjlJO', 'OlllO', 'OjjjO', '.OOO.'],
ch_65: ['OOO', 'OjO', '.O.'],
ch_66: ['..OO', '.OjO', 'OjjO', '.OjO', 'OO..'],
ch_67: ['.OO', 'OAO', '.O.'],
ch_68: ['.OOOOO...OOOOO.', 'ODwjjDO.ODwjjDO', 'ODjjjDODODjjjDO', 'ODjjjDO.ODjjjDO', '.OOOOO...OOOOO.'],
ch_69: ['.......OO', '......ODAO', '.....R.OO', 'cRRRR....'],
ch_70: ['OO..OO', 'OaOOaO', 'OajjaO', 'OAOOAO', 'OO..OO'],
ch_71: ['..OOO', '.OAAO', 'OjAO.', '.OO..'],
ch_72: ['...OO', '..OjO', '.OjO.', 'OjO..', 'OO...'],
ch_73: ['.O.', 'OjO', '.O.'],
ch_74: ['.O.', 'OAO', '.O.'],
ws_01: ['..oooooo..', '.oHHhshho.', 'oHHhwwhBBo', 'oHHhwwhBBo', 'oBBssssBBo', 'oBBBBBBBBo', 'oBSSSSSSBo', '.oSSSSSSo.', '..oooooo..'],
ws_02: ['..ccc..', '.c...c.', 'c..w..c', 'c.www.c', 'c..w..c', '.c...c.', '..ccc..'],
ws_03: ['g.....', '.g....', '..g...', '.g....', 'g..ggg'],
ws_04: ['rrrrrrrrr', '.rgggggr.', '..rgggr..', '...rgr...', '....r....', '...r.r...', '..r.a.r..', '.r.aaa.r.', 'rrrrrrrrr'],
ws_05: ['......aaa..', '.........a.', '...aa.....a', '.....a....a', '.aa...a....', '...a..a....', '....a......', '....a......'],
ws_06: ['....www', '..wwccw', 'wwcccw.', '..wcc..', '...w...'],
ws_07: ['........w', '.......wg', '......wg.', 'w....wg..', 'wg..wg...', '.wgwg....', '..gg.....'],
ws_08: ['.....a.....', '....aAa....', '...aAAAa...', '...aA!Aa...', '..aAA!AAa..', '..aAA!AAa..', '.aAAA!AAAa.', '.aAAAAAAAa.', 'aAAAA!AAAAa', 'aAAAAAAAAAa', 'aaaaaaaaaaa'],
ws_09: ['.oooo.', 'oHBBSo', 'oHBBSo', 'oBSSso', '.oooo.'],
ws_10: ['.oooo.', 'oSBBHo', 'oSBBHo', 'osSSBo', '.oooo.'],
ws_11: ['.oooooooo.', 'oHccccccHo', 'oHCCCCCCCo', 'oHHAAAAAao', 'oHHMMMMMso', 'oHHMMMMMso', 'oHMMMMMMso', '.oSSSSSSo.', '..oooooo..'],
ws_12: ['oo', 'oM', 'oS', 'oo'],
ws_13: ['oooo', 'oHBc', 'oHBc', 'oSsc', 'oooo'],
ws_14: ['oooo', 'cHBo', 'cSso', 'oooo'],
ws_15: ['..oo....', '..oHo...', '..oHBo..', '.oHBBSo.', '.oHBBSSo', '..oBSSo.', '...occ..'],
ws_16: ['......ooo.', '.....oAAo.', '.....oMwo.', '.....oAAo.', '......ooo.', '....oo....', '..oo......', '.cW.......'],
ws_17: ['..oo....', '.oHBo...', 'oHBBBo..', 'oHBBSSo.', '.oBSSco.', '..occo..'],
ws_18: ['..ooooo..', '.oRRRRRo.', 'oR..W..Ro', 'oR.W.g.Ro', 'oR..g..Ro', '.oRSSSRo.', '..ooMoo..', '....oMo..', '...oHBo..', '...oHSSo.', '....occ..'],
ws_19: ['.ooooooo.', 'oRWWsssRo', 'oSppwwwSo', 'oSllllwSo', 'oSmmwwwSo', 'oSppmmmSo', 'oSllwwwSo', 'oSsssssSo', 'oRBBBBBRo', '.ooooooo.'],
ws_20: ['.ooo', 'cHBo', 'cHBo', 'cSso', '.ooo'],
ws_21: ['.oooo', 'oHBBc', 'oHBSc', '.oSsc', '..ooo'],
ws_22: ['.ooooo.', 'oBAAAoo', 'oBAwAoo', 'oBAAAoo', 'oBAAAoo', 'oBAAAoo', 'oBMMMoo', '.ooooo.'],
ws_23: ['.ooooo.', 'ooAAABo', 'ooAwABo', 'ooAAABo', 'ooAAABo', 'ooAAABo', 'ooMMMBa', '.ooooo.'],
ws_24: ['.oo..oo.', 'oHBo.oHo', 'oHBo.oHo', 'oHBo.oHo', '.oHBoHBo', '.oHBBBBo', '.oHBBSSo', '..oBSSo.', '..occco.'],
ws_25: ['.oooo.', 'oHBBBo', 'oHBBSo', '.oSSco', '..occo'],
ws_26: ['.o.o.o.', 'oHBHBBo', 'oHBBBSo', '.oBSSco', '..occo.'],
ws_27: ['.o.o.o.', 'oBBHBHo', 'oSBBBHo', 'ocSSBo.', '.occo..'],
ws_28: ['...g...', '.g.G.g.', '..GwG..', 'gGw.wGg', '..GwG..', '.g.G.g.', '...g...'],
ws_29: ['.w.', 'wGw', '.w.'],
ws_30: ['.cccc..', 'cW..cc.', 'c....c.', 'c....c.', '.cccc..', '....cc.', '.....cc', '......c'],
ws_31: ['..s....s.', '.sS...sS.', '.SW...SW.', '..SS...SS', '..SW..SW.', '.sS..sS..', '.SS..SS..', '..s...s..'],
ws_32: ['.......www', '.....wwAAw', '...wwAAAAw', '.wwAAwwAA.', 'www..wAA..', '....wwA...', '....w.....'],
ws_33: ['....aaaa', '....a..a', '....a..a', '....a..a', '..wwa..a', '.waaawwa', '.waa.waa', '..aa..aa'],
ws_34: ['..jj', '..j.', '..j.', 'wjj.', 'jjj.', '.j..'],
ws_35: ['..g..', '.gwg.', 'gwWwg', '.gwg.', '..g..'],
ws_36: ['...y...', '..yWy..', '.yWWWy.', 'yWWWWWg', '.yWWWy.', '..yWy..', '...y...'],
ws_37: ['.y.', 'yWy', '.y.'],
ws_38: ['.g.', 'gWg', '.g.'],
ws_39: ['..oo..', '.oWmo.', 'oWmmdo', 'ommmDo', 'omDDDo', '.oDDo.', '..oo..'],
ws_40: ['....o....', '...oAo...', '..oAAAo..', '..oAoAo..', '.oAAoAAo.', '.oAAoAAo.', 'oAAAAAAAo', 'oAAAoAAAo', 'ooooooooo'],
sp_01: ['.aOOOa', 'OSSSSO', 'OWWWWO', '.WWWW.', '.WWWW.', '..aa..'],
sp_02: ['.aOOa.', 'OSSSSO', 'OWWWWO', 'WWWWWW', '.WWWW.', '..aa..'],
sp_03: ['.aOOOa', 'OSSSSO', 'OWWWWO', 'WWWWWW', 'WWWWWW', '.WWWW.', '..aa..'],
sp_04: ['.aOOOOO.', 'OSSSSSOO', 'OWWWWWWO', '.WWWWWW.', '.WWWWW..', '..aaa...'],
sp_05: ['.aOOOOa.', 'OSSSSSSO', 'OWWWWWWO', 'WWWWWWWO', '.SWWWWS.', '..aaa...'],
sp_06: ['.aOOOOa.', 'OSSSSSOO', 'OWWWWWWO', 'WWWWWWWW', 'SWWWWWWS', '.SSSSS..', '..aaa...'],
sp_07: ['RTTR', 'T1PT', 'TMPM', 'MBB2', '.BB.'],
sp_08: ['RTTR', 'T1PT', 'MPM2', '.BB.'],
sp_09: ['.RTTR.', 'T11PTT', 'MMPMMM', '.BBB2.'],
sp_10: ['.RTTR.', 'T11PTT', 'T11PMM', 'M3BB2M', '.BBBB.'],
sp_11: ['.RTTR.', 'T11PTT', 'T11PMM', 'MMBB2M', '.BBBB.'],
sp_12: ['.RTTR.', 'T11PTT', 'M11PMM', '.BBB2.'],
sp_13: ['......ooooooooooooooo......', '....oohhhhhhhhhhhhhhhoo....', '...ohhhbbbbbbbbbbbbbhhho...', '..ohbbSSShhSSSSShhSSSbbho..', '..obbhbbbSSbbbbbSSbbbhhbo..', '.obbbbbbbbbbbbbbbbbbbbbbbo.', '.obbbbbbbbbbbbbbbbbbbbbbbo.', '.odbbbbbbbbbbbbbbbbbbbbddo.'],
sp_14: ['O.OwwwwwwwO.O', 'OUUwOaaaOwUUO', 'OUUOwOaOwOUUO', '.OUwOaaaOwUO.', '..OUOaaaOUO..', '...OOaaaOO...', '....OaaaO....', '....OaaaO....', '.....OaO.....']
}
const createPixelGrid = (w = PX_SIZE, h = PX_SIZE) => ({ w, h, buf: new Array(w * h).fill(null) })
const createPixelGrid64 = () => createPixelGrid(64, 64)
const setPx = (g, x, y, col) => {
if (!col) return
const xi = x | 0
const yi = y | 0
if (xi < 0 || yi < 0 || xi >= g.w || yi >= g.h) return
g.buf[yi * g.w + xi] = col
}
const fillRect = (g, x0, y0, w, h, col) => {
if (!col || w <= 0 || h <= 0) return
const xs = Math.max(0, x0 | 0)
const ys = Math.max(0, y0 | 0)
const xe = Math.min(g.w, (x0 | 0) + (w | 0))
const ye = Math.min(g.h, (y0 | 0) + (h | 0))
for (let y = ys; y < ye; y++) {
const off = y * g.w
for (let x = xs; x < xe; x++) g.buf[off + x] = col
}
}
const hline = (g, x, y, w, col) => fillRect(g, x, y, w, 1, col)
const vline = (g, x, y, h, col) => fillRect(g, x, y, 1, h, col)
const drawSprite = (g, x0, y0, rows, charMap) => {
const bx = x0 | 0
const by = y0 | 0
for (let ry = 0; ry < rows.length; ry++) {
const yy = by + ry
if (yy < 0 || yy >= g.h) continue
const row = rows[ry]
const off = yy * g.w
for (let rx = 0; rx < row.length; rx++) {
const ch = row[rx]
if (ch === '.' || ch === ' ') continue
const col = charMap[ch]
if (!col) continue
const xx = bx + rx
if (xx >= 0 && xx < g.w) g.buf[off + xx] = col
}
}
}
const compileGridToPaths = (grid, colorMap = null) => {
const byColor = new Map()
const { w, h, buf } = grid
for (let y = 0; y < h; y++) {
const off = y * w
let x = 0
while (x < w) {
const raw = buf[off + x]
if (!raw) {
x++
continue
}
let end = x + 1
while (end < w && buf[off + end] === raw) end++
const fill = colorMap ? colorMap[raw] || raw : raw
if (fill) {
let segs = byColor.get(fill)
if (!segs) {
segs = []
byColor.set(fill, segs)
}
segs.push(`M${x} ${y}h${end - x}v1h-${end - x}z`)
}
x = end
}
}
const out = []
for (const [fill, segs] of byColor.entries()) out.push({ d: segs.join(''), fill })
return out
}
const makeLayer = drawFn => {
const g = createPixelGrid64()
drawFn(g)
return compileGridToPaths(g)
}
const FACE_BASE_TOP = [
'...osssssssssssssso...',
'..ospppppppppppppso..',
'.ospppppppppppppppso.',
'.opppppppppppppppppo.',
'.opppppppppppppppppo.',
'.opppppppppppppppppo.',
'.opppppppppppppppppo.',
'.opppppppppppppppppo.',
'.oppppppppppppppppso.',
'.oppppppppppppppppso.',
'.oppppppppppppppppso.',
'.oppppppppppppppppso.',
'..oppppppppppppppso..',
'..ophppppppppppppso..',
'...oppppppppppppso...'
]
const paintHeadBase = (g, persona, pal, expr) => {
const sk = persona.skin
const isSharp = persona.faceStyle === 'cool_sharp'
const isGentle = persona.faceStyle === 'cozy_gentle'
const blushCol = expr.blush === 'warm' ? sk.blushWarm : sk.blush
const neckMap = { o: sk.selOut, p: sk.base, s: sk.softShade, d: sk.deepContour }
drawSprite(g, 35, 35, MASCOT_SPRITES.ch_01, neckMap)
drawSprite(g, 46, 24, MASCOT_SPRITES.ch_02, neckMap)
const faceMap = { O: CORE_INK.masterInk, o: sk.selOut, h: sk.highlight, p: sk.base, s: sk.softShade, d: sk.deepContour }
const faceRows = [
...FACE_BASE_TOP,
isGentle ? '...osppppppppppppsso...' : '....osppppppppppppso....',
'....ospppppppppppsso....',
'.....ospppppppppsso.......',
isSharp ? '......oosppppsoo............' : '......oospppppsoo..........',
isSharp ? '........oooooo..................' : '........ooooooo................'
]
drawSprite(g, 27, 16, faceRows, faceMap)
setPx(g, 35, 28, sk.deepContour)
setPx(g, 36, 28, sk.softShade)
setPx(g, 35, 27, sk.highlight)
fillRect(g, 29, 29, 3, 1, blushCol)
fillRect(g, 30, 30, 2, 1, blushCol)
fillRect(g, 41, 29, 4, 1, blushCol)
fillRect(g, 42, 30, 2, 1, blushCol)
if (expr.blush === 'warm') {
setPx(g, 30, 29, sk.blushWarm)
setPx(g, 42, 29, sk.blushWarm)
setPx(g, 43, 29, sk.blushWarm)
}
if (persona.faceStyle === 'cozy_gentle') {
setPx(g, 29, 29, sk.freckle)
setPx(g, 31, 30, sk.freckle)
setPx(g, 42, 30, sk.freckle)
setPx(g, 44, 29, sk.freckle)
} else if (persona.faceStyle === 'cool_sharp') {
setPx(g, 43, 31, sk.selOut)
}
}
const paintEyesOpenFrame = (g, persona) => {
const isSharp = persona.faceStyle === 'cool_sharp'
const isGentle = persona.faceStyle === 'cozy_gentle'
const em = { O: CORE_INK.masterInk, a: CORE_INK.softLineInk, W: CORE_INK.sclera, S: CORE_INK.scleraShade }
const leftFrame = isSharp ? MASCOT_SPRITES.sp_01 : isGentle ? MASCOT_SPRITES.sp_02 : MASCOT_SPRITES.sp_03
const rightFrame = isSharp ? MASCOT_SPRITES.sp_04 : isGentle ? MASCOT_SPRITES.sp_05 : MASCOT_SPRITES.sp_06
const y0 = isSharp || isGentle ? 23 : 22
drawSprite(g, 29, y0, leftFrame, em)
drawSprite(g, 38, y0, rightFrame, em)
}
const paintIrisGroup = (g, persona, pal, gaze = [0, 0]) => {
const [gx, gy] = gaze
const isTall = persona.faceStyle === 'bright_anime' || persona.faceStyle === 'lively_wink'
const isSharp = persona.faceStyle === 'cool_sharp'
const isWink = persona.faceStyle === 'lively_wink'
const im = {
R: pal.eyeRim,
T: pal.eyeTop,
M: pal.eyeMid,
B: pal.eyeBot,
P: CORE_INK.pupilInk,
'1': CORE_INK.specPure,
'2': CORE_INK.specWarm,
'3': pal.jewelHi
}
const leftIris = isTall ? MASCOT_SPRITES.sp_07 : MASCOT_SPRITES.sp_08
const rightIris = isSharp ? MASCOT_SPRITES.sp_09 : isWink ? MASCOT_SPRITES.sp_10 : isTall ? MASCOT_SPRITES.sp_11 : MASCOT_SPRITES.sp_12
const y0 = isTall ? 23 : 24
drawSprite(g, 30 + gx, y0 + gy, leftIris, im)
drawSprite(g, 39 + gx, y0 + gy, rightIris, im)
}
const paintEyesBlink = (g, persona) => {
const sk = persona.skin
const bm = { b: sk.base, O: CORE_INK.masterInk, a: CORE_INK.softLineInk }
fillRect(g, 29, 22, 6, 7, sk.base)
fillRect(g, 38, 22, 8, 7, sk.base)
drawSprite(g, 29, 26, MASCOT_SPRITES.ch_03, bm)
drawSprite(g, 38, 26, MASCOT_SPRITES.ch_04, bm)
}
const paintEyesHappy = (g, persona, pal, isCelebrate) => {
const sk = persona.skin
const hm = { O: CORE_INK.masterInk, g: WS.goldBright, j: pal.jewelHi }
fillRect(g, 29, 22, 6, 7, sk.base)
fillRect(g, 38, 22, 8, 7, sk.base)
drawSprite(g, 29, 24, MASCOT_SPRITES.ch_05, hm)
drawSprite(g, 38, 24, MASCOT_SPRITES.ch_06, hm)
if (isCelebrate) {
setPx(g, 46, 23, WS.goldBright)
setPx(g, 45, 22, pal.jewelHi)
}
}
const paintEyesSquint = (g, persona, pal) => {
const sk = persona.skin
const sm = { O: CORE_INK.masterInk, W: CORE_INK.sclera, T: pal.eyeTop, M: pal.eyeMid, B: pal.eyeBot, P: CORE_INK.pupilInk, '1': CORE_INK.specPure }
fillRect(g, 29, 22, 6, 7, sk.base)
fillRect(g, 38, 22, 8, 7, sk.base)
drawSprite(g, 29, 24, MASCOT_SPRITES.ch_07, sm)
drawSprite(g, 38, 24, MASCOT_SPRITES.ch_08, sm)
}
const paintEyesWide = (g, persona, pal) => {
const sk = persona.skin
const wm = { O: CORE_INK.masterInk, a: CORE_INK.softLineInk, W: CORE_INK.sclera, R: pal.eyeRim, M: pal.eyeMid, B: pal.eyeBot, P: CORE_INK.pupilInk, '1': CORE_INK.specPure }
fillRect(g, 29, 22, 6, 7, sk.base)
fillRect(g, 38, 22, 8, 7, sk.base)
drawSprite(g, 29, 21, MASCOT_SPRITES.ch_09, wm)
drawSprite(g, 38, 21, MASCOT_SPRITES.ch_10, wm)
}
const paintEyebrows = (g, persona, browKind) => {
const m = { c: persona.hair.deepShadow }
let bL = ['..ccc.', 'cc....']
let bR = ['.ccc..', '....cc']
if (browKind === 'focused') {
bL = ['ccc...', '...cc.']
bR = ['...ccc', '.cc...']
} else if (browKind === 'curious') {
bL = ['.ccc..', 'c...c.']
bR = ['..ccc.', 'c....c']
} else if (browKind === 'triumphant') {
bL = ['.ccc..', 'c...c.']
bR = ['..ccc.', '.c...c']
} else if (browKind === 'skeptical') {
bL = ['......', 'ccccc.']
bR = ['..cccc', 'cc....']
} else if (browKind === 'alert') {
bL = ['...cc.', 'ccc...']
bR = ['.cc...', '...ccc']
}
const yOff = persona.faceStyle === 'lively_wink' ? 19 : 20
drawSprite(g, 29, yOff, bL, m)
drawSprite(g, 39, yOff, bR, m)
}
const MOUTH_SPRITE_BY_KIND = {
triumphant: [35, MASCOT_SPRITES.ch_11],
cheerful: [34, MASCOT_SPRITES.ch_12],
curious: [35, MASCOT_SPRITES.ch_13],
sipping: [36, MASCOT_SPRITES.ch_14],
surprised: [35, MASCOT_SPRITES.ch_15],
reviewing: [35, MASCOT_SPRITES.ch_16],
focused: [35, MASCOT_SPRITES.ch_17]
}
const paintMouth = (g, mouthKind) => {
const m = { L: CORE_INK.mouthLine, I: CORE_INK.mouthInner, T: CORE_INK.mouthTongue, W: CORE_INK.specPure }
const [x, sp] = MOUTH_SPRITE_BY_KIND[mouthKind] || MOUTH_SPRITE_BY_KIND.focused
drawSprite(g, x, 31, sp, m)
}
const hairColorMap = (persona, pal) => {
const hr = persona.hair
return {
o: hr.selOut,
D: hr.deepShadow,
d: hr.shadow,
b: hr.base,
h: hr.highlight,
S: hr.shineBand,
a: pal.accent,
A: pal.accentHi,
j: pal.jewel,
O: CORE_INK.masterInk
}
}
const paintHairBack = (g, persona, pal) => {
const hm = hairColorMap(persona, pal)
const st = persona.hairstyle
for (let y = 12; y <= 35; y++) {
const pad = y < 16 ? 16 - y : y > 31 ? y - 31 : 0
const xL = 25 + pad
const xR = 51 - pad
setPx(g, xL, y, hm.o)
setPx(g, xR, y, hm.o)
for (let x = xL + 1; x < xR; x++) setPx(g, x, y, y > 30 ? hm.D : y > 24 ? hm.d : hm.b)
}
if (st === 'hime_cut') {
for (let y = 20; y <= 49; y++) {
setPx(g, 24, y, hm.o)
setPx(g, 53, y, hm.o)
for (let x = 25; x <= 52; x++) setPx(g, x, y, x <= 26 || x >= 51 ? hm.d : y >= 40 ? hm.D : hm.b)
if (y >= 32 && y <= 45) {
setPx(g, 26, y, hm.b)
setPx(g, 51, y, hm.h)
}
}
} else if (st === 'half_up_ribbon') {
for (let y = 24; y <= 49; y++) {
const wave = (y >> 2) & 1 ? 1 : 0
const xL = 24 + wave
const xR = 53 - wave
setPx(g, xL, y, hm.o)
setPx(g, xR, y, hm.o)
for (let x = xL + 1; x < xR; x++) setPx(g, x, y, y > 40 ? hm.D : x > 49 ? hm.h : hm.b)
}
drawSprite(g, 47, 11, MASCOT_SPRITES.ch_18, hm)
} else if (st === 'high_ponytail') {
drawSprite(g, 47, 11, MASCOT_SPRITES.ch_19, hm)
} else if (st === 'twin_tails') {
drawSprite(g, 21, 16, MASCOT_SPRITES.ch_20, hm)
drawSprite(g, 49, 15, MASCOT_SPRITES.ch_21, hm)
} else if (st === 'studio_bun') {
drawSprite(g, 40, 4, MASCOT_SPRITES.ch_22, hm)
drawSprite(g, 24, 33, MASCOT_SPRITES.ch_23, hm)
drawSprite(g, 49, 33, MASCOT_SPRITES.ch_24, hm)
} else if (st === 'side_braid') {
for (let y = 26; y <= 42; y++) {
setPx(g, 25, y, hm.o)
setPx(g, 51, y, hm.o)
for (let x = 26; x <= 50; x++) setPx(g, x, y, hm.d)
}
drawSprite(g, 46, 29, MASCOT_SPRITES.ch_25, hm)
} else if (st === 'wolf_cut') {
drawSprite(g, 22, 29, MASCOT_SPRITES.ch_26, hm)
drawSprite(g, 49, 29, MASCOT_SPRITES.ch_27, hm)
for (let y = 33; y <= 44; y++) fillRect(g, 26, y, 25, 1, hm.D)
} else if (st === 'shoulder_waves') {
for (let y = 22; y <= 46; y++) {
const sway = Math.round(Math.sin((y - 22) * 0.45) * 1.4)
const xL = 24 + sway
const xR = 52 + sway
setPx(g, xL, y, hm.o)
setPx(g, xR, y, hm.o)
for (let x = xL + 1; x < xR; x++) setPx(g, x, y, x >= xR - 2 ? hm.h : x <= xL + 2 ? hm.b : y > 38 ? hm.D : hm.d)
}
} else if (st === 'wavy_bob') {
for (let y = 20; y <= 39; y++) {
const curve = y > 34 ? y - 34 : 0
const xL = 24 + curve
const xR = 52 - curve
setPx(g, xL, y, hm.o)
setPx(g, xR, y, hm.o)
for (let x = xL + 1; x < xR; x++) setPx(g, x, y, x >= xR - 2 ? hm.h : y > 35 ? hm.D : hm.b)
}
} else if (st === 'pixie_ahoge') {
drawSprite(g, 36, 4, MASCOT_SPRITES.ch_28, hm)
}
}
const paintHairFront = (g, persona, pal) => {
const hm = hairColorMap(persona, pal)
const st = persona.hairstyle
fillRect(g, 29, 19, 18, 1, persona.skin.softShade)
drawSprite(g, 25, 10, MASCOT_SPRITES.sp_13, hm)
if (st === 'hime_cut') {
drawSprite(g, 26, 17, MASCOT_SPRITES.ch_29, hm)
for (let y = 18; y <= 36; y++) {
setPx(g, 25, y, hm.o)
setPx(g, 26, y, hm.b)
setPx(g, 27, y, hm.d)
setPx(g, 28, y, hm.o)
setPx(g, 46, y, hm.o)
setPx(g, 47, y, hm.b)
setPx(g, 48, y, hm.h)
setPx(g, 49, y, hm.b)
setPx(g, 50, y, hm.o)
}
fillRect(g, 25, 36, 4, 1, hm.o)
fillRect(g, 46, 36, 5, 1, hm.o)
} else if (st === 'wavy_bob' || st === 'shoulder_waves') {
drawSprite(g, 26, 17, MASCOT_SPRITES.ch_30, hm)
drawSprite(g, 25, 20, MASCOT_SPRITES.ch_31, hm)
drawSprite(g, 46, 20, MASCOT_SPRITES.ch_32, hm)
} else if (st === 'wolf_cut' || st === 'pixie_ahoge') {
drawSprite(g, 26, 17, MASCOT_SPRITES.ch_33, hm)
if (st === 'wolf_cut') {
drawSprite(g, 25, 20, MASCOT_SPRITES.ch_34, hm)
drawSprite(g, 46, 20, MASCOT_SPRITES.ch_35, hm)
} else {
drawSprite(g, 46, 20, MASCOT_SPRITES.ch_36, hm)
}
} else {
drawSprite(g, 26, 17, MASCOT_SPRITES.ch_37, hm)
drawSprite(g, 25, 20, MASCOT_SPRITES.ch_38, hm)
drawSprite(g, 46, 20, MASCOT_SPRITES.ch_39, hm)
}
}
const paintWardrobe = (g, persona, pal) => {
const wm = {
O: CORE_INK.masterInk,
u: pal.outfit,
U: pal.outfitHi,
v: pal.outfitLo,
V: pal.outfitDeep,
w: WS.shirtWhite,
W: WS.shirtShade,
a: pal.accent,
A: pal.accentHi,
j: pal.jewel,
D: WS.bezelDark,
R: WS.bezelRim,
s: persona.skin.softShade
}
const fillBase = (mainCol, shadeCol) => {
for (let y = 38; y <= 49; y++) {
const inset = y === 38 ? 5 : y === 39 ? 3 : y === 40 ? 2 : y === 41 ? 1 : 0
const xL = 26 + inset
const xR = 51 - inset
setPx(g, xL, y, CORE_INK.masterInk)
setPx(g, xR, y, CORE_INK.masterInk)
for (let x = xL + 1; x < xR; x++) setPx(g, x, y, x <= xL + 2 || x >= xR - 2 ? shadeCol : mainCol)
}
fillRect(g, 31, 38, 15, 1, CORE_INK.masterInk)
}
const wType = persona.wardrobe
if (wType === 'coord_blazer') {
fillBase(pal.outfit, pal.outfitLo)
drawSprite(g, 32, 38, MASCOT_SPRITES.sp_14, wm)
setPx(g, 45, 43, pal.jewel)
setPx(g, 46, 43, pal.jewel)
} else if (wType === 'cyber_hoodie') {
fillBase(pal.outfit, pal.outfitLo)
drawSprite(g, 30, 37, MASCOT_SPRITES.ch_40, wm)
for (let y = 41; y <= 48; y++) {
setPx(g, 29, y, pal.accentHi)
setPx(g, 48, y, pal.accentHi)
}
} else if (wType === 'cozy_cardigan') {
fillBase(pal.outfit, pal.outfitLo)
drawSprite(g, 32, 38, MASCOT_SPRITES.ch_41, wm)
} else if (wType === 'street_bomber') {
fillBase(pal.outfit, pal.outfitDeep)
for (let y = 40; y <= 49; y++) {
fillRect(g, 27, y, 5, 1, pal.outfitDeep)
fillRect(g, 46, y, 5, 1, pal.outfitDeep)
}
drawSprite(g, 32, 38, MASCOT_SPRITES.ch_42, wm)
} else if (wType === 'lab_turtleneck') {
fillBase(WS.shirtWhite, WS.shirtShade)
drawSprite(g, 33, 37, MASCOT_SPRITES.ch_43, wm)
fillRect(g, 44, 44, 4, 3, WS.shirtShade)
setPx(g, 45, 43, pal.accent)
setPx(g, 45, 44, pal.accent)
} else if (wType === 'knit_beret_sweater') {
fillBase(pal.outfit, pal.outfitLo)
drawSprite(g, 31, 38, MASCOT_SPRITES.ch_44, wm)
for (let x = 30; x <= 47; x += 3) {
setPx(g, x, 45, pal.outfitLo)
setPx(g, x + 1, 45, pal.outfitLo)
}
} else if (wType === 'ops_tech_vest') {
fillBase(pal.accent, pal.accentLo)
for (let y = 39; y <= 49; y++) {
fillRect(g, 31, y, 16, 1, WS.bezelDark)
setPx(g, 31, y, CORE_INK.masterInk)
setPx(g, 46, y, CORE_INK.masterInk)
setPx(g, 39, y, WS.bezelRim)
setPx(g, 34, y, pal.outfitHi)
setPx(g, 43, y, pal.outfitHi)
}
fillRect(g, 33, 43, 3, 2, pal.jewel)
fillRect(g, 42, 43, 3, 2, pal.jewel)
} else if (wType === 'studio_tee_phones') {
fillBase(pal.outfit, pal.outfitLo)
fillRect(g, 35, 38, 7, 2, persona.skin.softShade)
fillRect(g, 34, 45, 10, 2, pal.accent)
drawSprite(g, 31, 39, MASCOT_SPRITES.ch_45, wm)
} else if (wType === 'rolled_vest_shirt') {
fillBase(WS.shirtWhite, WS.shirtShade)
for (let y = 39; y <= 49; y++) {
fillRect(g, 32, y, 14, 1, pal.outfit)
setPx(g, 32, y, CORE_INK.masterInk)
setPx(g, 45, y, CORE_INK.masterInk)
}
drawSprite(g, 34, 38, MASCOT_SPRITES.ch_46, wm)
} else {
fillBase(pal.outfit, pal.outfitLo)
drawSprite(g, 30, 38, MASCOT_SPRITES.ch_47, wm)
fillRect(g, 28, 40, 3, 1, pal.jewel)
fillRect(g, 47, 40, 3, 1, pal.jewel)
}
}
const paintAccessory = (g, persona, pal) => {
const acc = persona.accessory
const am = {
O: CORE_INK.masterInk,
g: WS.goldBright,
G: WS.goldMid,
S: WS.goldShade,
a: pal.accent,
A: pal.accentHi,
j: pal.jewel,
J: pal.jewelHi,
w: WS.shirtWhite,
e: WS.emerald,
D: WS.bezelDark,
R: WS.bezelRim,
c: WS.cyanSoft,
l: 'rgba(196,238,255,0.22)'
}
const drawGlasses = shape => {
const fr = shape === 'round' || shape === 'scholar' ? am.j : shape === 'cat' ? am.a : shape === 'hud' ? am.c : shape === 'half' ? am.O : am.A
const gm = { f: fr, g: am.g, w: am.w, A: am.A }
if (shape === 'round' || shape === 'scholar') {
drawSprite(g, 28, 22, MASCOT_SPRITES.ch_48, gm)
drawSprite(g, 37, 22, MASCOT_SPRITES.ch_49, gm)
fillRect(g, 35, 24, 2, 1, fr)
if (shape === 'scholar') fillRect(g, 44, 13, 2, 2, am.j)
} else if (shape === 'half') {
fillRect(g, 28, 22, 7, 1, am.O)
fillRect(g, 37, 22, 8, 1, am.O)
fillRect(g, 35, 22, 2, 1, am.O)
setPx(g, 29, 23, am.w)
setPx(g, 38, 23, am.w)
fillRect(g, 29, 28, 5, 1, am.A)
fillRect(g, 38, 28, 6, 1, am.A)
} else {
drawSprite(g, 28, 22, MASCOT_SPRITES.ch_50, gm)
drawSprite(g, 37, 22, MASCOT_SPRITES.ch_51, gm)
fillRect(g, 35, shape === 'cat' ? 23 : 24, 2, 1, fr)
if (shape === 'hud') fillRect(g, 39, 21, 3, 1, am.g)
}
}
switch (acc) {
case 'crown': drawSprite(g, 32, 4, MASCOT_SPRITES.ch_54, am); break
case 'star_halo':
drawSprite(g, 35, 3, MASCOT_SPRITES.ch_55, am)
fillRect(g, 30, 9, 5, 1, am.g)
fillRect(g, 42, 9, 5, 1, am.g)
break
case 'captain_star': drawSprite(g, 41, 11, MASCOT_SPRITES.ch_56, am); break
case 'thin_glasses': drawGlasses('thin'); break
case 'chess_pin': drawSprite(g, 41, 9, MASCOT_SPRITES.ch_57, am); break
case 'dual_clips':
fillRect(g, 41, 14, 5, 2, am.a)
fillRect(g, 42, 17, 4, 2, am.j)
break
case 'code_clip': drawSprite(g, 40, 13, MASCOT_SPRITES.ch_58, am); break
case 'beret_stylus': drawSprite(g, 24, 6, MASCOT_SPRITES.ch_59, { ...am, u: pal.outfit, U: pal.outfitHi }); break
case 'quill_pin': drawSprite(g, 43, 12, MASCOT_SPRITES.ch_60, am); break
case 'check_glasses':
drawGlasses('half')
drawSprite(g, 43, 12, MASCOT_SPRITES.ch_61, am)
break
case 'rect_glasses': drawGlasses('rect'); break
case 'cyber_horns':
drawSprite(g, 28, 6, MASCOT_SPRITES.ch_62, am)
drawSprite(g, 44, 6, MASCOT_SPRITES.ch_63, am)
break
case 'loupe_clip':
drawSprite(g, 40, 13, MASCOT_SPRITES.ch_64, am)
fillRect(g, 45, 15, 3, 1, am.R)
break
case 'visor_shield':
fillRect(g, 29, 14, 17, 1, am.A)
fillRect(g, 30, 15, 3, 1, am.c)
drawSprite(g, 44, 13, MASCOT_SPRITES.ch_65, am)
break
case 'bolt_pins':
drawSprite(g, 41, 11, MASCOT_SPRITES.ch_66, am)
drawSprite(g, 28, 12, MASCOT_SPRITES.ch_67, am)
break
case 'aviator_goggles':
case 'foundry_goggles': drawSprite(g, 28, 10, MASCOT_SPRITES.ch_68, am); break
case 'scholar_glasses': drawGlasses('scholar'); break
case 'round_glasses': drawGlasses('round'); break
case 'comms_ear': drawSprite(g, 40, 25, MASCOT_SPRITES.ch_69, am); break
case 'hud_glasses': drawGlasses('hud'); break
case 'satin_bow': drawSprite(g, 41, 11, MASCOT_SPRITES.ch_70, am); break
case 'leaf_pin': drawSprite(g, 41, 13, MASCOT_SPRITES.ch_71, am); break
case 'pen_accent': drawSprite(g, 42, 13, MASCOT_SPRITES.ch_72, am); break
case 'cat_glasses': drawGlasses('cat'); break
case 'prism_rings':
drawSprite(g, 42, 11, MASCOT_SPRITES.ch_73, am)
drawSprite(g, 29, 12, MASCOT_SPRITES.ch_74, am)
break
default: break
}
}
const paintFaceLight = (g, pal) => {
const glow = pal.accentHi
const soft = pal.accentSoft
setPx(g, 25, 17, soft)
setPx(g, 25, 18, glow)
setPx(g, 25, 19, glow)
setPx(g, 25, 20, soft)
setPx(g, 27, 29, soft)
setPx(g, 28, 30, glow)
setPx(g, 28, 31, soft)
setPx(g, 29, 32, soft)
}
const _LAYER_CACHE_CAP = 256
const _makeLayerCache = () => {
if (SdkNs && typeof SdkNs.LruCache === 'function') {
const inst = new SdkNs.LruCache(_LAYER_CACHE_CAP)
return {
get: key => inst.get(key),
set: (key, val) => {
inst.set(key, val)
return val
}
}
}
const map = new Map()
return {
get: key => _lruGet(map, key),
set: (key, val) => _lruSet(map, key, val, _LAYER_CACHE_CAP)
}
}
const _charLayerCache = _makeLayerCache()
const _wsLayerCache = _makeLayerCache()
const buildCharacterLayers = ({ persona, pal, animState = 'standby', idleVariant = 'coffee' } = {}) => {
const p = persona || getMemberPersona('coder')
const palette = pal || getAvatarPalette(p.role, p)
const st = MASCOT_STATES.includes(animState) ? animState : 'standby'
const ivKey = st === 'standby' ? (idleVariant === 'phone' || idleVariant === 'music' ? idleVariant : 'coffee') : '-'
const cacheKey = `${st}|${ivKey}|${p.variantId || p.role}|${palette.outfit}|${palette.accent}`
const cached = _charLayerCache.get(cacheKey)
if (cached) return cached
let expr = STATE_EXPR[st] || STATE_EXPR.standby
if (st === 'standby' && ivKey === 'phone') expr = { ...expr, gaze: [0, 1], blush: 'warm' }
else if (st === 'standby' && ivKey === 'music') expr = { ...expr, eyes: 'happy', brow: 'cheerful', mouth: 'cheerful', blush: 'warm' }
const layers = Object.freeze({
eyeMode: expr.eyes,
hairBack: makeLayer(g => paintHairBack(g, p, palette)),
torso: makeLayer(g => paintWardrobe(g, p, palette)),
headBase: makeLayer(g => paintHeadBase(g, p, palette, expr)),
eyesOpen: makeLayer(g => paintEyesOpenFrame(g, p)),
iris: makeLayer(g => paintIrisGroup(g, p, palette, expr.gaze)),
eyesBlink: makeLayer(g => paintEyesBlink(g, p)),
eyesHappy: makeLayer(g => paintEyesHappy(g, p, palette, st === 'done' || st === 'celebrating')),
eyesSquint: makeLayer(g => paintEyesSquint(g, p, palette)),
eyesWide: makeLayer(g => paintEyesWide(g, p, palette)),
brows: makeLayer(g => paintEyebrows(g, p, expr.brow)),
mouth: makeLayer(g => paintMouth(g, expr.mouth)),
hairFront: makeLayer(g => paintHairFront(g, p, palette)),
accessory: makeLayer(g => paintAccessory(g, p, palette)),
faceLight: makeLayer(g => paintFaceLight(g, palette))
})
return _charLayerCache.set(cacheKey, layers)
}
const extractColorRamps = (persona, pal) => {
const accentT = parseRgbTuple((persona && persona.accentRgb) || (pal && pal.fg), [82, 210, 255])
const outfitT = parseRgbTuple((persona && persona.outfitRgb) || (pal && pal.outfit), [58, 120, 190])
const jewelT = parseRgbTuple((persona && persona.jewelRgb) || (pal && pal.jewel), [255, 218, 104])
const skinSrc = (persona && persona.skin) || (pal && pal.skin) || SKIN_TONES.warm_peach
const skin = {
hi: skinSrc.highlight,
base: skinSrc.base,
shade: skinSrc.softShade,
deep: skinSrc.deepContour,
selOut: skinSrc.selOut
}
const outfit = {
hi: (pal && pal.outfitHi) || rgb(mix(outfitT, [255, 250, 240], 0.34)),
base: (pal && pal.outfit) || rgb(outfitT),
sleeve: (pal && pal.sleeve) || (pal && pal.outfit) || rgb(outfitT),
cuff: (pal && pal.cuff) || rgb(mix(outfitT, [255, 250, 240], 0.45)),
shade: (pal && pal.outfitLo) || rgb(mix(outfitT, [24, 16, 46], 0.42)),
selOut: (pal && pal.outfitDeep) || WS.ink
}
const accent = {
tuple: accentT,
hi: rgb(mix(accentT, [255, 255, 255], 0.56)),
bright: rgb(accentT),
mid: rgb(mix(accentT, [20, 24, 48], 0.35)),
deep: rgb(mix(accentT, [16, 18, 36], 0.68)),
glow16: rgb(accentT, 0.16),
glow28: rgb(accentT, 0.28),
glow44: rgb(accentT, 0.44),
glow62: rgb(accentT, 0.62)
}
const jewel = {
tuple: jewelT,
bright: rgb(jewelT),
hi: rgb(mix(jewelT, [255, 255, 255], 0.45)),
shade: rgb(mix(jewelT, [28, 18, 44], 0.45))
}
return { skin, outfit, accent, jewel }
}
const buildBackdropPaths = (accent, animState, reaction) => {
const g = createPixelGrid64()
fillRect(g, 0, 0, 64, 24, WS.cardBgTop)
fillRect(g, 0, 24, 64, 23, WS.cardBgMid)
const isAlert = animState === 'blocked'
const isCelebrate = animState === 'celebrating'
const tintTop = isAlert
? reaction === '429'
? 'rgba(250,176,56,0.16)'
: 'rgba(246,88,108,0.16)'
: isCelebrate
? 'rgba(255,218,104,0.16)'
: accent.glow16
const tintRim = isAlert
? 'rgba(250,176,56,0.32)'
: isCelebrate
? 'rgba(64,226,156,0.32)'
: accent.glow28
fillRect(g, 0, 0, 64, 6, tintTop)
hline(g, 2, 11, 60, WS.wallShelf)
hline(g, 2, 12, 60, tintRim)
for (let x = 52; x <= 60; x += 4) vline(g, x, 3, 6, 'rgba(122,138,178,0.16)')
return compileGridToPaths(g)
}
const buildDeskAndMonitorShellPaths = (accent, animState) => {
const g = createPixelGrid64()
hline(g, 0, 47, 64, WS.deskRim)
fillRect(g, 0, 48, 64, 15, WS.deskTop)
hline(g, 0, 63, 64, WS.deskEdge)
fillRect(g, 5, 49, 57, 13, WS.deskMat)
hline(g, 6, 49, 55, WS.deskMatRim)
vline(g, 5, 50, 11, WS.deskMatRim)
const rimGlow = animState === 'blocked' ? 'rgba(250,176,56,0.52)' : animState === 'standby' ? accent.glow28 : accent.glow44
hline(g, 3, 47, 22, rimGlow)
hline(g, 4, 48, 19, animState === 'blocked' ? 'rgba(246,88,108,0.22)' : accent.glow16)
fillRect(g, 10, 42, 5, 4, WS.bezelDark)
vline(g, 14, 42, 4, WS.bezelMid)
vline(g, 10, 42, 4, WS.ink)
fillRect(g, 6, 46, 13, 2, WS.bezelMid)
hline(g, 7, 46, 11, WS.bezelHi)
hline(g, 6, 47, 13, WS.ink)
setPx(g, 6, 46, WS.ink)
setPx(g, 18, 46, WS.ink)
fillRect(g, 3, 14, 19, 1, WS.ink)
fillRect(g, 3, 42, 19, 1, WS.ink)
vline(g, 2, 15, 27, WS.ink)
vline(g, 23, 15, 27, WS.ink)
fillRect(g, 3, 15, 20, 27, WS.bezelDark)
hline(g, 3, 15, 19, WS.bezelMid)
vline(g, 3, 15, 26, WS.bezelMid)
vline(g, 21, 15, 26, WS.bezelHi)
vline(g, 22, 15, 26, WS.bezelMid)
hline(g, 3, 40, 19, WS.bezelMid)
hline(g, 3, 41, 19, WS.bezelDark)
setPx(g, 21, 15, WS.bezelRim)
setPx(g, 21, 16, WS.bezelRim)
setPx(g, 20, 15, WS.bezelHi)
fillRect(g, 4, 16, 17, 24, WS.screenVoid)
const ledCol = animState === 'blocked' ? WS.amber : animState === 'standby' ? WS.violetSoft : WS.emerald
setPx(g, 19, 41, ledCol)
setPx(g, 20, 41, animState === 'standby' ? WS.bezelMid : WS.emeraldHi)
drawSprite(g, 52, 52, MASCOT_SPRITES.ws_01, {
o: WS.ink,
H: WS.mouseHi,
h: WS.bezelRim,
B: WS.mouseBody,
S: WS.mouseShade,
s: WS.bezelDark,
w: animState === 'blocked' ? WS.amber : accent.bright
})
return compileGridToPaths(g)
}
const buildKeyboardPaths = (accent, animState) => {
const g = createPixelGrid64()
const isBlocked = animState === 'blocked'
const isStandby = animState === 'standby'
const keyAccent = isBlocked ? WS.amber : isStandby ? accent.mid : accent.bright
const keyAccentHi = isBlocked ? WS.amberHi : isStandby ? accent.bright : accent.hi
const rgbStrip = isBlocked ? WS.coral : animState === 'celebrating' ? WS.goldBright : isStandby ? accent.glow44 : accent.bright
const rgbSpill = isBlocked ? 'rgba(246,88,108,0.28)' : isStandby ? accent.glow16 : accent.glow28
hline(g, 9, 49, 41, WS.ink)
fillRect(g, 8, 50, 43, 11, WS.ink)
fillRect(g, 9, 50, 41, 10, WS.keyChassis)
hline(g, 9, 50, 41, WS.keyChassisHi)
fillRect(g, 10, 51, 39, 8, WS.deskEdge)
const drawKey = (x, y, w, hiCol = WS.keyCapHi, bodyCol = WS.keyCap) => {
hline(g, x, y, w, hiCol)
hline(g, x, y + 1, w, bodyCol)
}
drawKey(10, 51, 2, keyAccentHi, keyAccent)
for (let kx = 13; kx <= 45; kx += 3) drawKey(kx, 51, 2)
drawKey(10, 54, 3, WS.keyCapHi, WS.keyCapShade)
for (let kx = 14; kx <= 40; kx += 3) drawKey(kx, 54, 2)
drawKey(44, 54, 4, keyAccentHi, keyAccent)
drawKey(10, 57, 4, WS.keyCapHi, WS.keyCapShade)
drawKey(15, 57, 2, WS.keyCapHi, WS.keyCapShade)
drawKey(18, 57, 15, WS.keyCapHi, WS.keyCap)
hline(g, 23, 57, 5, keyAccentHi)
drawKey(34, 57, 2, WS.keyCapHi, WS.keyCapShade)
drawKey(37, 57, 2, WS.keyCapHi, WS.keyCapShade)
drawKey(40, 57, 2, keyAccentHi, keyAccent)
drawKey(43, 57, 2, keyAccentHi, keyAccent)
drawKey(46, 57, 2, keyAccentHi, keyAccent)
hline(g, 9, 60, 41, rgbStrip)
hline(g, 14, 60, 12, isBlocked ? WS.amberHi : accent.hi)
hline(g, 9, 61, 41, WS.ink)
hline(g, 10, 62, 39, rgbSpill)
return compileGridToPaths(g)
}
const buildMonitorScenePaths = (animState, accent, jewel, reaction = '') => {
const base = createPixelGrid64()
const anim = createPixelGrid64()
hline(base, 4, 16, 17, WS.screenDeep)
setPx(base, 5, 16, 'rgba(255,255,255,0.12)')
setPx(base, 6, 16, 'rgba(255,255,255,0.08)')
if (animState === 'writing') {
setPx(base, 5, 17, WS.coral)
setPx(base, 7, 17, WS.amber)
setPx(base, 9, 17, WS.emerald)
hline(base, 4, 18, 17, 'rgba(114,230,255,0.16)')
hline(base, 5, 20, 4, WS.violetSoft)
hline(base, 10, 20, 6, accent.bright)
hline(base, 7, 22, 3, WS.cyanSoft)
hline(base, 11, 22, 7, WS.goldBright)
hline(base, 7, 24, 5, WS.emerald)
hline(base, 13, 24, 4, WS.whiteSoft)
hline(base, 5, 26, 3, WS.violetSoft)
hline(base, 9, 26, 8, accent.hi)
hline(base, 7, 28, 6, WS.cyanSoft)
hline(base, 14, 28, 4, WS.coral)
hline(base, 7, 30, 9, WS.goldBright)
hline(base, 5, 32, 4, WS.violetSoft)
hline(base, 10, 32, 6, WS.emerald)
hline(base, 7, 34, 8, accent.bright)
hline(base, 5, 36, 5, WS.whiteSoft)
fillRect(anim, 4, 35, 17, 3, accent.glow28)
fillRect(anim, 11, 36, 2, 2, WS.whitePure)
hline(anim, 7, 24, 9, 'rgba(255,255,255,0.18)')
} else if (animState === 'reading') {
fillRect(base, 5, 17, 10, 2, accent.bright)
hline(base, 5, 20, 14, WS.whiteSoft)
hline(base, 5, 22, 12, 'rgba(232,240,255,0.62)')
hline(base, 5, 24, 14, WS.whiteSoft)
fillRect(base, 5, 26, 2, 5, accent.bright)
hline(base, 8, 27, 10, WS.cyanSoft)
hline(base, 8, 29, 8, WS.cyanSoft)
hline(base, 5, 33, 13, 'rgba(232,240,255,0.68)')
hline(base, 5, 35, 11, 'rgba(232,240,255,0.52)')
hline(base, 5, 37, 14, WS.whiteSoft)
fillRect(anim, 4, 21, 17, 3, 'rgba(114,230,255,0.34)')
hline(anim, 4, 22, 17, 'rgba(255,255,255,0.28)')
} else if (animState === 'searching') {
fillRect(base, 5, 17, 15, 3, WS.bezelDark)
hline(base, 6, 18, 9, WS.cyanSoft)
setPx(base, 18, 18, accent.hi)
hline(base, 5, 22, 13, 'rgba(232,240,255,0.45)')
fillRect(base, 9, 22, 4, 1, WS.goldBright)
hline(base, 5, 25, 14, 'rgba(232,240,255,0.45)')
fillRect(base, 6, 25, 5, 1, WS.cyanSoft)
hline(base, 5, 28, 12, 'rgba(232,240,255,0.45)')
fillRect(base, 11, 28, 4, 1, WS.goldBright)
hline(base, 5, 31, 14, 'rgba(232,240,255,0.38)')
hline(base, 5, 34, 10, 'rgba(232,240,255,0.38)')
drawSprite(anim, 7, 23, MASCOT_SPRITES.ws_02, { c: WS.cyanSoft, w: WS.whitePure })
hline(anim, 4, 26, 17, 'rgba(114,230,255,0.32)')
} else if (animState === 'running') {
drawSprite(base, 5, 17, MASCOT_SPRITES.ws_03, { g: WS.emerald })
hline(base, 12, 19, 7, WS.whiteSoft)
hline(base, 5, 23, 12, 'rgba(64,226,156,0.52)')
hline(base, 5, 25, 14, WS.cyanSoft)
fillRect(base, 5, 36, 15, 2, WS.bezelDark)
fillRect(base, 5, 36, 10, 2, WS.emerald)
fillRect(anim, 6, 30, 2, 5, WS.emerald)
fillRect(anim, 9, 28, 2, 7, WS.emeraldHi)
fillRect(anim, 12, 31, 2, 4, WS.cyanSoft)
fillRect(anim, 15, 27, 2, 8, WS.emerald)
fillRect(anim, 18, 29, 2, 6, WS.emeraldHi)
fillRect(anim, 15, 36, 3, 2, WS.emeraldHi)
} else if (animState === 'thinking') {
setPx(base, 8, 21, WS.violetSoft)
setPx(base, 10, 23, 'rgba(194,148,255,0.5)')
setPx(base, 12, 25, 'rgba(194,148,255,0.5)')
setPx(base, 15, 22, accent.bright)
setPx(base, 14, 24, 'rgba(114,230,255,0.5)')
setPx(base, 11, 29, 'rgba(194,148,255,0.5)')
setPx(base, 9, 31, 'rgba(194,148,255,0.5)')
setPx(base, 15, 30, 'rgba(114,230,255,0.5)')
fillRect(base, 6, 19, 3, 3, WS.violetDeep)
setPx(base, 7, 20, WS.violetSoft)
fillRect(base, 15, 20, 3, 3, accent.mid)
setPx(base, 16, 21, accent.hi)
fillRect(base, 7, 32, 3, 3, accent.mid)
setPx(base, 8, 33, WS.cyanSoft)
fillRect(base, 15, 32, 3, 3, WS.violetDeep)
setPx(base, 16, 33, WS.violetSoft)
fillRect(anim, 11, 26, 3, 3, accent.bright)
setPx(anim, 12, 27, WS.whitePure)
setPx(anim, 12, 24, WS.goldBright)
setPx(anim, 12, 30, WS.goldBright)
setPx(anim, 9, 27, WS.cyanSoft)
setPx(anim, 15, 27, WS.cyanSoft)
} else if (animState === 'waiting_tool') {
drawSprite(base, 8, 21, MASCOT_SPRITES.ws_04, { r: WS.bezelRim, g: WS.cyanSoft, a: WS.amber })
setPx(anim, 12, 25, WS.amberHi)
setPx(anim, 12, 26, WS.amber)
setPx(anim, 7, 19, accent.hi)
setPx(anim, 17, 19, accent.bright)
setPx(anim, 17, 33, accent.hi)
setPx(anim, 7, 33, accent.bright)
hline(anim, 7, 35, 11, accent.glow44)
} else if (animState === 'coordinating') {
fillRect(base, 5, 34, 3, 3, accent.bright)
setPx(base, 6, 35, WS.whitePure)
drawSprite(base, 6, 22, MASCOT_SPRITES.ws_05, { a: accent.glow62 })
drawSprite(anim, 11, 18, MASCOT_SPRITES.ws_06, { w: WS.whitePure, c: accent.bright })
setPx(anim, 16, 34, WS.emerald)
setPx(anim, 18, 30, WS.goldBright)
} else if (animState === 'reviewing') {
for (let i = 0; i < 4; i++) {
const y = 18 + i * 5
fillRect(base, 5, y, 3, 3, WS.bezelMid)
setPx(base, 6, y + 1, WS.screenVoid)
hline(base, 10, y + 1, 9, i === 3 ? 'rgba(232,240,255,0.45)' : WS.whiteSoft)
}
for (let i = 0; i < 3; i++) {
const y = 18 + i * 5
fillRect(anim, 5, y, 3, 3, WS.emeraldDark)
setPx(anim, 5, y + 1, WS.emeraldHi)
setPx(anim, 6, y + 2, WS.emeraldHi)
setPx(anim, 7, y, WS.emeraldHi)
}
hline(anim, 4, 34, 17, 'rgba(64,226,156,0.34)')
} else if (animState === 'done' || animState === 'celebrating') {
fillRect(base, 6, 20, 13, 13, animState === 'celebrating' ? 'rgba(255,218,104,0.28)' : 'rgba(34,154,108,0.28)')
hline(base, 7, 20, 11, animState === 'celebrating' ? WS.goldBright : WS.emerald)
hline(base, 7, 32, 11, WS.emerald)
vline(base, 6, 21, 11, WS.emerald)
vline(base, 18, 21, 11, WS.emerald)
drawSprite(base, 8, 23, MASCOT_SPRITES.ws_07, { w: WS.whitePure, g: animState === 'celebrating' ? WS.goldBright : WS.emeraldHi })
setPx(anim, 6, 17, WS.goldBright)
setPx(anim, 18, 17, WS.goldBright)
setPx(anim, 6, 36, WS.goldMid)
setPx(anim, 18, 36, WS.goldBright)
if (animState === 'celebrating') {
setPx(anim, 12, 17, WS.emeraldHi)
setPx(anim, 5, 26, WS.violetSoft)
setPx(anim, 19, 26, WS.cyanSoft)
}
hline(anim, 9, 36, 7, WS.emerald)
} else if (animState === 'blocked') {
const bgTint = reaction === '429' ? 'rgba(250,176,56,0.24)' : 'rgba(168,42,64,0.3)'
fillRect(base, 4, 16, 17, 24, bgTint)
if (reaction === '429') {
drawSprite(base, 8, 21, MASCOT_SPRITES.ws_04, { r: WS.amber, g: WS.coral, a: WS.amberHi })
hline(anim, 4, 18, 17, 'rgba(250,176,56,0.52)')
hline(anim, 4, 36, 17, 'rgba(250,176,56,0.52)')
} else if (reaction === 'conflict') {
drawSprite(base, 7, 21, MASCOT_SPRITES.ws_08, { a: WS.coral, A: WS.amber, '!': WS.ink })
hline(anim, 5, 34, 6, WS.coral)
hline(anim, 14, 34, 6, WS.cyanSoft)
hline(anim, 4, 18, 17, 'rgba(246,88,108,0.5)')
} else {
drawSprite(base, 7, 21, MASCOT_SPRITES.ws_08, { a: WS.coral, A: reaction === '402' ? WS.goldBright : WS.amber, '!': WS.ink })
hline(anim, 4, 18, 17, 'rgba(246,88,108,0.48)')
hline(anim, 4, 36, 17, 'rgba(250,176,56,0.48)')
}
} else {
fillRect(base, 4, 24, 17, 4, 'rgba(92,84,158,0.24)')
fillRect(base, 4, 28, 17, 5, accent.glow16)
hline(base, 5, 26, 12, 'rgba(148,136,226,0.34)')
hline(base, 7, 29, 13, accent.glow28)
hline(base, 4, 33, 11, 'rgba(114,230,255,0.2)')
setPx(anim, 7, 19, 'rgba(255,250,236,0.72)')
setPx(anim, 16, 21, jewel.hi)
setPx(anim, 12, 18, 'rgba(210,232,255,0.52)')
setPx(anim, 18, 35, 'rgba(255,250,236,0.48)')
}
return { screenContent: compileGridToPaths(base), screenAnim: compileGridToPaths(anim) }
}
const buildScreenLightPaths = (animState, idleVariant, accent) => {
const glow = createPixelGrid64()
const face = createPixelGrid64()
const gMain =
animState === 'blocked'
? 'rgba(246,88,108,0.26)'
: animState === 'done' || animState === 'celebrating'
? 'rgba(64,226,156,0.22)'
: animState === 'standby'
? accent.glow16
: accent.glow28
const gEdge =
animState === 'blocked'
? 'rgba(250,176,56,0.16)'
: animState === 'standby'
? 'rgba(148,136,226,0.1)'
: accent.glow16
fillRect(glow, 4, 16, 17, 24, gEdge)
vline(glow, 22, 16, 24, gMain)
vline(glow, 23, 17, 22, gMain)
vline(glow, 24, 18, 20, gEdge)
vline(glow, 25, 20, 16, gEdge)
fillRect(glow, 8, 49, 14, 3, gEdge)
if (animState === 'standby' && idleVariant === 'phone') {
fillRect(face, 32, 32, 8, 3, WS.phoneGlow)
hline(face, 33, 31, 6, WS.phoneGlowSoft)
hline(face, 34, 35, 5, WS.phoneGlow)
}
return { screenGlow: compileGridToPaths(glow), faceLight: compileGridToPaths(face) }
}
const paintForearm = (g, x0, y0, x1, y1, outfit) => {
const steps = Math.max(1, Math.max(Math.abs(x1 - x0), Math.abs(y1 - y0)))
const pts = []
for (let i = 0; i <= steps; i++) {
const t = i / steps
pts.push([Math.round(x0 + (x1 - x0) * t), Math.round(y0 + (y1 - y0) * t)])
}
for (const [cx, cy] of pts) fillRect(g, cx - 2, cy - 2, 5, 5, WS.ink)
for (const [cx, cy] of pts) {
fillRect(g, cx - 1, cy - 1, 3, 3, outfit.sleeve)
hline(g, cx - 1, cy - 1, 3, outfit.hi)
hline(g, cx - 1, cy + 1, 3, outfit.shade)
}
const [wx, wy] = pts[pts.length - 1]
fillRect(g, wx - 1, wy - 1, 3, 3, outfit.cuff)
if (pts.length > 2) setPx(g, pts[pts.length - 2][0], pts[pts.length - 2][1], outfit.cuff)
}
const paintHand = (g, x, y, skin, side = 'left') => {
const sp = side === 'left' ? MASCOT_SPRITES.ws_09 : MASCOT_SPRITES.ws_10
drawSprite(g, x, y, sp, { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, s: skin.deep })
}
const paintCeramicMug = (g, x, y, accent, skin, outfit, twoHanded = false) => {
paintForearm(g, 48, 46, x + 9, y + 5, outfit)
if (twoHanded) paintForearm(g, 28, 46, x, y + 6, outfit)
drawSprite(g, x, y, MASCOT_SPRITES.ws_11, {
o: WS.ink,
H: WS.ceramicHi,
c: WS.coffeeCrema,
C: WS.coffeeRich,
A: accent.bright,
a: accent.mid,
M: WS.ceramicMug,
S: WS.ceramicShade,
s: WS.bezelRim
})
drawSprite(g, x - 2, y + 2, MASCOT_SPRITES.ws_12, { o: WS.ink, M: WS.ceramicMug, S: WS.ceramicShade })
const handMap = { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, s: skin.deep, c: outfit.cuff }
drawSprite(g, x + 7, y + 3, MASCOT_SPRITES.ws_13, handMap)
if (twoHanded) drawSprite(g, x - 1, y + 5, MASCOT_SPRITES.ws_14, handMap)
}
const buildHandsAndProps = (animState, idleVariant, skin, outfit, accent, jewel) => {
const gPoseA = createPixelGrid64()
const gPoseB = createPixelGrid64()
const gAction = createPixelGrid64()
const gSparks = createPixelGrid64()
const gHeadphones = createPixelGrid64()
const hm = { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, s: skin.deep, c: outfit.cuff }
paintForearm(gPoseA, 28, 46, 24, 52, outfit)
paintHand(gPoseA, 19, 52, skin, 'left')
paintForearm(gPoseA, 48, 46, 41, 50, outfit)
paintHand(gPoseA, 35, 49, skin, 'right')
paintForearm(gPoseB, 28, 46, 25, 50, outfit)
paintHand(gPoseB, 20, 49, skin, 'left')
paintForearm(gPoseB, 48, 46, 40, 52, outfit)
paintHand(gPoseB, 34, 52, skin, 'right')
if (animState === 'writing') {
setPx(gSparks, 17, 49, accent.hi)
setPx(gSparks, 19, 47, WS.whitePure)
setPx(gSparks, 16, 51, accent.bright)
setPx(gSparks, 33, 48, jewel.hi)
setPx(gSparks, 35, 47, WS.whitePure)
setPx(gSparks, 32, 50, accent.bright)
hline(gSparks, 18, 56, 5, accent.glow62)
hline(gSparks, 34, 56, 5, accent.glow62)
}
if (animState === 'thinking') {
paintForearm(gAction, 28, 46, 32, 39, outfit)
drawSprite(gAction, 31, 32, MASCOT_SPRITES.ws_15, hm)
paintForearm(gAction, 48, 46, 46, 50, outfit)
paintHand(gAction, 42, 49, skin, 'right')
} else if (animState === 'reading') {
paintForearm(gAction, 28, 46, 25, 49, outfit)
paintHand(gAction, 21, 48, skin, 'left')
paintForearm(gAction, 49, 46, 53, 52, outfit)
paintHand(gAction, 52, 51, skin, 'right')
} else if (animState === 'searching') {
paintForearm(gAction, 28, 46, 24, 51, outfit)
paintHand(gAction, 19, 50, skin, 'left')
paintForearm(gAction, 49, 46, 54, 52, outfit)
paintHand(gAction, 52, 51, skin, 'right')
} else if (animState === 'running') {
paintForearm(gAction, 28, 46, 25, 51, outfit)
paintHand(gAction, 21, 50, skin, 'left')
paintForearm(gAction, 49, 46, 53, 52, outfit)
paintHand(gAction, 51, 51, skin, 'right')
} else if (animState === 'waiting_tool') {
paintCeramicMug(gAction, 27, 41, accent, skin, outfit, false)
paintForearm(gAction, 28, 46, 25, 50, outfit)
paintHand(gAction, 21, 49, skin, 'left')
} else if (animState === 'coordinating') {
drawSprite(gHeadphones, 41, 22, MASCOT_SPRITES.ws_16, { o: WS.ink, M: WS.bezelMid, A: accent.bright, w: WS.whitePure, c: accent.bright, W: WS.cyanSoft })
paintForearm(gAction, 28, 46, 25, 42, outfit)
drawSprite(gAction, 20, 36, MASCOT_SPRITES.ws_17, hm)
paintForearm(gAction, 48, 46, 46, 50, outfit)
paintHand(gAction, 42, 49, skin, 'right')
} else if (animState === 'reviewing') {
paintForearm(gAction, 28, 46, 25, 44, outfit)
drawSprite(gAction, 19, 33, MASCOT_SPRITES.ws_18, {
o: WS.ink, R: WS.loupeRim, S: WS.loupeShade, g: WS.cyanSoft, W: WS.whitePure, M: WS.loupeWood, H: skin.hi, B: skin.base, c: outfit.cuff
})
paintForearm(gAction, 48, 46, 46, 50, outfit)
paintHand(gAction, 41, 49, skin, 'right')
hline(gAction, 37, 50, 5, WS.goldBright)
setPx(gAction, 36, 50, WS.whitePure)
} else if (animState === 'standby') {
if (idleVariant === 'phone') {
paintForearm(gAction, 28, 46, 26, 46, outfit)
paintForearm(gAction, 48, 46, 38, 46, outfit)
drawSprite(gAction, 27, 37, MASCOT_SPRITES.ws_19, {
o: WS.ink, R: WS.phoneRim, W: WS.whitePure, S: WS.phoneShell, s: WS.phoneScreen, p: WS.phonePink, m: WS.phoneMint, l: WS.phoneLav, w: WS.whitePure, B: WS.bezelDark
})
drawSprite(gAction, 24, 43, MASCOT_SPRITES.ws_20, hm)
drawSprite(gAction, 34, 43, MASCOT_SPRITES.ws_21, hm)
} else if (idleVariant === 'music') {
hline(gHeadphones, 30, 7, 17, WS.ink)
hline(gHeadphones, 28, 8, 21, WS.ink)
hline(gHeadphones, 29, 8, 19, WS.bezelMid)
hline(gHeadphones, 31, 8, 15, WS.bezelHi)
hline(gHeadphones, 35, 8, 7, WS.bezelRim)
hline(gHeadphones, 29, 9, 19, WS.ink)
fillRect(gHeadphones, 26, 9, 4, 4, WS.ink)
fillRect(gHeadphones, 27, 10, 2, 3, WS.bezelMid)
fillRect(gHeadphones, 47, 9, 4, 4, WS.ink)
fillRect(gHeadphones, 48, 10, 2, 3, WS.bezelMid)
fillRect(gHeadphones, 25, 13, 3, 8, WS.ink)
vline(gHeadphones, 26, 13, 8, WS.bezelHi)
fillRect(gHeadphones, 48, 13, 3, 8, WS.ink)
vline(gHeadphones, 49, 13, 8, WS.bezelHi)
drawSprite(gHeadphones, 23, 20, MASCOT_SPRITES.ws_22, { o: WS.ink, B: WS.bezelDark, M: WS.bezelMid, A: accent.bright, w: WS.whitePure })
drawSprite(gHeadphones, 47, 20, MASCOT_SPRITES.ws_23, { o: WS.ink, B: WS.bezelDark, M: WS.bezelMid, A: accent.bright, w: WS.whitePure, a: WS.ink })
paintForearm(gAction, 28, 46, 25, 50, outfit)
paintHand(gAction, 21, 49, skin, 'left')
paintForearm(gAction, 48, 46, 45, 50, outfit)
paintHand(gAction, 41, 49, skin, 'right')
} else {
paintCeramicMug(gAction, 27, 40, accent, skin, outfit, true)
}
} else if (animState === 'done' || animState === 'celebrating') {
paintForearm(gAction, 48, 46, 52, 40, outfit)
drawSprite(gAction, 48, 29, MASCOT_SPRITES.ws_24, hm)
paintForearm(gAction, 28, 46, 26, 44, outfit)
drawSprite(gAction, 22, 40, MASCOT_SPRITES.ws_25, hm)
} else if (animState === 'blocked') {
paintForearm(gAction, 28, 46, 25, 45, outfit)
drawSprite(gAction, 21, 41, MASCOT_SPRITES.ws_26, hm)
paintForearm(gAction, 48, 46, 50, 45, outfit)
drawSprite(gAction, 47, 41, MASCOT_SPRITES.ws_27, hm)
}
return {
poseA: compileGridToPaths(gPoseA),
poseB: compileGridToPaths(gPoseB),
poseAction: compileGridToPaths(gAction),
keySparks: compileGridToPaths(gSparks),
headphonesOverlay: compileGridToPaths(gHeadphones)
}
}
const buildFxLayers = (animState, idleVariant, accent, jewel, reaction = '') => {
const gSparkle = createPixelGrid64()
const gAlert = createPixelGrid64()
const gCheck = createPixelGrid64()
const gSteam = createPixelGrid64()
const gPackets = createPixelGrid64()
const gNotes = createPixelGrid64()
const gRadar = createPixelGrid64()
if (animState === 'thinking') {
drawSprite(gSparkle, 53, 7, MASCOT_SPRITES.ws_28, { g: accent.bright, G: WS.goldBright, w: WS.whitePure })
fillRect(gSparkle, 51, 16, 2, 2, accent.hi)
setPx(gSparkle, 49, 19, WS.whitePure)
drawSprite(gSparkle, 47, 5, MASCOT_SPRITES.ws_29, { w: WS.whitePure, G: jewel.hi })
}
if (animState === 'searching') {
drawSprite(gRadar, 53, 6, MASCOT_SPRITES.ws_30, { c: WS.cyanSoft, W: WS.whitePure })
}
if (animState === 'waiting_tool' || (animState === 'standby' && idleVariant === 'coffee')) {
drawSprite(gSteam, 28, 29, MASCOT_SPRITES.ws_31, { W: WS.whitePure, S: WS.steamHi, s: WS.steamSoft })
}
if (animState === 'coordinating') {
drawSprite(gPackets, 52, 4, MASCOT_SPRITES.ws_32, { w: WS.whitePure, A: accent.bright })
setPx(gPackets, 50, 12, accent.hi)
setPx(gPackets, 48, 14, accent.glow62)
setPx(gPackets, 53, 13, jewel.hi)
}
if (animState === 'standby' && idleVariant === 'music') {
drawSprite(gNotes, 53, 5, MASCOT_SPRITES.ws_33, { a: accent.bright, w: WS.whitePure })
drawSprite(gNotes, 19, 6, MASCOT_SPRITES.ws_34, { j: jewel.bright, w: WS.whitePure })
}
if (animState === 'reviewing') {
drawSprite(gCheck, 54, 7, MASCOT_SPRITES.ws_35, { g: WS.emerald, w: WS.emeraldHi, W: WS.whitePure })
}
if (animState === 'done' || animState === 'celebrating') {
drawSprite(gCheck, 53, 4, MASCOT_SPRITES.ws_36, { y: WS.goldBright, W: WS.whitePure, g: WS.goldMid })
drawSprite(gCheck, 24, 5, MASCOT_SPRITES.ws_37, { y: WS.goldBright, W: WS.whitePure })
drawSprite(gCheck, 57, 15, MASCOT_SPRITES.ws_38, { g: WS.emerald, W: WS.whitePure })
setPx(gCheck, 50, 11, WS.goldBright)
if (animState === 'celebrating') {
drawSprite(gSparkle, 16, 4, MASCOT_SPRITES.ws_37, { y: WS.violetSoft, W: WS.whitePure })
setPx(gSparkle, 12, 9, WS.cyanSoft)
setPx(gSparkle, 28, 3, WS.emeraldHi)
setPx(gSparkle, 60, 8, WS.goldBright)
}
}
if (animState === 'blocked') {
drawSprite(gAlert, 50, 16, MASCOT_SPRITES.ws_39, { o: WS.ink, W: WS.sweatHi, m: WS.sweatMid, d: WS.sweatDeep, D: WS.sweatDeep })
drawSprite(gAlert, 53, 4, MASCOT_SPRITES.ws_40, { o: WS.ink, A: reaction === '402' ? WS.coral : WS.amber })
setPx(gAlert, 57, 3, WS.coral)
setPx(gAlert, 52, 12, reaction === '429' ? WS.amberHi : WS.coral)
setPx(gAlert, 62, 12, reaction === '429' ? WS.amberHi : WS.coral)
}
return {
fxSparkle: compileGridToPaths(gSparkle),
fxAlert: compileGridToPaths(gAlert),
fxCheck: compileGridToPaths(gCheck),
fxSteam: compileGridToPaths(gSteam),
fxPackets: compileGridToPaths(gPackets),
fxNotes: compileGridToPaths(gNotes),
fxRadar: compileGridToPaths(gRadar)
}
}
const buildWorkstationLayers = ({ animState = 'writing', idleVariant = 'coffee', persona = null, pal = null, reaction = '' } = {}) => {
const { skin, outfit, accent, jewel } = extractColorRamps(persona, pal)
const ivKey = animState === 'standby' ? (idleVariant === 'phone' || idleVariant === 'music' ? idleVariant : 'coffee') : '-'
const rxKey = animState === 'blocked' ? String(reaction || '') : ''
const cacheKey = `${animState}|${ivKey}|${rxKey}|${skin.base}|${outfit.base}|${accent.bright}|${jewel.bright}`
const cached = _wsLayerCache.get(cacheKey)
if (cached) return cached
const backdrop = buildBackdropPaths(accent, animState, rxKey)
const deskBg = buildDeskAndMonitorShellPaths(accent, animState)
const { screenContent, screenAnim } = buildMonitorScenePaths(animState, accent, jewel, rxKey)
const { screenGlow, faceLight } = buildScreenLightPaths(animState, ivKey, accent)
const keyboardFg = buildKeyboardPaths(accent, animState)
const { poseA, poseB, poseAction, keySparks, headphonesOverlay } = buildHandsAndProps(animState, ivKey, skin, outfit, accent, jewel)
const fx = buildFxLayers(animState, ivKey, accent, jewel, rxKey)
const layers = Object.freeze({
backdrop,
deskBg,
screenContent,
screenAnim,
screenGlow,
faceLight,
keyboardFg,
keySparks,
poseA,
poseB,
poseAction,
headphonesOverlay,
fx: Object.freeze(fx)
})
return _wsLayerCache.set(cacheKey, layers)
}
const renderPathListJsx = (paths, keyPrefix) => {
if (!paths || !paths.length) return null
return paths.map((p, idx) => jsx('path', { d: p.d, fill: p.fill }, `${keyPrefix}${idx}`))
}
const resolvePersonaAndPalette = (role, memberName, sessionId, palOverride) => {
const normRole = normalizeAvatarRole(role, '', memberName)
const persona = getMemberPersona(normRole, memberName || '', sessionId || '')
const pal = palOverride || getAvatarPalette(normRole, persona)
return { normRole, persona, pal }
}
const PixelMascotGlyph = memo(function PixelMascotGlyph({
role = 'coder',
memberName = '',
sessionId = '',
persona: personaOverride = null,
svgRef = null,
animState = 'standby',
reaction = '',
idleVariant = '',
seed = '',
size = 46,
pal: palOverride = null
}) {
const resolved = personaOverride
? { normRole: personaOverride.role || normalizeAvatarRole(role), persona: personaOverride, pal: palOverride || getAvatarPalette(role, personaOverride) }
: resolvePersonaAndPalette(role, memberName, sessionId, palOverride)
const { normRole, persona, pal } = resolved
const lod = size >= 120 ? 'studio' : size >= 36 ? 'card' : 'micro'
const rx = resolveMascotReaction({ reaction, state: animState, activityKind: animState })
const st = resolveAvatarAnimState({ activityKind: animState, state: animState, role: normRole, reaction: rx })
const iv = resolveIdleVariant(seed || sessionId || memberName || normRole, normRole, idleVariant)
const ch = buildCharacterLayers({ persona, pal, animState: st, idleVariant: iv })
const ws = buildWorkstationLayers({ animState: st, idleVariant: iv, persona, pal, reaction: rx })
const isTyping = st === 'writing'
const faceLightPaths = ch.faceLight && ch.faceLight.length ? [...ch.faceLight, ...ws.faceLight] : ws.faceLight
const gWrap = (msName, paths, extraProps = null) =>
jsx('g', { 'data-ms-layer': msName, ...(extraProps || {}), children: renderPathListJsx(paths, `${msName}-`) }, msName)
const openHidden = ch.eyeMode === 'happy' || ch.eyeMode === 'squint' || ch.eyeMode === 'wide'
return jsxs('svg', {
ref: svgRef,
viewBox: MASCOT_VIEWBOX,
width: '100%',
height: '100%',
shapeRendering: 'crispEdges',
className: 'hsw-avatar-svg',
'data-ms-role': normRole,
'data-ms-persona': persona.variantId || normRole,
'data-ms-skin': persona.skinTone || 'porcelain',
'data-ms-face': persona.faceStyle || 'bright_anime',
'data-ms-hair': persona.hairstyle || 'twin_tails',
'data-ms-wardrobe': persona.wardrobe || 'cyber_hoodie',
'data-ms-acc': persona.accessory || 'code_clip',
'data-ms-state': st,
'data-ms-reaction': rx || undefined,
'data-ms-idle': st === 'standby' ? iv : undefined,
'data-ms-lod': lod,
'aria-hidden': 'true',
children: [
gWrap('backdrop', ws.backdrop),
gWrap('desk-bg', ws.deskBg),
gWrap('screen-content', ws.screenContent),
gWrap('screen-anim', ws.screenAnim),
jsxs(
'g',
{
'data-ms-layer': 'body-rig',
style: { transformOrigin: '39px 48px' },
children: [
gWrap('hair-back', ch.hairBack, { style: { transformOrigin: '39px 20px' } }),
gWrap('torso-wardrobe', ch.torso),
jsxs(
'g',
{
'data-ms-layer': 'head-rig',
style: { transformOrigin: '39px 34px' },
children: [
gWrap('face-base', ch.headBase),
jsxs(
'g',
{
'data-ms-layer': 'eyes-rig',
children: [
jsxs(
'g',
{
'data-ms-layer': 'eyes-open',
style: openHidden ? { opacity: 0 } : undefined,
children: [
gWrap('eyes-sclera', ch.eyesOpen),
gWrap('iris-group', ch.iris, { style: { transformOrigin: '36px 25px' } })
]
},
'eyes-open'
),
gWrap('eyes-blink', ch.eyesBlink, { style: { opacity: 0 } }),
gWrap('eyes-happy', ch.eyesHappy, { style: { opacity: ch.eyeMode === 'happy' ? 1 : 0 } }),
gWrap('eyes-squint', ch.eyesSquint, { style: { opacity: ch.eyeMode === 'squint' ? 1 : 0 } }),
gWrap('eyes-wide', ch.eyesWide, { style: { opacity: ch.eyeMode === 'wide' ? 1 : 0 } })
]
},
'eyes-rig'
),
gWrap('eyebrows', ch.brows),
gWrap('mouth', ch.mouth),
gWrap('hair-front', ch.hairFront),
gWrap('role-accessory', ch.accessory),
ws.headphonesOverlay.length ? gWrap('music-headphones', ws.headphonesOverlay) : null
]
},
'head-rig'
)
]
},
'body-rig'
),
gWrap('screen-glow', ws.screenGlow),
gWrap('face-light', faceLightPaths),
gWrap('keyboard-fg', ws.keyboardFg),
jsxs(
'g',
{
'data-ms-layer': 'hands-rig',
children: [
gWrap('pose-a', ws.poseA, { style: { opacity: isTyping ? 1 : 0 } }),
gWrap('pose-b', ws.poseB, { style: { opacity: 0 } }),
gWrap('pose-action', ws.poseAction, { style: { opacity: isTyping ? 0 : 1 } })
]
},
'hands-rig'
),
ws.keySparks.length ? gWrap('key-sparks', ws.keySparks) : null,
jsxs(
'g',
{
'data-ms-layer': 'fx-layer',
children: [
ws.fx.fxSparkle.length ? gWrap('fx-sparkle', ws.fx.fxSparkle, { style: { transformOrigin: '56px 10px' } }) : null,
ws.fx.fxAlert.length ? gWrap('fx-alert', ws.fx.fxAlert, { style: { transformOrigin: '56px 10px' } }) : null,
ws.fx.fxCheck.length ? gWrap('fx-check', ws.fx.fxCheck, { style: { transformOrigin: '56px 9px' } }) : null,
ws.fx.fxSteam.length ? gWrap('fx-steam', ws.fx.fxSteam, { style: { transformOrigin: '31px 36px' } }) : null,
ws.fx.fxPackets.length ? gWrap('fx-packets', ws.fx.fxPackets, { style: { transformOrigin: '54px 9px' } }) : null,
ws.fx.fxNotes.length ? gWrap('fx-notes', ws.fx.fxNotes, { style: { transformOrigin: '56px 10px' } }) : null,
ws.fx.fxRadar.length ? gWrap('fx-radar', ws.fx.fxRadar, { style: { transformOrigin: '56px 10px' } }) : null
]
},
'fx-layer'
)
]
})
})
const safeAnimate = (el, keyframes, opts) => {
if (!el || typeof el.animate !== 'function' || prefersReducedMotion()) return null
try {
return el.animate(keyframes, opts)
} catch {
return null
}
}
const attachPixelMascotWaapi = (svg, { animState = 'writing', idleVariant = 'coffee', seed = '', size = 48, includeBlink = true } = {}) => {
if (!svg || typeof svg.querySelector !== 'function' || prefersReducedMotion()) return []
const anims = []
const push = a => {
if (a) anims.push(a)
}
const loopAnim = (el, frames, duration, delay) => push(safeAnimate(el, frames, { duration, iterations: Infinity, delay }))
const layer = name => svg.querySelector(`[data-ms-layer="${name}"]`)
const body = layer('body-rig')
const head = layer('head-rig')
const hairBack = layer('hair-back')
const eyesOpen = layer('eyes-open')
const eyesBlink = layer('eyes-blink')
const iris = layer('iris-group')
const poseA = layer('pose-a')
const poseB = layer('pose-b')
const poseAction = layer('pose-action')
const screenAnim = layer('screen-anim')
const screenGlow = layer('screen-glow')
const faceLight = layer('face-light')
const keySparks = layer('key-sparks')
const fxSparkle = layer('fx-sparkle')
const fxAlert = layer('fx-alert')
const fxCheck = layer('fx-check')
const fxSteam = layer('fx-steam')
const fxPackets = layer('fx-packets')
const fxNotes = layer('fx-notes')
const fxRadar = layer('fx-radar')
const hs = hashSeed(`${seed}:${animState}:${idleVariant}`)
const allowMicro = size >= 24
const addBlink = (periodMs = 4400) => {
if (!includeBlink) return
const d = -(hs % periodMs)
loopAnim(eyesOpen, [{ opacity: 1, offset: 0, easing: 'steps(1, end)' }, { opacity: 0, offset: 0.92, easing: 'steps(1, end)' }, { opacity: 1, offset: 0.96, easing: 'steps(1, end)' }, { opacity: 1, offset: 1 }], periodMs, d)
loopAnim(eyesBlink, [{ opacity: 0, offset: 0, easing: 'steps(1, end)' }, { opacity: 1, offset: 0.92, easing: 'steps(1, end)' }, { opacity: 0, offset: 0.96, easing: 'steps(1, end)' }, { opacity: 0, offset: 1 }], periodMs, d)
}
if (animState === 'writing') {
const dStep = -(hs % 320)
const dGroove = -(hs % 640)
loopAnim(poseA, [{ opacity: 1, offset: 0, easing: 'steps(1, end)' }, { opacity: 0, offset: 0.5, easing: 'steps(1, end)' }, { opacity: 1, offset: 1 }], 320, dStep)
loopAnim(poseB, [{ opacity: 0, offset: 0, easing: 'steps(1, end)' }, { opacity: 1, offset: 0.5, easing: 'steps(1, end)' }, { opacity: 0, offset: 1 }], 320, dStep)
if (allowMicro) {
loopAnim(body, [{ transform: 'translate3d(0,0,0)', offset: 0, easing: 'steps(1, end)' }, { transform: 'translate3d(0,0.5px,0)', offset: 0.25, easing: 'steps(1, end)' }, { transform: 'translate3d(0,0,0)', offset: 0.5, easing: 'steps(1, end)' }, { transform: 'translate3d(0,0.5px,0)', offset: 0.75, easing: 'steps(1, end)' }, { transform: 'translate3d(0,0,0)', offset: 1 }], 640, dGroove)
loopAnim(hairBack, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0.4px,0.6px,0)' }, { transform: 'translate3d(0,0,0)' }], 640, dGroove - 90)
loopAnim(iris, [{ transform: 'translate3d(-0.8px,0,0)', offset: 0, easing: 'steps(1, end)' }, { transform: 'translate3d(-0.8px,0.6px,0)', offset: 0.68, easing: 'steps(1, end)' }, { transform: 'translate3d(-0.8px,0,0)', offset: 1 }], 1920, -(hs % 1920))
}
loopAnim(keySparks, [{ opacity: 0.95, transform: 'translate3d(0,0,0)', offset: 0, easing: 'steps(1, end)' }, { opacity: 0.35, transform: 'translate3d(0,-1px,0)', offset: 0.5, easing: 'steps(1, end)' }, { opacity: 0.95, transform: 'translate3d(0,0,0)', offset: 1 }], 320, dStep)
loopAnim(screenAnim, [{ opacity: 1, transform: 'translate3d(0,0,0)', offset: 0, easing: 'steps(1, end)' }, { opacity: 0.55, transform: 'translate3d(0,-2px,0)', offset: 0.33, easing: 'steps(1, end)' }, { opacity: 1, transform: 'translate3d(0,-4px,0)', offset: 0.66, easing: 'steps(1, end)' }, { opacity: 1, transform: 'translate3d(0,0,0)', offset: 1 }], 960, -(hs % 960))
loopAnim(screenGlow, [{ opacity: 0.78 }, { opacity: 1 }, { opacity: 0.82 }, { opacity: 0.98 }, { opacity: 0.78 }], 1120, -(hs % 1120))
addBlink(4800)
} else if (animState === 'thinking') {
const dT = -(hs % 2200)
if (allowMicro) {
loopAnim(body, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0.4px,-0.5px,0)' }, { transform: 'translate3d(0,0,0)' }], 2200, dT)
loopAnim(head, [{ transform: 'rotate(0deg)' }, { transform: 'rotate(3deg)' }, { transform: 'rotate(0deg)' }], 2200, dT)
loopAnim(iris, [{ transform: 'translate3d(0.4px,-0.18px,0)' }, { transform: 'translate3d(0.75px,-0.25px,0)' }, { transform: 'translate3d(0.4px,-0.18px,0)' }], 2200, dT)
}
loopAnim(fxSparkle, [{ opacity: 0.55, transform: 'translate3d(0,0.5px,0) rotate(0deg)' }, { opacity: 1, transform: 'translate3d(0,-1px,0) rotate(180deg)' }, { opacity: 0.55, transform: 'translate3d(0,0.5px,0) rotate(360deg)' }], 4200, -(hs % 4200))
loopAnim(screenAnim, [{ opacity: 0.45 }, { opacity: 1 }, { opacity: 0.45 }], 1800, -(hs % 1800))
addBlink(4200)
} else if (animState === 'reading' || animState === 'searching') {
const isSearch = animState === 'searching'
const dur = isSearch ? 1300 : 1700
const d = -(hs % dur)
if (allowMicro) {
loopAnim(body, [{ transform: 'translate3d(-0.6px,0.4px,0)' }, { transform: 'translate3d(-1px,0.7px,0)' }, { transform: 'translate3d(-0.6px,0.4px,0)' }], dur * 2, d)
loopAnim(iris, isSearch ? [{ transform: 'translate3d(-1.1px,-0.3px,0)' }, { transform: 'translate3d(-0.2px,0.3px,0)' }, { transform: 'translate3d(-1.1px,0.4px,0)' }, { transform: 'translate3d(-1.1px,-0.3px,0)' }] : [{ transform: 'translate3d(-1.1px,0,0)' }, { transform: 'translate3d(-0.1px,0,0)' }, { transform: 'translate3d(-1.1px,0,0)' }], dur, d)
}
loopAnim(screenAnim, isSearch ? [{ transform: 'translate3d(-2px,-3px,0)', opacity: 0.85 }, { transform: 'translate3d(2px,3px,0)', opacity: 1 }, { transform: 'translate3d(-2px,-3px,0)', opacity: 0.85 }] : [{ transform: 'translate3d(0,-3px,0)', opacity: 0.85 }, { transform: 'translate3d(0,9px,0)', opacity: 0.95 }, { transform: 'translate3d(0,-3px,0)', opacity: 0.85 }], dur * 1.4, d)
if (fxRadar) loopAnim(fxRadar, [{ opacity: 0.55, transform: 'translate3d(0,0,0)' }, { opacity: 1, transform: 'translate3d(-1px,-1px,0)' }, { opacity: 0.55, transform: 'translate3d(0,0,0)' }], 1300, d)
addBlink(4500)
} else if (animState === 'running') {
const d = -(hs % 1200)
if (allowMicro) loopAnim(head, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,0.8px,0)', offset: 0.18 }, { transform: 'translate3d(0,0,0)', offset: 0.36 }, { transform: 'translate3d(0,0,0)' }], 1800, -(hs % 1800))
loopAnim(screenAnim, [{ opacity: 0.65, transform: 'translate3d(0,1px,0)' }, { opacity: 1, transform: 'translate3d(0,0,0)' }, { opacity: 0.72, transform: 'translate3d(0,0.5px,0)' }, { opacity: 1, transform: 'translate3d(0,-0.5px,0)' }, { opacity: 0.65, transform: 'translate3d(0,1px,0)' }], 1100, d)
loopAnim(faceLight, [{ opacity: 0.55 }, { opacity: 1 }, { opacity: 0.55 }], 1100, d)
addBlink(4600)
} else if (animState === 'waiting_tool') {
const dS = -(hs % 2600)
if (allowMicro) {
loopAnim(body, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,-0.5px,0)' }, { transform: 'translate3d(0,0,0)' }], 3200, -(hs % 3200))
loopAnim(poseAction, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,-1.5px,0)', offset: 0.45 }, { transform: 'translate3d(0,-1.5px,0)', offset: 0.58 }, { transform: 'translate3d(0,0,0)', offset: 0.75 }, { transform: 'translate3d(0,0,0)' }], 5200, -(hs % 5200))
}
loopAnim(fxSteam, [{ opacity: 0.2, transform: 'translate3d(0,1.5px,0)' }, { opacity: 0.92, transform: 'translate3d(0.5px,-0.5px,0)' }, { opacity: 0.15, transform: 'translate3d(-0.5px,-2.5px,0)' }], 2600, dS)
loopAnim(screenAnim, [{ opacity: 0.4 }, { opacity: 1 }, { opacity: 0.4 }], 1800, dS)
addBlink(3800)
} else if (animState === 'coordinating') {
const dP = -(hs % 1500)
if (allowMicro) {
loopAnim(poseAction, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,-1px,0)' }, { transform: 'translate3d(0,0,0)' }], 920, -(hs % 920))
loopAnim(head, [{ transform: 'rotate(-1deg)' }, { transform: 'rotate(2deg)' }, { transform: 'rotate(-1deg)' }], 1840, -(hs % 1840))
}
loopAnim(fxPackets, [{ opacity: 0.2, transform: 'translate3d(-2px,2px,0)' }, { opacity: 1, transform: 'translate3d(0.5px,-0.5px,0)' }, { opacity: 0, transform: 'translate3d(3px,-3px,0)' }], 1500, dP)
loopAnim(screenAnim, [{ opacity: 0.5 }, { opacity: 1 }, { opacity: 0.5 }], 1500, dP)
addBlink(4200)
} else if (animState === 'reviewing') {
const dR = -(hs % 2400)
if (allowMicro) {
loopAnim(body, [{ transform: 'translate3d(-0.5px,0,0)' }, { transform: 'translate3d(-0.9px,0.5px,0)' }, { transform: 'translate3d(-0.5px,0,0)' }], 2400, dR)
loopAnim(poseAction, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(-0.8px,-0.8px,0)' }, { transform: 'translate3d(0,0,0)' }], 2400, dR)
}
loopAnim(screenAnim, [{ opacity: 0.45 }, { opacity: 1 }, { opacity: 0.85 }, { opacity: 1 }, { opacity: 0.45 }], 2400, dR)
loopAnim(fxCheck, [{ opacity: 0.35, transform: 'scale(0.88)' }, { opacity: 1, transform: 'scale(1.08)' }, { opacity: 0.35, transform: 'scale(0.88)' }], 2400, dR)
} else if (animState === 'standby') {
if (idleVariant === 'music') {
const dBeat = -(hs % 1160)
if (allowMicro) {
loopAnim(head, [{ transform: 'translate3d(0,0,0) rotate(-2deg)' }, { transform: 'translate3d(0,0.8px,0) rotate(2deg)' }, { transform: 'translate3d(0,0,0) rotate(-2deg)' }], 1160, dBeat)
loopAnim(hairBack, [{ transform: 'rotate(-1.5deg)' }, { transform: 'rotate(2deg)' }, { transform: 'rotate(-1.5deg)' }], 1160, dBeat - 90)
}
loopAnim(fxNotes, [{ opacity: 0.35, transform: 'translate3d(0,1.5px,0)' }, { opacity: 1, transform: 'translate3d(0.6px,-1px,0)' }, { opacity: 0.35, transform: 'translate3d(-0.6px,-2.5px,0)' }], 2320, dBeat)
addBlink(4400)
} else if (idleVariant === 'phone') {
const dPh = -(hs % 2100)
if (allowMicro) {
loopAnim(body, [{ transform: 'translate3d(0.4px,0,0)' }, { transform: 'translate3d(0.4px,-0.5px,0)' }, { transform: 'translate3d(0.4px,0,0)' }], 3600, -(hs % 3600))
loopAnim(iris, [{ transform: 'translate3d(-0.3px,1px,0)' }, { transform: 'translate3d(0.2px,1px,0)' }, { transform: 'translate3d(-0.3px,1px,0)' }], 2100, dPh)
loopAnim(poseAction, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,-0.5px,0)' }, { transform: 'translate3d(0,0,0)' }], 2100, dPh)
}
loopAnim(faceLight, [{ opacity: 0.55 }, { opacity: 1 }, { opacity: 0.55 }], 2100, dPh)
addBlink(4200)
} else {
const dB = -(hs % 3800)
if (allowMicro) {
loopAnim(body, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,-0.6px,0)' }, { transform: 'translate3d(0,0,0)' }], 3800, dB)
loopAnim(poseAction, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,-1.6px,0)', offset: 0.45 }, { transform: 'translate3d(0,-1.6px,0)', offset: 0.58 }, { transform: 'translate3d(0,0,0)', offset: 0.74 }, { transform: 'translate3d(0,0,0)' }], 5600, -(hs % 5600))
}
loopAnim(fxSteam, [{ opacity: 0.18, transform: 'translate3d(0,1.5px,0)' }, { opacity: 0.88, transform: 'translate3d(0.6px,-0.5px,0)' }, { opacity: 0.14, transform: 'translate3d(-0.5px,-2.5px,0)' }], 2800, -(hs % 2800))
addBlink(4800)
}
loopAnim(screenAnim, [{ opacity: 0.35 }, { opacity: 0.85 }, { opacity: 0.35 }], 3600, -(hs % 3600))
} else if (animState === 'done' || animState === 'celebrating') {
const dur = animState === 'celebrating' ? 1400 : 2200
const dD = -(hs % dur)
if (allowMicro) {
loopAnim(body, [{ transform: 'translate3d(0,0,0)' }, { transform: `translate3d(0,${animState === 'celebrating' ? '-1.6px' : '-1px'},0)` }, { transform: 'translate3d(0,0,0)' }], dur, dD)
loopAnim(poseAction, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,-1.6px,0)' }, { transform: 'translate3d(0,0,0)' }], dur, dD)
}
loopAnim(fxCheck, [{ opacity: 0.55, transform: 'scale(0.9)' }, { opacity: 1, transform: 'scale(1.12)' }, { opacity: 0.55, transform: 'scale(0.9)' }], dur, dD)
if (fxSparkle) loopAnim(fxSparkle, [{ opacity: 0.35, transform: 'translate3d(0,1px,0) scale(0.85)' }, { opacity: 1, transform: 'translate3d(0,-1.5px,0) scale(1.15)' }, { opacity: 0.35, transform: 'translate3d(0,1px,0) scale(0.85)' }], 1100, dD)
} else if (animState === 'blocked') {
const dA = -(hs % 1400)
if (allowMicro) loopAnim(body, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(-0.8px,0,0)', offset: 0.06 }, { transform: 'translate3d(0.8px,0,0)', offset: 0.12 }, { transform: 'translate3d(0,0,0)', offset: 0.18 }, { transform: 'translate3d(0,0,0)' }], 2200, -(hs % 2200))
loopAnim(fxAlert, [{ opacity: 0.55, transform: 'translate3d(0,0,0)' }, { opacity: 1, transform: 'translate3d(0,0.8px,0)' }, { opacity: 0.55, transform: 'translate3d(0,0,0)' }], 1400, dA)
loopAnim(screenAnim, [{ opacity: 0.35 }, { opacity: 1 }, { opacity: 0.35 }], 1100, dA)
}
return anims
}
const _avTracked = new Map()
let _avIo = null
let _avVisBound = false
const cancelAnimList = anims => {
if (!anims || !anims.length) return
for (const a of anims) {
try {
a.cancel()
} catch {
}
}
}
const syncAvPlayback = entry => {
if (!entry) return
const hidden = typeof document !== 'undefined' && Boolean(document.hidden)
const shouldRun = !hidden && !prefersReducedMotion() && entry.visible !== false
const apply = list => {
if (!list || !list.length) return
for (const a of list) {
try {
if (a.playState === 'finished') continue
if (shouldRun && a.playState === 'paused') a.play()
else if (!shouldRun && (a.playState === 'running' || a.playState === 'pending')) a.pause()
} catch {
}
}
}
apply(entry.ambient)
apply(entry.state)
}
const disposeAvatarFx = () => {
for (const rec of _avTracked.values()) {
cancelAnimList(rec.ambient)
cancelAnimList(rec.state)
}
_avTracked.clear()
if (_avIo) {
try {
_avIo.disconnect()
} catch {
}
_avIo = null
}
if (_avVisBound && typeof document !== 'undefined') {
document.removeEventListener('visibilitychange', onAvVisibility)
_avVisBound = false
}
}
function onAvVisibility() {
for (const [wrap, entry] of [..._avTracked.entries()]) {
if (wrap && wrap.isConnected === false) {
cancelAnimList(entry.ambient)
cancelAnimList(entry.state)
if (_avIo) {
try {
_avIo.unobserve(wrap)
} catch {
}
}
_avTracked.delete(wrap)
continue
}
syncAvPlayback(entry)
}
if (_avTracked.size === 0) disposeAvatarFx()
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
rec.visible = Boolean(ie.isIntersecting)
syncAvPlayback(rec)
}
},
{ rootMargin: '40px' }
)
}
}
const registerAvAnims = (wrap, slot, anims) => {
if (!wrap || !anims || !anims.length) return
ensureAvObservers()
let rec = _avTracked.get(wrap)
const isNew = !rec
if (!rec) {
rec = { ambient: [], state: [], visible: true }
_avTracked.set(wrap, rec)
}
if (rec[slot] && rec[slot].length) cancelAnimList(rec[slot])
rec[slot] = anims
if (isNew && _avIo) {
try {
_avIo.observe(wrap)
} catch {
}
}
syncAvPlayback(rec)
}
const releaseAvAnims = (wrap, slot, anims) => {
cancelAnimList(anims)
if (!wrap) return
const rec = _avTracked.get(wrap)
if (!rec) return
if (rec[slot] === anims) rec[slot] = []
if (!rec.ambient.length && !rec.state.length) {
if (_avIo) {
try {
_avIo.unobserve(wrap)
} catch {
}
}
_avTracked.delete(wrap)
if (_avTracked.size === 0) disposeAvatarFx()
}
}
const useMascotAvatarWaapi = (wrapRef, svgRef, auraRef, { animState, idleVariant, size = 48, animated = true, seed = '', reducedMotion = false }) => {
const motionOff = !animated || reducedMotion || prefersReducedMotion()
useEffect(() => {
const wrap = wrapRef.current
const svg = svgRef.current
if (!wrap || !svg || motionOff || typeof window === 'undefined') return undefined
const eyesOpen = svg.querySelector('[data-ms-layer="eyes-open"]')
const eyesBlink = svg.querySelector('[data-ms-layer="eyes-blink"]')
const hs = hashSeed(seed || 'ambient')
const periodMs = 4200 + (hs % 900)
const d = -(hs % periodMs)
const ambientAnims = []
const a1 = safeAnimate(eyesOpen, [{ opacity: 1, offset: 0, easing: 'steps(1, end)' }, { opacity: 0, offset: 0.92, easing: 'steps(1, end)' }, { opacity: 1, offset: 0.96, easing: 'steps(1, end)' }, { opacity: 1, offset: 1 }], { duration: periodMs, iterations: Infinity, delay: d })
const a2 = safeAnimate(eyesBlink, [{ opacity: 0, offset: 0, easing: 'steps(1, end)' }, { opacity: 1, offset: 0.92, easing: 'steps(1, end)' }, { opacity: 0, offset: 0.96, easing: 'steps(1, end)' }, { opacity: 0, offset: 1 }], { duration: periodMs, iterations: Infinity, delay: d })
if (a1) ambientAnims.push(a1)
if (a2) ambientAnims.push(a2)
if (!ambientAnims.length) return undefined
registerAvAnims(wrap, 'ambient', ambientAnims)
return () => releaseAvAnims(wrap, 'ambient', ambientAnims)
}, [motionOff, seed, wrapRef, svgRef])
useEffect(() => {
const wrap = wrapRef.current
const svg = svgRef.current
const aura = auraRef.current
if (!wrap || !svg || motionOff || typeof window === 'undefined') return undefined
const anims = attachPixelMascotWaapi(svg, { animState, idleVariant, seed, size, includeBlink: false })
const hs = hashSeed(seed || animState)
if (aura) {
let auraAnim = null
if (animState === 'writing' || animState === 'running' || animState === 'coordinating' || animState === 'celebrating') {
auraAnim = safeAnimate(aura, [{ opacity: 0.44 }, { opacity: 0.8 }, { opacity: 0.44 }], { duration: 1200, iterations: Infinity, delay: -(hs % 1200) })
} else if (animState === 'thinking' || animState === 'reading' || animState === 'searching' || animState === 'reviewing') {
auraAnim = safeAnimate(aura, [{ opacity: 0.3 }, { opacity: 0.66 }, { opacity: 0.3 }], { duration: 1850, iterations: Infinity, delay: -(hs % 1850) })
} else if (animState === 'blocked') {
auraAnim = safeAnimate(aura, [{ opacity: 0.34, transform: 'scale(0.96)' }, { opacity: 0.88, transform: 'scale(1.04)' }, { opacity: 0.34, transform: 'scale(0.96)' }], { duration: 1300, iterations: Infinity, delay: -(hs % 1300) })
} else if (animState === 'standby' || animState === 'waiting_tool') {
auraAnim = safeAnimate(aura, [{ opacity: 0.14 }, { opacity: 0.28 }, { opacity: 0.14 }], { duration: 3600, iterations: Infinity, delay: -(hs % 3600) })
}
if (auraAnim) anims.push(auraAnim)
}
if (!anims.length) return undefined
registerAvAnims(wrap, 'state', anims)
return () => releaseAvAnims(wrap, 'state', anims)
}, [animState, idleVariant, size, motionOff, seed, wrapRef, svgRef, auraRef])
}
const RoleAvatar = memo(function RoleAvatar({
role = 'coder',
memberName = '',
size = 44,
retired = false,
state = '',
phase = '',
activityKind = '',
reaction = '',
idleVariant = '',
seed = '',
animated = true,
throttled = false,
className = '',
onInspect = null,
inspectLabel = ''
}) {
const { displayMode, reducedMotion } = useContext(CockpitContext)
const norm = normalizeAvatarRole(role, '', memberName)
const persona = getMemberPersona(norm, memberName, seed)
const pal = getAvatarPalette(norm, persona)
const rx = resolveMascotReaction({ reaction, state, activityKind })
const animState = resolveAvatarAnimState({ state, phase, activityKind, role: norm, retired, reaction: rx })
const resolvedSeed = seed || memberName || `${norm}:${size}`
const resolvedIdle = resolveIdleVariant(resolvedSeed, norm, idleVariant)
const effectiveReduced = reducedMotion || prefersReducedMotion()
const isLive = Boolean(animated) && !throttled && !effectiveReduced && !retired && displayMode !== 'Minimal'
const wrapRef = useRef(null)
const svgRef = useRef(null)
const auraRef = useRef(null)
const interactive = typeof onInspect === 'function'
useMascotAvatarWaapi(wrapRef, svgRef, auraRef, {
animState,
idleVariant: resolvedIdle,
size,
animated: isLive,
seed: resolvedSeed,
reducedMotion: effectiveReduced
})
return jsxs('span', {
ref: wrapRef,
role: interactive ? 'button' : undefined,
tabIndex: interactive ? 0 : undefined,
className: joinClasses('hsw-avatar', retired && 'hsw-avatar-retired', interactive && 'hsw-avatar-inspectable', className),
'data-av-role': norm,
'data-av-persona': persona.variantId || 'canonical',
'data-av-state': animState,
'data-av-reaction': rx || undefined,
'data-av-idle': animState === 'standby' ? resolvedIdle : undefined,
'data-av-live': isLive ? '1' : '0',
'data-av-throttled': throttled ? '1' : undefined,
'data-av-reduced-motion': effectiveReduced ? '1' : undefined,
title: interactive ? inspectLabel || undefined : undefined,
'aria-label': interactive ? inspectLabel || `Inspect ${norm} mascot` : undefined,
'aria-hidden': interactive ? undefined : 'true',
onClick: interactive
? e => {
e.stopPropagation()
onInspect()
}
: undefined,
onKeyDown: interactive
? e => {
if (e.key === 'Enter' || e.key === ' ') {
e.preventDefault()
e.stopPropagation()
onInspect()
}
}
: undefined,
style: {
width: `${size}px`,
height: `${size}px`,
minWidth: `${size}px`,
color: pal.fg,
backgroundColor: pal.bg,
borderColor: animState === 'blocked' ? undefined : pal.bd
},
children: [
jsx('span', { ref: auraRef, className: 'hsw-av-aura' }, 'aura'),
jsx(
PixelMascotGlyph,
{
role: norm,
memberName,
sessionId: seed,
persona,
svgRef,
animState,
reaction: rx,
idleVariant: resolvedIdle,
seed: resolvedSeed,
size,
pal
},
'glyph'
)
]
})
})
const RANK_TIERS = [
{ level: 1, minXp: 0, title: 'Swarm Initiate' },
{ level: 2, minXp: 150, title: 'Lane Operator' },
{ level: 3, minXp: 400, title: 'Wave Tactician' },
{ level: 4, minXp: 800, title: 'Cache Architect' },
{ level: 5, minXp: 1400, title: 'Pod Commander' },
{ level: 6, minXp: 2200, title: 'Pyramid Maestro' },
{ level: 7, minXp: 3300, title: 'Swarm Overlord' },
{ level: 8, minXp: 4800, title: 'Grand Orchestrator' }
]
const ACHIEVEMENT_DEFS = [
{ id: 'first_wave', tone: 'good' },
{ id: 'cache_master', tone: 'info' },
{ id: 'yield_saver', tone: 'warn' },
{ id: 'clean_sweep', tone: 'good' },
{ id: 'pyramid_commander', tone: 'violet' },
{ id: 'streak_flame', tone: 'warn' },
{ id: 'conflict_resolver', tone: 'good' },
{ id: 'resilient_recovery', tone: 'info' }
]
const createEmptyGamificationProfile = () => ({
version: 1,
totalXp: 0,
completedPackets: 0,
completedRuns: 0,
totalTokensSaved: 0,
currentStreak: 0,
bestStreak: 0,
maxWorkersSeen: 0,
bestCacheHitPct: 0,
unlockedBadges: [],
seenRuns: {}
})
const normalizeGamificationProfile = raw => {
const src = raw && typeof raw === 'object' ? raw : {}
const seenRaw = src.seenRuns && typeof src.seenRuns === 'object' ? src.seenRuns : {}
const seenRuns = {}
const keys = Object.keys(seenRaw).slice(-32)
for (const k of keys) {
const entry = seenRaw[k]
if (!entry || typeof entry !== 'object') continue
seenRuns[k] = {
completedPackets: Math.max(0, Number(entry.completedPackets || 0) || 0),
stepsCount: Math.max(0, Number(entry.stepsCount || 0) || 0),
tokensSaved: Math.max(0, Number(entry.tokensSaved || 0) || 0),
finished: Boolean(entry.finished),
breakerSeen: Boolean(entry.breakerSeen)
}
}
const unlockedBadges = Array.isArray(src.unlockedBadges)
? [...new Set(src.unlockedBadges.map(v => String(v || '').trim()).filter(Boolean))]
: []
return {
version: 1,
totalXp: Math.max(0, Math.round(Number(src.totalXp || 0) || 0)),
completedPackets: Math.max(0, Math.round(Number(src.completedPackets || 0) || 0)),
completedRuns: Math.max(0, Math.round(Number(src.completedRuns || 0) || 0)),
totalTokensSaved: Math.max(0, Math.round(Number(src.totalTokensSaved || 0) || 0)),
currentStreak: Math.max(0, Math.round(Number(src.currentStreak || 0) || 0)),
bestStreak: Math.max(0, Math.round(Number(src.bestStreak || 0) || 0)),
maxWorkersSeen: Math.max(0, Math.round(Number(src.maxWorkersSeen || 0) || 0)),
bestCacheHitPct: Math.max(0, Math.min(100, Number(src.bestCacheHitPct || 0) || 0)),
unlockedBadges,
seenRuns
}
}
const $gamification = safeAtom(createEmptyGamificationProfile())
const getRankForXp = xpRaw => {
const xp = Math.max(0, Math.round(Number(xpRaw) || 0))
const lastTier = RANK_TIERS[RANK_TIERS.length - 1]
if (xp >= lastTier.minXp) {
const extraLevels = Math.floor((xp - lastTier.minXp) / 1800)
const level = lastTier.level + extraLevels
const floorXp = lastTier.minXp + extraLevels * 1800
const nextXp = floorXp + 1800
const xpInLevel = xp - floorXp
return {
level,
title: lastTier.title,
xp,
xpInLevel,
xpForNextLevel: 1800,
progressPct: Math.min(100, Math.round((xpInLevel / 1800) * 100))
}
}
let tier = RANK_TIERS[0]
let nextTier = RANK_TIERS[1]
for (let i = 0; i < RANK_TIERS.length; i++) {
if (xp >= RANK_TIERS[i].minXp) {
tier = RANK_TIERS[i]
nextTier = RANK_TIERS[i + 1] || null
}
}
const span = Math.max(1, (nextTier ? nextTier.minXp : tier.minXp + 1800) - tier.minXp)
const xpInLevel = xp - tier.minXp
return {
level: tier.level,
title: tier.title,
xp,
xpInLevel,
xpForNextLevel: span,
progressPct: Math.min(100, Math.round((xpInLevel / span) * 100))
}
}
const isWaveCompletedState = state => {
if (!state || !state.hasRun || !state.run) return false
const st = String(state.run.status || '').toLowerCase()
if (st === 'completed' || st === 'done' || st === 'shipped' || st === 'integrated') return true
return state.run.totalPackets > 0 && state.run.completedPackets >= state.run.totalPackets && state.run.failedPackets === 0
}
const computeTelemetryDeltas = (prevState, nextState) => {
const prevSteps = prevState && prevState.telemetry ? Number(prevState.telemetry.stepsCount || 0) : 0
const nextSteps = nextState && nextState.telemetry ? Number(nextState.telemetry.stepsCount || 0) : 0
const prevSaved = prevState && prevState.telemetry ? Number(prevState.telemetry.yieldTokensSaved || 0) : 0
const nextSaved = nextState && nextState.telemetry ? Number(nextState.telemetry.yieldTokensSaved || 0) : 0
const prevCached = prevState && prevState.telemetry ? Number(prevState.telemetry.cachedTokens || 0) : 0
const nextCached = nextState && nextState.telemetry ? Number(nextState.telemetry.cachedTokens || 0) : 0
const stepsDelta = Math.max(0, nextSteps - prevSteps)
const yieldDelta = Math.max(0, nextSaved - prevSaved)
const cachedDelta = Math.max(0, nextCached - prevCached)
const tokensDelta = yieldDelta > 0 ? yieldDelta : cachedDelta
const popups = []
if (stepsDelta > 0) popups.push({ kind: 'steps', text: `+${stepsDelta} ${stepsDelta === 1 ? 'step' : 'steps'}`, value: stepsDelta })
if (tokensDelta > 0) popups.push({ kind: 'tokens', text: `+${formatCompact(tokensDelta)} tok`, value: tokensDelta })
return { stepsDelta, tokensDelta, yieldDelta, cachedDelta, popups }
}
const applySwarmSnapshotToGamification = (profileRaw, state) => {
const prev = normalizeGamificationProfile(profileRaw)
const emptyDeltas = {
stepsDelta: 0,
tokensDelta: 0,
xpDelta: 0,
levelUp: false,
newlyUnlockedBadges: [],
waveCompleted: false,
popups: []
}
if (!state || !state.hasRun || !state.run) {
return { nextProfile: prev, deltas: emptyDeltas, changed: false }
}
const runKey = state.run.id || `goal:${state.run.goal || 'active'}`
const prevRun = prev.seenRuns[runKey] || {
completedPackets: 0,
stepsCount: 0,
tokensSaved: 0,
finished: false,
breakerSeen: false
}
const curPackets = Math.max(0, Number(state.run.completedPackets || 0) || 0)
const curSteps = Math.max(curPackets, Number((state.telemetry && state.telemetry.stepsCount) || 0) || 0)
const curSaved = Math.max(
0,
Number((state.telemetry && state.telemetry.yieldTokensSaved) || 0) +
Number((state.telemetry && state.telemetry.cachedTokens) || 0)
)
const curCachePct = Math.max(0, Number((state.telemetry && state.telemetry.cacheHitPct) || 0) || 0)
const curWorkersCount = Math.max(
Array.isArray(state.workers) ? state.workers.length : 0,
Number((state.scaling && state.scaling.activeWorkers) || 0) || 0
)
const breakerTripped = Boolean(state.circuitBreaker && state.circuitBreaker.tripped)
const hasFailed = (state.run.failedPackets || 0) > 0
const hasConflicts = Boolean(state.workspace && state.workspace.conflicts > 0)
const waveDoneNow = isWaveCompletedState(state)
const packetsDelta = Math.max(0, curPackets - prevRun.completedPackets)
const stepsDelta = Math.max(0, curSteps - prevRun.stepsCount)
const tokensDelta = Math.max(0, curSaved - prevRun.tokensSaved)
const newlyFinished = waveDoneNow && !prevRun.finished
const breakerSeen = prevRun.breakerSeen || breakerTripped
let xpDelta = 0
xpDelta += packetsDelta * 25
const prevTokBuckets = Math.floor(prevRun.tokensSaved / 5000)
const nextTokBuckets = Math.floor(Math.max(prevRun.tokensSaved, curSaved) / 5000)
xpDelta += Math.max(0, nextTokBuckets - prevTokBuckets) * 10
if (newlyFinished) {
xpDelta += 100
if (curCachePct >= 75) xpDelta += 40
if (!hasFailed && !hasConflicts) xpDelta += 50
if (state.scaling && state.scaling.mode === 'pyramid' && curWorkersCount > 12) xpDelta += 30
}
let nextStreak = prev.currentStreak
if (breakerTripped || hasFailed) {
nextStreak = 0
} else if (packetsDelta > 0) {
nextStreak += packetsDelta
}
const nextBestStreak = Math.max(prev.bestStreak, nextStreak)
const nextCompletedPackets = prev.completedPackets + packetsDelta
const nextCompletedRuns = prev.completedRuns + (newlyFinished ? 1 : 0)
const nextTokensSaved = prev.totalTokensSaved + tokensDelta
const nextMaxWorkers = Math.max(prev.maxWorkersSeen, curWorkersCount)
const nextBestCache = Math.max(prev.bestCacheHitPct, curCachePct)
const nextTotalXp = prev.totalXp + xpDelta
const badgeSet = new Set(prev.unlockedBadges)
const newlyUnlockedBadges = []
const unlock = id => {
if (!badgeSet.has(id)) {
badgeSet.add(id)
newlyUnlockedBadges.push(id)
}
}
if (nextCompletedPackets >= 1) unlock('first_wave')
if (nextBestCache >= 80) unlock('cache_master')
if (nextTokensSaved >= 25000) unlock('yield_saver')
if (newlyFinished && !hasFailed && !hasConflicts) unlock('clean_sweep')
if ((state.scaling && state.scaling.mode === 'pyramid' && nextMaxWorkers > 12) || nextMaxWorkers > 12) unlock('pyramid_commander')
if (nextBestStreak >= 5) unlock('streak_flame')
if (newlyFinished && state.workspace && state.workspace.isGitWorktree && !hasConflicts) unlock('conflict_resolver')
if (breakerSeen && (curPackets >= 1 || newlyFinished)) unlock('resilient_recovery')
const nextSeenRuns = {
...prev.seenRuns,
[runKey]: {
completedPackets: Math.max(prevRun.completedPackets, curPackets),
stepsCount: Math.max(prevRun.stepsCount, curSteps),
tokensSaved: Math.max(prevRun.tokensSaved, curSaved),
finished: prevRun.finished || newlyFinished,
breakerSeen
}
}
const prunedProfile = normalizeGamificationProfile({
version: 1,
totalXp: nextTotalXp,
completedPackets: nextCompletedPackets,
completedRuns: nextCompletedRuns,
totalTokensSaved: nextTokensSaved,
currentStreak: nextStreak,
bestStreak: nextBestStreak,
maxWorkersSeen: nextMaxWorkers,
bestCacheHitPct: nextBestCache,
unlockedBadges: [...badgeSet],
seenRuns: nextSeenRuns
})
const prevRank = getRankForXp(prev.totalXp)
const nextRank = getRankForXp(prunedProfile.totalXp)
const popups = []
if (stepsDelta > 0) popups.push({ kind: 'steps', text: `+${stepsDelta} ${stepsDelta === 1 ? 'step' : 'steps'}`, value: stepsDelta })
if (tokensDelta > 0) popups.push({ kind: 'tokens', text: `+${formatCompact(tokensDelta)} tok`, value: tokensDelta })
if (xpDelta > 0) popups.push({ kind: 'xp', text: `+${xpDelta} XP`, value: xpDelta })
const changed =
packetsDelta > 0 ||
stepsDelta > 0 ||
tokensDelta > 0 ||
xpDelta > 0 ||
newlyFinished ||
newlyUnlockedBadges.length > 0 ||
nextMaxWorkers !== prev.maxWorkersSeen ||
nextBestCache !== prev.bestCacheHitPct ||
nextStreak !== prev.currentStreak ||
breakerSeen !== prevRun.breakerSeen
return {
nextProfile: prunedProfile,
changed,
deltas: {
stepsDelta,
tokensDelta,
xpDelta,
levelUp: nextRank.level > prevRank.level,
newlyUnlockedBadges,
waveCompleted: newlyFinished,
popups
}
}
}
const MAX_ABSORB_CHIPS = 4
const MAX_GLOBAL_FX_NODES = 48
const ABSORB_IMPACT_MS = 620
const ABSORB_CHIP_LIFE_MS = 680
const ABSORB_COUNT_MS = 320
const ABSORB_STAGGER_X = [0, -12, 12, -6]
const FX_LAYER_ID = 'hermes-swarm-fx-layer'
const _activeChips = new Set()
const _lastAbsorbByKey = new Map()
const TONE_PALETTE = {
steps: { fg: 'var(--hsw-info-fg)', bg: 'var(--hsw-info-bg)', border: 'var(--hsw-info-fg)' },
tokens: { fg: 'var(--hsw-warn-fg)', bg: 'var(--hsw-warn-bg)', border: 'var(--hsw-warn-fg)' },
xp: { fg: 'var(--hsw-violet-fg)', bg: 'var(--hsw-violet-bg)', border: 'var(--hsw-violet-fg)' },
good: { fg: 'var(--hsw-good-fg)', bg: 'var(--hsw-good-bg)', border: 'var(--hsw-good-fg)' },
bad: { fg: 'var(--hsw-bad-fg)', bg: 'var(--hsw-bad-bg)', border: 'var(--hsw-bad-fg)' }
}
let fxLayerEl = null
const getFxLayer = () => {
if (typeof document === 'undefined' || !document.body || document.hidden) return null
if (fxLayerEl && fxLayerEl.isConnected) return fxLayerEl
const existing = document.getElementById(FX_LAYER_ID)
const el = existing || document.createElement('div')
el.id = FX_LAYER_ID
el.className = 'hsw-fx-layer'
el.setAttribute('aria-hidden', 'true')
if (!existing) document.body.appendChild(el)
fxLayerEl = el
return el
}
const disposeFxLayer = () => {
_activeChips.clear()
if (!fxLayerEl) return
try {
fxLayerEl.remove()
} catch {
}
fxLayerEl = null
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
return {
cx: Math.max(24, Math.min(vw - 24, rect.left + rect.width / 2)),
cy: Math.max(12, Math.min(vh - 12, rect.top + rect.height / 2)),
nearTop: rect.top < 40
}
}
const spawnAbsorbFlight = ({ targetEl, text, tone = 'steps', dx = 0, metricKey = '', ownedNodes, ownedTimers }) => {
if (prefersReducedMotion()) return
const layer = getFxLayer()
const pt = measureAnchor(targetEl)
if (!layer || !pt || typeof document === 'undefined') return
trimFxLayer(layer)
const pal = TONE_PALETTE[tone] || TONE_PALETTE.good
const estW = Math.max(24, Math.round(String(text || '').length * 5.6 + 12))
const chipX = pt.cx + dx
let apexY = pt.nearTop ? 18 : -26
for (let tier = 0; tier <= 3; tier++) {
const rawApex = pt.nearTop ? 18 + tier * 16 : -26 - tier * 16
const candY = pt.cy + rawApex
let overlaps = false
for (const a of _activeChips) {
if (Math.abs(chipX - a.x) < (estW + a.estW) / 2 + 6 && Math.abs(candY - a.y) < 15) {
overlaps = true
break
}
}
apexY = rawApex
if (!overlaps) break
}
const entry = { x: chipX, y: pt.cy + apexY, estW }
_activeChips.add(entry)
const chipEl = document.createElement('span')
chipEl.className = `hsw-absorb-chip hsw-absorb-chip-overlay hsw-tone-${tone === 'steps' ? 'info' : tone === 'tokens' ? 'warn' : tone === 'xp' ? 'violet' : 'good'}`
chipEl.setAttribute('data-hsw-fx-chip', '1')
if (metricKey) chipEl.setAttribute('data-fx-key', metricKey)
chipEl.setAttribute('aria-hidden', 'true')
chipEl.textContent = text
chipEl.style.left = `${pt.cx.toFixed(1)}px`
chipEl.style.top = `${pt.cy.toFixed(1)}px`
chipEl.style.color = pal.fg
chipEl.style.backgroundColor = pal.bg
chipEl.style.borderColor = pal.border
layer.appendChild(chipEl)
if (ownedNodes) ownedNodes.add(chipEl)
let cleaned = false
const removeChip = () => {
if (cleaned) return
cleaned = true
_activeChips.delete(entry)
if (ownedNodes) ownedNodes.delete(chipEl)
try {
chipEl.remove()
} catch {
}
}
const spawnY = pt.nearTop ? 6 : -6
const anim = safeAnimate(
chipEl,
[
{ transform: `translate3d(calc(-50% + ${(dx * 0.35).toFixed(1)}px), calc(-50% + ${spawnY}px), 0) scale(0.76)`, opacity: 0, offset: 0 },
{ transform: `translate3d(calc(-50% + ${dx}px), calc(-50% + ${apexY}px), 0) scale(1)`, opacity: 0.98, offset: 0.22 },
{ transform: `translate3d(calc(-50% + ${dx}px), calc(-50% + ${apexY - 2}px), 0) scale(0.96)`, opacity: 0.92, offset: 0.48 },
{ transform: 'translate3d(-50%, -50%, 0) scale(0.58)', opacity: 0, offset: 1 }
],
{ duration: ABSORB_IMPACT_MS, fill: 'forwards', easing: 'cubic-bezier(0.22, 1, 0.36, 1)' }
)
if (anim) {
anim.onfinish = removeChip
anim.oncancel = removeChip
}
const safetyId = setTimeout(() => {
if (ownedTimers) ownedTimers.delete(safetyId)
removeChip()
}, ABSORB_CHIP_LIFE_MS)
if (ownedTimers) ownedTimers.add(safetyId)
}
const spawnCelebrationSparkles = (anchorEl, count = 8) => {
if (typeof document === 'undefined' || !anchorEl || document.hidden || prefersReducedMotion()) return
const layer = getFxLayer()
const pt = measureAnchor(anchorEl)
if (!layer || !pt) return
trimFxLayer(layer)
const tones = ['var(--hsw-good-fg)', 'var(--hsw-warn-fg)', 'var(--hsw-violet-fg)', 'var(--hsw-info-fg)']
for (let i = 0; i < count; i++) {
const dot = document.createElement('span')
dot.className = 'hsw-fx-spark'
const angle = (Math.PI * 2 * i) / count
const dist = 18 + (i % 3) * 10
const dx = Math.cos(angle) * dist
const dy = Math.sin(angle) * dist - 8
dot.style.left = `${(pt.cx + ((i % 5) - 2) * 12).toFixed(1)}px`
dot.style.top = `${pt.cy.toFixed(1)}px`
dot.style.backgroundColor = tones[i % tones.length]
layer.appendChild(dot)
const clean = () => {
try {
dot.remove()
} catch {
}
}
const anim = safeAnimate(
dot,
[
{ opacity: 0, transform: 'translate3d(0,0,0) scale(0.4)' },
{ opacity: 1, transform: `translate3d(${(dx * 0.55).toFixed(1)}px,${(dy * 0.55).toFixed(1)}px,0) scale(1.2)`, offset: 0.35 },
{ opacity: 0, transform: `translate3d(${dx.toFixed(1)}px,${(dy - 6).toFixed(1)}px,0) scale(0.2)` }
],
{ duration: 640 + (i % 3) * 80, easing: 'cubic-bezier(0.22, 1, 0.36, 1)', fill: 'forwards' }
)
if (anim) {
anim.onfinish = clean
anim.oncancel = clean
}
setTimeout(clean, 950)
}
}
const AbsorbMetric = memo(function AbsorbMetric({
rawValue,
format,
deltaFormat = null,
tone = 'steps',
metricKey = '',
inlineDeltaText = '',
title = '',
className = ''
}) {
const { displayMode, reducedMotion } = useContext(CockpitContext)
const target = Math.max(0, Math.round(Number(rawValue) || 0))
const stored = metricKey && _lastAbsorbByKey.has(metricKey) ? _lastAbsorbByKey.get(metricKey) : target
const [display, setDisplay] = useState(stored)
const [recentPopup, setRecentPopup] = useState(inlineDeltaText || '')
const valRef = useRef(null)
const prevRef = useRef(stored)
const timersRef = useRef(new Set())
const nodesRef = useRef(new Set())
const rafRef = useRef(0)
const idRef = useRef(1)
useEffect(() => {
if (inlineDeltaText) setRecentPopup(inlineDeltaText)
}, [inlineDeltaText])
useEffect(
() => () => {
if (rafRef.current && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(rafRef.current)
for (const id of timersRef.current) clearTimeout(id)
timersRef.current.clear()
for (const n of nodesRef.current) {
try {
n.remove()
} catch {
}
}
nodesRef.current.clear()
},
[]
)
useEffect(() => {
const prev = prevRef.current
if (metricKey) _lastAbsorbByKey.set(metricKey, target)
if (prev === target) return
const diff = target - prev
prevRef.current = target
if (diff <= 0 || displayMode === 'Minimal' || reducedMotion || prefersReducedMotion() || typeof window === 'undefined') {
setDisplay(target)
return
}
const formattedDelta = typeof deltaFormat === 'function' ? deltaFormat(diff) : formatCompact(diff)
const popupLabel = `+${formattedDelta}`
setRecentPopup(popupLabel)
if (displayMode === 'Full') {
const idx = idRef.current++
if (nodesRef.current.size < MAX_ABSORB_CHIPS) {
spawnAbsorbFlight({
targetEl: valRef.current,
text: popupLabel,
tone,
dx: ABSORB_STAGGER_X[idx % ABSORB_STAGGER_X.length],
metricKey,
ownedNodes: nodesRef.current,
ownedTimers: timersRef.current
})
}
}
const startTs = typeof performance !== 'undefined' ? performance.now() : Date.now()
const tick = now => {
const p = Math.min(1, ((typeof now === 'number' ? now : Date.now()) - startTs) / ABSORB_COUNT_MS)
setDisplay(p >= 1 ? target : Math.round(prev + diff * (1 - (1 - p) ** 3)))
if (p < 1 && typeof requestAnimationFrame === 'function') rafRef.current = requestAnimationFrame(tick)
}
if (typeof requestAnimationFrame === 'function') rafRef.current = requestAnimationFrame(tick)
else setDisplay(target)
if (valRef.current) {
safeAnimate(
valRef.current,
[{ transform: 'scale(1)' }, { transform: 'scale(1.12)', offset: 0.3 }, { transform: 'scale(1)' }],
{ duration: 300, easing: 'ease-out' }
)
}
const clearId = setTimeout(() => {
timersRef.current.delete(clearId)
setRecentPopup('')
}, 1800)
timersRef.current.add(clearId)
}, [target, metricKey, tone, deltaFormat, displayMode, reducedMotion])
const shownDelta = inlineDeltaText || recentPopup
const chipTone = tone === 'steps' ? 'hsw-tone-info' : tone === 'tokens' ? 'hsw-tone-warn' : 'hsw-tone-violet'
return jsxs('span', {
className: joinClasses('hsw-absorb', className),
'data-hsw-metric': tone,
title: title || undefined,
children: [
jsx('span', { ref: valRef, className: 'hsw-absorb-val hsw-mono', children: format(display) }, 'val'),
shownDelta
? jsx(
'span',
{
className: joinClasses('hsw-delta-popup', chipTone, 'hsw-mono'),
'data-hsw-delta': tone,
children: shownDelta
},
'delta'
)
: null
]
})
})
const AchievementIcon = ({ id }) => {
const k = String(id || '').toLowerCase()
const p = {
viewBox: '0 0 12 12',
width: 11,
height: 11,
fill: 'none',
stroke: 'currentColor',
strokeWidth: '1.35',
strokeLinecap: 'round',
strokeLinejoin: 'round',
className: 'hsw-ach-ico',
'aria-hidden': 'true'
}
if (k === 'clean_sweep' || k === 'conflict_resolver') {
return jsxs('svg', { ...p, children: [jsx('circle', { cx: '6', cy: '6', r: '4.5' }, 'c'), jsx('path', { d: 'M4 6.1l1.4 1.4 2.7-2.9' }, 'p')] })
}
if (k === 'resilient_recovery') {
return jsxs('svg', { ...p, children: [jsx('path', { d: 'M6 1.5l3.8 1.6v3.2c0 2.1-1.6 3.7-3.8 4.2-2.2-.5-3.8-2.1-3.8-4.2V3.1L6 1.5z' }, 's'), jsx('path', { d: 'M4.4 6l1.1 1.1 2.2-2.2' }, 'k')] })
}
if (k === 'streak_flame') {
return jsx('svg', { ...p, children: jsx('path', { d: 'M6.8 1.4L2.9 6.5h2.9L5.2 10.6 9.1 5.5H6.2l.6-4.1z' }, 'z') })
}
if (k === 'pyramid_commander') {
return jsxs('svg', { ...p, children: [jsx('path', { d: 'M6 1.8L10.4 9.8H1.6L6 1.8z' }, 't'), jsx('path', { d: 'M3.8 6.8h4.4' }, 'm')] })
}
if (k === 'cache_master' || k === 'yield_saver') {
return jsxs('svg', { ...p, children: [jsx('path', { d: 'M6 1.6L10.2 4v4L6 10.4 1.8 8V4L6 1.6z' }, 'h'), jsx('path', { d: 'M6 6v4.4M6 6L10.2 4M6 6L1.8 4' }, 'm')] })
}
return jsx('svg', { ...p, children: jsx('path', { d: 'M6 1.6l1.3 2.7 3 .4-2.2 2.1.5 3-2.6-1.4-2.6 1.4.5-3-2.2-2.1 3-.4L6 1.6z' }, 'st') })
}
const AchievementBadgeRow = memo(function AchievementBadgeRow({ unlockedIds, t, max = 4 }) {
const ids = Array.isArray(unlockedIds) ? unlockedIds : []
if (!ids.length) return null
const defById = new Map(ACHIEVEMENT_DEFS.map(d => [d.id, d]))
const shown = max > 0 ? ids.slice(0, max) : ids
const overflow = max > 0 && ids.length > max ? ids.length - max : 0
return jsxs('div', {
className: 'hsw-ach-row',
'data-hsw-achievements': String(ids.length),
children: [
...shown.map(id => {
const def = defById.get(id) || { id, tone: 'info' }
const label = t(`gamification.badges.${id}.label`)
const proof = t(`gamification.badges.${id}.proof`)
return jsxs(
'span',
{
className: joinClasses('hsw-ach-chip', `hsw-tone-${def.tone}`),
'data-hsw-ach-id': id,
title: `${label} — ${proof}`,
children: [jsx(AchievementIcon, { id }, 'i'), jsx('span', null, label)]
},
id
)
}),
overflow > 0
? jsx('span', { className: 'hsw-pill hsw-tone-muted hsw-mono', children: `+${overflow}` }, 'more')
: null
]
})
})
const MascotActivityBubble = memo(function MascotActivityBubble({ t, animState = 'standby', reaction = '', detail = '', idleVariant = 'coffee', className = '' }) {
const rxLabel = reaction ? t(`mascot.reaction.${reaction}`) : ''
const stateLabel = animState === 'standby' ? t(`mascot.idle.${idleVariant || 'coffee'}`) : t(`mascot.state.${animState}`)
const text = clipText(detail || rxLabel || stateLabel, 36)
const isBusy = ['thinking', 'writing', 'reading', 'searching', 'running', 'waiting_tool', 'coordinating', 'reviewing'].includes(animState)
const glyph = animState === 'celebrating' ? '★' : animState === 'done' ? '✓' : animState === 'blocked' ? '!' : null
return jsxs('span', {
className: joinClasses('hsw-av-bubble', `hsw-st-${animState}`, className),
'data-av-bubble': animState,
title: detail || rxLabel || stateLabel,
children: [
glyph
? jsx('span', { className: 'hsw-av-bubble-ico', 'aria-hidden': 'true', children: glyph }, 'g')
: isBusy
? jsxs('span', { className: 'hsw-av-bubble-dots', 'aria-hidden': 'true', children: [jsx('span', null, '1'), jsx('span', null, '2'), jsx('span', null, '3')] }, 'd')
: null,
jsx('span', { className: 'hsw-av-bubble-txt', children: text }, 'txt')
]
})
})
const MISSION_PHASES = ['launch', 'plan', 'build', 'verify', 'shipped']
const deriveMissionPhase = state => {
if (!state || !state.hasRun) return 'launch'
if (isWaveCompletedState(state)) return 'shipped'
const workers = state.workers || []
if (workers.some(w => normalizeAvatarRole(w.role) === 'verifier' && isActiveWorkerStatus(w.status))) return 'verify'
if (workers.some(w => isActiveWorkerStatus(w.status)) || (state.run && state.run.completedPackets > 0)) return 'build'
if ((state.run && state.run.totalPackets > 0) || workers.length > 0) return 'plan'
return 'launch'
}
const MissionPhaseHud = memo(function MissionPhaseHud({ state, t }) {
const phase = deriveMissionPhase(state)
const activeIdx = Math.max(0, MISSION_PHASES.indexOf(phase))
const isShipped = phase === 'shipped'
return jsx('div', {
className: joinClasses('hsw-mission-stepper', isShipped && 'hsw-mission-shipped'),
'data-mission-phase': phase,
role: 'list',
children: MISSION_PHASES.map((ph, idx) => {
const done = isShipped || idx < activeIdx
const cur = !isShipped && idx === activeIdx
return jsxs(
'span',
{
role: 'listitem',
className: joinClasses('hsw-mission-step', done && 'hsw-step-done', cur && 'hsw-step-current'),
'aria-current': cur ? 'step' : undefined,
children: [
jsx('span', { className: 'hsw-mission-dot', 'aria-hidden': 'true', children: done ? '✓' : '' }, 'd'),
jsx('span', { className: 'hsw-mission-lbl', children: t(`gamification.phase.${ph}`) }, 'l'),
idx < MISSION_PHASES.length - 1 ? jsx('span', { className: 'hsw-mission-conn', 'aria-hidden': 'true' }, 'c') : null
]
},
ph
)
})
})
})
const GamificationHud = memo(function GamificationHud({
state,
profile,
displayMode,
recentDeltas = null,
t,
onInspectHero = null
}) {
if (displayMode === 'Minimal') return null
const prof = normalizeGamificationProfile(profile)
const rank = getRankForXp(prof.totalXp)
const waveDone = isWaveCompletedState(state)
const cb = state && state.circuitBreaker
const heroReaction = cb && cb.tripped ? resolveMascotReaction({ breakerCategory: cb.category, state: cb.reason }) : ''
const heroState = heroReaction
? 'blocked'
: waveDone
? 'celebrating'
: state && state.run && state.run.status === 'paused'
? 'waiting_tool'
: state && state.scaling && state.scaling.activeWorkers > 0
? 'coordinating'
: 'thinking'
const isCompact = displayMode === 'Compact'
const runId = (state && state.run && state.run.id) || 'active'
const stepsCount = (state && state.telemetry && state.telemetry.stepsCount) || 0
const tokensSaved =
((state && state.telemetry && state.telemetry.yieldTokensSaved) || 0) +
((state && state.telemetry && state.telemetry.cachedTokens) || 0)
const stepsDeltaText = recentDeltas && recentDeltas.stepsDelta > 0 ? `+${recentDeltas.stepsDelta} ${recentDeltas.stepsDelta === 1 ? 'step' : 'steps'}` : ''
const tokDeltaText = recentDeltas && recentDeltas.tokensDelta > 0 ? `+${formatCompact(recentDeltas.tokensDelta)} tok` : ''
const xpDeltaText = recentDeltas && recentDeltas.xpDelta > 0 ? `+${recentDeltas.xpDelta} XP` : ''
return jsxs('section', {
className: joinClasses('hsw-gamify-hud', isCompact && 'hsw-gamify-compact', waveDone && 'hsw-gamify-celebrate'),
'data-hsw-gamification': displayMode,
'data-hsw-level': String(rank.level),
'aria-label': t('gamification.hudLabel'),
children: [
jsxs(
'div',
{
className: 'hsw-gamify-main',
children: [
jsx(
RoleAvatar,
{
role: state && state.scaling && state.scaling.mode === 'pyramid' ? 'coordinator' : 'lead',
memberName: 'coordinator',
seed: runId,
size: isCompact ? 34 : 52,
activityKind: heroState,
reaction: heroReaction,
animated: true,
onInspect: onInspectHero,
inspectLabel: t('mascot.inspect', 'coordinator')
},
'hero'
),
jsxs(
'div',
{
className: 'hsw-gamify-meta',
children: [
jsxs(
'div',
{
className: 'hsw-gamify-top',
children: [
jsx('span', { className: 'hsw-pill hsw-tone-violet hsw-mono', 'data-hsw-rank-level': String(rank.level), children: t('gamification.levelShort', rank.level) }, 'lvl'),
jsx('span', { className: 'hsw-rank-title', children: rank.title }, 'ttl'),
prof.currentStreak > 0
? jsx('span', { className: 'hsw-pill hsw-tone-warn hsw-mono', 'data-hsw-streak': String(prof.currentStreak), children: `★ ${t('gamification.streak', prof.currentStreak)}` }, 'str')
: null,
jsx(MascotActivityBubble, { t, animState: heroState, reaction: heroReaction }, 'bub')
]
},
'top'
),
jsxs(
'div',
{
className: 'hsw-xp-wrap',
children: [
jsx(
'div',
{
className: 'hsw-xp-track',
role: 'progressbar',
'aria-valuenow': rank.progressPct,
'aria-valuemin': 0,
'aria-valuemax': 100,
'aria-label': t('gamification.xpProgress', rank.xpInLevel, rank.xpForNextLevel),
children: jsx('div', { className: 'hsw-xp-fill', style: { width: `${rank.progressPct}%` } }, 'fill')
},
'bar'
),
jsx(
AbsorbMetric,
{
rawValue: prof.totalXp,
format: v => `${v} XP`,
deltaFormat: d => `${d} XP`,
tone: 'xp',
metricKey: `xp:${runId}`,
inlineDeltaText: xpDeltaText
},
'xp'
)
]
},
'xp-row'
),
jsxs(
'div',
{
className: 'hsw-gamify-counters',
children: [
jsx(
AbsorbMetric,
{
rawValue: stepsCount,
format: v => t('telemetry.steps', v),
deltaFormat: d => `${d} ${d === 1 ? 'step' : 'steps'}`,
tone: 'steps',
metricKey: `steps:${runId}`,
inlineDeltaText: stepsDeltaText,
className: 'hsw-pill hsw-tone-info'
},
'steps'
),
jsx(
AbsorbMetric,
{
rawValue: tokensSaved,
format: v => t('telemetry.tokensSaved', formatCompact(v)),
deltaFormat: d => `${formatCompact(d)} tok`,
tone: 'tokens',
metricKey: `tokens:${runId}`,
inlineDeltaText: tokDeltaText,
className: 'hsw-pill hsw-tone-warn'
},
'tok'
)
]
},
'cnt'
)
]
},
'meta'
)
]
},
'main'
),
!isCompact ? jsx(MissionPhaseHud, { state, t }, 'phase') : null,
prof.unlockedBadges.length > 0
? jsx(AchievementBadgeRow, { unlockedIds: [...prof.unlockedBadges].reverse(), t, max: isCompact ? 3 : 8 }, 'ach')
: null,
waveDone
? jsxs(
'div',
{
className: 'hsw-wave-banner',
'data-hsw-wave-celebration': '1',
role: 'status',
children: [
jsx('span', { className: 'hsw-wave-title', children: `★ ${t('gamification.waveCompleteTitle')}` }, 'wt'),
jsx(
'span',
{
className: 'hsw-wave-sub hsw-mono',
children: t(
'gamification.waveCompleteSub',
state.run.completedPackets,
Math.max(state.run.totalPackets, state.run.completedPackets),
(recentDeltas && recentDeltas.xpDelta) || 100
)
},
'ws'
)
]
},
'wave'
)
: null
]
})
})
const MascotStudioModal = memo(function MascotStudioModal({ t }) {
const item = useAtomValue($studio)
const [previewState, setPreviewState] = useState('live')
const [previewIdle, setPreviewIdle] = useState('coffee')
const [previewReaction, setPreviewReaction] = useState('')
useEffect(() => {
setPreviewState('live')
setPreviewReaction('')
}, [item && item.id])
if (!item) return null
const role = normalizeAvatarRole(item.role, '', item.name)
const persona = getMemberPersona(role, item.name, item.seed || item.id)
const effectiveState = previewState === 'live' ? item.animState || 'writing' : previewState
const effectiveReaction = previewState === 'live' ? item.reaction || '' : previewReaction
const effectiveIdle = previewIdle || resolveIdleVariant(item.seed || item.id, role)
const titleText = t('mascot.studioTitle', item.name || item.id)
const hasSdkDialog = Boolean(
SdkNs &&
typeof SdkNs.Dialog === 'function' &&
typeof SdkNs.DialogContent === 'function' &&
typeof SdkNs.DialogHeader === 'function' &&
typeof SdkNs.DialogTitle === 'function'
)
const studioBody = jsxs(
'div',
{
className: 'hsw-studio-body',
children: [
jsxs(
'div',
{
className: 'hsw-studio-stage',
children: [
jsx(MascotActivityBubble, { t, animState: effectiveState, reaction: effectiveReaction, idleVariant: effectiveIdle }, 'bub'),
jsx(
'div',
{
className: 'hsw-studio-frame',
children: jsx(RoleAvatar, {
role,
memberName: item.name || item.id,
seed: item.seed || item.id,
size: 192,
activityKind: effectiveState,
reaction: effectiveReaction,
idleVariant: effectiveIdle,
animated: true,
className: 'hsw-studio-avatar'
})
},
'fr'
)
]
},
'st'
),
jsxs(
'div',
{
className: 'hsw-studio-sidebar',
children: [
jsx('div', { className: 'hsw-section-label', children: t('mascot.previewStates') }, 'sl'),
jsxs(
'div',
{
className: 'hsw-studio-pills',
children: [
jsx('button', { type: 'button', className: joinClasses('hsw-btn', previewState === 'live' && 'hsw-btn-active'), onClick: () => { setPreviewState('live'); setPreviewReaction('') }, children: t('mascot.liveMode') }, 'lv'),
...MASCOT_STATES.map(st =>
jsx('button', { type: 'button', className: joinClasses('hsw-btn', previewState === st && !previewReaction && 'hsw-btn-active'), onClick: () => { setPreviewState(st); setPreviewReaction('') }, children: t(`mascot.state.${st}`) }, st)
),
...['402', '429', 'conflict'].map(rx =>
jsx('button', { type: 'button', className: joinClasses('hsw-btn', previewReaction === rx && 'hsw-btn-active'), onClick: () => { setPreviewState('blocked'); setPreviewReaction(rx) }, children: t(`mascot.reaction.${rx}`) }, `rx-${rx}`)
)
]
},
'sp'
),
effectiveState === 'standby'
? jsxs(
'div',
{
className: 'hsw-studio-pills',
children: IDLE_VARIANTS.map(v =>
jsx('button', { type: 'button', className: joinClasses('hsw-btn', effectiveIdle === v && 'hsw-btn-active'), onClick: () => setPreviewIdle(v), children: t(`mascot.idle.${v}`) }, v)
)
},
'iv'
)
: null,
jsx('div', { className: 'hsw-section-label', children: t('mascot.persona') }, 'pl'),
jsxs(
'div',
{
className: 'hsw-studio-pills',
children: [
jsx('span', { className: 'hsw-pill hsw-tone-muted', children: persona.skinTone }, 'sk'),
jsx('span', { className: 'hsw-pill hsw-tone-muted', children: persona.hairstyle }, 'hr'),
jsx('span', { className: 'hsw-pill hsw-tone-muted', children: persona.wardrobe }, 'wd'),
jsx('span', { className: 'hsw-pill hsw-tone-muted', children: persona.accessory }, 'ac')
]
},
'pm'
)
]
},
'sb'
)
]
},
'bd'
)
if (hasSdkDialog) {
return jsx(SdkNs.Dialog, {
open: true,
onOpenChange: open => {
if (!open) closeMascotStudio()
},
children: jsxs(SdkNs.DialogContent, {
className: 'hsw-studio-card',
fitContent: true,
showCloseButton: false,
'aria-label': titleText,
'data-studio-role': role,
'data-studio-state': effectiveState,
children: [
jsxs(
SdkNs.DialogHeader,
{
className: 'hsw-studio-head',
children: [
jsx(SdkNs.DialogTitle, { className: 'hsw-studio-name hsw-mono', children: item.name || item.id }, 'nm'),
jsx('span', { className: 'hsw-pill hsw-tone-violet', children: role }, 'rl'),
jsx('button', { type: 'button', className: 'hsw-btn hsw-studio-close', onClick: closeMascotStudio, children: t('mascot.close') }, 'cl')
]
},
'hd'
),
studioBody
]
})
})
}
return jsx('div', {
className: 'hsw-studio-backdrop',
role: 'dialog',
'aria-modal': 'true',
'aria-label': titleText,
onClick: e => {
if (e.target === e.currentTarget) closeMascotStudio()
},
children: jsxs('div', {
className: 'hsw-studio-card',
'data-studio-role': role,
'data-studio-state': effectiveState,
children: [
jsxs(
'div',
{
className: 'hsw-studio-head',
children: [
jsx('span', { className: 'hsw-studio-name hsw-mono', children: item.name || item.id }, 'nm'),
jsx('span', { className: 'hsw-pill hsw-tone-violet', children: role }, 'rl'),
jsx('button', { type: 'button', className: 'hsw-btn hsw-studio-close', onClick: closeMascotStudio, children: t('mascot.close') }, 'cl')
]
},
'hd'
),
studioBody
]
})
})
})
const renderStatusDot = tone => {
if (SdkNs && typeof SdkNs.StatusDot === 'function') {
return h(SdkNs.StatusDot, { tone, className: 'hsw-dot' })
}
return h('span', { className: joinClasses('hsw-dot', `hsw-dot-${tone}`), 'aria-hidden': 'true' })
}
const workerTone = status => {
if (status === 'failed' || status === 'error' || status === 'refused') return 'red'
if (status === 'blocked' || status === 'paused') return 'yellow'
if (status === 'running' || status === 'active' || status === 'dispatched') return 'blue'
if (status === 'completed' || status === 'done' || status === 'integrated') return 'green'
return 'muted'
}
const ScalingTopologyBadge = ({ scaling, t }) => {
if (!scaling) return null
const modeLabel =
scaling.mode === 'pyramid'
? t('scaling.pyramid')
: scaling.mode === 'elastic'
? t('scaling.elastic')
: t('scaling.flat')
const countText = t('scaling.workers', scaling.activeWorkers, scaling.maxConcurrentChildren)
const modeTone = scaling.mode === 'pyramid' ? 'hsw-tone-violet' : 'hsw-tone-info'
return h(
'span',
{
className: 'hsw-badge hsw-badge-scaling',
'data-hsw-badge': 'scaling-topology',
role: 'status',
title: t('scaling.title'),
'aria-label': `Concurrency ${countText}, ${modeLabel} topology`
},
h('span', { className: 'hsw-badge-strong hsw-mono' }, countText),
h('span', { className: joinClasses('hsw-pill', modeTone) }, modeLabel)
)
}
const WorkspaceModeBadge = ({ workspace, t }) => {
if (!workspace) return null
const modeLabel = workspace.isRemoteScoped
? t('workspace.remoteScoped')
: workspace.isGitWorktree
? t('workspace.gitWorktree')
: t('workspace.nonGit')
const modeClass = workspace.isGitWorktree ? 'hsw-tone-good' : workspace.isRemoteScoped ? 'hsw-tone-violet' : 'hsw-tone-info'
let healthText = t('workspace.healthy')
let healthClass = 'hsw-tone-good'
if (workspace.conflicts > 0) {
healthText = t('workspace.conflicts', workspace.conflicts)
healthClass = 'hsw-tone-bad'
} else if (!workspace.scopeHealthy) {
healthText = t('workspace.scopeWarn')
healthClass = 'hsw-tone-warn'
}
return h(
'span',
{
className: 'hsw-badge hsw-badge-workspace',
'data-hsw-badge': 'workspace-mode',
role: 'status',
title: `Workspace mode: ${workspace.mode}`,
'aria-label': `${modeLabel}, ${healthText}`
},
h('span', { className: joinClasses('hsw-pill', modeClass) }, modeLabel),
h('span', { className: joinClasses('hsw-pill', healthClass) }, healthText)
)
}
const WorkerRouteBadge = ({ worker, t }) => {
if (!worker) return null
const hasNamedRoute = Boolean(worker.route)
const routeLabel = hasNamedRoute ? worker.route : t('route.defaultLabel')
const modelText = worker.model || t('route.defaultLabel')
const routeTone = worker.routeRefused
? 'hsw-tone-bad'
: worker.routeFallback
? 'hsw-tone-warn'
: hasNamedRoute
? 'hsw-tone-violet'
: 'hsw-tone-muted'
return h(
'span',
{
className: 'hsw-route-group',
'data-hsw-badge': 'worker-route',
'aria-label': `Route ${routeLabel}, model ${modelText}${worker.provider ? `, provider ${worker.provider}` : ''}`
},
h('span', { className: joinClasses('hsw-pill', routeTone) }, h('bdi', { dir: 'ltr' }, routeLabel)),
h('span', { className: 'hsw-model-chip hsw-mono' }, h('bdi', { dir: 'ltr' }, modelText)),
worker.provider
? h('span', { className: 'hsw-provider-chip' }, h('bdi', { dir: 'ltr' }, worker.provider))
: null,
worker.routeRefused ? h('span', { className: 'hsw-pill hsw-tone-bad' }, t('route.refused')) : null,
worker.routeFallback ? h('span', { className: 'hsw-pill hsw-tone-warn' }, t('route.fallback')) : null
)
}
const CacheEfficiencyIndicator = ({ telemetry, t }) => {
if (!telemetry) return null
const pctText = formatPercent(telemetry.cacheHitPct)
const savedText = formatCompact(telemetry.yieldTokensSaved)
const cacheTone =
telemetry.cacheHitPct >= 75
? 'hsw-tone-good'
: telemetry.cacheHitPct >= 40
? 'hsw-tone-warn'
: 'hsw-tone-muted'
return h(
'span',
{
className: 'hsw-badge hsw-badge-cache',
'data-hsw-badge': 'cache-efficiency',
role: 'status',
'aria-label': `${t('telemetry.cacheHit', pctText)}, ${t('telemetry.yieldSaved', savedText)}`
},
h('span', { className: joinClasses('hsw-pill', cacheTone, 'hsw-mono') }, t('telemetry.cacheHit', pctText)),
h('span', { className: 'hsw-cache-saved hsw-mono' }, t('telemetry.yieldSaved', savedText))
)
}
const isBillingOrAuthBreaker = category => {
const cat = String(category || '').trim().toLowerCase()
return (
cat === 'billing_or_auth' ||
cat.includes('402') ||
cat.includes('401') ||
cat.includes('403') ||
cat.includes('bill') ||
cat.includes('quota') ||
cat.includes('auth')
)
}
const classifyBreaker = (category, t) => {
const cat = String(category || '').toLowerCase()
if (isBillingOrAuthBreaker(cat)) {
return { title: t('breaker.billing'), toneClass: 'hsw-alert-danger', isBillingOrAuth: true }
}
if (cat.includes('429') || cat.includes('rate') || cat.includes('transient') || cat.includes('capacity') || cat.includes('529')) {
return { title: t('breaker.rateLimit'), toneClass: 'hsw-alert-warn', isBillingOrAuth: false }
}
if (cat.includes('merge') || cat.includes('conflict')) {
return { title: t('breaker.conflict'), toneClass: 'hsw-alert-danger', isBillingOrAuth: false }
}
return { title: t('breaker.generic'), toneClass: 'hsw-alert-danger', isBillingOrAuth: false }
}
const CircuitBreakerBanner = ({ circuitBreaker, onControl, busy, controlError, t }) => {
if (!circuitBreaker || !circuitBreaker.tripped) return null
const { title, toneClass, isBillingOrAuth } = classifyBreaker(circuitBreaker.category, t)
const primaryAction = isBillingOrAuth ? 'reset_breaker' : 'resume'
const primaryLabel = isBillingOrAuth ? t('panel.resetBreaker') : t('panel.resume')
return h(
'div',
{
className: joinClasses('hsw-alert', toneClass),
'data-hsw-badge': 'circuit-breaker',
role: 'alert',
'aria-live': 'assertive'
},
h(
'div',
{ className: 'hsw-alert-head' },
h('span', { className: 'hsw-alert-title' }, title),
circuitBreaker.retryAfterS !== null && circuitBreaker.retryAfterS > 0
? h('span', { className: 'hsw-pill hsw-tone-warn hsw-mono' }, t('breaker.retryIn', circuitBreaker.retryAfterS))
: null
),
circuitBreaker.reason ? h('div', { className: 'hsw-alert-reason' }, circuitBreaker.reason) : null,
controlError ? h('div', { className: 'hsw-control-error', role: 'alert' }, controlError) : null,
typeof onControl === 'function'
? h(
'div',
{ className: 'hsw-alert-actions' },
h(
'button',
{
type: 'button',
className: 'hsw-btn',
'data-hsw-action': primaryAction,
disabled: busy,
onClick: () => onControl(primaryAction)
},
primaryLabel
),
h(
'button',
{
type: 'button',
className: 'hsw-btn hsw-btn-danger',
'data-hsw-action': 'stop',
disabled: busy,
onClick: () => onControl('stop')
},
t('panel.stop')
)
)
: null
)
}
const DisplayModeToggle = ({ mode, onChange, t, compact = false }) => {
const active = normalizeDisplayMode(mode)
if (SdkNs && typeof SdkNs.SegmentedControl === 'function') {
return h(
'div',
{
className: joinClasses('hsw-mode-toggle', compact && 'hsw-mode-toggle-compact'),
role: 'group',
'aria-label': t('gamification.displayLabel'),
'data-hsw-display-mode': active
},
h(SdkNs.SegmentedControl, {
options: DISPLAY_MODES.map(opt => ({
id: opt,
label: h('span', { 'data-hsw-mode-opt': opt }, opt)
})),
value: active,
onChange,
sizing: 'content'
})
)
}
return h(
'div',
{
className: joinClasses('hsw-mode-toggle', compact && 'hsw-mode-toggle-compact'),
role: 'radiogroup',
'aria-label': t('gamification.displayLabel'),
'data-hsw-display-mode': active
},
DISPLAY_MODES.map(opt =>
h(
'button',
{
key: opt,
type: 'button',
role: 'radio',
'aria-checked': active === opt,
className: joinClasses('hsw-mode-btn', active === opt && 'hsw-mode-btn-active'),
'data-hsw-mode-opt': opt,
onClick: () => onChange(opt)
},
opt
)
)
)
}
const WaveGanttChart = memo(function WaveGanttChart({ workers, displayMode }) {
if (displayMode === 'Minimal' || !Array.isArray(workers) || !workers.length) return null
const maxWave = workers.reduce((m, w) => Math.max(m, Number(w.wave || 0)), 0)
const hasTiming = workers.some(
w => w.startedAt > 0 || w.finishedAt > 0 || w.durationMs > 0
)
if (maxWave === 0 && !hasTiming) return null
const sorted = [...workers].sort((a, b) => a.wave - b.wave || a.id.localeCompare(b.id)).slice(0, 40)
const nowSec = Date.now() / 1000
const minStart = sorted.reduce(
(m, w) => (w.startedAt > 0 && w.startedAt < m ? w.startedAt : m),
Infinity
)
const maxEnd = sorted.reduce((m, w) => {
const end =
w.finishedAt > 0
? w.finishedAt
: w.startedAt > 0
? Math.max(w.startedAt + Math.max(0.05, w.durationMs / 1000), w.status === 'running' ? nowSec : w.startedAt)
: 0
return end > m ? end : m
}, 0)
const hasWallClock = Number.isFinite(minStart) && maxEnd > minStart
const span = hasWallClock ? maxEnd - minStart : 1
const rowH = 18
const labelW = 104
const barAreaW = 240
const svgW = labelW + barAreaW + 16
const svgH = sorted.length * rowH + 10
const barColorVar = status => {
if (status === 'completed' || status === 'integrated') return 'var(--hsw-good-fg)'
if (status === 'failed' || status === 'blocked' || status === 'refused') return 'var(--hsw-bad-fg)'
if (status === 'running' || status === 'dispatched') return 'var(--hsw-accent)'
return 'var(--hsw-border)'
}
return h(
'div',
{ className: 'hsw-gantt-wrap', 'data-hsw-wave-gantt': '1' },
h(
'div',
{ className: 'hsw-section-head' },
h('span', { className: 'hsw-section-label' }, `Wave Timeline (${maxWave + 1} wave${maxWave > 0 ? 's' : ''})`)
),
h(
'div',
{ className: 'hsw-gantt-scroll' },
h(
'svg',
{
width: '100%',
height: svgH,
viewBox: `0 0 ${svgW} ${svgH}`,
preserveAspectRatio: 'xMinYMin meet',
role: 'img',
'aria-label': 'Swarm wave execution timeline'
},
sorted.map((w, idx) => {
const y = idx * rowH + 4
let xPct = 0.8 + (w.wave / Math.max(1, maxWave + 1)) * 0.16
let wPct = 0.16 / Math.max(1, maxWave + 1)
if (hasWallClock && w.startedAt > 0) {
const end =
w.finishedAt > 0
? w.finishedAt
: w.status === 'running'
? Math.max(w.startedAt + 0.05, nowSec)
: w.startedAt + Math.max(0.05, w.durationMs / 1000)
xPct = Math.max(0, Math.min(0.74, ((w.startedAt - minStart) / span) * 0.78))
wPct = Math.max(0.04, Math.min(0.78 - xPct, ((end - w.startedAt) / span) * 0.78))
} else if (!hasWallClock) {
xPct = (w.wave / Math.max(1, maxWave + 1)) * 0.9
wPct = 0.9 / Math.max(1, maxWave + 1)
}
return h(
'g',
{ key: w.id },
h(
'text',
{ x: 2, y: y + 11, fontSize: 10, fill: 'var(--hsw-fg-muted)' },
`W${w.wave} ${clipText(w.id, 12)}`
),
h('rect', {
x: labelW + xPct * barAreaW,
y: y + 2,
width: Math.max(6, wPct * barAreaW),
height: 11,
rx: 3,
fill: barColorVar(w.status)
})
)
})
)
)
)
})
const resolveWorkerMascotState = (worker, state) => {
const cb = state && state.circuitBreaker
const waveDone = isWaveCompletedState(state)
let reaction = ''
if (cb && cb.tripped && (isActiveWorkerStatus(worker.status) || isErrorWorkerStatus(worker.status) || worker.status === 'paused')) {
reaction = resolveMascotReaction({ breakerCategory: cb.category, state: cb.reason })
} else if (isErrorWorkerStatus(worker.status)) {
reaction = worker.routeRefused
? '402'
: state && state.workspace && state.workspace.conflicts > 0
? 'conflict'
: 'error'
}
const animState = reaction
? 'blocked'
: waveDone && (worker.status === 'completed' || worker.status === 'done' || worker.status === 'integrated')
? 'celebrating'
: resolveAvatarAnimState({
state: worker.status,
activityKind: worker.activity,
role: worker.role,
reaction
})
return { animState, reaction }
}
const WorkerRow = memo(function WorkerRow({ worker, state, displayMode, animated, throttled, onInspectReport, t }) {
const { animState, reaction } = resolveWorkerMascotState(worker, state)
const isMinimal = displayMode === 'Minimal'
const isCompact = displayMode === 'Compact'
const avatarSize = isCompact ? 32 : 46
const isLead = worker.tier === 'lead'
return h(
'li',
{
className: joinClasses(
'hsw-worker-row',
isLead && 'hsw-worker-lead',
isCompact && 'hsw-worker-compact'
),
'data-hsw-worker-id': worker.id,
'data-hsw-tier': worker.tier
},
!isMinimal
? h(RoleAvatar, {
role: worker.role,
memberName: worker.name || worker.id,
seed: worker.packetId || worker.id,
size: avatarSize,
state: worker.status,
activityKind: animState,
reaction,
animated,
throttled,
onInspect: () =>
openMascotStudio({
id: worker.id,
name: worker.name || worker.id,
role: worker.role,
seed: worker.packetId || worker.id,
animState,
reaction
}),
inspectLabel: t('mascot.inspect', worker.id)
})
: null,
h(
'div',
{ className: 'hsw-worker-body' },
h(
'div',
{ className: 'hsw-worker-main' },
renderStatusDot(workerTone(worker.status)),
h('span', { className: 'hsw-worker-id hsw-mono' }, h('bdi', { dir: 'ltr' }, worker.id)),
h('span', { className: joinClasses('hsw-pill', isLead ? 'hsw-tone-violet' : 'hsw-tone-muted') }, worker.role),
h('span', { className: 'hsw-worker-status' }, worker.status),
!isMinimal && !isCompact
? h(MascotActivityBubble, { t, animState, reaction, detail: worker.detail })
: null,
worker.tokensSaved > 0
? h('span', { className: 'hsw-worker-saved hsw-mono' }, t('route.saved', formatCompact(worker.tokensSaved)))
: null
),
h(
'div',
{ className: 'hsw-worker-meta' },
h(WorkerRouteBadge, { worker, t }),
typeof onInspectReport === 'function'
? h(
'button',
{
type: 'button',
className: 'hsw-btn',
'data-hsw-inspect-report': worker.id,
onClick: () => onInspectReport(worker.id)
},
t('panel.report')
)
: null
)
)
)
})
const SwarmCockpitPanel = ({
ctx,
sessionKey,
state,
onOpenSidecar,
forceShowAll = false,
displayModeOverride = '',
reducedMotionOverride = null
}) => {
const t = useSwarmText()
const { dir } = useSwarmLocale()
const ui = useAtomValue($ui)
const gamification = useAtomValue($gamification)
const systemReduced = useReducedMotion()
const [busy, setBusy] = useState(false)
const [controlError, setControlError] = useState('')
const [inspectReq, setInspectReq] = useState(null)
const [confirmAction, setConfirmAction] = useState('')
const [lastConfirmKind, setLastConfirmKind] = useState('stop')
const panelRef = useRef(null)
const celebratedRunRef = useRef('')
const displayMode = displayModeOverride ? normalizeDisplayMode(displayModeOverride) : normalizeDisplayMode(ui.displayMode)
const reducedMotion = reducedMotionOverride !== null ? Boolean(reducedMotionOverride) : systemReduced
const showAll = Boolean(forceShowAll || ui.showAllWorkers[sessionKey || 'default'])
const gamifyEval = useMemo(
() => applySwarmSnapshotToGamification(gamification, state),
[gamification, state]
)
useEffect(() => {
if (!gamifyEval.changed) return
$gamification.set(gamifyEval.nextProfile)
}, [gamifyEval])
useEffect(() => {
if (!state || !state.hasRun || displayMode === 'Minimal' || reducedMotion) return
const runId = (state.run && state.run.id) || 'active'
if ((gamifyEval.deltas.waveCompleted || isWaveCompletedState(state)) && celebratedRunRef.current !== runId) {
celebratedRunRef.current = runId
if (panelRef.current) spawnCelebrationSparkles(panelRef.current, 10)
}
}, [state, gamifyEval.deltas.waveCompleted, displayMode, reducedMotion])
const handleControl = useCallback(
async (action, extra = null, opts = null) => {
const throwOnError = Boolean(opts && opts.throwOnError)
if (!ctx || busy) {
if (throwOnError) throw new Error(t('panel.controlError'))
return { ok: false, error: t('panel.controlError') }
}
setBusy(true)
setControlError('')
try {
const res = await sendSwarmControl(
ctx,
action,
state && state.run ? state.run.id : '',
sessionKey,
extra
)
if (!res || res.ok === false) {
const msg = (res && res.error) || t('panel.controlError')
setControlError(msg)
if (throwOnError) throw new Error(msg)
return { ok: false, error: msg }
}
return { ok: true, error: '' }
} catch (err) {
const msg = extractControlError(err)
setControlError(msg)
if (throwOnError) throw new Error(msg)
return { ok: false, error: msg }
} finally {
setBusy(false)
}
},
[ctx, busy, state, sessionKey, t]
)
const hasConfirmDialog = Boolean(SdkNs && typeof SdkNs.ConfirmDialog === 'function')
const handleRequestedControl = useCallback(
(action, extra = null) => {
if ((action === 'stop' || action === 'undo') && hasConfirmDialog) {
setLastConfirmKind(action)
setConfirmAction(action)
return
}
return handleControl(action, extra)
},
[hasConfirmDialog, handleControl]
)
const ctxValue = useMemo(() => ({ displayMode, reducedMotion }), [displayMode, reducedMotion])
if (!state || !state.hasRun) {
if (SdkNs && typeof SdkNs.PanelEmpty === 'function') {
return h(
'section',
{ className: 'hsw-root hsw-panel', 'aria-label': t('panel.title') },
h(SdkNs.PanelEmpty, { title: t('panel.emptyTitle'), description: t('panel.emptyBody') })
)
}
return h(
'section',
{ className: 'hsw-root hsw-panel', 'aria-label': t('panel.title') },
h('div', { className: 'hsw-empty' }, h('strong', null, t('panel.emptyTitle')), h('p', null, t('panel.emptyBody')))
)
}
const workers = state.workers || []
const { leads, leaves } = partitionPyramidWorkers(workers)
const isPyramidRoster = state.scaling.mode === 'pyramid' && leads.length > 0 && leaves.length > 0
const isHighScale = workers.length > MAX_ANIMATED_MASCOTS
const animatedIds = selectAnimatedWorkerIds(workers, MAX_ANIMATED_MASCOTS)
const visibleLeads = isPyramidRoster ? leads : []
const leafBudget = isPyramidRoster ? Math.max(0, WORKER_PAGE_SIZE - visibleLeads.length) : WORKER_PAGE_SIZE
const visibleLeaves = showAll ? (isPyramidRoster ? leaves : workers) : (isPyramidRoster ? leaves.slice(0, leafBudget) : workers.slice(0, WORKER_PAGE_SIZE))
const totalVisible = visibleLeads.length + visibleLeaves.length
const hiddenCount = Math.max(0, workers.length - totalVisible)
const isPaused = state.run.status === 'paused'
const isLive = state.run.status === 'running' || isPaused
const billingBreakerOpen = Boolean(
state.circuitBreaker &&
state.circuitBreaker.tripped &&
isBillingOrAuthBreaker(state.circuitBreaker.category)
)
const headerPrimaryAction = isPaused ? (billingBreakerOpen ? 'reset_breaker' : 'resume') : 'pause'
const headerPrimaryLabel = isPaused
? billingBreakerOpen
? t('panel.resetBreaker')
: t('panel.resume')
: t('panel.pause')
const renderWorkerItem = w => {
const canAnimate = animatedIds.has(w.id)
return h(WorkerRow, {
key: w.id,
worker: w,
state,
displayMode,
animated: canAnimate,
throttled: isHighScale && !canAnimate,
onInspectReport: wid => setInspectReq({ kind: 'report', workerId: wid, ts: Date.now() }),
t
})
}
return h(
CockpitContext.Provider,
{ value: ctxValue },
h(
'section',
{
ref: panelRef,
className: joinClasses('hsw-root hsw-panel', isHighScale && 'hsw-panel-highscale'),
dir,
'data-hsw-surface': 'cockpit',
'data-hsw-display-mode': displayMode,
'data-hsw-worker-count': String(workers.length),
'aria-label': t('panel.title')
},
h(
'header',
{ className: 'hsw-header' },
h(
'div',
{ className: 'hsw-header-title' },
renderStatusDot(state.circuitBreaker.tripped ? 'red' : isLive ? 'blue' : 'green'),
h('span', { className: 'hsw-title-text' }, state.run.goal || t('panel.title')),
state.run.totalPackets > 0
? h('span', { className: 'hsw-pill hsw-tone-muted hsw-mono' }, `${state.run.completedPackets}/${state.run.totalPackets}`)
: null
),
h(
'div',
{ className: 'hsw-header-actions' },
h(DisplayModeToggle, { mode: displayMode, onChange: setDisplayMode, t, compact: true }),
isLive
? h(
'button',
{
type: 'button',
className: 'hsw-btn',
'data-hsw-action': headerPrimaryAction,
disabled: busy,
onClick: () => handleControl(headerPrimaryAction)
},
headerPrimaryLabel
)
: null,
isLive
? h(
'button',
{
type: 'button',
className: 'hsw-btn hsw-btn-danger',
'data-hsw-action': 'stop',
disabled: busy,
onClick: () => handleRequestedControl('stop')
},
t('panel.stop')
)
: null,
state.run.undoStatus === 'available'
? h(
'button',
{
type: 'button',
className: 'hsw-btn hsw-btn-danger',
'data-hsw-action': 'undo',
disabled: busy,
onClick: () => handleRequestedControl('undo')
},
t('panel.undo')
)
: null,
typeof onOpenSidecar === 'function'
? h('button', { type: 'button', className: 'hsw-btn', onClick: onOpenSidecar }, t('panel.openSidecar'))
: null
)
),
!state.circuitBreaker.tripped && controlError
? h('div', { className: 'hsw-control-error', role: 'alert' }, controlError)
: null,
h(CircuitBreakerBanner, {
circuitBreaker: state.circuitBreaker,
onControl: handleRequestedControl,
busy,
controlError,
t
}),
h(GamificationHud, {
state,
profile: gamifyEval.nextProfile,
displayMode,
recentDeltas: gamifyEval.deltas,
t,
onInspectHero: () =>
openMascotStudio({
id: 'coordinator',
name: 'coordinator',
role: state.scaling.mode === 'pyramid' ? 'coordinator' : 'lead',
seed: state.run.id || 'active',
animState: isWaveCompletedState(state) ? 'celebrating' : state.circuitBreaker.tripped ? 'blocked' : 'coordinating',
reaction: state.circuitBreaker.tripped ? resolveMascotReaction({ breakerCategory: state.circuitBreaker.category }) : ''
})
}),
h(
'div',
{ className: 'hsw-metrics-bar', role: 'group', 'aria-label': 'Swarm telemetry badges' },
h(ScalingTopologyBadge, { scaling: state.scaling, t }),
h(WorkspaceModeBadge, { workspace: state.workspace, t }),
h(CacheEfficiencyIndicator, { telemetry: state.telemetry, t })
),
workers.length > 0
? h(
'div',
{ className: 'hsw-workers-section' },
isPyramidRoster
? h(
'div',
{ className: 'hsw-pyramid-group', 'data-hsw-pyramid-leads': String(visibleLeads.length) },
h(
'div',
{ className: 'hsw-section-head' },
h('span', { className: 'hsw-section-label' }, `${t('panel.leadsHeading')} (${visibleLeads.length})`),
isHighScale && displayMode !== 'Minimal'
? h(
'span',
{ className: 'hsw-pill hsw-tone-info hsw-mono', 'data-hsw-anim-throttle': '1' },
t('panel.spotlightHint', animatedIds.size, workers.length)
)
: null
),
h('ul', { className: 'hsw-leads-grid' }, visibleLeads.map(renderWorkerItem))
)
: null,
h(
'div',
{ className: 'hsw-section-head' },
h(
'span',
{ className: 'hsw-section-label' },
isPyramidRoster
? `${t('panel.leavesHeading')} (${leaves.length})`
: `${t('panel.workersHeading')} (${workers.length})`
),
!isPyramidRoster && isHighScale && displayMode !== 'Minimal'
? h(
'span',
{ className: 'hsw-pill hsw-tone-info hsw-mono', 'data-hsw-anim-throttle': '1' },
t('panel.spotlightHint', animatedIds.size, workers.length)
)
: null
),
h(
'ul',
{
className: joinClasses('hsw-worker-list', isHighScale && 'hsw-worker-grid'),
'data-hsw-pyramid-leaves': isPyramidRoster ? String(visibleLeaves.length) : undefined
},
visibleLeaves.map(renderWorkerItem)
),
hiddenCount > 0 || showAll
? h(
'button',
{
type: 'button',
className: 'hsw-btn hsw-more-btn',
onClick: () => toggleShowAllWorkers(sessionKey)
},
showAll ? t('panel.showLess') : t('panel.showMore', workers.length)
)
: null
)
: null,
h(WaveGanttChart, { workers, displayMode }),
h(HistoryAndArtifactDrawer, { ctx, sessionKey, state, onControl: handleRequestedControl, busy, inspectReq }),
h(MascotStudioModal, { t }),
hasConfirmDialog
? h(SdkNs.ConfirmDialog, {
open: Boolean(confirmAction),
onClose: () => setConfirmAction(''),
onConfirm: async () => {
const action = confirmAction
if (action) await handleControl(action, null, { throwOnError: true })
},
title: (confirmAction || lastConfirmKind) === 'undo' ? t('panel.confirmUndoTitle') : t('panel.confirmStopTitle'),
description: (confirmAction || lastConfirmKind) === 'undo' ? t('panel.confirmUndoDesc') : t('panel.confirmStopDesc'),
confirmLabel: (confirmAction || lastConfirmKind) === 'undo' ? t('panel.undo') : t('panel.stop'),
cancelLabel: t('panel.cancel'),
destructive: true
})
: null
)
)
}
class SwarmErrorBoundary extends Component {
constructor(props) {
super(props)
this.state = { error: null }
}
static getDerivedStateFromError(error) {
return { error: error || new Error('Render error') }
}
componentDidCatch() {
}
render() {
if (this.state.error) {
const msg = String((this.state.error && this.state.error.message) || this.state.error)
const locale = resolveHostLocale()
const bundle = isRtlLocale(locale) ? AR : EN
const title = bundle.panel.errorBoundaryTitle
const retry = bundle.panel.errorBoundaryRetry
const description = h('span', { className: 'hsw-mono' }, h('bdi', { dir: 'ltr' }, clipText(msg, 180)))
const retryBtn = h(
'button',
{
type: 'button',
className: 'hsw-btn',
onClick: () => this.setState({ error: null })
},
retry
)
return h(
'div',
{
className: 'hsw-root hsw-error-boundary',
role: 'alert',
dir: isRtlLocale(locale) ? 'rtl' : 'ltr',
'data-hsw-error-boundary': '1'
},
SdkNs && typeof SdkNs.ErrorState === 'function'
? h(SdkNs.ErrorState, { title, description }, retryBtn)
: h('div', { className: 'hsw-error-boundary-fallback' }, h('strong', null, title), description, retryBtn)
)
}
return this.props.children
}
}
const SwarmComposerBand = ({ ctx, onOpenSidecar }) => {
const t = useSwarmText()
const { dir } = useSwarmLocale()
const ui = useAtomValue($ui)
const gamification = useAtomValue($gamification)
const reducedMotion = useReducedMotion()
const sessionKey = useActiveSessionKey()
const { state } = useSwarmState(ctx, sessionKey)
if (!state.hasRun) return null
const displayMode = normalizeDisplayMode(ui.displayMode)
const expanded = Boolean(ui.expanded[sessionKey || 'default'])
const { nextProfile } = applySwarmSnapshotToGamification(gamification, state)
const rank = getRankForXp(nextProfile.totalXp)
const cbReaction = state.circuitBreaker.tripped
? resolveMascotReaction({ breakerCategory: state.circuitBreaker.category, state: state.circuitBreaker.reason })
: ''
const bandMascotState = cbReaction
? 'blocked'
: isWaveCompletedState(state)
? 'celebrating'
: state.scaling.activeWorkers > 0
? 'writing'
: 'standby'
return h(
SwarmErrorBoundary,
null,
h(
CockpitContext.Provider,
{ value: { displayMode, reducedMotion } },
h(
'div',
{ className: 'hsw-root hsw-composer-wrap', dir, 'data-hsw-surface': 'composer-band' },
h(
'button',
{
type: 'button',
className: 'hsw-band',
'aria-expanded': expanded,
'aria-label': expanded ? t('panel.collapse') : t('panel.expand'),
onClick: () => setExpanded(sessionKey, !expanded)
},
displayMode !== 'Minimal'
? h(RoleAvatar, {
role: state.scaling.mode === 'pyramid' ? 'coordinator' : 'coder',
memberName: 'coordinator',
seed: state.run.id || 'band',
size: 24,
activityKind: bandMascotState,
reaction: cbReaction,
animated: !reducedMotion
})
: renderStatusDot(state.circuitBreaker.tripped ? 'red' : 'blue'),
h('span', { className: 'hsw-band-title' }, t('panel.title')),
displayMode !== 'Minimal'
? h('span', { className: 'hsw-pill hsw-tone-violet hsw-mono' }, `${t('gamification.levelShort', rank.level)} · ${rank.xp} XP`)
: null,
h(ScalingTopologyBadge, { scaling: state.scaling, t }),
h(WorkspaceModeBadge, { workspace: state.workspace, t }),
h(CacheEfficiencyIndicator, { telemetry: state.telemetry, t }),
state.circuitBreaker.tripped
? h('span', { className: 'hsw-pill hsw-tone-bad' }, classifyBreaker(state.circuitBreaker.category, t).title)
: null,
SdkNs && typeof SdkNs.DisclosureCaret === 'function'
? h(SdkNs.DisclosureCaret, {
open: expanded,
instant: reducedMotion,
className: 'hsw-band-caret',
'aria-hidden': 'true'
})
: h('span', { className: 'hsw-band-caret', 'aria-hidden': 'true' }, expanded ? '▾' : '▸')
),
expanded
? h(SwarmCockpitPanel, { ctx, sessionKey, state, onOpenSidecar })
: state.circuitBreaker.tripped
? h(CircuitBreakerBanner, { circuitBreaker: state.circuitBreaker, t })
: null
)
)
)
}
const SwarmSidecarSurface = ({ ctx }) => {
const sessionKey = useActiveSessionKey()
const { state } = useSwarmState(ctx, sessionKey)
return h(SwarmErrorBoundary, null, h(SwarmCockpitPanel, { ctx, sessionKey, state }))
}
const SwarmStatusBarPill = ({ ctx, onToggle }) => {
const t = useSwarmText()
const { dir } = useSwarmLocale()
const sessionKey = useActiveSessionKey()
const { state } = useSwarmState(ctx, sessionKey)
const label = state.hasRun
? `${t('panel.title')} ${state.scaling.activeWorkers}/${state.scaling.maxConcurrentChildren || state.scaling.activeWorkers}`
: t('panel.title')
const tone = !state.hasRun ? 'muted' : state.circuitBreaker.tripped ? 'red' : 'blue'
return h(
SwarmErrorBoundary,
null,
h(
'button',
{
type: 'button',
className: 'hsw-statusbar-pill',
dir,
'data-hsw-surface': 'statusbar-pill',
'aria-label': label,
onClick: onToggle
},
renderStatusDot(tone),
h('span', { className: 'hsw-mono' }, h('bdi', { dir: 'ltr' }, label))
)
)
}
const V1_SETTINGS_ROWS = [
['workspace_mode', 'auto', 'Workspace isolation strategy: auto, git_worktree, shared_scoped, isolated_copy, or remote_scoped.'],
['role_routes', '{}', 'Optional map of swarm roles to advanced-delegation option or profile names.'],
['fallback_to_default_route', 'true', 'Fall back to the active default Hermes route if a mapped route is refused or unavailable.'],
['max_swarm_depth', '2', 'Maximum nested orchestrator depth for pyramid scaling.'],
['max_total_packets_per_run', '64', 'Hard ceiling on total dispatched work packets per run.'],
['packet_timeout_s', '600', 'Per-packet execution timeout budget in seconds.'],
['max_stored_runs', '25', 'Retention limit for archived runs and spill artifacts under .swarm/artifacts/.']
]
const SwarmSettingsSummary = () => {
const t = useSwarmText()
const { dir } = useSwarmLocale()
const ui = useAtomValue($ui)
const gamification = useAtomValue($gamification)
const rank = getRankForXp(gamification.totalXp)
return h(
SwarmErrorBoundary,
null,
h(
'section',
{ className: 'hsw-root hsw-settings', dir, 'data-hsw-surface': 'settings', 'aria-label': t('settings.title') },
h('h2', { className: 'hsw-settings-title' }, `${t('settings.title')} v${PLUGIN_VERSION_FALLBACK}`),
h('p', { className: 'hsw-settings-sub' }, t('settings.subtitle')),
h('p', { className: 'hsw-settings-note' }, t('settings.ceilingNote')),
h(
'div',
{ className: 'hsw-settings-card' },
h(
'div',
{ className: 'hsw-settings-card-head' },
h('strong', { className: 'hsw-settings-card-title' }, t('settings.displayTitle')),
h(DisplayModeToggle, { mode: ui.displayMode, onChange: setDisplayMode, t })
),
h('p', { className: 'hsw-settings-desc' }, t('settings.displayDesc')),
h(
'div',
{ className: 'hsw-settings-prog hsw-mono' },
`${t('gamification.levelShort', rank.level)} ${rank.title} · ${rank.xp} XP · ${gamification.completedPackets} packets · ${gamification.unlockedBadges.length} badges`
)
),
h(
'dl',
{ className: 'hsw-settings-list' },
V1_SETTINGS_ROWS.map(([key, defVal, desc]) =>
h(
'div',
{ key, className: 'hsw-settings-item' },
h(
'dt',
{ className: 'hsw-settings-key hsw-mono' },
key,
h('span', { className: 'hsw-pill hsw-tone-muted hsw-mono' }, defVal)
),
h('dd', { className: 'hsw-settings-desc' }, desc)
)
)
)
)
)
}
const HistoryAndArtifactDrawer = ({
ctx,
sessionKey = '',
state,
onControl,
busy,
inspectReq = null,
initialOpen = false,
initialArtifact = null
}) => {
const t = useSwarmText()
const { dir } = useSwarmLocale()
const [open, setOpen] = useState(Boolean(initialOpen))
const [runs, setRuns] = useState([])
const [artifact, setArtifact] = useState(initialArtifact)
const [artifactErr, setArtifactErr] = useState('')
const runId = state && state.run ? state.run.id : ''
const outboxPending = state && Array.isArray(state.outboxPending) ? state.outboxPending : []
const outboxRecent = state && Array.isArray(state.outboxRecent) ? state.outboxRecent : []
const loadRuns = useCallback(async () => {
const list = await fetchSwarmRuns(ctx, 12, sessionKey)
setRuns(list)
}, [ctx, sessionKey])
const loadArtifact = useCallback(
async (targetRunId, kind, workerId = '') => {
setArtifactErr('')
const res = await fetchSwarmArtifact(ctx, targetRunId, kind, workerId)
if (res) {
setArtifact(res)
} else {
setArtifact(null)
setArtifactErr(t('panel.artifactMissing', kind, targetRunId))
}
},
[ctx, t]
)
useEffect(() => {
if (open) loadRuns()
}, [open, loadRuns])
useEffect(() => {
if (inspectReq && inspectReq.kind && runId) {
setOpen(true)
loadArtifact(runId, inspectReq.kind, inspectReq.workerId || '')
}
}, [inspectReq, runId, loadArtifact])
return h(
'div',
{ className: 'hsw-history-wrap', dir, 'data-hsw-history-drawer': open ? 'open' : 'closed' },
h(
'div',
{ className: 'hsw-section-head' },
h(
'button',
{ type: 'button', className: 'hsw-btn', onClick: () => setOpen(v => !v) },
open ? t('panel.historyHide') : t('panel.historyShow')
),
runId
? h(
'button',
{
type: 'button',
className: 'hsw-btn',
onClick: () => {
setOpen(true)
loadArtifact(runId, 'handover')
}
},
t('panel.handover')
)
: null,
runId
? h(
'button',
{
type: 'button',
className: 'hsw-btn',
onClick: () => {
setOpen(true)
loadArtifact(runId, 'proof')
}
},
t('panel.proofCapsule')
)
: null
),
outboxPending.length > 0
? h(
'div',
{ className: 'hsw-settings-card', 'data-hsw-outbox-pending': String(outboxPending.length) },
h('strong', null, t('panel.outboxTitle', outboxPending.length)),
h(
'ul',
{ className: 'hsw-worker-list' },
outboxPending.map(item =>
h(
'li',
{ key: item.item_id, className: 'hsw-worker-row' },
h('span', { className: 'hsw-pill hsw-tone-muted hsw-mono' }, item.action_type),
h('span', { className: 'hsw-mono' }, h('bdi', { dir: 'ltr' }, item.worker_id || 'worker')),
h('span', null, item.summary),
item.payload && Object.keys(item.payload).length > 0
? h('code', { className: 'hsw-mono' }, h('bdi', { dir: 'ltr' }, clipText(JSON.stringify(item.payload), 60)))
: null,
h(
'button',
{
type: 'button',
className: 'hsw-btn',
disabled: busy,
onClick: () => onControl('approve_outbox', { itemIds: [item.item_id] })
},
t('panel.approve')
),
h(
'button',
{
type: 'button',
className: 'hsw-btn hsw-btn-danger',
disabled: busy,
onClick: () => onControl('dismiss_outbox', { itemIds: [item.item_id] })
},
t('panel.dismiss')
)
)
)
),
h(
'div',
{ className: 'hsw-header-actions' },
h(
'button',
{ type: 'button', className: 'hsw-btn', disabled: busy, onClick: () => onControl('approve_outbox') },
t('panel.approveAll')
),
h(
'button',
{ type: 'button', className: 'hsw-btn hsw-btn-danger', disabled: busy, onClick: () => onControl('dismiss_outbox') },
t('panel.dismissAll')
)
)
)
: null,
open
? h(
'div',
{ className: 'hsw-settings-card' },
runs.length > 0
? h(
'ul',
{ className: 'hsw-worker-list' },
runs.map(r =>
h(
'li',
{ key: r.run_id, className: 'hsw-worker-row' },
h('span', { className: 'hsw-mono' }, h('bdi', { dir: 'ltr' }, clipText(r.run_id, 18))),
h('span', { className: 'hsw-pill hsw-tone-muted' }, r.status),
h('span', null, clipText(r.goal || '', 38)),
h(
'button',
{ type: 'button', className: 'hsw-btn', onClick: () => loadArtifact(r.run_id, 'handover') },
t('panel.handover')
),
h(
'button',
{ type: 'button', className: 'hsw-btn', onClick: () => loadArtifact(r.run_id, 'proof') },
t('panel.proof')
)
)
)
)
: h('p', { className: 'hsw-settings-desc' }, t('panel.noPastRuns')),
outboxRecent.length > 0
? h(
'p',
{ className: 'hsw-settings-desc hsw-mono' },
t('panel.decidedOutbox', outboxRecent.map(x => `${x.action_type}:${x.status}`).join(', '))
)
: null,
artifactErr
? h('p', { className: 'hsw-control-error', role: 'alert' }, artifactErr)
: null,
artifact
? (() => {
const artifactText = String(artifact.content || '').slice(0, 6000)
const hasLogView = Boolean(SdkNs && typeof SdkNs.LogView === 'function')
const hasCopyButton = Boolean(SdkNs && typeof SdkNs.CopyButton === 'function')
return h(
'div',
{ className: 'hsw-artifact-wrap', 'data-hsw-artifact-viewer': '1' },
hasCopyButton || artifact.path
? h(
'div',
{ className: 'hsw-artifact-head' },
artifact.path
? h('span', { className: 'hsw-mono hsw-artifact-path' }, h('bdi', { dir: 'ltr' }, clipText(artifact.path, 56)))
: h('span', null),
hasCopyButton
? h(SdkNs.CopyButton, {
text: artifactText,
appearance: 'button',
buttonSize: 'sm'
})
: null
)
: null,
hasLogView
? h(SdkNs.LogView, { className: 'hsw-artifact-pre hsw-mono', dir: 'ltr' }, artifactText)
: h('pre', { className: 'hsw-artifact-pre hsw-mono', dir: 'ltr' }, artifactText)
)
})()
: null
)
: null
)
}
const STYLE_ID = 'hermes-swarm-cockpit-styles-v1'
const CSS = `
.hsw-root,.hsw-fx-layer,.hsw-studio-card{
color-scheme:dark;
--hsw-surface:var(--ui-bg-elevated,rgba(24,24,27,.94));
--hsw-surface-sub:var(--ui-bg-secondary,rgba(18,18,21,.78));
--hsw-border:var(--ui-stroke-tertiary,rgba(255,255,255,.12));
--hsw-fg:var(--ui-text-primary,rgb(244,244,245));
--hsw-fg-muted:var(--ui-text-tertiary,rgb(161,161,170));
--hsw-good-fg:rgb(110,231,183);
--hsw-good-bg:rgba(16,185,129,.16);
--hsw-warn-fg:rgb(252,211,77);
--hsw-warn-bg:rgba(245,158,11,.18);
--hsw-bad-fg:rgb(252,165,165);
--hsw-bad-bg:rgba(239,68,68,.18);
--hsw-info-fg:rgb(125,211,252);
--hsw-info-bg:rgba(14,165,233,.16);
--hsw-violet-fg:rgb(196,181,253);
--hsw-violet-bg:rgba(139,92,246,.18);
--hsw-muted-bg:rgba(255,255,255,.07);
--hsw-accent:var(--ui-accent,rgb(59,130,246));
box-sizing:border-box;
display:flex;
flex-direction:column;
gap:8px;
width:100%;
min-width:0;
color:var(--hsw-fg);
font-size:.78rem;
line-height:1.35;
container:hsw-root / inline-size
}
:is([data-theme="light"],.light,.theme-light) :is(.hsw-root,.hsw-fx-layer,.hsw-studio-card){
color-scheme:light;
--hsw-surface:var(--ui-bg-elevated,rgb(255,255,255));
--hsw-surface-sub:var(--ui-bg-secondary,rgb(244,244,245));
--hsw-border:var(--ui-stroke-tertiary,rgba(24,24,27,.14));
--hsw-fg:var(--ui-text-primary,rgb(24,24,27));
--hsw-fg-muted:var(--ui-text-tertiary,rgb(82,82,91));
--hsw-good-fg:rgb(6,95,70);
--hsw-good-bg:rgba(16,185,129,.14);
--hsw-warn-fg:rgb(146,64,14);
--hsw-warn-bg:rgba(245,158,11,.18);
--hsw-bad-fg:rgb(153,27,27);
--hsw-bad-bg:rgba(239,68,68,.14);
--hsw-info-fg:rgb(7,89,133);
--hsw-info-bg:rgba(14,165,233,.14);
--hsw-violet-fg:rgb(91,33,182);
--hsw-violet-bg:rgba(139,92,246,.14);
--hsw-muted-bg:rgba(24,24,27,.07)
}
@media (prefers-color-scheme: light){
:root:not([data-theme="dark"]):not(.dark):not(.theme-dark) :is(.hsw-root,.hsw-fx-layer,.hsw-studio-card){
color-scheme:light;
--hsw-surface:var(--ui-bg-elevated,rgb(255,255,255));
--hsw-surface-sub:var(--ui-bg-secondary,rgb(244,244,245));
--hsw-border:var(--ui-stroke-tertiary,rgba(24,24,27,.14));
--hsw-fg:var(--ui-text-primary,rgb(24,24,27));
--hsw-fg-muted:var(--ui-text-tertiary,rgb(82,82,91));
--hsw-good-fg:rgb(6,95,70);
--hsw-good-bg:rgba(16,185,129,.14);
--hsw-warn-fg:rgb(146,64,14);
--hsw-warn-bg:rgba(245,158,11,.18);
--hsw-bad-fg:rgb(153,27,27);
--hsw-bad-bg:rgba(239,68,68,.14);
--hsw-info-fg:rgb(7,89,133);
--hsw-info-bg:rgba(14,165,233,.14);
--hsw-violet-fg:rgb(91,33,182);
--hsw-violet-bg:rgba(139,92,246,.14);
--hsw-muted-bg:rgba(24,24,27,.07)
}
}
.hsw-root *,.hsw-studio-card *{box-sizing:border-box}
.hsw-mono{font-family:var(--dt-font-mono,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:.71rem;font-variant-numeric:tabular-nums}
.hsw-dot{display:inline-block;width:7px;height:7px;border-radius:999px;flex:none;background:var(--hsw-fg-muted)}
.hsw-dot-blue{background:var(--hsw-info-fg)}
.hsw-dot-green{background:var(--hsw-good-fg)}
.hsw-dot-yellow{background:var(--hsw-warn-fg)}
.hsw-dot-red{background:var(--hsw-bad-fg)}
.hsw-dot-muted{background:var(--hsw-fg-muted)}
.hsw-composer-wrap{width:100%}
.hsw-band{display:flex;align-items:center;flex-wrap:wrap;gap:6px;width:100%;min-height:30px;padding:4px 8px;border:1px solid var(--hsw-border);border-radius:8px;background:var(--hsw-surface);color:var(--hsw-fg);text-align:start;cursor:pointer}
.hsw-band:focus-visible,.hsw-btn:focus-visible,.hsw-mode-btn:focus-visible,.hsw-statusbar-pill:focus-visible,.hsw-avatar-inspectable:focus-visible{outline:2px solid var(--hsw-accent);outline-offset:1px}
.hsw-band-title{font-weight:600;margin-inline-end:2px}
.hsw-band-caret{margin-inline-start:auto;color:var(--hsw-fg-muted)}
.hsw-panel{padding:10px;border:1px solid var(--hsw-border);border-radius:10px;background:var(--hsw-surface);overflow-x:hidden}
.hsw-panel-highscale{gap:7px}
.hsw-empty{padding:12px;color:var(--hsw-fg-muted);text-align:center}
.hsw-header{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px}
.hsw-header-title{display:flex;align-items:center;gap:6px;min-width:0;flex:1 1 160px}
.hsw-title-text{font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-header-actions{display:flex;align-items:center;flex-wrap:wrap;gap:4px;flex:0 1 auto}
.hsw-metrics-bar{display:flex;align-items:center;flex-wrap:wrap;gap:6px}
.hsw-badge{display:inline-flex;align-items:center;gap:4px;padding:2px 6px;border:1px solid var(--hsw-border);border-radius:6px;background:var(--hsw-surface-sub);max-width:100%}
.hsw-badge-scaling,.hsw-badge-workspace,.hsw-badge-cache{flex:0 1 auto}
.hsw-badge-strong{font-weight:600;color:var(--hsw-fg)}
.hsw-cache-saved{color:var(--hsw-fg-muted)}
.hsw-pill{display:inline-flex;align-items:center;gap:3px;padding:1px 6px;border-radius:999px;font-size:.67rem;font-weight:600;white-space:nowrap;max-width:100%}
.hsw-tone-good{color:var(--hsw-good-fg);background:var(--hsw-good-bg)}
.hsw-tone-warn{color:var(--hsw-warn-fg);background:var(--hsw-warn-bg)}
.hsw-tone-bad{color:var(--hsw-bad-fg);background:var(--hsw-bad-bg)}
.hsw-tone-info{color:var(--hsw-info-fg);background:var(--hsw-info-bg)}
.hsw-tone-violet{color:var(--hsw-violet-fg);background:var(--hsw-violet-bg)}
.hsw-tone-muted{color:var(--hsw-fg-muted);background:var(--hsw-muted-bg)}
.hsw-alert{display:flex;flex-direction:column;gap:4px;padding:8px 10px;border-radius:8px;border:1px solid var(--hsw-border)}
.hsw-alert-danger{background:var(--hsw-bad-bg);color:var(--hsw-bad-fg);border-color:var(--hsw-bad-fg)}
.hsw-alert-warn{background:var(--hsw-warn-bg);color:var(--hsw-warn-fg);border-color:var(--hsw-warn-fg)}
.hsw-alert-head{display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap}
.hsw-alert-title{font-weight:700}
.hsw-alert-reason{color:var(--hsw-fg);font-size:.74rem}
.hsw-control-error{padding:5px 8px;border-radius:6px;border:1px solid var(--hsw-bad-fg);background:var(--hsw-bad-bg);color:var(--hsw-bad-fg);font-size:.72rem}
.hsw-alert-actions{display:flex;align-items:center;gap:6px;margin-top:2px}
.hsw-mode-toggle{display:inline-flex;align-items:center;gap:2px;padding:2px;border:1px solid var(--hsw-border);border-radius:7px;background:var(--hsw-surface-sub)}
.hsw-mode-toggle-compact{padding:1px}
.hsw-mode-btn{min-height:20px;padding:1px 6px;border:0;border-radius:5px;background:transparent;color:var(--hsw-fg-muted);font-size:.66rem;font-weight:600;cursor:pointer}
.hsw-mode-btn-active{background:var(--hsw-violet-bg);color:var(--hsw-violet-fg)}
.hsw-avatar{position:relative;display:inline-flex;align-items:center;justify-content:center;padding:0;border-radius:9px;border:1px solid var(--hsw-border);overflow:hidden;flex:none;isolation:isolate}
.hsw-avatar-inspectable{cursor:pointer;transition:transform .14s ease}
.hsw-avatar-inspectable:hover{transform:scale(1.04)}
.hsw-avatar-retired{opacity:.65}
.hsw-avatar-svg{position:relative;z-index:2;width:100%;height:100%;display:block;overflow:visible;image-rendering:crisp-edges;image-rendering:pixelated}
.hsw-av-aura{position:absolute;inset:-2px;z-index:1;pointer-events:none;border-radius:inherit;opacity:.22;background:radial-gradient(circle at 58% 62%,currentColor 0%,transparent 72%)}
.hsw-avatar[data-av-live="1"] .hsw-av-aura,.hsw-avatar[data-av-live="1"] [data-ms-layer="body-rig"],.hsw-avatar[data-av-live="1"] [data-ms-layer="head-rig"]{will-change:transform,opacity}
.hsw-avatar[data-av-state="blocked"]{border-color:var(--hsw-bad-fg)}
.hsw-av-bubble{display:inline-flex;align-items:center;gap:4px;max-width:170px;min-width:0;height:18px;padding:0 6px;border-radius:999px;border:1px solid var(--hsw-border);background:var(--hsw-muted-bg);color:var(--hsw-fg);font-size:.62rem;font-weight:600;overflow:hidden}
.hsw-av-bubble-txt{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-av-bubble-ico{flex:none;font-weight:700}
.hsw-av-bubble-dots{display:inline-flex;align-items:center;gap:2px;flex:none}
.hsw-av-bubble-dots>span{width:3px;height:3px;border-radius:50%;background:currentColor;opacity:.45;animation:hsw-bubble-dot 1.2s ease-in-out infinite}
.hsw-av-bubble-dots>span:nth-child(2){animation-delay:.2s}
.hsw-av-bubble-dots>span:nth-child(3){animation-delay:.4s}
.hsw-st-writing,.hsw-st-running,.hsw-st-done,.hsw-st-celebrating{color:var(--hsw-good-fg);background:var(--hsw-good-bg);border-color:var(--hsw-good-fg)}
.hsw-st-thinking,.hsw-st-reading,.hsw-st-searching{color:var(--hsw-info-fg);background:var(--hsw-info-bg);border-color:var(--hsw-info-fg)}
.hsw-st-coordinating,.hsw-st-reviewing{color:var(--hsw-violet-fg);background:var(--hsw-violet-bg);border-color:var(--hsw-violet-fg)}
.hsw-st-waiting_tool{color:var(--hsw-warn-fg);background:var(--hsw-warn-bg);border-color:var(--hsw-warn-fg)}
.hsw-st-blocked{color:var(--hsw-bad-fg);background:var(--hsw-bad-bg);border-color:var(--hsw-bad-fg)}
.hsw-st-standby{color:var(--hsw-fg-muted);background:var(--hsw-muted-bg)}
.hsw-gamify-hud{display:flex;flex-direction:column;gap:7px;padding:8px 10px;border:1px solid var(--hsw-border);border-radius:9px;background:var(--hsw-surface-sub)}
.hsw-gamify-compact{padding:6px 8px;gap:5px}
.hsw-gamify-celebrate{border-color:var(--hsw-good-fg)}
.hsw-gamify-main{display:flex;align-items:center;gap:10px;min-width:0}
.hsw-gamify-meta{display:flex;flex-direction:column;gap:4px;flex:1 1 auto;min-width:0}
.hsw-gamify-top{display:flex;align-items:center;flex-wrap:wrap;gap:5px;min-width:0}
.hsw-rank-title{font-weight:700;color:var(--hsw-fg)}
.hsw-xp-wrap{display:flex;align-items:center;gap:8px;min-width:0}
.hsw-xp-track{flex:1 1 auto;min-width:60px;height:6px;border-radius:999px;background:var(--hsw-muted-bg);overflow:hidden}
.hsw-xp-fill{height:100%;border-radius:999px;background:var(--hsw-violet-fg);transition:width .28s ease}
.hsw-gamify-counters{display:flex;align-items:center;flex-wrap:wrap;gap:5px}
.hsw-absorb{position:relative;display:inline-flex;align-items:center;gap:4px}
.hsw-absorb-val{display:inline-block;transform-origin:center center}
.hsw-delta-popup{display:inline-flex;align-items:center;padding:0 5px;border-radius:999px;font-size:.63rem;font-weight:700;white-space:nowrap}
.hsw-fx-layer{position:fixed;inset:0;width:100vw;height:100vh;pointer-events:none;overflow:visible;z-index:2147483000;background:transparent}
.hsw-absorb-chip{display:inline-flex;align-items:center;padding:1px 6px;border-radius:999px;border:1px solid transparent;font-size:10px;font-weight:700;line-height:1.2;white-space:nowrap;pointer-events:none}
.hsw-absorb-chip-overlay{position:fixed;left:0;top:0;z-index:2147483001;will-change:transform,opacity}
.hsw-fx-spark{position:fixed;width:5px;height:5px;border-radius:999px;pointer-events:none;z-index:2147483002;will-change:transform,opacity}
.hsw-mission-stepper{display:flex;align-items:center;flex-wrap:wrap;gap:4px;min-width:0}
.hsw-mission-shipped .hsw-mission-step{color:var(--hsw-good-fg)}
.hsw-mission-step{display:inline-flex;align-items:center;gap:4px;font-size:.64rem;font-weight:600;color:var(--hsw-fg-muted);white-space:nowrap}
.hsw-step-done{color:var(--hsw-good-fg)}
.hsw-step-current{color:var(--hsw-fg);font-weight:700}
.hsw-mission-dot{display:inline-flex;align-items:center;justify-content:center;width:13px;height:13px;border-radius:999px;border:1px solid var(--hsw-border);font-size:.55rem;flex:none}
.hsw-step-done .hsw-mission-dot{border-color:var(--hsw-good-fg);background:var(--hsw-good-bg);color:var(--hsw-good-fg)}
.hsw-step-current .hsw-mission-dot{border-color:var(--hsw-info-fg);background:var(--hsw-info-bg)}
.hsw-mission-lbl{white-space:nowrap}
.hsw-mission-conn{display:inline-block;width:10px;height:1px;background:var(--hsw-border)}
.hsw-ach-row{display:flex;align-items:center;flex-wrap:wrap;gap:4px}
.hsw-ach-chip{display:inline-flex;align-items:center;gap:3px;padding:1px 6px;border-radius:999px;font-size:.64rem;font-weight:600;white-space:nowrap}
.hsw-ach-ico{flex:none}
.hsw-wave-banner{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px;padding:6px 8px;border-radius:7px;border:1px solid var(--hsw-good-fg);background:var(--hsw-good-bg);color:var(--hsw-good-fg)}
.hsw-wave-title{font-weight:700}
.hsw-wave-sub{color:var(--hsw-fg);font-size:.7rem}
.hsw-workers-section{display:flex;flex-direction:column;gap:6px;min-width:0}
.hsw-pyramid-group{display:flex;flex-direction:column;gap:5px;min-width:0}
.hsw-section-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px}
.hsw-section-label{font-size:.68rem;font-weight:600;text-transform:uppercase;letter-spacing:.04em;color:var(--hsw-fg-muted)}
.hsw-leads-grid{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(auto-fill,minmax(min(220px,100%),1fr));gap:6px;min-width:0}
.hsw-worker-list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:4px;min-width:0}
.hsw-worker-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(230px,100%),1fr));gap:5px;max-height:420px;overflow-y:auto;padding-inline-end:2px}
.hsw-worker-row{display:flex;align-items:center;gap:8px;min-width:0;padding:6px 8px;border:1px solid var(--hsw-border);border-radius:8px;background:var(--hsw-surface-sub);content-visibility:auto;contain-intrinsic-size:58px}
.hsw-worker-lead{border-color:var(--hsw-violet-fg)}
.hsw-worker-compact{padding:4px 6px;gap:6px}
.hsw-worker-body{display:flex;flex-direction:column;gap:3px;flex:1 1 auto;min-width:0}
.hsw-worker-main{display:flex;align-items:center;flex-wrap:wrap;gap:5px;min-width:0}
.hsw-worker-id{font-weight:600;color:var(--hsw-fg);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:100%}
.hsw-worker-status{font-size:.7rem;color:var(--hsw-fg-muted);text-transform:capitalize}
.hsw-worker-saved{margin-inline-start:auto;color:var(--hsw-good-fg)}
.hsw-worker-meta{display:flex;align-items:center;flex-wrap:wrap;gap:4px;min-width:0}
.hsw-route-group{display:inline-flex;align-items:center;flex-wrap:wrap;gap:4px;min-width:0}
.hsw-model-chip{color:var(--hsw-fg);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:150px}
.hsw-provider-chip{font-size:.68rem;color:var(--hsw-fg-muted)}
.hsw-btn{min-height:24px;padding:2px 8px;border:1px solid var(--hsw-border);border-radius:6px;background:var(--hsw-surface-sub);color:var(--hsw-fg);font-size:.72rem;cursor:pointer}
.hsw-btn:hover:not(:disabled){background:var(--hsw-muted-bg)}
.hsw-btn:disabled{opacity:.5;cursor:not-allowed}
.hsw-btn-active{border-color:var(--hsw-violet-fg);background:var(--hsw-violet-bg);color:var(--hsw-violet-fg)}
.hsw-btn-danger{color:var(--hsw-bad-fg);border-color:var(--hsw-bad-fg)}
.hsw-more-btn{align-self:flex-start}
.hsw-statusbar-pill{display:inline-flex;align-items:center;gap:5px;min-height:22px;padding:0 7px;border:1px solid transparent;border-radius:6px;background:transparent;color:var(--hsw-fg);cursor:pointer}
.hsw-statusbar-pill:hover{border-color:var(--hsw-border);background:var(--hsw-muted-bg)}
.hsw-settings{padding:12px;border:1px solid var(--hsw-border);border-radius:10px;background:var(--hsw-surface)}
.hsw-settings-title{margin:0;font-size:.96rem;font-weight:700}
.hsw-settings-sub{margin:0;color:var(--hsw-fg-muted)}
.hsw-settings-note{margin:0;padding:6px 8px;border-radius:6px;background:var(--hsw-info-bg);color:var(--hsw-info-fg);font-size:.74rem}
.hsw-settings-card{display:flex;flex-direction:column;gap:5px;padding:8px 10px;border:1px solid var(--hsw-border);border-radius:8px;background:var(--hsw-surface-sub)}
.hsw-settings-card-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px}
.hsw-settings-card-title{font-size:.78rem;font-weight:700;color:var(--hsw-fg)}
.hsw-settings-prog{font-size:.69rem;color:var(--hsw-violet-fg)}
.hsw-settings-list{margin:4px 0 0;padding:0;display:flex;flex-direction:column;gap:6px}
.hsw-settings-item{padding:6px 8px;border:1px solid var(--hsw-border);border-radius:6px;background:var(--hsw-surface-sub)}
.hsw-settings-key{display:flex;align-items:center;gap:6px;font-weight:600}
.hsw-settings-desc{margin:2px 0 0;color:var(--hsw-fg-muted);font-size:.74rem}
.hsw-studio-backdrop{position:fixed;inset:0;z-index:10010;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(0,0,0,.62)}
.hsw-studio-card{display:flex;flex-direction:column;width:min(92vw,640px);max-height:88vh;border:1px solid var(--hsw-border);border-radius:12px;background:var(--hsw-surface);overflow:hidden}
.hsw-studio-head{display:flex;flex-direction:row;align-items:center;gap:8px;padding:10px 12px;border-bottom:1px solid var(--hsw-border)}
.hsw-studio-name{font-weight:700}
.hsw-studio-close{margin-inline-start:auto}
.hsw-studio-body{display:flex;flex-wrap:wrap;gap:12px;padding:12px;overflow-y:auto}
.hsw-studio-stage{display:flex;flex-direction:column;align-items:center;gap:8px;flex:1 1 200px}
.hsw-studio-frame{display:flex;align-items:center;justify-content:center;width:208px;height:208px;border:1px solid var(--hsw-border);border-radius:12px;background:var(--hsw-surface-sub);padding:6px}
.hsw-studio-avatar{width:192px;height:192px}
.hsw-studio-sidebar{display:flex;flex-direction:column;gap:8px;flex:1 1 220px;min-width:0}
.hsw-studio-pills{display:flex;flex-wrap:wrap;gap:4px}
.hsw-gantt-wrap{display:flex;flex-direction:column;gap:4px;padding:8px 0;border-top:1px solid var(--hsw-border)}
.hsw-gantt-scroll{max-height:180px;overflow-y:auto;width:100%}
.hsw-history-wrap{display:flex;flex-direction:column;gap:6px;padding:8px 0;border-top:1px solid var(--hsw-border)}
.hsw-artifact-wrap{display:flex;flex-direction:column;gap:4px;min-width:0}
.hsw-artifact-head{display:flex;align-items:center;justify-content:space-between;gap:6px;min-width:0}
.hsw-artifact-path{color:var(--hsw-fg-muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-artifact-pre{max-height:220px;overflow:auto;padding:8px;border:1px solid var(--hsw-border);border-radius:8px;background:var(--hsw-surface-sub);font-size:11px;white-space:pre-wrap;word-break:break-word;margin:0}
.hsw-error-boundary{display:flex;flex-direction:column;gap:6px;padding:10px 12px;border:1px solid var(--hsw-bad-fg);border-radius:8px;background:var(--hsw-bad-bg);color:var(--hsw-bad-fg);font-size:.76rem}
.hsw-error-boundary-fallback{display:flex;flex-direction:column;gap:6px}
[dir="rtl"].hsw-root{text-align:right}
[dir="rtl"] .hsw-band-title{text-align:right}
@keyframes hsw-bubble-dot{0%,100%{opacity:.3;transform:scale(.85)}50%{opacity:1;transform:scale(1.15)}}
@media (prefers-reduced-motion: reduce){
.hsw-xp-fill,.hsw-avatar-inspectable{transition:none;transform:none}
.hsw-av-bubble-dots>span,.hsw-absorb-chip-overlay,.hsw-fx-spark{animation:none!important}
}
@container hsw-root (max-width: 360px){
.hsw-header{flex-direction:column;align-items:stretch}
.hsw-metrics-bar{flex-direction:column;align-items:stretch}
.hsw-badge{justify-content:space-between}
.hsw-gamify-main{flex-direction:column;align-items:flex-start}
}
`
const ensureStyle = registerDispose => {
if (typeof document === 'undefined' || !document.head) return
let el = document.getElementById(STYLE_ID)
if (!el) {
el = document.createElement('style')
el.id = STYLE_ID
el.textContent = CSS
document.head.appendChild(el)
}
if (typeof registerDispose === 'function') {
registerDispose(() => {
if (el && el.parentNode) el.parentNode.removeChild(el)
})
}
}
const SIDECAR_WORKSPACE_ID = 'hermes-swarm:cockpit'
const resolveArea = (primary, fallback) => (typeof primary === 'string' && primary ? primary : fallback)
const HermesSwarmPlugin = {
id: ID,
name: 'Hermes Swarm',
version: PLUGIN_VERSION_FALLBACK,
description:
'SDK-pure multi-agent swarm cockpit with 64x64 crispEdges living mascots, WAAPI animations, gamification telemetry, topology/workspace/route badges, and circuit-breaker alerts.',
defaultEnabled: true,
register(ctx) {
ensureStyle(fn => ctx.onDispose(fn))
ctx.onDispose(() => {
disposeAvatarFx()
disposeFxLayer()
closeMascotStudio()
})
if (ctx.i18n && typeof ctx.i18n.register === 'function') {
ctx.i18n.register({ en: EN, ar: AR })
}
if (ctx.storage && typeof ctx.storage.get === 'function') {
const savedUi = ctx.storage.get(UI_STORAGE_KEY, null)
if (savedUi && typeof savedUi === 'object') $ui.set(pruneUiState(savedUi))
const stopUiPersist = $ui.listen(next => {
try {
ctx.storage.set(UI_STORAGE_KEY, next)
} catch {
}
})
ctx.onDispose(stopUiPersist)
const savedGamify = ctx.storage.get(GAMIFICATION_STORAGE_KEY, null)
if (savedGamify && typeof savedGamify === 'object') {
$gamification.set(normalizeGamificationProfile(savedGamify))
}
const stopGamifyPersist = $gamification.listen(next => {
try {
ctx.storage.set(GAMIFICATION_STORAGE_KEY, next)
} catch {
}
})
ctx.onDispose(stopGamifyPersist)
}
let closeSidecarHandle = null
const closeSidecar = () => {
if (typeof closeSidecarHandle === 'function') {
const fn = closeSidecarHandle
closeSidecarHandle = null
try {
fn()
} catch {
}
}
setSidecarOpen(false)
}
const hostT = (key, ...args) => {
if (ctx.i18n && typeof ctx.i18n.t === 'function') {
try {
const out = ctx.i18n.t(key, ...args)
if (out && out !== key) return out
} catch {
}
}
return fallbackTranslate(key, ...args)
}
const openSidecar = () => {
if (SdkNs && SdkNs.host && typeof SdkNs.host.openWorkspace === 'function') {
if (closeSidecarHandle) return
closeSidecarHandle = SdkNs.host.openWorkspace(SIDECAR_WORKSPACE_ID, {
title: hostT('panel.title'),
surface: 'tool-panel',
minWidth: '22rem',
render: () => h(SwarmSidecarSurface, { ctx }),
onClose: () => {
closeSidecarHandle = null
setSidecarOpen(false)
}
})
setSidecarOpen(true)
return
}
const key = resolveSessionKey() || 'default'
setExpanded(key, true)
}
const toggleCockpit = () => {
if (closeSidecarHandle) {
closeSidecar()
return
}
if (SdkNs && SdkNs.host && typeof SdkNs.host.openWorkspace === 'function') {
openSidecar()
return
}
const key = resolveSessionKey() || 'default'
setExpanded(key, !$ui.get().expanded[key])
}
ctx.onDispose(closeSidecar)
if (typeof ctx.onEvent === 'function') {
const stopEvents = ctx.onEvent('*', ev => {
const type = String((ev && ev.type) || '')
if (!type.startsWith(`plugin.${ID}.`)) return
if (SdkNs && SdkNs.queryClient && typeof SdkNs.queryClient.invalidateQueries === 'function') {
SdkNs.queryClient.invalidateQueries({ queryKey: [SWARM_QUERY_KEY_PREFIX] })
}
})
if (typeof stopEvents === 'function') ctx.onDispose(stopEvents)
}
const composerTop = resolveArea(
SdkNs && SdkNs.COMPOSER_AREAS && SdkNs.COMPOSER_AREAS.top,
'composer.top'
)
const statusBarRight = resolveArea(
SdkNs && SdkNs.STATUSBAR_AREAS && SdkNs.STATUSBAR_AREAS.right,
'statusBar.right'
)
const kanbanBadges = resolveArea(
SdkNs && SdkNs.KANBAN_CARD_AREAS && SdkNs.KANBAN_CARD_AREAS.badges,
'kanban.card.badges'
)
const paletteArea = resolveArea(SdkNs && SdkNs.PALETTE_AREA, 'palette')
const keybindsArea = resolveArea(SdkNs && SdkNs.KEYBINDS_AREA, 'keybinds')
ctx.register({
id: 'composer-surface',
area: composerTop,
render: () => h(SwarmComposerBand, { ctx, onOpenSidecar: openSidecar })
})
ctx.register({
id: 'statusbar-pill',
area: statusBarRight,
render: () => h(SwarmStatusBarPill, { ctx, onToggle: toggleCockpit })
})
ctx.register({
id: 'kanban-badges',
area: kanbanBadges,
data: {
decorate: card => {
const runId = String((card && (card.run_id || card.swarm_id)) || '').trim()
if (!runId) return null
return { label: `Swarm ${runId.slice(0, 8)}`, tone: 'blue' }
}
}
})
if (typeof ctx.registerMany === 'function') {
ctx.registerMany([
{
id: 'palette-toggle',
area: paletteArea,
data: {
id: 'hermes-swarm.toggle',
action: 'hermes-swarm.toggle',
label: hostT('cmd.toggle'),
keywords: hostT('cmd.keywords').split(' '),
run: toggleCockpit
}
},
{
id: 'keybind-toggle',
area: keybindsArea,
data: {
id: 'hermes-swarm.toggle',
category: 'view',
defaults: ['mod+alt+s'],
label: hostT('cmd.toggle'),
run: toggleCockpit
}
}
])
}
if (typeof ctx.registerSettingsPage === 'function') {
ctx.registerSettingsPage({
id: 'swarm-settings',
title: hostT('settings.title'),
icon: 'organization',
order: 40,
render: () => h(SwarmSettingsSummary)
})
}
}
}
export {$gamification,$ui,AR,AbsorbMetric,AchievementBadgeRow,CacheEfficiencyIndicator,CircuitBreakerBanner,CockpitContext,DISPLAY_MODES,DisplayModeToggle,EN,GAMIFICATION_STORAGE_KEY,GamificationHud,HistoryAndArtifactDrawer,MASCOT_STATES,MAX_ANIMATED_MASCOTS,MascotActivityBubble,MascotStudioModal,MissionPhaseHud,PLUGIN_VERSION_FALLBACK,PixelMascotGlyph,RANK_TIERS,RoleAvatar,ScalingTopologyBadge,SwarmCockpitPanel,SwarmComposerBand,SwarmErrorBoundary,SwarmSettingsSummary,SwarmStatusBarPill,UI_STORAGE_KEY,WaveGanttChart,WorkerRouteBadge,WorkspaceModeBadge,applySwarmSnapshotToGamification,attachPixelMascotWaapi,buildCharacterLayers,closeMascotStudio,computeTelemetryDeltas,createEmptyGamificationProfile,extractControlError,fetchSwarmState,getAvatarPalette,getMemberPersona,getRankForXp,isRtlLocale,normalizeSwarmState,openMascotStudio,partitionPyramidWorkers,prefersReducedMotion,resolveHostLocale,resolveAvatarAnimState,resolveMascotReaction,selectAnimatedWorkerIds,sendSwarmControl,setDisplayMode,toggleShowAllWorkers,useSwarmLocale}
export default HermesSwarmPlugin

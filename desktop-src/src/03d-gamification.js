// ── Gamification Engine, Flying Delta Pop-ups, XP/Ranks/Streaks/Achievements & Studio Modal ──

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

// ── GPU-Composited WAAPI Floating Delta Chips & Impact Glow Overlay ─────────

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
    /* ignore */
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
      /* ignore */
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
        /* ignore */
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
          /* ignore */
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

// ── Achievement Badge Icons, Mission Phase Stepper, Gamification HUD & Studio Modal ──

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
  const { dir } = useSwarmLocale()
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
        className: 'hsw-studio-dialog',
        bodyClassName: 'hsw-studio-dialog-body',
        dir,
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
                jsx(SdkNs.DialogTitle, { className: 'hsw-studio-name', children: item.name || item.id }, 'nm'),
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
    dir,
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

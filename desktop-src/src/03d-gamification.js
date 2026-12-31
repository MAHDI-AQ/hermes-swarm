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
                        jsx(MascotActivityBubble, { t, animState: heroState, detail: heroReaction ? t(`mascot.reaction.${heroReaction}`) : '', showOnStandby: true }, 'bub')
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
      !isCompact ? jsx(MissionPhaseHud, { t, data: state }, 'phase') : null,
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

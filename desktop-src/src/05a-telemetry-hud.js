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

// Shared 1Hz clock for all mounted LiveElapsedTimer instances (S4B-05):
// 0 timers when idle/unmounted, exactly 1 timer total even with 100 active agents.
const _elapsedClockListeners = new Set()
let _elapsedClockTimer = null
let _elapsedClockNow = Date.now()
const _elapsedClockGet = () => _elapsedClockNow
const _elapsedNoopSubscribe = () => () => {}
const _elapsedClockSubscribe = cb => {
  _elapsedClockListeners.add(cb)
  if (!_elapsedClockTimer && typeof window !== 'undefined' && typeof setInterval === 'function') {
    _elapsedClockNow = Date.now()
    _elapsedClockTimer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return
      _elapsedClockNow = Date.now()
      for (const fn of _elapsedClockListeners) {
        try {
          fn()
        } catch (err) {
          console.warn('[hermes-swarm] elapsed clock listener failed:', err)
        }
      }
    }, 1000)
  }
  return () => {
    _elapsedClockListeners.delete(cb)
    if (_elapsedClockListeners.size === 0 && _elapsedClockTimer) {
      clearInterval(_elapsedClockTimer)
      _elapsedClockTimer = null
    }
  }
}

const LiveElapsedTimer = memo(function LiveElapsedTimer({ startedTs, active = true, durationS = 0, className = '' }) {
  const fixedDur = Number(durationS) || 0
  const startSec = Number(startedTs) || 0
  const shouldTick = Boolean(active && fixedDur <= 0 && startSec > 0)
  const nowMs = useSyncExternalStore(shouldTick ? _elapsedClockSubscribe : _elapsedNoopSubscribe, _elapsedClockGet, _elapsedClockGet)

  if (fixedDur <= 0 && startSec <= 0) return null
  const elapsed = fixedDur > 0 ? fixedDur : Math.max(0, (active ? nowMs : Date.now()) / 1000 - startSec)
  return jsx('span', { className: cn('hsw-elapsed', className), children: formatElapsed(elapsed) })
})

function BadgeIcon({ id }) {
  const k = String(id || '').toLowerCase()
  const p = {
    viewBox: '0 0 12 12',
    width: 10,
    height: 10,
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: '1.35',
    strokeLinecap: 'round',
    strokeLinejoin: 'round',
    className: 'hsw-badge-ico',
    'aria-hidden': 'true'
  }
  if (k === 'clean_sweep' || k === 'verified_ship') {
    return jsxs('svg', { ...p, children: [jsx('circle', { cx: '6', cy: '6', r: '4.5' }, 'c'), jsx('path', { d: 'M4 6.1l1.4 1.4 2.7-2.9' }, 'p')] })
  }
  if (k === 'zero_error') {
    return jsxs('svg', { ...p, children: [jsx('path', { d: 'M6 1.5l3.8 1.6v3.2c0 2.1-1.6 3.7-3.8 4.2-2.2-.5-3.8-2.1-3.8-4.2V3.1L6 1.5z' }, 's'), jsx('path', { d: 'M4.4 6l1.1 1.1 2.2-2.2' }, 'k')] })
  }
  if (k === 'bug_hunter') {
    return jsxs('svg', { ...p, children: [jsx('circle', { cx: '6', cy: '6.3', r: '2.6' }, 'b'), jsx('path', { d: 'M4.7 3.7L3.8 2.4M7.3 3.7l.9-1.3M2.2 6.3h1.2M8.6 6.3h1.2M2.7 8.4l1.1-.6M9.3 8.4l-1.1-.6' }, 'l')] })
  }
  if (k === 'fast_responder') {
    return jsx('svg', { ...p, children: jsx('path', { d: 'M6.8 1.4L2.9 6.5h2.9L5.2 10.6 9.1 5.5H6.2l.6-4.1z' }, 'z') })
  }
  if (k === 'architect') {
    return jsxs('svg', { ...p, children: [jsx('path', { d: 'M6 1.6L10.2 4v4L6 10.4 1.8 8V4L6 1.6z' }, 'h'), jsx('path', { d: 'M6 6v4.4M6 6L10.2 4M6 6L1.8 4' }, 'm')] })
  }
  if (k === 'deep_researcher') {
    return jsxs('svg', { ...p, children: [jsx('circle', { cx: '5.2', cy: '5.2', r: '3.1' }, 'c'), jsx('path', { d: 'M7.5 7.5l2.7 2.7' }, 'h')] })
  }
  return jsx('svg', { ...p, children: jsx('path', { d: 'M6 1.6l1.3 2.7 3 .4-2.2 2.1.5 3-2.6-1.4-2.6 1.4.5-3-2.2-2.1 3-.4L6 1.6z' }, 'st') })
}

const filterEarnedBadges = (badges, { doneTasks = 0, memberDone = 0, role = '', toolCalls = 0, isSwarm = false, paused = false } = {}) => {
  void toolCalls
  if (paused) return []
  const list = Array.isArray(badges) ? badges.filter(b => b && (b.label || b.id)) : []
  if (!list.length) return []
  const completed = isSwarm ? Number(doneTasks) || 0 : Number(memberDone ?? doneTasks) || 0
  const roleLc = String(role || '').toLowerCase()
  const isArchitectRole = /coordinator|lead|primary|architect|planner|orchestrator/.test(roleLc)
  const isResearchRole = /research|analyst|scout|review|judge|verify|audit/.test(roleLc)
  const isBugRole = /debug|fix|qa|verif|judge|test|audit|coder|dev/.test(roleLc)
  return list.filter(b => {
    const bid = String(b.id || '').toLowerCase()
    if (bid === 'zero_error') return completed >= 1
    if (bid === 'bug_hunter') {
      const hasRealProof = Boolean(b.proof && /\b[1-9]\d*\s+(?:issue|defect)/i.test(String(b.proof)))
      return isSwarm ? (completed >= 1 || hasRealProof) : (isBugRole && (completed >= 1 || hasRealProof))
    }
    if (bid === 'architect') return isSwarm ? completed >= 2 : (completed >= 2 && isArchitectRole)
    if (bid === 'deep_researcher') return isSwarm ? completed >= 1 : (completed >= 1 && isResearchRole)
    return true
  })
}

const BadgeRow = memo(function BadgeRow({ badges, max = 2, showProof = false, className = '' }) {
  const list = Array.isArray(badges) ? badges.filter(b => b && (b.label || b.id)) : []
  if (!list.length) return null
  const shown = max > 0 ? list.slice(0, max) : list
  const overflow = max > 0 && list.length > max ? list.slice(max) : []
  return jsxs('div', {
    className: cn('hsw-badge-row', showProof && 'is-detailed', className),
    children: [
      ...shown.map((b, idx) => {
        const tone = String(b.tone || 'info').toLowerCase()
        const lbl = String(b.label || friendlyRoleLabel(b.id))
        const proof = cleanUiText(b.proof || '')
        if (showProof) {
          return jsxs(
            'div',
            {
              className: cn('hsw-badge-card', `is-tone-${tone}`),
              title: proof || lbl,
              children: [
                jsxs('span', { className: 'hsw-badge-card-head', children: [jsx(BadgeIcon, { id: b.id }, 'i'), jsx('span', { children: lbl }, 'l')] }, 'h'),
                proof ? jsx('span', { className: 'hsw-badge-card-proof', children: proof }, 'p') : null
              ]
            },
            `${b.id || idx}`
          )
        }
        return jsxs(
          'span',
          {
            className: cn('hsw-badge-chip', `is-tone-${tone}`),
            title: proof ? `${lbl} — ${proof}` : lbl,
            children: [jsx(BadgeIcon, { id: b.id }, 'i'), jsx('span', { className: 'hsw-badge-lbl', children: lbl }, 'l')]
          },
          `${b.id || idx}`
        )
      }),
      overflow.length > 0
        ? jsx(
            'span',
            {
              className: 'hsw-badge-chip is-tone-muted hsw-mono',
              title: overflow.map(b => `${b.label || friendlyRoleLabel(b.id)}${b.proof ? `: ${b.proof}` : ''}`).join(' · '),
              children: `+${overflow.length}`
            },
            'more'
          )
        : null
    ]
  })
})

const MascotActivityBubble = memo(function MascotActivityBubble({
  t,
  animState = 'standby',
  detail = '',
  toolName = '',
  idleVariant = '',
  showOnStandby = false,
  className = ''
}) {
  if (!animState || (animState === 'standby' && !showOnStandby)) return null
  const isStandby = animState === 'standby'
  const isBusy = ['thinking', 'writing', 'reading', 'searching', 'running', 'waiting_tool', 'coordinating', 'reviewing'].includes(animState)
  const fallbackLabel = isStandby
    ? t(`mascot.idle.${idleVariant || 'coffee'}`)
    : t(`mascot.state.${animState}`)
  const text = clipText(detail || toolName || fallbackLabel, 44) || fallbackLabel
  const glyph =
    animState === 'cancelled' || animState === 'stopped'
      ? '⊘'
      : animState === 'done'
        ? '✓'
        : animState === 'blocked'
          ? '!'
          : isStandby
            ? idleVariant === 'music'
              ? '♪'
              : idleVariant === 'phone'
                ? '▢'
                : '☕'
            : null

  return jsxs('span', {
    className: cn('hsw-av-bubble', `is-st-${animState}`, className),
    'data-av-bubble': animState,
    title: detail || fallbackLabel,
    children: [
      glyph
        ? jsx('span', { className: 'hsw-av-bubble-ico', 'aria-hidden': 'true', children: glyph }, 'g')
        : isBusy
          ? jsxs(
              'span',
              {
                className: 'hsw-av-bubble-dots',
                'aria-hidden': 'true',
                children: [jsx('span', {}, 'd1'), jsx('span', {}, 'd2'), jsx('span', {}, 'd3')]
              },
              'dots'
            )
          : null,
      jsx('span', { className: 'hsw-av-bubble-txt', children: text }, 'txt')
    ]
  })
})

const MISSION_PHASES = ['launch', 'plan', 'build', 'verify', 'shipped']

const MissionPhaseHud = memo(function MissionPhaseHud({ t, data, className = '' }) {
  const overview = (data && data.overview) || {}
  const mp = overview.mission_phase && typeof overview.mission_phase === 'object' ? overview.mission_phase : null
  const status = (data && data.status) || {}
  const steps = Array.isArray(data && data.steps) ? data.steps : []
  const summaryProg = overview.summary_progress || {}
  const doneTasks =
    Number(
      summaryProg.done_only ??
        summaryProg.done ??
        steps.filter(s => String(s.status || s.state || '').toLowerCase() === 'done').length
    ) || 0
  const activeScope = (data && data.active_scope) || {}
  const scopeSpec = (activeScope.loop_spec && typeof activeScope.loop_spec === 'object' && activeScope.loop_spec) || (data && data.loop_spec) || {}
  const psObj =
    (status.pause_summary && typeof status.pause_summary === 'object' && status.pause_summary) ||
    (activeScope.pause_summary && typeof activeScope.pause_summary === 'object' && activeScope.pause_summary) ||
    null
  const bsObj =
    (activeScope.budget_summary && typeof activeScope.budget_summary === 'object' && activeScope.budget_summary) ||
    (status.budget_summary && typeof status.budget_summary === 'object' && status.budget_summary) ||
    null
  const isPausedHud = Boolean(
    !status.closed &&
      !isSwarmCancelled(data) &&
      (scopeSpec.suspended ||
        status.suspended ||
        status.budget_frozen ||
        String(status.run_status || '').toLowerCase() === 'paused' ||
        (psObj && (psObj.paused === true || (psObj.kind && psObj.kind !== 'none' && psObj.kind !== 'running'))) ||
        (bsObj && (bsObj.frozen || String(bsObj.status || '').toLowerCase() === 'freeze_100')))
  )
  const rawBadges = Array.isArray(overview.swarm_badges) ? overview.swarm_badges : []
  const swarmBadges = isSwarmCancelled(data) || isPausedHud
    ? []
    : filterEarnedBadges(rawBadges, { doneTasks, isSwarm: true, paused: isPausedHud })

  const rawPhase = String(
    (mp && (mp.phase || mp.current)) ||
      (isSwarmCancelled(data)
        ? 'cancelled'
        : status.reopened || overview.reopened
          ? 'reopened'
          : status.closed
            ? 'shipped'
            : steps.some(s => String(s.status || s.state || '').toLowerCase() === 'review')
              ? 'verify'
              : steps.some(s => isWorkingState(s.status || s.state) || String(s.status || s.state || '').toLowerCase() === 'done')
                ? 'build'
                : steps.length > 0
                  ? 'plan'
                  : 'launch')
  ).toLowerCase()

  const isCancelled = rawPhase === 'cancelled' || rawPhase === 'canceled'
  const isReopened = rawPhase === 'reopened'
  const isShipped = rawPhase === 'shipped'
  const activeIdx =
    rawPhase === 'shipped'
      ? 4
      : rawPhase === 'verify'
        ? 3
        : rawPhase === 'build' || rawPhase === 'reopened'
          ? 2
          : rawPhase === 'plan'
            ? 1
            : isCancelled
              ? steps.some(s => String(s.status || s.state || '').toLowerCase() === 'done')
                ? 2
                : steps.length > 0
                  ? 1
                  : 0
              : 0

  const checksPassed = Number(mp && mp.checks_passed) || 0
  const checksFailed = Number(mp && mp.checks_failed) || 0
  const checksTotal = Number(mp && (mp.checks_total ?? (checksPassed + checksFailed))) || 0

  return jsxs('section', {
    className: cn('hsw-card hsw-mission-hud', isShipped && 'is-shipped', isCancelled && 'is-cancelled', isReopened && 'is-reopened', className),
    'data-mission-phase': rawPhase,
    'aria-label': t('hud.label'),
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-mission-stepper',
          role: 'list',
          children: MISSION_PHASES.map((ph, idx) => {
            const isDone = isShipped ? true : !isCancelled && idx < activeIdx
            const isCurrent = !isShipped && idx === activeIdx
            return jsxs(
              'span',
              {
                role: 'listitem',
                className: cn(
                  'hsw-mission-step',
                  isDone && 'is-done',
                  isCurrent && (isCancelled ? 'is-cancelled' : 'is-current')
                ),
                'aria-current': isCurrent ? 'step' : undefined,
                children: [
                  jsx('span', { className: 'hsw-mission-dot', 'aria-hidden': 'true', children: isDone ? '✓' : isCurrent && isCancelled ? '■' : '' }, 'd'),
                  jsx('span', { className: 'hsw-mission-lbl', children: t(`hud.phase.${ph}`) }, 'l'),
                  idx < MISSION_PHASES.length - 1 ? jsx('span', { className: 'hsw-mission-conn', 'aria-hidden': 'true' }, 'c') : null
                ]
              },
              ph
            )
          })
        },
        'steps'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-mission-meta',
          children: [
            isReopened ? jsx('span', { className: 'hsw-chip is-kind-woke', children: t('hud.reopened') }, 'ro') : null,
            isCancelled ? jsx('span', { className: 'hsw-ws-state is-cancelled', children: t('state.cancelled') }, 'cn') : null,
            checksTotal > 0 ? jsx('span', { className: 'hsw-mono hsw-mission-stat', title: t('hud.checksTitle'), children: t('hud.checks', checksPassed, checksTotal) }, 'chk') : null,
            swarmBadges.length > 0 ? jsx(BadgeRow, { badges: swarmBadges, max: 2 }, 'bdg') : null
          ]
        },
        'meta'
      )
    ]
  })
})

const MascotStudioModal = memo(function MascotStudioModal({ t, data, telemetry, onSelectMember, fxMode }) {
  const { mountId } = useContext(PaneContext)
  const itemMap = useSyncExternalStore($mascotInspector.subscribe, $mascotInspector.get, $mascotInspector.get)
  const item = (itemMap && itemMap[mountId || 'default']) || null
  const cardRef = useRef(null)
  const [previewState, setPreviewState] = useState('live')
  const [previewIdle, setPreviewIdle] = useState('auto')

  const itemSession = item ? String(item.session || '') : ''
  const itemName = item ? String(item.name || item.role || '') : ''

  useEffect(() => {
    setPreviewState('live')
    setPreviewIdle('auto')
  }, [itemSession, itemName])

  useModalFocusTrap(cardRef, Boolean(item), () => closeMascotInspector(mountId))

  useEffect(() => {
    const el = cardRef.current
    if (!item || !el || fxMode === 'lite' || prefersReducedMotion() || typeof el.animate !== 'function') return undefined
    try {
      const anim = el.animate(
        [
          { opacity: 0, transform: 'scale(0.95) translate3d(0, 6px, 0)' },
          { opacity: 1, transform: 'scale(1) translate3d(0, 0, 0)' }
        ],
        { duration: 190, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' }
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
  }, [item, fxMode])

  const liveMember = useMemo(() => {
    if (!item) return null
    const members = Array.isArray(data && data.members) ? data.members : []
    const tp = Array.isArray(data && data.overview && data.overview.team_preview) ? data.overview.team_preview : []
    if (item.session) {
      const hit = members.find(m => m && m.session === item.session) || tp.find(m => m && m.session === item.session)
      if (hit) return hit
    }
    return item.member || null
  }, [item, data])

  const memberObj = liveMember || (item && item.member) || {}
  const liveInfo = useMemberLiveActivity(memberObj)

  if (!item) return null

  const name = cleanHandle(memberObj.name || item.name || memberObj.role || item.role || 'agent')
  const role = normalizeAvatarRole(memberObj.avatar_role || item.role, memberObj.role_profile || memberObj.kind, name)
  const seed = String(memberObj.session || item.seed || name)
  const persona = getMemberPersona(role, name, seed)
  const effectiveState = previewState === 'live' ? liveInfo.animState : previewState
  const effectiveIdle = previewIdle === 'auto' ? resolveIdleVariant(seed, role, item.idleVariant || '') : previewIdle
  const isStandbyShown = effectiveState === 'standby'

  const telEntry =
    memberObj.session && Array.isArray(telemetry && telemetry.members)
      ? telemetry.members.find(e => e && e.session === memberObj.session)
      : null
  const mTel = (telEntry && telEntry.telemetry) || memberObj.telemetry || item.tel || {}
  const callsCount = memberStepsCount(mTel)
  const tokCount = Number(mTel.tokens || mTel.proc) || 0
  const lastSeq = Number(memberObj.last_seq || item.last_seq) || 0
  const modelName = shortModel(memberObj.model || item.model)
  const badges = Array.isArray(memberObj.badges) ? memberObj.badges : Array.isArray(item.badges) ? item.badges : []
  const bubbleDetail = previewState === 'live' ? liveInfo.activityDetail : ''

  return jsx('div', {
    className: 'hsw-lightbox hsw-studio-backdrop',
    role: 'dialog',
    'aria-modal': 'true',
    'aria-label': t('mascot.studioTitle', name),
    onClick: e => {
      if (e.target === e.currentTarget) closeMascotInspector(mountId)
    },
    children: jsxs('div', {
      ref: cardRef,
      className: 'hsw-studio-card',
      'data-studio-role': role,
      'data-studio-persona': persona.variantId || 'canonical',
      'data-studio-state': effectiveState,
      children: [
        jsxs(
          'div',
          {
            className: 'hsw-lightbox-head hsw-studio-head',
            children: [
              jsx('span', { className: 'hsw-studio-name', children: `@${name}` }, 'nm'),
              jsx('span', { className: 'hsw-chip', children: friendlyRoleLabel(memberObj.role_profile || role) }, 'rl'),
              jsx('span', { className: 'hsw-chip hsw-mono', children: t(`mascot.state.${effectiveState}`) }, 'st'),
              jsx('span', { className: 'hsw-spacer' }, 'sp'),
              memberObj.session && onSelectMember
                ? jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-link-btn',
                      onClick: () => {
                        const sid = memberObj.session
                        closeMascotInspector(mountId)
                        onSelectMember(sid)
                      },
                      children: t('mascot.openSession')
                    },
                    'open'
                  )
                : null,
              jsx(
                'button',
                {
                  type: 'button',
                  className: 'hsw-retire-btn',
                  onClick: () => closeMascotInspector(mountId),
                  children: t('attachments.close')
                },
                'close'
              )
            ]
          },
          'hd'
        ),
        jsxs(
          'div',
          {
            className: 'hsw-studio-body',
            children: [
              jsxs(
                'div',
                {
                  className: 'hsw-studio-stage',
                  children: [
                    jsx(
                      MascotActivityBubble,
                      {
                        t,
                        animState: effectiveState,
                        detail: bubbleDetail,
                        toolName: previewState === 'live' ? liveInfo.toolName : '',
                        idleVariant: effectiveIdle,
                        showOnStandby: true,
                        className: 'hsw-studio-bubble'
                      },
                      'bub'
                    ),
                    jsx(
                      'div',
                      {
                        className: 'hsw-studio-frame',
                        children: jsx(
                          RoleAvatar,
                          {
                            role,
                            memberName: name,
                            size: 512,
                            retired: false,
                            state: effectiveState === 'done' ? 'done' : effectiveState === 'blocked' ? 'blocked' : effectiveState === 'standby' ? 'waiting' : 'active',
                            activityKind: effectiveState,
                            idleVariant: effectiveIdle,
                            seed,
                            animated: true,
                            immediate: true,
                            className: 'hsw-studio-avatar'
                          },
                          'av'
                        )
                      },
                      'frame'
                    )
                  ]
                },
                'stage'
              ),
              jsxs(
                'div',
                {
                  className: 'hsw-studio-sidebar',
                  children: [
                    jsxs(
                      'div',
                      {
                        className: 'hsw-studio-sec',
                        children: [
                          jsx('span', { className: 'hsw-section-label-inline', children: t('mascot.previewStates') }, 'lbl'),
                          jsxs(
                            'div',
                            {
                              className: 'hsw-studio-pills',
                              role: 'group',
                              'aria-label': t('mascot.previewStates'),
                              children: [
                                jsx(
                                  'button',
                                  {
                                    type: 'button',
                                    className: cn('hsw-filter-pill', previewState === 'live' && 'is-on'),
                                    'aria-pressed': previewState === 'live',
                                    onClick: () => {
                                      setPreviewState('live')
                                      setPreviewIdle('auto')
                                    },
                                    children: t('mascot.liveMode')
                                  },
                                  'live'
                                ),
                                ...MASCOT_STATES.map(st =>
                                  jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: cn('hsw-filter-pill', previewState === st && 'is-on'),
                                      'aria-pressed': previewState === st,
                                      onClick: () => setPreviewState(st),
                                      children: t(`mascot.state.${st}`)
                                    },
                                    st
                                  )
                                )
                              ]
                            },
                            'st-pills'
                          )
                        ]
                      },
                      'states'
                    ),
                    isStandbyShown
                      ? jsxs(
                          'div',
                          {
                            className: 'hsw-studio-sec',
                            children: [
                              jsx('span', { className: 'hsw-section-label-inline', children: t('mascot.idleVignette') }, 'lbl'),
                              jsx(
                                'div',
                                {
                                  className: 'hsw-studio-pills',
                                  role: 'group',
                                  'aria-label': t('mascot.idleVignette'),
                                  children: IDLE_VARIANTS.map(v =>
                                    jsx(
                                      'button',
                                      {
                                        type: 'button',
                                        className: cn('hsw-filter-pill', effectiveIdle === v && 'is-on'),
                                        'aria-pressed': effectiveIdle === v,
                                        onClick: () => setPreviewIdle(v),
                                        children: t(`mascot.idle.${v}`)
                                      },
                                      v
                                    )
                                  )
                                },
                                'id-pills'
                              )
                            ]
                          },
                          'idle'
                        )
                      : null,
                    jsxs(
                      'div',
                      {
                        className: 'hsw-studio-sec',
                        children: [
                          jsx('span', { className: 'hsw-section-label-inline', children: t('mascot.persona') }, 'lbl'),
                          jsxs(
                            'div',
                            {
                              className: 'hsw-studio-meta-chips',
                              children: [
                                jsx('span', { className: 'hsw-chip', children: friendlyRoleLabel(persona.skinTone || 'porcelain') }, 'sk'),
                                jsx('span', { className: 'hsw-chip', children: friendlyRoleLabel(persona.faceStyle || 'bright_anime') }, 'fc'),
                                jsx('span', { className: 'hsw-chip', children: friendlyRoleLabel(persona.hairstyle) }, 'hr'),
                                jsx('span', { className: 'hsw-chip', children: friendlyRoleLabel(persona.wardrobe) }, 'wd'),
                                jsx('span', { className: 'hsw-chip', children: friendlyRoleLabel(persona.accessory) }, 'ac')
                              ]
                            },
                            'p-chips'
                          )
                        ]
                      },
                      'persona'
                    ),
                    modelName || callsCount > 0 || tokCount > 0 || lastSeq > 0
                      ? jsxs(
                          'div',
                          {
                            className: 'hsw-studio-sec',
                            children: [
                              jsx('span', { className: 'hsw-section-label-inline', children: t('mascot.telemetry') }, 'lbl'),
                              jsxs(
                                'div',
                                {
                                  className: 'hsw-studio-meta-chips hsw-mono',
                                  children: [
                                    modelName ? jsx('span', { className: 'hsw-chip', children: modelName }, 'md') : null,
                                    callsCount > 0 ? jsx('span', { className: 'hsw-chip', children: t('panel.callsCompact', num(callsCount)) }, 'cl') : null,
                                    tokCount > 0 ? jsx('span', { className: 'hsw-chip', children: t('panel.tokensCompact', num(tokCount)) }, 'tk') : null,
                                    lastSeq > 0 ? jsx('span', { className: 'hsw-chip', children: jsx('bdi', { dir: 'ltr', className: 'hsw-seq-ltr', children: `#${lastSeq}` }, 'b') }, 'sq') : null
                                  ]
                                },
                                't-chips'
                              )
                            ]
                          },
                          'tele'
                        )
                      : null,
                    badges.length > 0
                      ? jsxs(
                          'div',
                          {
                            className: 'hsw-studio-sec',
                            children: [
                              jsx('span', { className: 'hsw-section-label-inline', children: t('mascot.badges') }, 'lbl'),
                              jsx(BadgeRow, { badges, max: 0, showProof: true }, 'bdg')
                            ]
                          },
                          'badges'
                        )
                      : null
                  ]
                },
                'side'
              )
            ]
          },
          'bd'
        )
      ]
    })
  })
})

function spawnCelebrationSparkles(anchorEl, tone = 'good', count = 8) {
  if (typeof document === 'undefined' || !anchorEl || typeof anchorEl.getBoundingClientRect !== 'function') return
  if (document.hidden || prefersReducedMotion()) return
  const layer = getFxLayer()
  if (!layer) return
  const rect = anchorEl.getBoundingClientRect()
  if (!rect || rect.width <= 0 || rect.height <= 0) return
  trimFxLayer(layer)
  const pal = TONE_PALETTE[tone] || TONE_PALETTE.activated
  const cx = rect.left + rect.width * 0.5
  const cy = rect.top + rect.height * 0.5
  for (let i = 0; i < count; i++) {
    const dot = document.createElement('span')
    dot.className = 'hsw-fx-spark'
    const angle = (Math.PI * 2 * i) / count + (i % 2 === 0 ? 0.18 : -0.14)
    const dist = 16 + (i % 3) * 11
    const dx = Math.cos(angle) * dist
    const dy = Math.sin(angle) * dist - 8
    dot.style.left = `${(cx + ((i % 5) - 2) * 14).toFixed(1)}px`
    dot.style.top = `${cy.toFixed(1)}px`
    dot.style.background = pal.fg
    dot.style.boxShadow = `0 0 8px ${pal.glow}`
    layer.appendChild(dot)
    const clean = () => {
      try {
        dot.remove()
      } catch {
        /* ignore */
      }
    }
    if (typeof dot.animate === 'function') {
      try {
        const anim = dot.animate(
          [
            { opacity: 0, transform: 'translate3d(0, 0, 0) scale(0.4)' },
            { opacity: 1, transform: `translate3d(${(dx * 0.55).toFixed(1)}px, ${(dy * 0.55).toFixed(1)}px, 0) scale(1.15)`, offset: 0.35 },
            { opacity: 0, transform: `translate3d(${dx.toFixed(1)}px, ${(dy - 6).toFixed(1)}px, 0) scale(0.2)` }
          ],
          { duration: 640 + (i % 3) * 90, easing: 'cubic-bezier(0.22, 1, 0.36, 1)', fill: 'forwards' }
        )
        anim.onfinish = clean
        anim.oncancel = clean
        setTimeout(clean, 1000)
      } catch {
        setTimeout(clean, 450)
      }
    } else {
      setTimeout(clean, 450)
    }
  }
}

function useCelebrationWatcher(panelRef, data, fxMode) {
  const initRef = useRef(false)
  const prevDoneRef = useRef(new Set())
  const prevPhaseRef = useRef('')
  const lastBurstRef = useRef(0)

  useEffect(() => {
    if (!data || typeof data !== 'object') return
    const steps = Array.isArray(data.steps) ? data.steps : []
    const curDone = new Set()
    for (const s of steps) {
      if (!s) continue
      const st = String(s.status || s.state || '').toLowerCase()
      if (st === 'done' || st === 'passed') curDone.add(String(s.id || s.step_id || s.name || ''))
    }
    const mp = data.overview && data.overview.mission_phase
    const curPhase = String((mp && mp.phase) || '').toLowerCase()

    if (!initRef.current) {
      initRef.current = true
      prevDoneRef.current = curDone
      prevPhaseRef.current = curPhase
      return
    }

    let newlyDone = false
    for (const id of curDone) {
      if (id && !prevDoneRef.current.has(id)) {
        newlyDone = true
        break
      }
    }
    const newlyShipped = curPhase === 'shipped' && prevPhaseRef.current !== 'shipped'
    prevDoneRef.current = curDone
    prevPhaseRef.current = curPhase

    if ((!newlyDone && !newlyShipped) || fxMode === 'lite' || prefersReducedMotion()) return
    const now = Date.now()
    if (now - lastBurstRef.current < 1200) return
    lastBurstRef.current = now

    const root = panelRef && panelRef.current
    const anchor = (root && (root.querySelector('.hsw-mission-hud') || root.querySelector('.hsw-head'))) || root
    if (anchor) {
      spawnCelebrationSparkles(anchor, newlyShipped ? 'tokens' : 'activated', newlyShipped ? 10 : 6)
    }
  }, [panelRef, data, fxMode])
}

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


// ── Wave 29.0: Seat & Protocol-Overhead HUD (per-seat FinOps forensics) ────

const SeatOverheadHud = memo(function SeatOverheadHud({ t, telemetry }) {
  const fx = telemetry && typeof telemetry === 'object' ? telemetry.forensics : null
  if (!fx || typeof fx !== 'object' || Array.isArray(fx)) return null
  const totals = fx.totals && typeof fx.totals === 'object' ? fx.totals : {}
  const seats = Array.isArray(fx.seats) ? fx.seats.filter(s => s && typeof s === 'object') : []
  const hasAny =
    seats.length > 0 ||
    ['total_tokens', 'domain_tool_calls', 'protocol_tool_calls', 'resumption_idle_gap_s', 'reported_cost_usd', 'estimated_api_equiv_usd'].some(
      k => Number(totals[k]) > 0
    )
  if (!hasAny) return null
  const domainCalls = Number(totals.domain_tool_calls) || 0
  const showRatio = domainCalls > 0
  const ratioPct = showRatio ? Math.round(Math.max(0, Number(totals.orchestration_overhead_ratio) || 0) * 1000) / 10 : null
  const reported = Number(totals.reported_cost_usd) || 0
  const estimated = Number(totals.estimated_api_equiv_usd) || 0
  const active = Number(totals.wall_active_s) || 0
  const idle = Number(totals.resumption_idle_gap_s) || 0
  const tl = (key, fallback, ...args) => {
    if (typeof t !== 'function') return fallback
    const out = t(key, ...args)
    return typeof out === 'string' && out && out !== key ? out : fallback
  }
  const meta = []
  if (Number(totals.domain_tool_calls) > 0 || Number(totals.protocol_tool_calls) > 0) {
    meta.push(`${tl('finops.domainLabel', 'domain')} ${num(totals.domain_tool_calls)} · ${tl('finops.protocolLabel', 'protocol')} ${num(totals.protocol_tool_calls)}`)
  }
  if (Number(totals.protocol_rejections_count) > 0) meta.push(`${tl('finops.rejectedLabel', 'rejected')} ${num(totals.protocol_rejections_count)}`)
  if (active > 0 || idle > 0) meta.push(`${tl('finops.activeLabel', 'active')} ${formatElapsed(active)} · ${tl('finops.idleLabel', 'idle')} ${formatElapsed(idle)}`)
  if (reported > 0) meta.push(`${tl('finops.reportedUsd', 'reported')} ${reported.toFixed(4)} USD`)
  if (estimated > 0) meta.push(`${tl('finops.apiEquivUsd', 'api-equiv est')} ${estimated.toFixed(4)} USD`)
  const title = tl('finops.seatOverheadTitle', 'Seat & Protocol-Overhead')
  const overheadLbl = tl('finops.overheadLabel', 'overhead')
  return jsxs('section', {
    className: 'hsw-finops-hud',
    'data-finops-hud': '1',
    'data-overhead-pct': showRatio ? String(ratioPct) : '',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-finops-head',
          children: [
            jsx('span', { className: 'hsw-section-label-inline', children: title }, 'lbl'),
            jsx('span', {
              className: 'hsw-chip hsw-mono',
              title: showRatio ? overheadLbl : undefined,
              children: showRatio ? `${ratioPct}% ${overheadLbl}` : '—'
            }, 'ratio'),
            jsx('span', { className: 'hsw-mono hsw-dim', children: `${num(totals.total_tokens)} tok` }, 'toks')
          ]
        },
        'head'
      ),
      meta.length ? jsx('div', { className: 'hsw-finops-meta hsw-mono', children: meta.join(' · ') }, 'meta') : null,
      seats.length
        ? jsx(
            'div',
            {
              className: 'hsw-finops-seats',
              children: seats.slice(0, 8).map((seat, idx) => {
                const sid = String(seat.session_id || seat.role || idx)
                const roleRaw = String(seat.role_profile || seat.role || 'seat')
                const role = cleanUiText(String(seat.role || seat.role_profile || 'seat'))
                return jsxs(
                  'div',
                  {
                    className: 'hsw-finops-seat',
                    'data-seat-role': roleRaw,
                    children: [
                      jsx('span', { className: 'hsw-finops-seat-role', children: `${seat.is_orchestrator ? '★ ' : ''}@${role}` }, 'role'),
                      jsx('span', { className: 'hsw-mono hsw-dim', children: `${num(seat.total_tokens)} tok` }, 'tok'),
                      jsx('span', { className: 'hsw-mono hsw-dim', children: `D ${num(seat.domain_tool_calls)} · P ${num(seat.protocol_tool_calls)}` }, 'tools'),
                      jsx('span', { className: 'hsw-mono hsw-dim', children: `${tl('finops.idleLabel', 'idle')} ${formatElapsed(Number(seat.resumption_idle_gap_s) || 0)}` }, 'idle')
                    ]
                  },
                  sid
                )
              })
            },
            'seats'
          )
        : null
    ]
  })
})

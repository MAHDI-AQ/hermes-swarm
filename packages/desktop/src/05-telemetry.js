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
    animState === 'done'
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
  const swarmBadges = Array.isArray(overview.swarm_badges) ? overview.swarm_badges : []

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

  const velocity = Number(mp && mp.velocity_ppm) || 0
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
            velocity > 0 ? jsx('span', { className: 'hsw-mono hsw-mission-stat', title: t('hud.velocityTitle'), children: t('hud.velocity', velocity.toFixed(1)) }, 'vel') : null,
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

  useEffect(() => {
    if (!item || typeof window === 'undefined') return undefined
    const onKey = ev => {
      if (ev.key === 'Escape') {
        ev.stopPropagation()
        if (typeof ev.stopImmediatePropagation === 'function') ev.stopImmediatePropagation()
        closeMascotInspector(mountId)
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [item, mountId])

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
  const callsCount = Number(mTel.tool_calls || mTel.calls) || 0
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
                                    lastSeq > 0 ? jsx('span', { className: 'hsw-chip', children: `#${lastSeq}` }, 'sq') : null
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


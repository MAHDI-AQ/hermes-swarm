const resolveMemberTriageTier = m => {
  const monitoring = isMonitoringMember(m)
  if (isOrphanedMember(m)) return 'attention'
  const raw = String((m && m.triage_tier) || '').toLowerCase()
  if (raw === 'attention' || raw === 'active') return raw
  if (raw === 'settled') return 'settled'
  if (raw === 'standby' && !monitoring && !isSettledMember(m)) return 'standby'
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
  if (monitoring || (m && !isSettledMember(m) && isWorkingState(m.display_state || m.state))) return 'active'
  if (isSettledMember(m)) return 'settled'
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

const resolveMemberIsCancelled = m => {
  if (!m || typeof m !== 'object') return false
  return Boolean(
    isCancelledState(m.display_state || m.state || '') ||
      isCancelledState(m.final_step_state || '') ||
      isCancelledState(memberFinalStepState(m))
  )
}

const resolveAdaptiveDensity = (pref, count) => {
  const p = String(pref || 'auto').toLowerCase()
  if (p === 'cards') return 'cards'
  if (p === 'matrix') return 'matrix'
  if (p === 'tiles') return 'tiles'
  const n = Number(count) || 0
  if (n >= 20) return 'matrix'
  if (n >= 8) return 'tiles'
  return 'cards'
}

const MemberMatrixCell = memo(function MemberMatrixCell({ t, m, tel, active, onSelect }) {
  const { mountId } = useContext(PaneContext)
  const name = label(m)
  const actInfo = useMemberLiveActivity(m)
  const retired = actInfo.retired
  const dormant = actInfo.dormant
  const settled = actInfo.settled
  const working = actInfo.working
  const isStandby = actInfo.isStandby
  const isCancelled = resolveMemberIsCancelled(m) || actInfo.animState === 'cancelled'
  const stateTone = isCancelled ? 'cancelled' : toneOf(m)
  const avatarRole = normalizeAvatarRole(m.avatar_role, m.role_profile || m.kind, name)
  const mTel = tel || m.telemetry || {}
  const callsCount = memberStepsCount(mTel)
  const toolCallsCount = memberToolCallsCount(mTel)
  const tokCount = Number(mTel.tokens || mTel.proc) || 0
  const statusTxt = isCancelled ? t('state.cancelled') : stateWord(t, m)
  const tipParts = [`@${name}`, m.role_profile || avatarRole, statusTxt]
  if (actInfo.activityDetail) tipParts.push(actInfo.activityDetail)
  if (callsCount > 0) tipParts.push(t('panel.callsCompact', num(callsCount)))
  if (toolCallsCount > 0 && toolCallsCount !== callsCount) tipParts.push(`${num(toolCallsCount)} tools`)
  if (tokCount > 0) tipParts.push(t('panel.tokensCompact', num(tokCount)))

  return jsxs('div', {
    className: cn(
      'hsw-member-card hsw-matrix-cell is-matrix',
      retired && 'is-retired',
      isCancelled && 'is-cancelled',
      working && 'is-live',
      isStandby && 'is-standby',
      active && 'is-selected',
      `is-ring-${stateTone}`
    ),
    'data-standby': isStandby ? '1' : '0',
    'data-dormant': dormant ? '1' : '0',
    'data-settled': settled ? '1' : '0',
    'data-cancelled': isCancelled ? '1' : '0',
    title: tipParts.join(' · '),
    onClick: () => onSelect(m),
    children: [
      jsxs(
        'button',
        {
          type: 'button',
          className: 'hsw-matrix-hit',
          'aria-label': `@${name} — ${statusTxt}`,
          onClick: e => {
            e.stopPropagation()
            onSelect(m)
          },
          children: [
            jsxs(
              'span',
              {
                className: cn('hsw-matrix-av-ring', `is-${stateTone}`, working && 'is-live'),
                children: [
                  jsx(
                    RoleAvatar,
                    {
                      role: avatarRole,
                      memberName: name,
                      size: 32,
                      retired,
                      state: m.display_state || m.state || '',
                      phase: actInfo.phase || (m.live_stream && m.live_stream.phase) || '',
                      activityKind: actInfo.activityKind || (m.live_activity && m.live_activity.kind) || '',
                      seed: m.session || name,
                      animated: true,
                      staticThumb: true
                    },
                    'av'
                  ),
                  jsx(StateDot, { m, className: 'hsw-matrix-dot' }, 'dot')
                ]
              },
              'ring'
            ),
            jsx('span', { className: 'hsw-member-name hsw-matrix-name', children: jsx('bdi', { dir: 'ltr', children: `@${name}` }) }, 'nm')
          ]
        },
        'hit'
      ),
      jsx(
        'button',
        {
          type: 'button',
          className: 'hsw-mascot-studio-btn',
          title: t('mascot.inspectHint', name),
          'aria-label': t('mascot.inspectHint', name),
          onClick: e => {
            e.stopPropagation()
            openMascotInspector(
              {
                session: m.session || '',
                name,
                member: m,
                tel: mTel,
                role: avatarRole,
                seed: m.session || name,
                animState: actInfo.animState
              },
              mountId
            )
          },
          children: '✦'
        },
        'studio'
      )
    ]
  })
})

const MemberCard = memo(function MemberCard({ t, m, tel, isAllView, active, compact = false, tile = false, onSelect, onSelectScope, onRecover = null }) {
  const { mountId } = useContext(PaneContext)
  const name = label(m)
  const actInfo = useMemberLiveActivity(m)
  const retired = actInfo.retired
  const dormant = actInfo.dormant
  const settled = actInfo.settled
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
  const isCancelled = resolveMemberIsCancelled(m) || actInfo.animState === 'cancelled'
  const stateTone = isCancelled ? 'cancelled' : toneOf(m)
  const working = actInfo.working
  const isStandby = actInfo.isStandby
  const parked = !retired && !settled && !working && isParkedState(m.display_state || m.state)
  const liveAct = actInfo.liveAct
  const wakeCount = Number(m.wake_count) || 0
  const tasksTotal = Number(m.tasks_total) || 0
  const tasksDone = Number(m.tasks_done) || 0
  const mTel = tel || m.telemetry || {}
  const callsCount = memberStepsCount(mTel)
  const toolCallsCount = memberToolCallsCount(mTel)
  const tokCount = Number(mTel.tokens || mTel.proc) || 0
  const unreadCnt = Number(m.unread) || 0
  const waitClean = cleanHandle(m.waiting_on_label)
  const rawBadges = Array.isArray(m.badges) ? m.badges : []
  const badges =
    typeof filterEarnedBadges === 'function'
      ? filterEarnedBadges(rawBadges, {
          doneTasks: tasksDone,
          memberDone: tasksDone,
          role: String(m.role_profile || m.role || avatarRole || ''),
          toolCalls: callsCount,
          isSwarm: false
        })
      : rawBadges.filter(b => {
          const bid = String((b && (b.id || b.key || b)) || '').toLowerCase()
          if (bid === 'zero_error' || bid === 'deep_researcher') return tasksDone >= 1
          if (bid === 'architect') return tasksDone >= 2
          return true
        })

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
          metricKey: `mb:${m.session || name}:calls`,
          title: toolCallsCount > 0 && toolCallsCount !== callsCount ? `${t('panel.callsTitle')} · ${num(toolCallsCount)} tools` : t('panel.callsTitle')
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

  return jsxs('article', {
    className: cn(
      'hsw-member-card',
      compact && 'is-compact',
      tile && 'is-tile',
      retired && 'is-retired',
      isCancelled && 'is-cancelled',
      working && 'is-live',
      isStandby && 'is-standby',
      active && 'is-selected'
    ),
    'data-standby': isStandby ? '1' : '0',
    'data-dormant': dormant ? '1' : '0',
    'data-settled': settled ? '1' : '0',
    'data-cancelled': isCancelled ? '1' : '0',
    onClick: () => onSelect(m),
    children: [
      isStandby ? jsx('span', { className: 'hsw-standby-veil', 'aria-hidden': 'true' }, 'veil') : null,
      jsx(
        RoleAvatar,
        {
          role: avatarRole,
          memberName: name,
          size: tile || compact ? 64 : 88,
          retired,
          state: m.display_state || m.state || '',
          phase: actInfo.phase || (m.live_stream && m.live_stream.phase) || '',
          activityKind: actInfo.activityKind || (m.live_activity && m.live_activity.kind) || '',
          seed: m.session || name,
          animated: true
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
                  jsxs(
                    'div',
                    {
                      className: 'hsw-member-head-row',
                      children: [
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: 'hsw-member-name hsw-member-name-btn',
                            onClick: e => {
                              e.stopPropagation()
                              onSelect(m)
                            },
                            children: jsx('bdi', { dir: 'ltr', children: `@${name}` })
                          },
                          'nm'
                        ),
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: 'hsw-mascot-studio-btn',
                            title: t('mascot.inspectHint', name),
                            'aria-label': t('mascot.inspectHint', name),
                            onClick: e => {
                              e.stopPropagation()
                              openMascotInspector(
                                {
                                  session: m.session || '',
                                  name,
                                  member: m,
                                  tel: mTel,
                                  role: avatarRole,
                                  seed: m.session || name,
                                  animState: actInfo.animState
                                },
                                mountId
                              )
                            },
                            children: '✦'
                          },
                          'studio'
                        ),
                        jsxs(
                          'span',
                          {
                            className: cn('hsw-member-state', `is-${stateTone}`),
                            title: actInfo.waitingOnWorkers.length > 0 && !working
                              ? actInfo.activityDetail || t('mascot.state.waiting_tool')
                              : parked
                                ? t('members.parkedHint')
                                : undefined,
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
                        isOrphanedMember(m)
                          ? jsxs(
                              'span',
                              {
                                className: 'hsw-orphan-pill',
                                title: t('members.orphanedHint', m.orphan_reason || (m.runtime_liveness && m.runtime_liveness.orphan_reason) || ''),
                                children: [
                                  jsx('span', { children: t('members.orphanedBadge') }, 'olbl'),
                                  typeof onRecover === 'function'
                                    ? jsx(
                                        'button',
                                        {
                                          type: 'button',
                                          className: 'hsw-recover-btn',
                                          onClick: e => {
                                            e.stopPropagation()
                                            onRecover(m)
                                          },
                                          children: t('members.recover')
                                        },
                                        'orec'
                                      )
                                    : null
                                ]
                              },
                              'orphan'
                            )
                          : null,
                        !isStandby && !retired && !settled && !isCancelled && !(actInfo.waitingOnWorkers.length > 0 && !working)
                          ? jsx(
                              MascotActivityBubble,
                              {
                                t,
                                animState: actInfo.animState,
                                detail: liveAct ? '' : actInfo.activityDetail,
                                toolName: liveAct ? '' : actInfo.toolName
                              },
                              'bub'
                            )
                          : null,
                        jsx('span', { className: 'hsw-spacer' }, 'sp'),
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
                          : null
                      ]
                    },
                    'head-row'
                  ),
                  (objective || (isAllView && m.scope_label && m.scope_id) || m.branch_name || m.worktree_branch || activeClaims.length || (Array.isArray(m.activity_bins) && m.activity_bins.length >= 2) || metaNodes.length)
                    ? jsxs(
                        'div',
                        {
                          className: 'hsw-member-meta-row',
                          children: [
                            objective ? jsx('span', { className: 'hsw-member-obj', title: objective, children: objective }, 'obj') : null,
                            isAllView && m.scope_label && m.scope_id
                              ? jsx(
                                  'button',
                                  {
                                    type: 'button',
                                    className: 'hsw-chip hsw-scope-chip',
                                    onClick: e => {
                                      e.stopPropagation()
                                      onSelectScope(m.scope_id)
                                    },
                                    children: m.scope_label
                                  },
                                  'scope'
                                )
                              : null,
                            m.branch_name || m.worktree_branch
                              ? jsx(
                                  'span',
                                  {
                                    className: 'hsw-chip hsw-mono hsw-wt-pill',
                                    'data-worktree-branch': String(m.branch_name || m.worktree_branch),
                                    title: String(m.branch_name || m.worktree_branch),
                                    children: ['🌿 ', jsx('bdi', { dir: 'ltr', children: String(m.branch_name || m.worktree_branch).split('/').slice(-1)[0] }, 'br')]
                                  },
                                  'wt'
                                )
                              : null,
                            jsx('span', { className: 'hsw-spacer' }, 'sp'),
                            activeClaims.length
                              ? (() => {
                                  const firstClaim = activeClaims[0]
                                  const firstDisp =
                                    (firstClaim && typeof firstClaim === 'object' && firstClaim.display_path) ||
                                    shortPath(
                                      typeof firstClaim === 'string'
                                        ? firstClaim
                                        : (firstClaim && (firstClaim.item || firstClaim.path)) || ''
                                    )
                                  const tipPaths = activeClaims
                                    .slice(0, 3)
                                    .map(c =>
                                      shortPath(
                                        typeof c === 'string'
                                          ? c
                                          : String((c && (c.display_path || c.item || c.path)) || '')
                                      )
                                    )
                                    .filter(Boolean)
                                  const lockTip =
                                    tipPaths.join(', ') +
                                    (activeClaims.length > 3 ? ` (+${activeClaims.length - 3})` : '')
                                  const lockSummary =
                                    activeClaims.length === 1
                                      ? firstDisp
                                      : firstDisp
                                        ? `${firstDisp} +${activeClaims.length - 1}`
                                        : String(activeClaims.length)
                                  return jsxs(
                                    'span',
                                    {
                                      className: 'hsw-lock-pill',
                                      title: clipText(lockTip, 140),
                                      children: [
                                        jsx('span', { 'aria-hidden': 'true', children: '🔒' }, 'ico'),
                                        jsx(
                                          'span',
                                          {
                                            className: 'hsw-mono',
                                            children: jsx('bdi', { dir: 'ltr', children: lockSummary })
                                          },
                                          'it'
                                        )
                                      ]
                                    },
                                    'claims'
                                  )
                                })()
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
                        'meta-row'
                      )
                    : null
                ]
              },
              'top'
            ),
            (badges.length > 0 || liveAct)
              ? jsxs(
                  'div',
                  {
                    className: 'hsw-member-foot-row',
                    children: [
                      liveAct ? jsx(LiveActivityPill, { activity: liveAct, working: working || actInfo.animState === 'waiting_tool' }, 'act') : null,
                      badges.length > 0 ? jsx(BadgeRow, { badges, max: 2 }, 'bdg') : null
                    ]
                  },
                  'foot-row'
                )
              : null,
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
  offline = false,
  selected,
  onSelect,
  onSelectScope,
  onAsk,
  onOpenSession,
  onMutate,
  workstreamFilter = 'all',
  onWorkstreamFilter = null
}) {
  const { uiPrefs } = useContext(PaneContext)
  const collapseThreshold = Math.max(1, Number((uiPrefs && uiPrefs.collapse_completed_threshold) || 12) || 12)
  const defaultDensity = String((uiPrefs && uiPrefs.default_members_density) || 'auto').toLowerCase()
  const memPageCards = typeof MEMBERS_PAGE_CARDS === 'number' && MEMBERS_PAGE_CARDS > 0 ? MEMBERS_PAGE_CARDS : 10
  const memPageMatrix = typeof MEMBERS_PAGE_MATRIX === 'number' && MEMBERS_PAGE_MATRIX > 0 ? MEMBERS_PAGE_MATRIX : 36
  const [query, setQuery] = useState('')
  const [searchOpen, setSearchOpen] = useState(false)
  const [triageFilter, setTriageFilter] = useState('all')
  const [densityPref, setDensityPref] = useState(null)
  const [collapsedPods, setCollapsedPods] = useState({})
  const [cursorSession, setCursorSession] = useState(null)
  const [retiredOpen, setRetiredOpen] = useState(null)
  const [cancelledOpen, setCancelledOpen] = useState(null)
  const [isWide, setIsWide] = useState(false)
  const [recoverErr, setRecoverErr] = useState('')
  // Bounded dynamic window: 10 full cards or 36 compact matrix cells, growing on explicit "Show more".
  const [windowCap, setWindowCap] = useState(memPageCards)
  const membersRootRef = useRef(null)
  const searchWrapRef = useRef(null)
  const membersClosed = Boolean((data.status || {}).closed)
  const prevClosedMemRef = useRef(membersClosed)
  useEffect(() => {
    if (prevClosedMemRef.current && !membersClosed) {
      setRetiredOpen(null)
      setCancelledOpen(null)
    }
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
    const counts = { all: 0, attention: 0, active: 0, standby: 0, done: 0, cancelled: 0 }
    for (const m of searchMatched) {
      counts.all++
      if (resolveMemberIsCancelled(m)) {
        counts.cancelled++
        continue
      }
      if (isSettledMember(m)) {
        counts.done++
        continue
      }
      const tier = resolveMemberTriageTier(m)
      if (counts[tier] != null) counts[tier]++
    }
    return counts
  }, [searchMatched])

  const teamRows = useMemo(() => {
    if (triageFilter === 'done' || triageFilter === 'cancelled') return []
    const activeList = searchMatched.filter(m => !isSettledMember(m) && !resolveMemberIsCancelled(m))
    const byTier =
      triageFilter === 'all' ? activeList : activeList.filter(m => resolveMemberTriageTier(m) === triageFilter)
    if (byTier.length <= 8 && searchMatched.length <= 8) return byTier
    return byTier.slice().sort((a, b) => {
      const da = TRIAGE_ORDER[resolveMemberTriageTier(a)] ?? 9
      const db = TRIAGE_ORDER[resolveMemberTriageTier(b)] ?? 9
      if (da !== db) return da - db
      return String(label(a)).localeCompare(String(label(b)))
    })
  }, [searchMatched, triageFilter])

  const doneRows = useMemo(() => {
    if (triageFilter !== 'all' && triageFilter !== 'done') return []
    return searchMatched.filter(m => isSettledMember(m) && !resolveMemberIsCancelled(m))
  }, [searchMatched, triageFilter])

  const cancelledRows = useMemo(() => {
    if (triageFilter !== 'all' && triageFilter !== 'cancelled') return []
    return searchMatched.filter(m => resolveMemberIsCancelled(m))
  }, [searchMatched, triageFilter])

  const retiredRows = useMemo(() => [...doneRows, ...cancelledRows], [doneRows, cancelledRows])

  const denseMode = teamRows.length > 8
  const activeDensityPref = densityPref || defaultDensity || 'auto'
  const effectiveDensity = resolveAdaptiveDensity(activeDensityPref, teamRows.length || searchMatched.length)
  const pageSize = effectiveDensity === 'matrix' ? memPageMatrix : memPageCards

  // Reset the window whenever the roster view changes, so a filter switch never hides rows silently.
  useEffect(() => {
    setWindowCap(pageSize)
  }, [scopeId, query, triageFilter, workstreamFilter, effectiveDensity, pageSize])

  const visibleTeam = useMemo(
    () => (teamRows.length > windowCap ? teamRows.slice(0, windowCap) : teamRows),
    [teamRows, windowCap]
  )
  const visibleDone = useMemo(
    () => (doneRows.length > windowCap ? doneRows.slice(0, windowCap) : doneRows),
    [doneRows, windowCap]
  )
  const visibleCancelled = useMemo(
    () => (cancelledRows.length > windowCap ? cancelledRows.slice(0, windowCap) : cancelledRows),
    [cancelledRows, windowCap]
  )
  const hiddenTeam = teamRows.length - visibleTeam.length
  const hiddenDone = doneRows.length - visibleDone.length
  const hiddenCancelled = cancelledRows.length - visibleCancelled.length
  // Pod headers must keep reporting the true group size, even when the window truncates the grid.
  const podTotals = useMemo(() => {
    const totals = new Map()
    for (const m of teamRows) {
      const key = String(m.pod_label || m.workstream_id || m.parent_scope_id || '').trim() || '__default__'
      totals.set(key, (totals.get(key) || 0) + 1)
    }
    return totals
  }, [teamRows])
  const renderWindowMore = (hidden, total, key) =>
    hidden > 0 || total > pageSize
      ? jsxs(
          'div',
          {
            className: 'hsw-window-more hsw-more-bar',
            'data-window-more': hidden > 0 ? '1' : '0',
            'data-window-hidden': String(Math.max(0, hidden)),
            children: [
              jsx('span', { className: 'hsw-dim hsw-mono', children: t('members.windowed', total - hidden, total) }, 'lbl'),
              hidden > 0
                ? jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-window-more-btn hsw-btn hsw-more-btn',
                      onClick: () => setWindowCap(cap => cap + pageSize),
                      children: t('members.showMore', Math.min(pageSize, hidden))
                    },
                    'btn'
                  )
                : null,
              hidden > 0 && hidden <= 40
                ? jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-btn hsw-btn-ghost hsw-more-btn',
                      onClick: () => setWindowCap(total),
                      children: `Show all ${total}`
                    },
                    'all'
                  )
                : null,
              hidden > 0 && effectiveDensity !== 'matrix' && total >= 25
                ? jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-btn hsw-btn-ghost hsw-more-btn',
                      onClick: () => setDensityPref('matrix'),
                      children: t('members.switchToMatrix')
                    },
                    'mx'
                  )
                : null,
              hidden === 0 && total > pageSize
                ? jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-btn hsw-btn-ghost hsw-more-btn',
                      onClick: () => setWindowCap(pageSize),
                      children: t('overview.rev.showLess')
                    },
                    'less'
                  )
                : null
            ]
          },
          key
        )
      : null
  const podGroups = useMemo(() => {
    if (effectiveDensity !== 'matrix') return []
    const byPod = new Map()
    for (const m of visibleTeam) {
      const podKey = String(m.pod_label || m.workstream_id || m.parent_scope_id || '').trim() || '__default__'
      let entry = byPod.get(podKey)
      if (!entry) {
        const wsLabel = m.workstream_id && wsIndex.byId.has(m.workstream_id) ? wsIndex.byId.get(m.workstream_id).title : ''
        entry = {
          id: podKey,
          label: String(m.pod_label || wsLabel || m.scope_label || t('members.podDefault')),
          lead: '',
          members: []
        }
        byPod.set(podKey, entry)
      }
      if (m.is_lead && !entry.lead) entry.lead = label(m)
      entry.members.push(m)
    }
    return [...byPod.values()]
  }, [effectiveDensity, visibleTeam, wsIndex, t])
  const filtered = useMemo(() => [...teamRows, ...retiredRows], [teamRows, retiredRows])
  const showDone =
    triageFilter === 'done'
      ? true
      : retiredOpen !== null
        ? retiredOpen
        : teamRows.length === 0 || Boolean(q) || searchMatched.length <= collapseThreshold
  const showCancelled =
    triageFilter === 'cancelled'
      ? true
      : cancelledOpen !== null
        ? cancelledOpen
        : teamRows.length === 0 || Boolean(q) || searchMatched.length <= collapseThreshold
  const showSearchInput = members.length >= 10 || searchOpen || Boolean(q)
  const navRows = useMemo(
    () => [
      ...teamRows,
      ...(showDone ? doneRows : []),
      ...(showCancelled ? cancelledRows : [])
    ],
    [teamRows, doneRows, cancelledRows, showDone, showCancelled]
  )

  useEffect(() => {
    const splitOpen = Boolean(selected && isWide)
    const onKey = event => {
      if (event.defaultPrevented) return
      if (isImeComposing(event)) return
      if (event.ctrlKey || event.metaKey || event.altKey) return
      if (selected && !isWide) return
      const root = membersRootRef.current
      if (!root) return
      const inField = isEditableTarget(event.target)
      const activeEl = typeof document !== 'undefined' ? document.activeElement : null
      const focusInside = Boolean(
        (event.target && root.contains(event.target)) || (activeEl && root.contains(activeEl))
      )
      if (!focusInside) return
      if (event.key === '/' && !inField) {
        event.preventDefault()
        setSearchOpen(true)
        const input = searchWrapRef.current && searchWrapRef.current.querySelector('input')
        if (input) input.focus()
        return
      }
      if (inField) return
      if (event.key !== 'j' && event.key !== 'k' && event.key !== 'Enter') return
      if (!navRows.length) return
      if (event.key === 'Enter') {
        if (event.target && event.target.tagName === 'BUTTON') return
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
  const handleRecoverMember = useCallback(
    async m => {
      if (!m || !viewer || closed || !ctx || typeof ctx.rest !== 'function') return
      const targetScope = m.scope_id || scopeId || ''
      setRecoverErr('')
      try {
        const res = await ctx.rest('/say', {
          method: 'POST',
          body: withStoredSessionBody(viewer, {
            viewer,
            scope_id: targetScope,
            to: m.session || m.name,
            action: 'wake',
            body: 'Recover interrupted session and resume.'
          })
        })
        if (res && res.ok !== false) {
          if (onMutate) onMutate()
        } else {
          setRecoverErr(t('budget.actionFailed', (res && res.error) || ''))
        }
      } catch (err) {
        setRecoverErr(t('budget.actionFailed', (err && err.message) || ''))
      }
    },
    [ctx, viewer, scopeId, closed, onMutate, t]
  )
  const detailMember = selectedMember
  const highlightedSession = detailMember ? detailMember.session : cursorSession

  if (!isWide && selectedMember) {
    return jsx(
      'div',
      {
        ref: membersRootRef,
        className: 'hsw-members-root',
        tabIndex: -1,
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
          offline,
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
      recoverErr ? jsx('div', { className: 'hsw-inline-err hsw-mono', role: 'alert', children: recoverErr }, 'rec-err') : null,
      jsxs(
        'div',
        {
          className: 'hsw-toolbar',
          children: [
            showSearchInput
              ? jsx(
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
                )
              : jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-icon-btn hsw-search-toggle-btn',
                    title: t('agents.search'),
                    'aria-label': t('agents.search'),
                    onClick: () => setSearchOpen(true),
                    children: '⌕'
                  },
                  'search-tgl'
                ),
            jsx(
              'div',
              {
                className: 'hsw-triage-bar',
                role: 'group',
                'aria-label': t('members.triageLabel'),
                children: [
                  { id: 'all', label: t('members.triageAll'), count: triageCounts.all, cls: 'is-all', gainTone: 'info', dropTone: 'standby' },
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
                  },
                  {
                    id: 'done',
                    label: t('members.triageDone'),
                    count: triageCounts.done,
                    cls: 'is-done',
                    gainTone: 'good',
                    dropTone: 'standby'
                  },
                  {
                    id: 'cancelled',
                    label: t('members.triageCancelled'),
                    count: triageCounts.cancelled,
                    cls: 'is-cancelled',
                    gainTone: 'standby',
                    dropTone: 'standby'
                  }
                ]
                  .filter(tier => tier.id === 'all' || tier.count > 0 || triageFilter === tier.id)
                  .map(tier =>
                    jsxs(
                      'button',
                      {
                        type: 'button',
                        'data-status-filter': tier.id,
                        className: cn('hsw-triage-pill', tier.cls, triageFilter === tier.id && 'is-on'),
                        'aria-pressed': triageFilter === tier.id,
                        onClick: () =>
                          setTriageFilter(cur => (tier.id === 'all' ? 'all' : cur === tier.id ? 'all' : tier.id)),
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
            ),
            jsx(
              'div',
              {
                className: 'hsw-density-bar',
                'data-density-toggle': '1',
                role: 'group',
                'aria-label': t('members.densityLabel'),
                children: [
                  { id: 'auto', label: t('members.densityAuto') },
                  { id: 'cards', label: t('members.densityCards') },
                  { id: 'matrix', label: t('members.densityMatrix') }
                ].map(opt =>
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: cn('hsw-density-btn', activeDensityPref === opt.id && 'is-on'),
                      'aria-pressed': activeDensityPref === opt.id,
                      'data-density-opt': opt.id,
                      onClick: () => setDensityPref(opt.id),
                      children: opt.label
                    },
                    opt.id
                  )
                )
              },
              'density'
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
            ? members.length
              ? jsx(PanelEmpty, { icon: 'search', title: t('agents.noMatch'), description: t('agents.noMatchHint') }, 'empty')
              : jsx(
                  'div',
                  { className: 'hsw-members-empty', 'data-members-empty': '1', children: jsx(PanelEmpty, { icon: 'comment-discussion', title: t('members.empty'), description: t('members.emptyHint') }, 'empty') },
                  'no-members'
                )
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
                          effectiveDensity === 'matrix'
                            ? podGroups.map(pod => {
                                const isPodOpen = collapsedPods[pod.id] !== true
                                return jsxs(
                                  'div',
                                  {
                                    className: 'hsw-pod-sec',
                                    'data-pod-group': pod.id,
                                    children: [
                                      jsxs(
                                        'button',
                                        {
                                          type: 'button',
                                          className: 'hsw-group-toggle hsw-pod-head',
                                          'aria-expanded': isPodOpen,
                                          onClick: () => setCollapsedPods(prev => ({ ...prev, [pod.id]: isPodOpen })),
                                          children: [
                                            jsx('span', { className: 'hsw-section-label-inline', children: pod.label }, 'lbl'),
                                            pod.lead ? jsx('span', { className: 'hsw-chip hsw-mono', children: `${t('members.podLead')} @${pod.lead}` }, 'ld') : null,
                                            jsx('span', { className: 'hsw-mono hsw-dim', children: `(${podTotals.get(pod.id) || pod.members.length})` }, 'cnt'),
                                            jsx('span', { className: 'hsw-spacer' }, 'sp'),
                                            jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: isPodOpen ? '⌄' : '›' }, 'chv')
                                          ]
                                        },
                                        'hd'
                                      ),
                                      isPodOpen
                                        ? jsx(
                                            'div',
                                            {
                                              className: 'hsw-mc-grid is-matrix',
                                              'data-mc-mode': 'matrix',
                                              children: pod.members.map(m =>
                                                jsx(
                                                  MemberMatrixCell,
                                                  {
                                                    t,
                                                    m,
                                                    tel: telFor[m.session],
                                                    active: m.session === highlightedSession,
                                                    onSelect
                                                  },
                                                  m.session
                                                )
                                              )
                                            },
                                            'grid'
                                          )
                                        : null
                                    ]
                                  },
                                  pod.id
                                )
                              })
                            : jsx(
                                'div',
                                {
                                  className: cn('hsw-mc-grid', `is-${effectiveDensity}`),
                                  'data-mc-mode': effectiveDensity,
                                  'data-mc-window': String(visibleTeam.length),
                                  children: visibleTeam.map(m =>
                                    jsx(
                                      MemberCard,
                                      {
                                        t,
                                        m,
                                        tel: telFor[m.session],
                                        isAllView,
                                        active: m.session === highlightedSession,
                                        compact: denseMode || effectiveDensity === 'tiles',
                                        tile: effectiveDensity === 'tiles',
                                        onSelect,
                                        onSelectScope,
                                        onRecover: closed ? null : handleRecoverMember
                                      },
                                      m.session
                                    )
                                  )
                                },
                                'mc-grid'
                              ),
                          renderWindowMore(hiddenTeam, teamRows.length, 'team-more')
                        ]
                      },
                      'team-sec'
                    )
                  : null,
                doneRows.length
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
                              'data-completed-toggle': '1',
                              'data-completed-count': String(doneRows.length),
                              'aria-expanded': showDone,
                              onClick: () => setRetiredOpen(!showDone),
                              children: [
                                jsx('span', { className: 'hsw-section-label-inline', children: t('members.retired') }, 'lbl'),
                                jsx(
                                  AbsorbMetric,
                                  {
                                    rawValue: doneRows.length,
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
                                jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: showDone ? '⌄' : '›' }, 'chv')
                              ]
                            },
                            'tgl'
                          ),
                          showDone
                            ? visibleDone.map(m =>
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
                            : null,
                          showDone ? renderWindowMore(hiddenDone, doneRows.length, 'done-more') : null
                        ]
                      },
                      'done-sec'
                    )
                  : null,
                cancelledRows.length
                  ? jsxs(
                      'section',
                      {
                        className: cn('hsw-section is-cancelled', denseMode && 'is-dense'),
                        'data-cancelled-sec': '1',
                        children: [
                          jsxs(
                            'button',
                            {
                              type: 'button',
                              className: 'hsw-group-toggle is-cancelled',
                              'data-cancelled-toggle': '1',
                              'data-cancelled-count': String(cancelledRows.length),
                              'aria-expanded': showCancelled,
                              onClick: () => setCancelledOpen(!showCancelled),
                              children: [
                                jsx('span', { className: 'hsw-section-label-inline', children: t('state.cancelled') }, 'lbl'),
                                jsx('span', { className: 'hsw-mono hsw-dim', children: String(cancelledRows.length) }, 'cnt'),
                                jsx('span', { className: 'hsw-spacer' }, 'sp'),
                                jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: showCancelled ? '⌄' : '›' }, 'chv')
                              ]
                            },
                            'ctgl'
                          ),
                          showCancelled
                            ? visibleCancelled.map(m =>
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
                            : null,
                          showCancelled ? renderWindowMore(hiddenCancelled, cancelledRows.length, 'cancelled-more') : null
                        ]
                      },
                      'cancelled-sec'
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
      tabIndex: -1,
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
              offline,
              showBack: true,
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
    tabIndex: -1,
    children: listPane
  })
})


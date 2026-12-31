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
  offline = false,
  storedSession = '',
  showBack = true,
  onSelectScope = null,
  onBack,
  onAsk,
  onOpenSession,
  onMutate
}) {
  const { mountId } = useContext(PaneContext)
  const [unitBusy, setUnitBusy] = useState('')
  const [unitHint, setUnitHint] = useState('')
  const [confirmRetire, setConfirmRetire] = useState(false)
  const [tasksExpanded, setTasksExpanded] = useState(false)
  const [claimsExpanded, setClaimsExpanded] = useState(false)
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
  const effStoredSession = storedSession || resolveStoredSessionForViewer(viewer)
  const { query: q, loadOlder, loadingOlder } = useLane(ctx, viewer, member.session, effectiveScopeId, tipSessionId, true, wsLive, effStoredSession)
  const hasMoreOlder = Boolean(q.data && q.data.has_more_older)
  const name = (q.data || {}).name || label(member)
  const tel = telemetry || member.telemetry || {}
  const avatarRole = normalizeAvatarRole(member.avatar_role, member.role_profile || member.kind, name)
  const retired = isRetiredMember(member)
  const rawStateLower = String(member.display_state || member.state || '').toLowerCase()
  const paused = !retired && (rawStateLower === 'paused' || rawStateLower === 'frozen')
  const liveStream = useMemberLiveStream(member.session, tipSessionId, (q.data || {}).live_stream || member.live_stream)
  const actInfo = useMemberLiveActivity(member, liveStream)
  const working = actInfo.working
  const liveAct = actInfo.liveAct
  const isCancelledMem =
    (typeof resolveMemberIsCancelled === 'function'
      ? resolveMemberIsCancelled(member)
      : isCancelledState(member.display_state || member.state || '')) || actInfo.animState === 'cancelled'
  const rawBadges = Array.isArray(member.badges) ? member.badges : []
  const taskHistory = Array.isArray(member.task_history) ? member.task_history : []
  const tasksTotal = Number(member.tasks_total ?? taskHistory.length) || 0
  const tasksDone = Number(member.tasks_done ?? taskHistory.filter(x => x.status === 'done').length) || 0
  const laneCalls = memberStepsCount(tel)
  const memberBadges =
    typeof filterEarnedBadges === 'function'
      ? filterEarnedBadges(rawBadges, {
          doneTasks: tasksDone,
          memberDone: tasksDone,
          role: String(member.role_profile || member.role || avatarRole || ''),
          toolCalls: laneCalls,
          isSwarm: false
        })
      : rawBadges.filter(b => {
          const bid = String((b && (b.id || b.key || b)) || '').toLowerCase()
          if (bid === 'zero_error' || bid === 'deep_researcher') return tasksDone >= 1
          if (bid === 'architect') return tasksDone >= 2
          return true
        })
  const claims = member.active_claims || []
  const modelName = shortModel(member.model)
  const apiError = q.data && q.data.ok === false ? String(q.data.error || t('lane.errorHint')) : ''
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

  useEffect(() => {
    setConfirmRetire(false)
    setClaimsExpanded(false)
    setArtifactsOpen(false)
    setTasksExpanded(false)
  }, [member.session])

  useEffect(() => {
    if (!confirmRetire) return undefined
    const timer = setTimeout(() => setConfirmRetire(false), 6000)
    return () => clearTimeout(timer)
  }, [confirmRetire])

  const handleUnitAction = useCallback(
    async action => {
      if (unitBusy || retired || closed || offline || isRootOwner || !viewer) return
      if (action === 'retire' && !confirmRetire) {
        setConfirmRetire(true)
        return
      }
      setConfirmRetire(false)
      setUnitBusy(action)
      setUnitHint('')
      try {
        const out = await ctx.rest('/say', {
          method: 'POST',
          body: withStoredSessionBody(viewer, { viewer, scope_id: effectiveScopeId, to: member.session || name, action })
        })
        if (out && out.ok !== false) {
          setUnitHint(
            action === 'pause'
              ? t('lane.pausedAck')
              : action === 'resume'
                ? t('lane.resumedAck')
                : action === 'nudge'
                  ? t('lane.nudgedAck')
                  : action === 'wake'
                    ? t('members.recoveredAck')
                    : action === 'retire'
                      ? t('lane.retiredAck')
                      : ''
          )
          if (typeof q.refetch === 'function') q.refetch()
          if (onMutate) onMutate()
        } else {
          setUnitHint(t('budget.actionFailed', (out && out.error) || ''))
        }
      } catch (err) {
        setUnitHint(t('budget.actionFailed', (err && err.message) || ''))
      } finally {
        setUnitBusy('')
      }
    },
    [unitBusy, retired, closed, offline, confirmRetire, isRootOwner, viewer, ctx, effectiveScopeId, member, name, q, onMutate, t]
  )

  return jsxs('section', {
    className: cn('hsw-drawer', isCancelledMem && 'is-cancelled'),
    'data-cancelled': isCancelledMem ? '1' : '0',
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
                memberName: name,
                size: 64,
                retired,
                state: member.display_state || member.state || '',
                phase: actInfo.phase || (liveStream && liveStream.phase) || '',
                activityKind: actInfo.activityKind || (liveAct && liveAct.kind) || '',
                seed: member.session || name,
                animated: true,
                inspectLabel: t('lane.liveSession'),
                onInspect: () => setViewMode('session')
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
                        jsx('span', { className: 'hsw-lane-name', children: jsx('bdi', { dir: 'ltr', children: `@${name}` }) }, 'nm'),
                        jsx(StateDot, { m: member }, 'dot'),
                        jsx('span', { className: 'hsw-muted', children: stateWord(t, member) }, 'st'),
                        !actInfo.isStandby && !retired && !isCancelledMem && !(actInfo.waitingOnWorkers.length > 0 && !working)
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
                        waitClean
                          ? jsx('span', { className: 'hsw-handoff-chip', children: t('overview.waitingOn', waitClean) }, 'wo')
                          : null
                      ]
                    },
                    'trow'
                  ),
                  memberBadges.length > 0 ? jsx(BadgeRow, { badges: memberBadges, max: 0 }, 'bdg') : null,
                  liveAct
                    ? jsx(LiveActivityPill, { activity: liveAct, working: working || actInfo.animState === 'waiting_tool' }, 'act')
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
                  isOrphanedMember(member) && !closed && !retired && !isRootOwner
                    ? jsxs(
                        'span',
                        {
                          className: 'hsw-orphan-pill',
                          title: t('members.orphanedHint', member.orphan_reason || (member.runtime_liveness && member.runtime_liveness.orphan_reason) || ''),
                          children: [
                            jsx('span', { children: t('members.orphanedBadge') }, 'lbl'),
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-recover-btn',
                                disabled: Boolean(unitBusy),
                                onClick: () => handleUnitAction('wake'),
                                children: t('members.recover')
                              },
                              'rec'
                            )
                          ]
                        },
                        'orphan'
                      )
                    : null,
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
                                disabled: Boolean(unitBusy) || offline,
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
                                disabled: Boolean(unitBusy) || offline,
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
                                className: cn('hsw-retire-btn', confirmRetire && 'is-confirm'),
                                'data-retire-confirm': confirmRetire ? '1' : '0',
                                disabled: Boolean(unitBusy) || offline,
                                onClick: () => handleUnitAction('retire'),
                                onKeyDown: e => {
                                  if (e.key === 'Escape' && confirmRetire) {
                                    e.stopPropagation()
                                    setConfirmRetire(false)
                                  }
                                },
                                title: t('lane.retireHint'),
                                children: confirmRetire
                                  ? (() => {
                                      const v = t('overview.confirmRetire')
                                      return v && v !== 'overview.confirmRetire' ? v : 'Click again to retire'
                                    })()
                                  : t('lane.retire')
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
                      className: 'hsw-icon-btn hsw-mascot-studio-btn',
                      onClick: () =>
                        openMascotInspector(
                          {
                            session: member.session || '',
                            name,
                            member,
                            tel,
                            role: avatarRole,
                            seed: member.session || name,
                            animState: actInfo.animState
                          },
                          mountId
                        ),
                      title: t('mascot.inspectHint', name),
                      'aria-label': t('mascot.inspectHint', name),
                      children: '✦'
                    },
                    'studio'
                  ),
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
      taskHistory.length > 1 || claims.length > 0 || memberArtifacts.length > 0
        ? jsxs(
            'div',
            {
              className: cn('hsw-drawer-chrome-strip', (tasksExpanded || claimsExpanded || artifactsOpen) && 'is-expanded'),
              children: [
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
                  ? (() => {
                      const DRAWER_CLAIMS_PREVIEW_MAX = 3
                      const visibleClaims =
                        claimsExpanded || claims.length <= DRAWER_CLAIMS_PREVIEW_MAX
                          ? claims
                          : claims.slice(0, DRAWER_CLAIMS_PREVIEW_MAX)
                      const hiddenClaimsCount = Math.max(0, claims.length - visibleClaims.length)
                      const hiddenPreviewNames = claims
                        .slice(DRAWER_CLAIMS_PREVIEW_MAX, DRAWER_CLAIMS_PREVIEW_MAX + 4)
                        .map(it =>
                          shortPath(typeof it === 'string' ? it : String((it && (it.display_path || it.item || it.path)) || ''))
                        )
                        .filter(Boolean)
                      const moreTip = claimsExpanded
                        ? t('lane.claimsShowLess')
                        : hiddenPreviewNames.length
                          ? `${hiddenPreviewNames.join(', ')}${hiddenClaimsCount > hiddenPreviewNames.length ? ` (+${hiddenClaimsCount - hiddenPreviewNames.length})` : ''}`
                          : t('lane.claimsShowMore', hiddenClaimsCount)
                      return jsxs(
                        'div',
                        {
                          className: cn('hsw-drawer-claims', claimsExpanded && 'is-expanded'),
                          'data-hsw-claims-total': String(claims.length),
                          children: [
                            ...visibleClaims.map((item, idx) => {
                              const rawItem = typeof item === 'string' ? item : String((item && (item.item || item.path)) || '')
                              const dispItem = (item && typeof item === 'object' && item.display_path) || shortPath(rawItem)
                              return jsxs(
                                'span',
                                {
                                  className: 'hsw-lock-pill',
                                  title: clipText(rawItem || dispItem, 120),
                                  children: [
                                    jsx('span', { 'aria-hidden': 'true', children: '🔒' }, 'ico'),
                                    jsx('span', { className: 'hsw-mono', children: jsx('bdi', { dir: 'ltr', children: dispItem }) }, 'it')
                                  ]
                                },
                                rawItem || dispItem || String(idx)
                              )
                            }),
                            claims.length > DRAWER_CLAIMS_PREVIEW_MAX
                              ? jsx(
                                  'button',
                                  {
                                    type: 'button',
                                    className: 'hsw-lock-more-btn',
                                    'aria-expanded': claimsExpanded,
                                    'data-hsw-claims-toggle': claimsExpanded ? 'expanded' : 'collapsed',
                                    title: moreTip,
                                    onClick: () => setClaimsExpanded(v => !v),
                                    children: claimsExpanded ? t('lane.claimsShowLess') : t('lane.claimsShowMore', hiddenClaimsCount)
                                  },
                                  'more'
                                )
                              : null
                          ]
                        },
                        'claims'
                      )
                    })()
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
                            ? jsx(
                                'div',
                                {
                                  className: 'hsw-drawer-artifacts-body',
                                  children: jsx(
                                    AttachmentStrip,
                                    { t, ctx, viewer, scopeId: effectiveScopeId, attachments: memberArtifacts, maxInitial: 8 },
                                    'strip'
                                  )
                                },
                                'body'
                              )
                            : null
                        ]
                      },
                      'artifacts'
                    )
                  : null
              ]
            },
            'chrome-strip'
          )
        : null,
      jsxs(
        'div',
        {
          className: 'hsw-lane-scroll-wrap',
          children: [
            jsx(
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
                                    viewer,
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
              : null
          ]
        },
        'scroll'
      ),
      !isRootOwner
        ? jsx(
            LaneSay,
            {
              t,
              ctx,
              viewer,
              scopeId: effectiveScopeId,
              member,
              closed,
              offline,
              onMutate,
              onTranscriptMutate: () => typeof q.refetch === 'function' && q.refetch()
            },
            'say'
          )
        : null
    ]
  })
}


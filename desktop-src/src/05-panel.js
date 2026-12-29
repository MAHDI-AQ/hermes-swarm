// ── Cockpit surfaces (Composer Band, Sidecar Panel, StatusBar Pill, Settings) ──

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
          if (!throwOnError) setControlError(msg)
          if (throwOnError) throw new Error(msg)
          return { ok: false, error: msg }
        }
        return { ok: true, error: '' }
      } catch (err) {
        const msg = extractControlError(err)
        if (!throwOnError) setControlError(msg)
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
          renderStatusDot(state.circuitBreaker.tripped ? 'bad' : isPaused ? 'warn' : 'good'),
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
    // Error captured cleanly by boundary fallback UI.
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
          : renderStatusDot(state.circuitBreaker.tripped ? 'bad' : 'good'),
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
  const tone = !state.hasRun ? 'muted' : state.circuitBreaker.tripped ? 'bad' : 'good'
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

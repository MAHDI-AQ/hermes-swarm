// ── Pillar 5: User-Selectable Cockpit Placement (Sidecar · Composer · In-Chat) ──
//
// Three official Hermes Desktop placement targets, switchable live with zero reload
// and zero dropped live updates (powered by the ref-counted lease in 06-transport.js):
//   - 'sidecar' (default): Portal `host.openWorkspace(..., { surface: 'tool-panel' })`
//     tab right beside native Overview (leaves Overview untouched),
//     with Classic shell `PANES_AREA` (placement: 'right') fallback.
//   - 'composer': `COMPOSER_AREAS.top` ('composer.top') via `useComposerSession()`.
//   - 'chat': `CHAT_OVERLAY_AREA` ('chat.overlay') via `useChatOverlay(clearancePx)`,
//     auto-degrading to 'composer' on older hosts lacking CHAT_OVERLAY_AREA.

const SIDECAR_WORKSPACE_ID = 'hermes-swarm:cockpit'
const SIDECAR_PANE_REG_ID = 'swarm-sidecar'
const SIDECAR_MIN_WIDTH = '22rem'
const CHAT_OVERLAY_COLLAPSED_CLEARANCE = 44

const PLACEMENT_OPTIONS = ['sidecar', 'composer', 'chat']

const safeNormalizePlacement = raw => {
  if (typeof normalizeUiPlacement === 'function') return normalizeUiPlacement(raw)
  const s = String(raw || '').trim().toLowerCase()
  return PLACEMENT_OPTIONS.includes(s) ? s : 'sidecar'
}

const getCurrentPlacement = () => {
  if (typeof $placement !== 'undefined' && $placement && typeof $placement.get === 'function') {
    return safeNormalizePlacement($placement.get())
  }
  return 'sidecar'
}

const useActivePlacement = () => {
  if (typeof $placement !== 'undefined' && $placement && typeof $placement.subscribe === 'function') {
    return safeNormalizePlacement(
      useSyncExternalStore($placement.subscribe, getCurrentPlacement, getCurrentPlacement)
    )
  }
  if (typeof useUiPlacement === 'function') return safeNormalizePlacement(useUiPlacement())
  return 'sidecar'
}

const getCurrentSidecarOpen = () => {
  if (typeof $sidecarOpen !== 'undefined' && $sidecarOpen && typeof $sidecarOpen.get === 'function') {
    return Boolean($sidecarOpen.get())
  }
  return true
}

const writeSidecarOpen = open => {
  if (typeof setSidecarOpen === 'function') setSidecarOpen(Boolean(open))
  else if (typeof $sidecarOpen !== 'undefined' && $sidecarOpen && typeof $sidecarOpen.set === 'function') {
    $sidecarOpen.set(Boolean(open))
  }
}

const useSidecarOpenFlag = () => {
  if (typeof $sidecarOpen !== 'undefined' && $sidecarOpen && typeof $sidecarOpen.subscribe === 'function') {
    return Boolean(useSyncExternalStore($sidecarOpen.subscribe, getCurrentSidecarOpen, getCurrentSidecarOpen))
  }
  if (typeof useSidecarOpen === 'function') return Boolean(useSidecarOpen())
  return true
}

const applyPlacementChoice = (next, ctx, { persist = true, syncGateway = false, onSyncError = null } = {}) => {
  const normalized = safeNormalizePlacement(next)
  if (typeof setUiPlacement === 'function') {
    setUiPlacement(normalized, { persist, storage: ctx && ctx.storage ? ctx.storage : null })
  } else if (typeof $placement !== 'undefined' && $placement && typeof $placement.set === 'function') {
    $placement.set(normalized)
  }
  if (syncGateway && typeof saveSwarmSettingsValues === 'function') {
    const reportSyncError = err => {
      const detail = String((err && (err.error || err.message)) || err || 'gateway_unavailable')
      if (typeof onSyncError === 'function') {
        try {
          onSyncError(detail)
        } catch {
          /* caller callback must never throw */
        }
      }
      if (typeof console !== 'undefined' && typeof console.warn === 'function') {
        console.warn(`[hermes-swarm] placement gateway sync failed: ${detail}`)
      }
      try {
        if (ctx && ctx.os && typeof ctx.os.notify === 'function') {
          ctx.os.notify({ title: 'Swarm', body: `Placement sync failed: ${detail}` })
        }
      } catch {
        /* native notifications are best-effort */
      }
    }
    try {
      Promise.resolve(saveSwarmSettingsValues({ ui_placement: normalized }))
        .then(res => {
          if (res && res.ok === false) reportSyncError(res)
        })
        .catch(reportSyncError)
    } catch (err) {
      reportSyncError(err)
    }
  }
  return normalized
}

const isNoRoomQuery = query => {
  const q = query || {}
  if (typeof isNoRoomState === 'function' && isNoRoomState(q.data)) return true
  if (typeof isNoRoomError === 'function' && isNoRoomError(q.error)) return true
  return false
}

export const hasChatOverlayArea = () =>
  Boolean(
    typeof SdkNs !== 'undefined' &&
      SdkNs &&
      typeof SdkNs.CHAT_OVERLAY_AREA === 'string' &&
      SdkNs.CHAT_OVERLAY_AREA &&
      typeof SdkNs.useChatOverlay === 'function'
  )

export const resolveEffectivePlacement = (raw, overlayAvailable = hasChatOverlayArea()) => {
  const p = safeNormalizePlacement(raw)
  if (p === 'chat' && !overlayAvailable) return 'composer'
  return p
}

const resolveIsPortalShell = () => {
  try {
    if (typeof SdkNs !== 'undefined' && SdkNs && SdkNs.$portalShell && typeof SdkNs.$portalShell.get === 'function') {
      return Boolean(SdkNs.$portalShell.get())
    }
  } catch {
    /* ignore */
  }
  try {
    if (typeof document !== 'undefined' && document.documentElement && document.documentElement.dataset) {
      if (document.documentElement.dataset.shell === 'portal') return true
      if (document.documentElement.dataset.shell === 'classic') return false
    }
  } catch {
    /* ignore */
  }
  try {
    return Boolean(typeof host !== 'undefined' && host && typeof host.openWorkspace === 'function')
  } catch {
    return false
  }
}

const resolveStatusBarArea = () =>
  (typeof SdkNs !== 'undefined' && SdkNs && SdkNs.STATUSBAR_AREAS && SdkNs.STATUSBAR_AREAS.right) || 'statusBar.right'

const resolveComposerTopArea = () =>
  (typeof SdkNs !== 'undefined' && SdkNs && SdkNs.COMPOSER_AREAS && SdkNs.COMPOSER_AREAS.top) || 'composer.top'

const resolvePanesArea = () =>
  (typeof SdkNs !== 'undefined' && SdkNs && SdkNs.PANES_AREA) || 'panes'

const resolveKanbanBadgesArea = () =>
  (typeof SdkNs !== 'undefined' && SdkNs && SdkNs.KANBAN_CARD_AREAS && SdkNs.KANBAN_CARD_AREAS.badges) || 'kanban.card.badges'

// Small 14x14 hex icon matching native tool-panel tab leads (no emoji clutter).
function SwarmTabLead() {
  return jsxs('svg', {
    viewBox: '0 0 16 16',
    width: '14',
    height: '14',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: '1.4',
    strokeLinejoin: 'round',
    'aria-hidden': 'true',
    className: 'hsw-tab-lead-icon',
    children: [
      jsx('polygon', { points: '8,1.5 13.5,4.7 13.5,11.3 8,14.5 2.5,11.3 2.5,4.7' }, 'hex'),
      jsx('circle', { cx: '8', cy: '8', r: '1.7', fill: 'currentColor', stroke: 'none' }, 'core')
    ]
  })
}

// ── Companion pill shown inside composer.top ONLY when sidecar is closed ──
export function SwarmCompanionPill({ ctx, controller = null }) {
  const hostT = usePluginI18n(ID)
  const localeState = useCockpitLocale(ctx)
  const dir = localeState.dir
  const locale = localeState.locale || 'en'
  const t = makeCockpitTranslator(hostT, locale, localeState.override)
  const composerSess = (typeof useComposerSession === 'function' ? useComposerSession() : null) || {}
  const focusedSid = useSafeAtomValue(host && host.state ? host.state.focusedSessionId : null)
  const focusedStored = useSafeAtomValue(host && host.state ? host.state.focusedStoredSessionId : null)
  const viewer = composerSess.sessionId || composerSess.storedSessionId || focusedSid || focusedStored || ''
  const storedSid = composerSess.storedSessionId || focusedStored || ''
  const isFocusedPane = Boolean(
    (storedSid && focusedStored && storedSid === focusedStored) ||
      (viewer && focusedSid && viewer === focusedSid) ||
      (!focusedSid && !focusedStored)
  )
  const summaries = useSyncExternalStore($statusBarSummary.subscribe, $statusBarSummary.get, $statusBarSummary.get)
  const knownSummary = (storedSid && summaries && summaries[storedSid]) || (viewer && summaries && summaries[viewer]) || null
  const statusMap = useSyncExternalStore($swarmStatus.subscribe, $swarmStatus.get, $swarmStatus.get)
  const knownStatus = (viewer && statusMap && statusMap[viewer]) || (storedSid && statusMap && statusMap[storedSid]) || null
  const storedParam = storedSessionQueryParam(viewer, storedSid)

  const [liveRoomData, setLiveRoomData] = useState(null)
  const refetchProbeRef = useRef(null)

  const probe = useQuery({
    queryKey: stateQueryKey(viewer, 'all', storedSid),
    queryFn: () => ctx.rest(`/state?viewer=${encodeURIComponent(viewer)}&scope_id=all${storedParam}&board_limit=100`),
    enabled: Boolean(viewer && ctx && typeof ctx.rest === 'function' && !knownSummary && !knownStatus),
    // Collapsed REST probe: wakes the pill (and the Sidecar) once a live run appears in this chat.
    refetchInterval: () => (typeof document !== 'undefined' && document.hidden ? false : 3000),
    refetchOnWindowFocus: false,
    staleTime: 1500,
    retry: 0
  })
  refetchProbeRef.current = probe && typeof probe.refetch === 'function' ? probe.refetch : null

  // Reset cached live push payload when switching sessions.
  useEffect(() => {
    setLiveRoomData(null)
  }, [viewer, storedSid])

  const handleWakeEvent = useCallback(
    msg => {
      const mType = String((msg && (msg.type || msg.event)) || '').toLowerCase()
      const isOpenSignal =
        Boolean(msg && msg.forceRefresh) ||
        mType === 'scope.opened' ||
        mType === 'scope_opened' ||
        mType === 'scope.reopened' ||
        mType === 'scope_reopened' ||
        (typeof isScopeReopenEvent === 'function' && isScopeReopenEvent(mType))
      if (isFocusedPane && isOpenSignal && controller && typeof controller.notifyRoomAvailable === 'function') {
        controller.notifyRoomAvailable()
      }
      if (typeof refetchProbeRef.current === 'function') refetchProbeRef.current()
    },
    [controller, isFocusedPane]
  )

  const handlePushPatch = useCallback(
    msg => {
      if (!msg || typeof msg !== 'object') return
      if (msg.type === 'hello') {
        const payload = msg.state
        if (payload && payload.ok === true) {
          setLiveRoomData(prev => reconcileStateData(prev, payload))
          if (isFocusedPane && controller && typeof controller.notifyRoomAvailable === 'function') {
            controller.notifyRoomAvailable()
          }
          return
        }
        if (typeof refetchProbeRef.current === 'function') refetchProbeRef.current()
        return
      }
      if (msg.type === 'patch') {
        setLiveRoomData(prev => {
          const merged = mergeStatePatch(prev, msg)
          if (merged && merged.ok === true) {
            if (isFocusedPane && controller && typeof controller.notifyRoomAvailable === 'function') {
              controller.notifyRoomAvailable()
            }
            return merged
          }
          const raw = msg.data || msg.patch
          if (raw && raw.ok === true && !prev) {
            if (isFocusedPane && controller && typeof controller.notifyRoomAvailable === 'function') {
              controller.notifyRoomAvailable()
            }
            return raw
          }
          if (typeof refetchProbeRef.current === 'function') refetchProbeRef.current()
          return prev
        })
      }
    },
    [controller, isFocusedPane]
  )

  const handleScopeReopened = useCallback(() => {
    if (isFocusedPane && controller && typeof controller.notifyRoomAvailable === 'function') controller.notifyRoomAvailable()
    if (typeof refetchProbeRef.current === 'function') refetchProbeRef.current()
  }, [controller, isFocusedPane])

  // Attach the existing ref-counted WS lease while waiting in sidecar-closed / blank-chat mode
  // so EVENT_HUB scope.opened / hello wakes this pill in <50ms with zero idle polling and
  // hands the live socket cleanly to SwarmSidecarSurface within WS_LEASE_GRACE_MS.
  useSwarmEvents(ctx, viewer, Boolean(viewer && ctx && typeof ctx.rest === 'function'), handleWakeEvent, {
    scopeId: 'all',
    storedSessionId: storedSid,
    onPushPatch: handlePushPatch,
    onScopeReopened: handleScopeReopened
  })

  const pData =
    (liveRoomData && liveRoomData.ok === true ? liveRoomData : null) ||
    (probe && probe.data && probe.data.ok === true ? probe.data : null)
  const pCounts = (pData && (pData.tree_counts || pData.counts)) || {}
  const active = knownSummary ? Number(knownSummary.active) || 0 : Number(pCounts.active) || 0
  const total = knownSummary ? Number(knownSummary.total) || 0 : Number(pCounts.members) || 0
  const isClosedRoom = Boolean(
    (knownSummary && knownSummary.closed) ||
      (knownStatus && knownStatus.closed) ||
      (pData && (pData.status || {}).closed)
  )
  const isCancelledRoom = Boolean(
    (knownSummary && String(knownSummary.runStatus || '').toLowerCase() === 'cancelled') ||
      (pData && isSwarmCancelled(pData))
  )
  const hasRoom = Boolean(
    viewer &&
      ((knownSummary && (knownSummary.open || knownSummary.hasRoom)) ||
        (knownStatus && (knownStatus.open || knownStatus.hasRoom)) ||
        (pData && pData.ok === true && !isNoRoomState(pData)))
  )

  // INV-B4: auto-open the Sidecar only for a LIVE run in the focused chat (never for an empty chat,
  // a closed/cancelled room, or after the user closed it explicitly).
  const isLiveRoom = hasRoom && !isClosedRoom && !isCancelledRoom
  useEffect(() => {
    if (!pData || !hasRoom) return
    const closed = Boolean((pData.status || {}).closed)
    const open = !closed && !isCancelledRoom
    const { paused, runStatus } =
      typeof deriveStatusBarPauseState === 'function'
        ? deriveStatusBarPauseState(pData, open)
        : { paused: !open, runStatus: String(((pData.status || {}).run_status) || '').toLowerCase() }
    const ov = pData.overview || {}
    const rawCache = ov.cache_hit_pct !== undefined && ov.cache_hit_pct !== null ? Number(ov.cache_hit_pct) : 0
    const cachePct = Number.isFinite(rawCache) ? Math.round(rawCache) : 0
    const camp = pData.campaign && typeof pData.campaign === 'object' ? pData.campaign : null
    const nextEntry = {
      open,
      hasRoom: true,
      closed,
      active: Number(pCounts.active) || 0,
      total: Number(pCounts.members) || 0,
      epoch: camp ? Number(camp.current_epoch) || 0 : 0,
      cachePct,
      paused,
      runStatus
    }
    const cur = $statusBarSummary.get() || {}
    const keys = [viewer, storedSid].filter(Boolean)
    let changed = false
    const next = { ...cur }
    for (const k of keys) {
      const prev = cur[k]
      if (
        !prev ||
        prev.open !== nextEntry.open ||
        prev.hasRoom !== nextEntry.hasRoom ||
        prev.closed !== nextEntry.closed ||
        prev.active !== nextEntry.active ||
        prev.total !== nextEntry.total ||
        prev.epoch !== nextEntry.epoch ||
        prev.cachePct !== nextEntry.cachePct ||
        prev.paused !== nextEntry.paused ||
        prev.runStatus !== nextEntry.runStatus
      ) {
        next[k] = nextEntry
        changed = true
      }
    }
    if (changed) $statusBarSummary.set(next)
  }, [pData, hasRoom, isCancelledRoom, pCounts.active, pCounts.members, viewer, storedSid])

  useEffect(() => {
    if (!isLiveRoom || !isFocusedPane || !controller) return
    if (typeof controller.notifyRoomAvailable === 'function') controller.notifyRoomAvailable()
  }, [isLiveRoom, isFocusedPane, controller])

  if (!hasRoom) return null

  const reopen = () => {
    if (controller && typeof controller.openSidecar === 'function') controller.openSidecar()
    else writeSidecarOpen(true)
  }

  const countLabel = isCancelledRoom
    ? t('statusBar.cancelled')
    : isClosedRoom
      ? t('statusBar.closed')
      : total > 0
        ? t('band.active', active, total)
        : t('band.open')

  return jsxs('button', {
    type: 'button',
    className: 'hsw-band hsw-companion-pill',
    dir,
    lang: locale,
    'data-hsw-companion': 'sidecar',
    'data-hsw-placement': 'sidecar',
    'data-hsw-room-state': isCancelledRoom ? 'cancelled' : isClosedRoom ? 'closed' : 'open',
    'aria-label': `${t('band.title')} · ${countLabel} · ${t('placement.openInSidecar')}`,
    onClick: reopen,
    children: [
      jsx(StatusDot, { tone: !isClosedRoom && !isCancelledRoom && active > 0 ? 'good' : 'muted', className: 'hsw-band-dot', 'aria-hidden': 'true' }, 'dot'),
      jsx('span', { className: 'hsw-band-title', children: t('band.title') }, 'ti'),
      jsx('span', { className: 'hsw-mono hsw-band-count', children: countLabel }, 'cnt'),
      jsx('span', { className: 'hsw-spacer' }, 'sp'),
      jsx('span', { className: 'hsw-companion-cta', children: t('placement.openInSidecar') }, 'cta')
    ]
  })
}

// ── 1. Composer surface (routes between composer mode, companion pill, or hidden) ──
export function SwarmComposerSurface({ ctx, controller = null }) {
  const placement = useActivePlacement()
  const sidecarOpen = useSidecarOpenFlag()
  const effective = resolveEffectivePlacement(placement)

  if (effective === 'composer') {
    return jsx(SwarmSurface, { ctx })
  }
  if (effective === 'sidecar' && !sidecarOpen) {
    return jsx(SwarmCompanionPill, { ctx, controller })
  }
  return null
}

// ── 2. Full-height Sidecar surface (Portal tool-panel beside Overview / Classic right pane) ──
let _activePlacementController = null

function setPlacementViaController(next, ctx = null, opts = { persist: true, syncGateway: true }) {
  if (_activePlacementController && typeof _activePlacementController.setPlacement === 'function') {
    return _activePlacementController.setPlacement(next, opts)
  }
  return applyPlacementChoice(next, ctx, opts)
}

export function SwarmSidecarSurface({ ctx, controller = null }) {
  const hostT = usePluginI18n(ID)
  const localeState = useCockpitLocale(ctx)
  const dir = localeState.dir
  const locale = localeState.locale || 'en'
  const t = makeCockpitTranslator(hostT, locale, localeState.override)
  const standaloneCfg = useMemo(() => (typeof readStandaloneConfig === 'function' ? readStandaloneConfig() : {}), [])
  const focusedStored = useSafeAtomValue(host && host.state ? host.state.focusedStoredSessionId : null)
  const focusedSid = useSafeAtomValue(host && host.state ? host.state.focusedSessionId : null)
  const activeSid = useSafeAtomValue(host && host.state ? host.state.activeSessionId : null)
  const viewer = focusedSid || activeSid || focusedStored || standaloneCfg.sessionId || ''
  const storedSessionId = focusedStored || standaloneCfg.storedSessionId || ''
  const uiKey = storedSessionId || viewer
  const fxMode = useFxMode()
  const [emptyExplorerOpen, setEmptyExplorerOpen] = useState(false)
  const [emptyPastOpen, setEmptyPastOpen] = useState(false)

  const insertEmptyCommand = useCallback(
    command => {
      const text = String(command || '').trim()
      if (!text) return
      try {
        if (viewer && host && host.composer && typeof host.composer.insertText === 'function') {
          const res = host.composer.insertText(viewer, `${text} `, { mode: 'prefix' })
          if (res && typeof res.catch === 'function') res.catch(() => {})
        }
        if (viewer && host && host.composer && typeof host.composer.focus === 'function') {
          host.composer.focus(viewer)
        }
      } catch {
        /* composer unavailable in stub/SSR */
      }
    },
    [viewer]
  )

  const s = useCockpitSessionData({ ctx, viewer, storedSessionId, uiKey, expanded: true })
  useRootSwarmNotifications(ctx, s.data, t)
  useEffect(() => retainFxLayer(), [])
  useEffect(() => {
    if (typeof subscribeSwarmSettingsChanged !== 'function') return undefined
    return subscribeSwarmSettingsChanged(() => {
      if (typeof s.refetchRef.current === 'function') s.refetchRef.current()
    })
  }, [s.refetchRef])

  const handleClose = useCallback(() => {
    if (controller && typeof controller.closeSidecar === 'function') controller.closeSidecar({ userInitiated: true })
    else writeSidecarOpen(false)
  }, [controller])

  const rootStyle = {
    display: 'flex',
    flexDirection: 'column',
    width: '100%',
    height: '100%',
    minHeight: 0,
    minWidth: 0,
    overflow: 'hidden'
  }

  if (!viewer || (!s.data && isNoRoomQuery(s.query))) {
    const trEmpty = (k, fb) => {
      const v = t(k)
      return v && v !== k ? v : fb
    }
    return jsxs('div', {
      className: 'hsw-root hsw-sidecar-root',
      dir,
      lang: locale,
      'data-hsw-placement': 'sidecar',
      'data-hsw-sidecar-empty': 'true',
      style: rootStyle,
      children: [
        jsx(PanelEmpty, {
          title: t('placement.emptyTitle'),
          description: t('placement.emptyDesc')
        }, 'empty'),
        jsxs('div', {
          className: 'hsw-empty-actions',
          children: [
            jsx('button', {
              type: 'button',
              className: 'hsw-btn hsw-btn-primary',
              'data-hsw-empty-action': 'start',
              onClick: () => insertEmptyCommand('/swarm'),
              children: trEmpty('placement.startSwarm', 'Start a swarm')
            }, 'start'),
            typeof CapabilityExplorer === 'function'
              ? jsx('button', {
                  type: 'button',
                  className: 'hsw-btn',
                  'data-hsw-empty-action': 'recipes',
                  onClick: () => setEmptyExplorerOpen(true),
                  children: trEmpty('placement.recipes', 'Recipes')
                }, 'recipes')
              : null,
            viewer && typeof PastSwarmsDrawer === 'function'
              ? jsx('button', {
                  type: 'button',
                  className: 'hsw-btn',
                  'data-hsw-empty-action': 'past',
                  onClick: () => setEmptyPastOpen(true),
                  children: t('placement.viewPast')
                }, 'past')
              : null
          ]
        }, 'empty-actions'),
        emptyExplorerOpen && typeof CapabilityExplorer === 'function'
          ? jsx(CapabilityExplorer, {
              dir,
              open: emptyExplorerOpen,
              onClose: () => setEmptyExplorerOpen(false),
              onInsertCommand: insertEmptyCommand
            }, 'empty-explorer')
          : null,
        emptyPastOpen && viewer && typeof PastSwarmsDrawer === 'function'
          ? jsx(PastSwarmsDrawer, {
              t,
              ctx,
              viewer,
              storedSession: storedSessionId,
              onClose: () => setEmptyPastOpen(false),
              onOpenForked: () => {
                setEmptyPastOpen(false)
                if (typeof s.refetchRef.current === 'function') s.refetchRef.current()
              }
            }, 'empty-past')
          : null
      ]
    })
  }

  if (!s.data) {
    const failed = Boolean(s.query.isError) || Boolean(s.query.data && s.query.data.ok === false)
    return jsx('div', {
      className: 'hsw-root hsw-sidecar-root',
      dir,
      lang: locale,
      'data-hsw-placement': 'sidecar',
      style: rootStyle,
      children: jsx(SwarmBandStandby, {
        t,
        dir,
        locale,
        expanded: true,
        loading: !failed,
        error: failed ? stateErrorMessage(s.query) : '',
        transport: s.events.transport,
        onRetry: () => {
          if (typeof s.query.refetch === 'function') s.query.refetch()
        },
        onToggle: handleClose
      })
    })
  }

  const surface = swarmSurface(s.data)
  return jsx(PaneContext.Provider, {
    value: s.paneCtxValue,
    children: jsx('div', {
      className: 'hsw-root hsw-sidecar-root',
      dir,
      lang: locale,
      'data-hsw-dir': dir,
      'data-hsw-locale': locale,
      'data-swarm-surface': (s.data.root_swarm || s.data.swarm || {}).short || '',
      'data-mount-id': s.mountIdRef.current,
      'data-hsw-fx': fxMode === 'lite' ? 'lite' : 'full',
      'data-hsw-surface': surface,
      'data-hsw-placement': 'sidecar',
      'data-hsw-layout-mode': 'sidecar',
      'data-hsw-density': 'cockpit',
      style: rootStyle,
      children: jsx(SwarmSection, {
        id: 'cockpit-sidecar',
        label: t('v20.settingsTitle'),
        resetKey: `sidecar|${uiKey}|${s.scopeId}`,
        onReload: () => {
          if (typeof s.refetchRef.current === 'function') s.refetchRef.current()
        },
        t,
        children: jsx(
          Panel,
          buildPanelProps(s, {
            t,
            ctx,
            viewer,
            storedSessionId,
            uiKey,
            height: 0,
            surface,
            dir,
            locale,
            localeState,
            onClose: handleClose
          })
        )
      })
    })
  })
}

// ── 3. Floating In-Chat Overlay surface (chat.overlay + useChatOverlay) ──
function SwarmChatOverlayInner({ ctx }) {
  const placement = useActivePlacement()
  const active = resolveEffectivePlacement(placement, true) === 'chat'
  const hostT = usePluginI18n(ID)
  const localeState = useCockpitLocale(ctx)
  const dir = localeState.dir
  const locale = localeState.locale || 'en'
  const t = makeCockpitTranslator(hostT, locale, localeState.override)
  const focusedStored = useSafeAtomValue(host && host.state ? host.state.focusedStoredSessionId : null)
  const focusedSid = useSafeAtomValue(host && host.state ? host.state.focusedSessionId : null)
  const fxMode = useFxMode()
  const ui = useValue($ui)

  // Always call useChatOverlay exactly once (Rules of Hooks). Reserve bottom clearance only
  // while the collapsed floating pill is rendered so it never obscures the last transcript line.
  const [clearancePx, setClearancePx] = useState(0)
  const overlay = SdkNs.useChatOverlay(clearancePx)
  const viewer = (overlay && overlay.sessionId) || ''
  // RACE-01: keep split-screen overlay strictly pane-local — never pair this pane's sessionId
  // with another focused tile's storedSessionId or uiKey.
  const overlayStored = (overlay && (overlay.storedSessionId || overlay.stored_session_id)) || ''
  const isFocusedPane = !viewer || !focusedSid || viewer === focusedSid
  const storedSessionId = overlayStored || (isFocusedPane ? focusedStored || '' : '')
  const uiKey = storedSessionId || viewer
  const expanded = Boolean(uiKey && uiAt(ui, uiKey, 'expanded'))

  const s = useCockpitSessionData({ ctx, viewer: active ? viewer : '', storedSessionId, uiKey, expanded })
  const noRoom = isNoRoomQuery(s.query)
  const loadFailed = Boolean(!s.data && !noRoom && (s.query.isError || (s.query.data && s.query.data.ok === false)))
  const hasVisibleBand = Boolean(active && viewer && (s.data || loadFailed))
  const desiredClearance = hasVisibleBand && !expanded ? CHAT_OVERLAY_COLLAPSED_CLEARANCE : 0
  useEffect(() => {
    setClearancePx(prev => (prev === desiredClearance ? prev : desiredClearance))
  }, [desiredClearance])

  useRootSwarmNotifications(ctx, active ? s.data : null, t)

  const onToggle = useCallback(() => {
    if (!uiKey) return
    setExpanded(uiKey, !expanded)
  }, [uiKey, expanded])
  const onClose = useCallback(() => {
    if (!uiKey) return
    setExpanded(uiKey, false)
  }, [uiKey])

  if (!active || !viewer) return null
  if (!s.data && noRoom) return null

  const vw = Math.max(240, Number(overlay && overlay.width) || 640)
  const vh = Math.max(240, Number(overlay && overlay.height) || 640)
  const comp = (overlay && overlay.composer) || { left: 16, top: vh - 96, width: vw - 32 }
  const compLeft = Math.max(8, Number(comp.left) || 16)
  const compTop = Math.max(120, Math.min(vh - 48, Number(comp.top) || vh - 96))
  const compWidth = Math.max(220, Math.min(vw - compLeft - 8, Number(comp.width) || vw - 32))
  const bottomOffset = Math.max(8, vh - compTop + 8)
  const maxPanelH = Math.max(240, Math.min(compTop - 16, Math.round(vh * 0.72)))
  const anchorStyle = {
    position: 'absolute',
    left: `${compLeft}px`,
    bottom: `${bottomOffset}px`,
    width: `${compWidth}px`,
    maxWidth: 'calc(100% - 16px)',
    pointerEvents: 'auto',
    zIndex: 20
  }

  if (!s.data) {
    return jsx('div', {
      className: 'hsw-root hsw-chat-overlay-anchor',
      dir,
      lang: locale,
      'data-hsw-dir': dir,
      'data-hsw-locale': locale,
      'data-hsw-placement': 'chat',
      'data-hsw-overlay-clearance': String(clearancePx),
      style: anchorStyle,
      children: jsx(SwarmBandStandby, {
        t,
        dir,
        locale,
        expanded,
        loading: !loadFailed,
        error: loadFailed ? stateErrorMessage(s.query) : '',
        transport: s.events.transport,
        onRetry: () => {
          if (typeof s.query.refetch === 'function') s.query.refetch()
        },
        onToggle
      })
    })
  }

  const surface = swarmSurface(s.data)
  const statusSurface = surface === 'status'

  return jsx(PaneContext.Provider, {
    value: s.paneCtxValue,
    children: jsxs('div', {
      className: 'hsw-root hsw-chat-overlay-anchor',
      dir,
      lang: locale,
      'data-hsw-dir': dir,
      'data-hsw-locale': locale,
      'data-hsw-placement': 'chat',
      'data-hsw-overlay-clearance': String(clearancePx),
      'data-swarm-surface': (s.data.root_swarm || s.data.swarm || {}).short || '',
      'data-mount-id': s.mountIdRef.current,
      'data-hsw-fx': fxMode === 'lite' ? 'lite' : 'full',
      'data-hsw-surface': surface,
      'data-hsw-density': expanded ? 'cockpit' : statusSurface ? 'status' : 'full',
      style: anchorStyle,
      children: [
        expanded
          ? jsx(
              SwarmSection,
              {
                id: 'cockpit-chat-overlay',
                label: t('v20.settingsTitle'),
                resetKey: `chat|${uiKey}|${s.scopeId}`,
                onReload: () => {
                  if (typeof s.refetchRef.current === 'function') s.refetchRef.current()
                },
                t,
                children: jsx('div', {
                  style: { maxHeight: `${maxPanelH}px`, display: 'flex', flexDirection: 'column', minHeight: 0 },
                  children: jsx(
                    Panel,
                    buildPanelProps(s, {
                      t,
                      ctx,
                      viewer,
                      storedSessionId,
                      uiKey,
                      height: Math.min(s.height || DEFAULT_H, maxPanelH),
                      surface,
                      dir,
                      locale,
                      localeState,
                      onClose
                    })
                  )
                })
              },
              'panel'
            )
          : null,
        statusSurface
          ? jsx(StatusPillBand, { t, data: s.data, expanded, onToggle }, 'band')
          : jsx(Band, { t, data: s.data, telemetry: s.tele, expanded, onToggle, offline: Boolean(s.query.isError) }, 'band')
      ]
    })
  })
}

export function SwarmChatOverlaySurface({ ctx }) {
  if (!hasChatOverlayArea()) return null
  return jsx(SwarmChatOverlayInner, { ctx })
}

// ── 4. StatusBar right-slot pill (adapts click to active placement) ─────────
export function SwarmStatusBarControl({ ctx, controller = null }) {
  const localeState = useCockpitLocale(ctx)
  const hostT = usePluginI18n(ID)
  const t = useMemo(
    () => makeCockpitTranslator(hostT, localeState.locale || 'en', localeState.override),
    [hostT, localeState.locale, localeState.override]
  )
  const placement = useActivePlacement()
  const focusedSid = useSafeAtomValue(host && host.state ? host.state.focusedSessionId : null)
  const focusedStored = useSafeAtomValue(host && host.state ? host.state.focusedStoredSessionId : null)
  const summaries = useSyncExternalStore($statusBarSummary.subscribe, $statusBarSummary.get, $statusBarSummary.get)
  const knownEntry =
    (focusedStored && summaries && summaries[focusedStored]) ||
    (focusedSid && summaries && summaries[focusedSid]) ||
    null
  const probeViewer = focusedSid || focusedStored || ''
  const probeStored = focusedStored || ''
  const probeStoredParam = storedSessionQueryParam(probeViewer, probeStored)
  const fallbackProbe = useQuery({
    queryKey: stateQueryKey(probeViewer, 'all', probeStored),
    queryFn: () => ctx.rest(`/state?viewer=${encodeURIComponent(probeViewer)}&scope_id=all${probeStoredParam}&board_limit=100`),
    enabled: Boolean(probeViewer && ctx && typeof ctx.rest === 'function' && !knownEntry),
    refetchInterval: () => (typeof document !== 'undefined' && document.hidden ? false : 4000),
    refetchOnWindowFocus: false,
    staleTime: 2000,
    retry: 0
  })
  const probeData = fallbackProbe && fallbackProbe.data && fallbackProbe.data.ok === true && !isNoRoomState(fallbackProbe.data) ? fallbackProbe.data : null
  const derivedEntry = useMemo(() => {
    if (!probeData) return null
    const counts = probeData.tree_counts || probeData.counts || {}
    const camp = probeData.campaign && typeof probeData.campaign === 'object' ? probeData.campaign : null
    const ov = probeData.overview || {}
    const rawCache = ov.cache_hit_pct !== undefined && ov.cache_hit_pct !== null ? Number(ov.cache_hit_pct) : 0
    const cachePct = Number.isFinite(rawCache) ? Math.round(rawCache) : 0
    const closed = Boolean((probeData.status || {}).closed)
    const open = !closed && !isSwarmCancelled(probeData)
    const { paused, runStatus } =
      typeof deriveStatusBarPauseState === 'function'
        ? deriveStatusBarPauseState(probeData, open)
        : { paused: !open, runStatus: String(((probeData.status || {}).run_status) || '').toLowerCase() }
    return {
      open,
      hasRoom: true,
      closed,
      active: Number(counts.active) || 0,
      total: Number(counts.members) || 0,
      epoch: camp ? Number(camp.current_epoch) || 0 : 0,
      cachePct,
      paused,
      runStatus
    }
  }, [probeData])
  const entry = knownEntry || derivedEntry
  useEffect(() => {
    if (!derivedEntry || knownEntry) return
    const cur = $statusBarSummary.get() || {}
    const keys = [probeViewer, probeStored].filter(Boolean)
    let changed = false
    const next = { ...cur }
    for (const k of keys) {
      if (!cur[k]) {
        next[k] = derivedEntry
        changed = true
      }
    }
    if (changed) $statusBarSummary.set(next)
  }, [derivedEntry, knownEntry, probeViewer, probeStored])
  useEffect(() => {
    if (!entry || !entry.open || entry.closed) return
    const rs = String(entry.runStatus || '').toLowerCase()
    if (rs === 'cancelled' || rs === 'canceled' || rs === 'completed' || rs === 'stopped') return
    if (controller && typeof controller.notifyRoomAvailable === 'function') {
      controller.notifyRoomAvailable()
    }
  }, [entry, controller])
  if (!entry || (!entry.open && !entry.hasRoom)) return null
  const key = focusedStored || focusedSid
  const entryRunStatus = String(entry.runStatus || '').toLowerCase()
  const isEntryCancelled = entryRunStatus === 'cancelled' || entryRunStatus === 'canceled'
  const isEntryClosed = Boolean(entry.closed || entryRunStatus === 'closed' || (!entry.open && entry.hasRoom && !isEntryCancelled))
  const parts = isEntryCancelled
    ? [t('statusBar.cancelled')]
    : isEntryClosed
      ? [t('statusBar.closed')]
      : [`${entry.active}/${entry.total}`]
  if (!isEntryClosed && !isEntryCancelled && entry.epoch > 0) parts.push(`R${entry.epoch}`)
  if (entry.cachePct > 0) {
    const cLbl = t('statusBar.cachePct', entry.cachePct)
    parts.push(cLbl && cLbl !== 'statusBar.cachePct' ? cLbl : `${entry.cachePct}% cache`)
  }
  const isEntryPaused = Boolean(
    entry.paused ||
      entryRunStatus === 'paused' ||
      entryRunStatus === 'stopped' ||
      isEntryCancelled ||
      isEntryClosed
  )
  const titleLabel = t('band.title')
  const swarmLabel = titleLabel && titleLabel !== 'band.title' ? titleLabel : 'Swarm'

  const onClick = () => {
    const eff = resolveEffectivePlacement(placement)
    if (eff === 'sidecar') {
      if (controller && typeof controller.toggleSidecar === 'function') controller.toggleSidecar()
      else writeSidecarOpen(!getCurrentSidecarOpen())
      return
    }
    if (key) setExpanded(key, !$ui.get().expanded[key])
  }

  return jsxs('button', {
    type: 'button',
    className: 'hsw-sb-pill hsw-mono',
    'data-hsw-statusbar': 'swarm',
    'data-hsw-placement': resolveEffectivePlacement(placement),
    'data-hsw-state': isEntryPaused ? 'paused' : 'live',
    title: t('cmd.toggle'),
    onClick,
    children: [
      jsx('span', { className: cn(isEntryPaused ? 'hsw-live-dot is-paused' : 'hsw-dot-pulse'), 'aria-hidden': 'true' }, 'd'),
      jsx('span', { children: `${swarmLabel} · ${parts.join(' · ')}` }, 'txt')
    ]
  })
}

// ── 5. Reactive Placement Controller (Portal tool-panel + Classic right pane) ─
export function createPlacementController({ ctx, getTitle = () => 'Swarm' }) {
  let paneDisposer = null
  let closingByController = false
  let userClosed = false
  let disposed = false

  const closeSidecar = ({ fromExternal = false, userInitiated = false } = {}) => {
    if (userInitiated) userClosed = true
    const d = paneDisposer
    paneDisposer = null
    if (!fromExternal && typeof d === 'function') {
      closingByController = true
      try {
        d()
      } catch {
        /* already closed */
      } finally {
        closingByController = false
      }
    }
    writeSidecarOpen(false)
  }

  const openSidecar = () => {
    if (disposed) return false
    userClosed = false
    if (typeof paneDisposer === 'function') {
      writeSidecarOpen(true)
      return true
    }
    const title = String((typeof getTitle === 'function' ? getTitle() : 'Swarm') || 'Swarm')
    const render = () => jsx(SwarmSidecarSurface, { ctx, controller })

    // Preferred: Portal shell right-hand tool panel beside native Overview (keeps native Overview intact).
    if (typeof host !== 'undefined' && host && typeof host.openWorkspace === 'function' && resolveIsPortalShell()) {
      try {
        const closeFn = host.openWorkspace(SIDECAR_WORKSPACE_ID, {
          title,
          surface: 'tool-panel',
          minWidth: SIDECAR_MIN_WIDTH,
          tabLead: () => jsx(SwarmTabLead, {}),
          render,
          onClose: () => {
            if (closingByController) return
            userClosed = true
            paneDisposer = null
            writeSidecarOpen(false)
          }
        })
        if (typeof closeFn === 'function') paneDisposer = closeFn
        writeSidecarOpen(true)
        return true
      } catch {
        /* fall through to Classic PANES_AREA fallback */
      }
    }

    // Classic shell fallback (or host without openWorkspace).
    if (ctx && typeof ctx.register === 'function') {
      try {
        const stopPane = ctx.register({
          id: SIDECAR_PANE_REG_ID,
          area: resolvePanesArea(),
          title,
          data: {
            placement: 'right',
            dock: { pane: 'workspace', pos: 'right' },
            minWidth: SIDECAR_MIN_WIDTH
          },
          render
        })
        if (typeof stopPane === 'function') paneDisposer = stopPane
        writeSidecarOpen(true)
        return true
      } catch {
        return false
      }
    }
    return false
  }

  const toggleSidecar = () => {
    const eff = resolveEffectivePlacement(getCurrentPlacement())
    if (eff !== 'sidecar') {
      applyPlacementChoice('sidecar', ctx, { persist: true })
      openSidecar()
      return
    }
    if (paneDisposer || getCurrentSidecarOpen()) closeSidecar({ userInitiated: true })
    else openSidecar()
  }

  const sync = nextRaw => {
    if (disposed) return
    const eff = resolveEffectivePlacement(nextRaw !== undefined ? nextRaw : getCurrentPlacement())
    if (eff === 'sidecar') {
      if (getCurrentSidecarOpen()) openSidecar()
      else closeSidecar()
    } else {
      closeSidecar()
    }
  }

  let syncingPlacement = false

  const applyPlacementSync = () => {
    if (disposed || syncingPlacement) return
    syncingPlacement = true
    try {
      const eff = resolveEffectivePlacement(getCurrentPlacement())
      if (eff === 'sidecar') {
        writeSidecarOpen(true)
        openSidecar()
      } else {
        closeSidecar()
      }
    } finally {
      syncingPlacement = false
    }
  }

  const setPlacement = (next, opts = {}) => {
    syncingPlacement = true
    let normalized
    try {
      normalized = applyPlacementChoice(next, ctx, opts)
      if (resolveEffectivePlacement(normalized) === 'sidecar') {
        writeSidecarOpen(true)
        openSidecar()
      } else {
        closeSidecar()
      }
    } finally {
      syncingPlacement = false
    }
    return normalized
  }

  const cyclePlacement = (opts = {}) => {
    const cur = getCurrentPlacement()
    const idx = PLACEMENT_OPTIONS.indexOf(cur)
    const next = PLACEMENT_OPTIONS[(idx + 1) % PLACEMENT_OPTIONS.length]
    return setPlacement(next, opts)
  }

  const unsubPlacement =
    typeof $placement !== 'undefined' && $placement && typeof $placement.subscribe === 'function'
      ? $placement.subscribe(applyPlacementSync)
      : () => {}

  const notifyRoomAvailable = () => {
    if (disposed || userClosed) return false
    const eff = resolveEffectivePlacement(getCurrentPlacement())
    if (eff !== 'sidecar' || paneDisposer) return false
    return openSidecar()
  }

  // Expose live controller safely for cross-module calls without import cycles.
  const controller = {
    openSidecar,
    closeSidecar,
    toggleSidecar,
    setPlacement,
    cyclePlacement,
    sync,
    notifyRoomAvailable,
    isUserClosed: () => userClosed,
    isOpen: () => Boolean(paneDisposer),
    dispose: () => {
      disposed = true
      if (_activePlacementController === controller) _activePlacementController = null
      try {
        unsubPlacement()
      } catch {
        /* ignore */
      }
      closingByController = true
      try {
        if (typeof paneDisposer === 'function') paneDisposer()
      } catch {
        /* ignore */
      } finally {
        paneDisposer = null
        closingByController = false
      }
    }
  }

  _activePlacementController = controller
  return controller
}

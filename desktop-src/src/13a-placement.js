// ── Pillar 5: User-Selectable Cockpit Placement (Sidecar · Composer · In-Chat) ──
//
// Three official Hermes Desktop placement targets, switchable live with zero reload
// and zero dropped WebSockets (powered by the ref-counted lease in 06-transport.js):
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

const applyPlacementChoice = (next, ctx, { persist = true, syncGateway = false } = {}) => {
  const normalized = safeNormalizePlacement(next)
  if (typeof setUiPlacement === 'function') {
    setUiPlacement(normalized, { persist, storage: ctx && ctx.storage ? ctx.storage : null })
  } else if (typeof $placement !== 'undefined' && $placement && typeof $placement.set === 'function') {
    $placement.set(normalized)
  }
  if (syncGateway && typeof saveSwarmSettingsValues === 'function') {
    try {
      Promise.resolve(saveSwarmSettingsValues({ ui_placement: normalized })).catch(() => {})
    } catch {
      /* gateway sync is best-effort only */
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

// Shared reactive session data hook for non-composer surfaces (sidecar & chat.overlay).
// Reuses the exact same query keys, reconciler, and ref-counted WS lease as SwarmSurface.
function useCockpitSessionData({ ctx, viewer, storedSessionId, uiKey, expanded }) {
  const standaloneCfg = useMemo(() => (typeof readStandaloneConfig === 'function' ? readStandaloneConfig() : {}), [])
  const ui = useValue($ui)
  const rawTab = uiAt(ui, uiKey, 'tab')
  const tab = TABS.includes(rawTab) ? rawTab : 'overview'
  const rawScopeId = uiKey ? uiAt(ui, uiKey, 'scopeId') : undefined
  const scopeId = rawScopeId !== undefined ? String(rawScopeId || '') : standaloneCfg.scopeId || 'all'
  const height = uiKey ? uiAt(ui, uiKey, 'height') || 0 : 0
  const scopeKey = `${viewer}|${scopeId || 'all'}`
  const [selectedMember, setSelectedMember] = useState(null)
  const [pushedState, setPushedState] = useState(null)
  const [pushedTele, setPushedTele] = useState(null)
  const committedRef = useRef({ key: '', rootId: '', headSeq: -1, liveRev: -1, rev: '', data: null })
  const refetchRef = useRef(null)
  const mountIdRef = useRef(null)
  if (mountIdRef.current === null) mountIdRef.current = `hsw-m-${++_mountSeq}`

  useEffect(() => {
    setPushedState(null)
    setPushedTele(null)
  }, [scopeKey])

  useEffect(() => {
    setSelectedMember(null)
    committedRef.current = { key: '', rootId: '', headSeq: -1, liveRev: -1, rev: '', data: null }
    setPushedState(null)
    setPushedTele(null)
  }, [viewer])

  const onStateHint = useCallback(msg => {
    if (msg && (msg.type === 'heartbeat' || msg.type === 'ping')) return
    const force = Boolean(msg && (msg.forceRefresh || isScopeLifecycleEvent(msg.type)))
    if (!force && msg && msg.rev && committedRef.current.rev && String(msg.rev) === committedRef.current.rev) return
    if (typeof refetchRef.current === 'function') refetchRef.current()
  }, [])

  const onScopeReopened = useCallback(
    payload => {
      const stateKey = stateQueryKey(viewer, scopeId, storedSessionId)
      committedRef.current = { ...committedRef.current, liveRev: -1, rev: '' }
      if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
        SdkQueryClient.setQueryData(stateKey, prev => applyOptimisticReopenState(prev, payload))
      } else {
        setPushedState(prev =>
          prev && prev.key === scopeKey && prev.data ? { key: scopeKey, data: applyOptimisticReopenState(prev.data, payload) } : prev
        )
      }
      if (viewer || storedSessionId) {
        const cur = $swarmStatus.get()
        const keys = [viewer, storedSessionId].filter(Boolean)
        let changed = false
        const next = { ...cur }
        for (const k of keys) {
          if (!cur[k] || cur[k].known !== true || cur[k].open !== true) {
            next[k] = { known: true, open: true }
            changed = true
          }
        }
        if (changed) $swarmStatus.set(next)
      }
    },
    [viewer, storedSessionId, scopeId, scopeKey]
  )

  const onPushPatch = useCallback(
    msg => {
      if (!msg || typeof msg !== 'object') return
      const stateKey = stateQueryKey(viewer, scopeId, storedSessionId)
      const teleKey = telemetryQueryKey(viewer, scopeId, storedSessionId)
      if (msg.type === 'hello') {
        const nextSt = msg.state
        if (nextSt && typeof nextSt === 'object') {
          if (nextSt.ok) syncLiveStreamsFromMembers(nextSt.members)
          if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
            SdkQueryClient.setQueryData(stateKey, prev => reconcileStateData(prev, nextSt))
          } else {
            setPushedState(prev => ({ key: scopeKey, data: reconcileStateData(prev && prev.key === scopeKey ? prev.data : null, nextSt) }))
          }
        }
        if (msg.telemetry && msg.telemetry.ok) {
          if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
            SdkQueryClient.setQueryData(teleKey, msg.telemetry)
          } else {
            setPushedTele({ key: scopeKey, data: msg.telemetry })
          }
        }
        return
      }
      if (msg.type === 'patch') {
        const curBase =
          (SdkQueryClient && typeof SdkQueryClient.getQueryData === 'function' ? SdkQueryClient.getQueryData(stateKey) : null) ||
          (committedRef.current.key === scopeKey ? committedRef.current.data : null)
        const merged = mergeStatePatch(curBase, msg)
        if (merged) {
          if (Array.isArray(merged.members)) syncLiveStreamsFromMembers(merged.members)
          if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
            SdkQueryClient.setQueryData(stateKey, merged)
          } else {
            setPushedState({ key: scopeKey, data: merged })
          }
        } else if (typeof refetchRef.current === 'function') {
          refetchRef.current()
        }
        if (msg.telemetry && msg.telemetry.ok) {
          if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
            SdkQueryClient.setQueryData(teleKey, msg.telemetry)
          } else {
            setPushedTele({ key: scopeKey, data: msg.telemetry })
          }
        }
      }
    },
    [viewer, scopeId, scopeKey]
  )

  const onLaneDelta = useCallback(
    msg => {
      if (!msg || !msg.session_id) return
      const sid = String(msg.session_id)
      const tail = Array.isArray(msg.transcript_tail) ? msg.transcript_tail : []
      const newHead = Number(msg.head) || 0
      const targetScope = scopeId === 'all' ? '' : scopeId || ''
      const memMatch =
        committedRef.current.data && Array.isArray(committedRef.current.data.members)
          ? committedRef.current.data.members.find(m => m && (m.session === sid || m.tip_session_id === sid))
          : null
      const effScope = (memMatch && memMatch.scope_id) || targetScope
      const memberSid = (memMatch && memMatch.session) || sid
      const cacheKey = laneCacheKey(viewer, memberSid, effScope, storedSessionId)
      const cached = txCacheByKey.get(cacheKey)
      const prevHead = Number((cached && cached.head) || 0)
      const mergedOk = tail.length > 0 && Boolean(cached && cached.ok)
      if (mergedOk) {
        const merged = mergeTranscriptData(cached, { ok: true, items: tail, head: newHead }, cacheKey, { isIncremental: true })
        if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
          SdkQueryClient.setQueryData(laneQueryKey(viewer, memberSid, effScope, storedSessionId), merged)
        }
      }
      const lastTailId = tail.length ? Number((tail[tail.length - 1] && tail[tail.length - 1].id) || 0) : 0
      const hasHiddenToolRow = newHead > lastTailId && tail.some(it => Array.isArray(it.tool_calls) && it.tool_calls.length > 0)
      if (!mergedOk ? newHead > prevHead : hasHiddenToolRow) {
        const notify = laneSyncListeners.get(memberSid) || laneSyncListeners.get(sid)
        if (notify) notify()
      }
    },
    [viewer, scopeId, storedSessionId]
  )

  const curCommitted = committedRef.current.key === scopeKey ? committedRef.current.data : null
  const activeBindingMeta = useMemo(() => collectBindingScopeAndMembers(curCommitted), [curCommitted])
  const activeRootId = getRootSwarmId(curCommitted)

  const events = useSwarmEvents(ctx, viewer, Boolean(viewer), onStateHint, {
    scopeId,
    storedSessionId,
    mountId: mountIdRef.current,
    rootSwarmId: activeRootId,
    scopeIds: activeBindingMeta.scopeIds,
    onPushPatch,
    onLaneDelta,
    onScopeReopened
  })
  const query = useSwarm(ctx, viewer, scopeId, expanded, events.live, storedSessionId)
  const rawQueryData = query.data && query.data.ok === true ? query.data : null
  const rawData = pushedState && pushedState.key === scopeKey && pushedState.data && pushedState.data.ok === true ? pushedState.data : rawQueryData

  const [olderBoard, setOlderBoard] = useState({ key: '', items: [], hasOlder: undefined, loading: false })
  const olderBoardKeyRef = useRef(scopeKey)
  olderBoardKeyRef.current = scopeKey
  useEffect(() => {
    setOlderBoard({ key: scopeKey, items: [], hasOlder: undefined, loading: false })
  }, [scopeKey])

  const loadOlderBoard = useCallback(async () => {
    const curData = committedRef.current.key === scopeKey ? committedRef.current.data : null
    if (!curData || !viewer || !ctx || typeof ctx.rest !== 'function') return null
    const ob = olderBoard.key === scopeKey ? olderBoard : { items: [], hasOlder: undefined, loading: false }
    if (ob.loading) return null
    const hasMore = ob.hasOlder !== undefined ? ob.hasOlder : Boolean(curData.board_has_older)
    if (!hasMore) return null
    const curList = ob.items.length ? ob.items : Array.isArray(curData.messages) ? curData.messages : []
    const firstMsg = curList[0]
    const beforeId = Number(
      (ob.items.length
        ? firstMsg && (firstMsg.db_id || firstMsg.board_seq || firstMsg.seq)
        : curData.board_oldest_id || (firstMsg && (firstMsg.db_id || firstMsg.board_seq || firstMsg.seq))) || 0
    )
    if (!beforeId) return null
    const reqKey = scopeKey
    const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
    const storedParam = storedSessionQueryParam(viewer, storedSessionId)
    setOlderBoard(prev => ({
      ...(prev.key === reqKey ? prev : { items: [], hasOlder: undefined }),
      key: reqKey,
      loading: true
    }))
    try {
      const res = await ctx.rest(
        `/state?viewer=${encodeURIComponent(viewer)}${scopeParam}${storedParam}&board_before=${beforeId}&board_limit=100`
      )
      if (olderBoardKeyRef.current !== reqKey) return null
      const fetched = res && Array.isArray(res.messages) ? res.messages : []
      setOlderBoard(prev => {
        const base = prev.key === reqKey && prev.items.length ? prev.items : []
        const byId = new Map()
        for (const m of fetched) if (m) byId.set(String(m.db_id || m.board_seq || m.seq), m)
        for (const m of base) if (m) byId.set(String(m.db_id || m.board_seq || m.seq), m)
        const combined = [...byId.values()].sort(
          (a, b) => (Number(a.board_seq ?? a.seq ?? a.db_id) || 0) - (Number(b.board_seq ?? b.seq ?? b.db_id) || 0)
        )
        return { key: reqKey, items: combined, hasOlder: Boolean(res && res.board_has_older), loading: false }
      })
      return res
    } catch {
      if (olderBoardKeyRef.current === reqKey) {
        setOlderBoard(prev => ({
          ...(prev.key === reqKey ? prev : { items: [], hasOlder: undefined }),
          key: reqKey,
          loading: false
        }))
      }
      return null
    }
  }, [viewer, storedSessionId, scopeId, scopeKey, ctx, olderBoard])

  const baseData = useMemo(() => {
    if (!rawData) return committedRef.current.key === scopeKey ? committedRef.current.data : null
    const headSeq = Number(rawData.board_head_seq ?? rawData.head_seq ?? 0) || 0
    const liveRev = Number(rawData.live_rev ?? 0) || 0
    const rev = String(rawData.rev || '')
    const nextRootId = getRootSwarmId(rawData)
    const prev = committedRef.current
    const prevRootId = prev.rootId || getRootSwarmId(prev.data)
    const sameSwarm = Boolean(nextRootId && prevRootId ? nextRootId === prevRootId : !nextRootId && !prevRootId)
    const reopenedTransition = Boolean(
      prev.data &&
        (((prev.data.status || {}).closed && !(rawData.status || {}).closed) ||
          (prev.data._optimisticReopen && !rawData._optimisticReopen))
    )
    if (prev.key === scopeKey && prev.data && sameSwarm && !reopenedTransition) {
      if (headSeq < prev.headSeq || (headSeq === prev.headSeq && liveRev < prev.liveRev)) return prev.data
      if (rev && prev.rev && rev === prev.rev) return prev.data
    }
    const reconciled = reconcileStateData(prev.key === scopeKey && sameSwarm && !reopenedTransition ? prev.data : null, rawData)
    committedRef.current = { key: scopeKey, rootId: nextRootId, headSeq, liveRev, rev, data: reconciled }
    return reconciled
  }, [rawData, scopeKey])

  const data = useMemo(() => {
    if (!baseData) return baseData
    const ob = olderBoard.key === scopeKey ? olderBoard : null
    if (!ob || (!ob.items.length && ob.hasOlder === undefined && !ob.loading)) return baseData
    const liveMsgs = Array.isArray(baseData.messages) ? baseData.messages : []
    if (!ob.items.length) {
      return {
        ...baseData,
        board_has_older: ob.hasOlder !== undefined ? ob.hasOlder : Boolean(baseData.board_has_older),
        board_loading_older: Boolean(ob.loading)
      }
    }
    const byId = new Map()
    for (const m of ob.items) if (m) byId.set(String(m.db_id || m.board_seq || m.seq), m)
    for (const m of liveMsgs) if (m) byId.set(String(m.db_id || m.board_seq || m.seq), m)
    const mergedMsgs = [...byId.values()].sort(
      (a, b) => (Number(a.board_seq ?? a.seq ?? a.db_id) || 0) - (Number(b.board_seq ?? b.seq ?? b.db_id) || 0)
    )
    return {
      ...baseData,
      messages: mergedMsgs,
      board_has_older: ob.hasOlder !== undefined ? ob.hasOlder : Boolean(baseData.board_has_older),
      board_loading_older: Boolean(ob.loading)
    }
  }, [baseData, olderBoard, scopeKey])

  // Seed placement preference from gateway ui_prefs only when no local override exists.
  useEffect(() => {
    const pref = data && data.ui_prefs && data.ui_prefs.ui_placement
    if (pref && typeof seedUiPlacement === 'function') {
      seedUiPlacement(pref, { storage: ctx && ctx.storage ? ctx.storage : null })
    }
  }, [data && data.ui_prefs && data.ui_prefs.ui_placement, ctx])

  useEffect(() => {
    const mid = mountIdRef.current
    const meta = collectBindingScopeAndMembers(data)
    const rootId = getRootSwarmId(data)
    if (viewer) {
      mountedSessions.set(mid, {
        viewer,
        storedSessionId,
        rootSwarmId: rootId,
        scopeIds: meta.scopeIds,
        memberSessions: meta.memberSessions
      })
    } else {
      mountedSessions.delete(mid)
    }
    pruneLiveStreamsToMounted()
    return undefined
  }, [viewer, storedSessionId, data])

  useEffect(() => {
    const mid = mountIdRef.current
    return () => {
      mountedSessions.delete(mid)
      pruneLiveStreamsToMounted()
    }
  }, [])

  useEffect(() => {
    if (!viewer && !storedSessionId) return
    const ok = Boolean(data && data.ok === true)
    const resolvedKnown = ok || Boolean(query.data && query.data.ok === false)
    if (!resolvedKnown) return
    const open = Boolean(ok && !(data.status || {}).closed)
    const cur = $swarmStatus.get()
    const keys = [viewer, storedSessionId].filter(Boolean)
    let changed = false
    const next = { ...cur }
    for (const k of keys) {
      const prev = cur[k]
      if (!prev || prev.known !== true || prev.open !== open) {
        next[k] = { known: true, open }
        changed = true
      }
    }
    if (changed) $swarmStatus.set(next)
  }, [viewer, storedSessionId, data, query.data])

  const telemetry = useTelemetry(ctx, viewer, scopeId, Boolean(data), events.live, storedSessionId)
  const tele =
    pushedTele && pushedTele.key === scopeKey && pushedTele.data && pushedTele.data.ok === true
      ? pushedTele.data
      : telemetry.data && telemetry.data.ok === true
        ? telemetry.data
        : null

  refetchRef.current = () => {
    if (typeof query.refetch === 'function') query.refetch()
    if (typeof telemetry.refetch === 'function') telemetry.refetch()
  }

  // Publish summary under BOTH viewer runtime id AND stored session id so StatusBar never misses.
  useEffect(() => {
    if (!viewer && !storedSessionId) return undefined
    const counts = (data && (data.tree_counts || data.counts)) || {}
    const camp = data && data.campaign && typeof data.campaign === 'object' ? data.campaign : null
    const ov = (data && data.overview) || {}
    const tTotals = (tele && (tele.totals || tele.total)) || {}
    const rawCache =
      ov.cache_hit_pct !== undefined
        ? Number(ov.cache_hit_pct)
        : tTotals.cacheHitRate !== undefined
          ? Number(tTotals.cacheHitRate) * 100
          : Number(tTotals.cache_pct || 0)
    const cachePct = Number.isFinite(rawCache) ? Math.round(rawCache) : 0
    const open = Boolean(data && data.ok === true && !(data.status || {}).closed)
    const cur = $statusBarSummary.get() || {}
    const nextEntry = {
      open,
      active: Number(counts.active) || 0,
      total: Number(counts.members) || 0,
      epoch: camp ? Number(camp.current_epoch) || 0 : 0,
      cachePct
    }
    const keys = [viewer, storedSessionId].filter(Boolean)
    let changed = false
    const next = { ...cur }
    for (const k of keys) {
      const prev = cur[k]
      if (
        !prev ||
        prev.open !== nextEntry.open ||
        prev.active !== nextEntry.active ||
        prev.total !== nextEntry.total ||
        prev.epoch !== nextEntry.epoch ||
        prev.cachePct !== nextEntry.cachePct
      ) {
        next[k] = nextEntry
        changed = true
      }
    }
    if (changed) $statusBarSummary.set(next)
    return undefined
  }, [viewer, storedSessionId, data, tele])

  const onMutate = useCallback(() => {
    if (typeof refetchRef.current === 'function') refetchRef.current()
  }, [])
  const onSelectScope = useCallback(
    nextScopeId => {
      if (!uiKey) return
      setScopeId(uiKey, String(nextScopeId || ''))
    },
    [uiKey]
  )
  const onTabChange = useCallback(
    name => {
      if (!uiKey) return
      setTab(uiKey, name)
    },
    [uiKey]
  )
  const onAsk = useCallback(
    member => {
      if (!viewer) return
      const name = String(member.name || member.role || '').trim()
      if (!name) return
      try {
        host.composer.insertText(viewer, `@${name} `, { mode: 'prefix' })
        host.composer.focus(viewer)
      } catch {
        /* composer unavailable in stub/test */
      }
    },
    [viewer]
  )
  const onOpenSession = useCallback(member => {
    const sid = String((member && (member.tip_session_id || member.session)) || '')
    if (!sid) return
    try {
      host.openSession(sid, { intent: 'tab' })
    } catch {
      /* openSession unavailable in stub/test */
    }
  }, [])

  const paneCtxValue = useMemo(() => {
    const prefs = data && data.ui_prefs && typeof data.ui_prefs === 'object' ? data.ui_prefs : {}
    const rawMotion = String(prefs.mascot_motion || 'smooth').toLowerCase()
    const mascotMotion = rawMotion === 'off' || rawMotion === 'minimal' ? rawMotion : 'smooth'
    return { mountId: mountIdRef.current, mascotMotion, uiPrefs: prefs }
  }, [data])

  return {
    ui,
    tab,
    scopeId,
    height,
    events,
    query,
    data,
    tele,
    selectedMember,
    setSelectedMember,
    loadOlderBoard,
    onMutate,
    onSelectScope,
    onTabChange,
    onAsk,
    onOpenSession,
    paneCtxValue,
    mountIdRef,
    refetchRef
  }
}

// ── Companion pill shown inside composer.top ONLY when sidecar is closed ──
export function SwarmCompanionPill({ ctx, controller = null }) {
  const hostT = usePluginI18n(ID)
  const localeState = useCockpitLocale(ctx)
  const dir = localeState.dir
  const locale = localeState.locale || 'en'
  const t = makeCockpitTranslator(hostT, locale, localeState.override)
  const composerSess = (typeof useComposerSession === 'function' ? useComposerSession() : null) || {}
  const viewer = composerSess.sessionId || ''
  const storedSid = composerSess.storedSessionId || ''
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
    refetchInterval: false,
    refetchOnWindowFocus: false,
    staleTime: 15000,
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
      if (isOpenSignal && controller && typeof controller.notifyRoomAvailable === 'function') {
        controller.notifyRoomAvailable()
      }
      if (typeof refetchProbeRef.current === 'function') refetchProbeRef.current()
    },
    [controller]
  )

  const handlePushPatch = useCallback(
    msg => {
      if (!msg || typeof msg !== 'object') return
      if (msg.type === 'hello') {
        const payload = msg.state
        if (payload && payload.ok === true) {
          setLiveRoomData(prev => reconcileStateData(prev, payload))
          if (!(payload.status || {}).closed && controller && typeof controller.notifyRoomAvailable === 'function') {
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
            if (!(merged.status || {}).closed && controller && typeof controller.notifyRoomAvailable === 'function') {
              controller.notifyRoomAvailable()
            }
            return merged
          }
          const raw = msg.data || msg.patch
          if (raw && raw.ok === true && !prev) {
            if (!(raw.status || {}).closed && controller && typeof controller.notifyRoomAvailable === 'function') {
              controller.notifyRoomAvailable()
            }
            return raw
          }
          if (typeof refetchProbeRef.current === 'function') refetchProbeRef.current()
          return prev
        })
      }
    },
    [controller]
  )

  const handleScopeReopened = useCallback(() => {
    if (controller && typeof controller.notifyRoomAvailable === 'function') controller.notifyRoomAvailable()
    if (typeof refetchProbeRef.current === 'function') refetchProbeRef.current()
  }, [controller])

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
  const hasRoom = Boolean(
    viewer &&
      ((knownSummary && knownSummary.open) ||
        (knownStatus && knownStatus.open) ||
        (pData && !(pData.status || {}).closed))
  )

  // INV-B4: auto-open sidecar once an active room actually appears (unless user explicitly closed it).
  useEffect(() => {
    if (!hasRoom || !controller) return
    if (typeof controller.notifyRoomAvailable === 'function') controller.notifyRoomAvailable()
  }, [hasRoom, controller])

  if (!hasRoom) return null

  const reopen = () => {
    if (controller && typeof controller.openSidecar === 'function') controller.openSidecar()
    else writeSidecarOpen(true)
  }

  return jsxs('button', {
    type: 'button',
    className: 'hsw-band hsw-companion-pill',
    dir,
    lang: locale,
    'data-hsw-companion': 'sidecar',
    'data-hsw-placement': 'sidecar',
    'aria-label': `${t('band.title')} · ${t('band.active', active, total)} · ${t('placement.openInSidecar')}`,
    onClick: reopen,
    children: [
      jsx(StatusDot, { tone: active > 0 ? 'good' : 'muted', className: 'hsw-band-dot', 'aria-hidden': 'true' }, 'dot'),
      jsx('span', { className: 'hsw-band-title', children: t('band.title') }, 'ti'),
      jsx('span', { className: 'hsw-mono hsw-band-count', children: total > 0 ? t('band.active', active, total) : t('band.open') }, 'cnt'),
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
        }, 'empty')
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
        t,
        children: jsx(Panel, {
          t,
          ctx,
          viewer,
          scopeId: s.scopeId,
          data: s.data,
          ui: s.ui,
          uiKey,
          tab: s.tab,
          height: 0,
          wsLive: s.events.live,
          selectedMember: s.selectedMember,
          onSelectMember: s.setSelectedMember,
          onTab: s.onTabChange,
          onSelectScope: s.onSelectScope,
          onClose: handleClose,
          onAsk: s.onAsk,
          onOpenSession: s.onOpenSession,
          onMutate: s.onMutate,
          onLoadOlderBoard: s.loadOlderBoard,
          telemetry: s.tele,
          storedSession: storedSessionId,
          surface,
          dir,
          locale,
          onRefresh: () => {
            if (typeof s.refetchRef.current === 'function') s.refetchRef.current()
          }
        })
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
  const hasRoom = Boolean(active && viewer && s.data)
  const desiredClearance = hasRoom && !expanded ? CHAT_OVERLAY_COLLAPSED_CLEARANCE : 0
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
  if (!s.data) {
    if (isNoRoomQuery(s.query)) return null
    return null
  }

  const vw = Math.max(240, Number(overlay && overlay.width) || 640)
  const vh = Math.max(240, Number(overlay && overlay.height) || 640)
  const comp = (overlay && overlay.composer) || { left: 16, top: vh - 96, width: vw - 32 }
  const compLeft = Math.max(8, Number(comp.left) || 16)
  const compTop = Math.max(120, Math.min(vh - 48, Number(comp.top) || vh - 96))
  const compWidth = Math.max(220, Math.min(vw - compLeft - 8, Number(comp.width) || vw - 32))
  const bottomOffset = Math.max(8, vh - compTop + 8)
  const maxPanelH = Math.max(240, Math.min(compTop - 16, Math.round(vh * 0.72)))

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
      style: {
        position: 'absolute',
        left: `${compLeft}px`,
        bottom: `${bottomOffset}px`,
        width: `${compWidth}px`,
        maxWidth: 'calc(100% - 16px)',
        pointerEvents: 'auto',
        zIndex: 20
      },
      children: [
        expanded
          ? jsx(
              SwarmSection,
              {
                id: 'cockpit-chat-overlay',
                label: t('v20.settingsTitle'),
                resetKey: `chat|${uiKey}|${s.scopeId}`,
                t,
                children: jsx('div', {
                  style: { maxHeight: `${maxPanelH}px`, display: 'flex', flexDirection: 'column', minHeight: 0 },
                  children: jsx(Panel, {
                    t,
                    ctx,
                    viewer,
                    scopeId: s.scopeId,
                    data: s.data,
                    ui: s.ui,
                    uiKey,
                    tab: s.tab,
                    height: Math.min(s.height || DEFAULT_H, maxPanelH),
                    wsLive: s.events.live,
                    selectedMember: s.selectedMember,
                    onSelectMember: s.setSelectedMember,
                    onTab: s.onTabChange,
                    onSelectScope: s.onSelectScope,
                    onClose,
                    onAsk: s.onAsk,
                    onOpenSession: s.onOpenSession,
                    onMutate: s.onMutate,
                    onLoadOlderBoard: s.loadOlderBoard,
                    telemetry: s.tele,
                    storedSession: storedSessionId,
                    surface,
                    dir,
                    locale,
                    onRefresh: () => {
                      if (typeof s.refetchRef.current === 'function') s.refetchRef.current()
                    }
                  })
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
  const t = usePluginI18n(ID)
  const placement = useActivePlacement()
  const focusedSid = useSafeAtomValue(host && host.state ? host.state.focusedSessionId : null)
  const focusedStored = useSafeAtomValue(host && host.state ? host.state.focusedStoredSessionId : null)
  const summaries = useSyncExternalStore($statusBarSummary.subscribe, $statusBarSummary.get, $statusBarSummary.get)
  const entry =
    (focusedStored && summaries && summaries[focusedStored]) ||
    (focusedSid && summaries && summaries[focusedSid]) ||
    null
  if (!entry || !entry.open) return null
  const key = focusedStored || focusedSid
  const parts = [`${entry.active}/${entry.total}`]
  if (entry.epoch > 0) parts.push(`E${entry.epoch}`)
  if (entry.cachePct > 0) {
    const cLbl = t('statusBar.cachePct', entry.cachePct)
    parts.push(cLbl && cLbl !== 'statusBar.cachePct' ? cLbl : `${entry.cachePct}% cache`)
  }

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
    title: t('cmd.toggle'),
    onClick,
    children: [
      jsx('span', { className: 'hsw-dot-pulse', 'aria-hidden': 'true' }, 'd'),
      jsx('span', { children: `Swarm · ${parts.join(' · ')}` }, 'txt')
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
    if (paneDisposer || getCurrentSidecarOpen()) closeSidecar()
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

  return controller
}

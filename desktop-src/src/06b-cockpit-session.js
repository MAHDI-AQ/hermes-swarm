// ── Unified Cockpit Session Data & Panel Prop Builder ──
//
// Single canonical source of truth for all three cockpit placements:
//   - Composer (`SwarmSurface` in 11-panel.js)
//   - Sidecar (`SwarmSidecarSurface` in 13a-placement.js)
//   - In-Chat Overlay (`SwarmChatOverlayInner` in 13a-placement.js)
//
// Owns query keys, WS/SSE event wiring, state reconciliation, pagination,
// `$swarmStatus` / `$statusBarSummary` publishing, and `buildPanelProps()`.

function deriveStatusBarPauseState(data, open) {
  const stObj = data && data.status && typeof data.status === 'object' ? data.status : {}
  const actScope = data && data.active_scope && typeof data.active_scope === 'object' ? data.active_scope : {}
  const lSpec =
    (actScope.loop_spec && typeof actScope.loop_spec === 'object' ? actScope.loop_spec : null) ||
    (data && data.loop_spec && typeof data.loop_spec === 'object' ? data.loop_spec : {})
  const psObj =
    (stObj.pause_summary && typeof stObj.pause_summary === 'object' ? stObj.pause_summary : null) ||
    (actScope.pause_summary && typeof actScope.pause_summary === 'object' ? actScope.pause_summary : null) ||
    (data && data.pause_summary && typeof data.pause_summary === 'object' ? data.pause_summary : null)
  const paused = Boolean(
    stObj.suspended ||
      stObj.budget_frozen ||
      lSpec.suspended ||
      String(stObj.run_status || '').toLowerCase() === 'paused' ||
      (psObj && (psObj.paused === true || (psObj.kind && psObj.kind !== 'none' && psObj.kind !== 'running')))
  )
  const runStatus = String(stObj.run_status || (paused ? 'paused' : open ? 'running' : 'closed')).toLowerCase()
  return { paused, runStatus }
}

/**
 * Shared reactive session data hook consumed by Composer, Sidecar, and Chat Overlay.
 * Ensures identical query keys, WS lease behavior, reconciler, pagination, and StatusBar publishing.
 */
function useCockpitSessionData({ ctx, viewer, storedSessionId = '', uiKey = '', expanded = false }) {
  const standaloneCfg = useMemo(() => (typeof readStandaloneConfig === 'function' ? readStandaloneConfig() : {}), [])
  const ui = useValue($ui)
  const rawTab = uiKey ? uiAt(ui, uiKey, 'tab') : undefined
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
            setPushedState(prev => ({ key: scopeKey, data: reconcileStateData(prev && prev.key === scopeKey ? prev.data : null, nextSt), ts: Date.now() }))
          }
        }
        if (msg.telemetry && msg.telemetry.ok) {
          if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
            SdkQueryClient.setQueryData(teleKey, msg.telemetry)
          }
          setPushedTele({ key: scopeKey, data: msg.telemetry, ts: Date.now() })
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
            setPushedState({ key: scopeKey, data: merged, ts: Date.now() })
          }
        } else if (typeof refetchRef.current === 'function') {
          refetchRef.current()
        }
        if (msg.telemetry && msg.telemetry.ok) {
          if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
            SdkQueryClient.setQueryData(teleKey, msg.telemetry)
          }
          setPushedTele({ key: scopeKey, data: msg.telemetry, ts: Date.now() })
        }
      }
    },
    [viewer, storedSessionId, scopeId, scopeKey]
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
      const needsToolSync = !mergedOk ? newHead > prevHead : hasHiddenToolRow
      if (needsToolSync) {
        notifyLaneSync(memberSid)
        if (sid !== memberSid) notifyLaneSync(sid)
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
  const rawQueryData = !query.isPlaceholderData && query.data && query.data.ok === true ? query.data : null
  const queryUpdatedAt = Number(query.dataUpdatedAt) || 0
  const usePushedState =
    pushedState &&
    pushedState.key === scopeKey &&
    pushedState.data &&
    pushedState.data.ok === true &&
    (!rawQueryData || (events.live && (Number(pushedState.ts) || 0) >= queryUpdatedAt))
  const rawData = usePushedState ? pushedState.data : rawQueryData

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
      if (rev && prev.rev && rev === prev.rev && liveRev <= prev.liveRev) return prev.data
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
    const closed = Boolean(ok && (data.status || {}).closed)
    const hasRoom = Boolean(ok)
    const cur = $swarmStatus.get()
    const keys = [viewer, storedSessionId].filter(Boolean)
    let changed = false
    const next = { ...cur }
    for (const k of keys) {
      const prev = cur[k]
      if (!prev || prev.known !== true || prev.open !== open || prev.hasRoom !== hasRoom || prev.closed !== closed) {
        next[k] = { known: true, open, hasRoom, closed }
        changed = true
      }
    }
    if (changed) $swarmStatus.set(next)
  }, [viewer, storedSessionId, data, query.data])

  const telemetry = useTelemetry(ctx, viewer, scopeId, Boolean(data), events.live, storedSessionId)
  const teleQueryData = telemetry.data && telemetry.data.ok === true ? telemetry.data : null
  const teleUpdatedAt = Number(telemetry.dataUpdatedAt) || 0
  const usePushedTele =
    pushedTele &&
    pushedTele.key === scopeKey &&
    pushedTele.data &&
    pushedTele.data.ok === true &&
    (!teleQueryData || (events.live && (Number(pushedTele.ts) || 0) >= teleUpdatedAt))
  const tele = usePushedTele ? pushedTele.data : teleQueryData

  refetchRef.current = () => {
    if (!events.live && typeof retryTransportLease === 'function') retryTransportLease({ viewer, scopeId, storedSessionId })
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
      ov.cache_hit_pct !== undefined && ov.cache_hit_pct !== null
        ? Number(ov.cache_hit_pct)
        : tTotals.cacheHitRate !== undefined && tTotals.cacheHitRate !== null
          ? Number(tTotals.cacheHitRate) * 100
          : Number(tTotals.cache_pct || 0)
    const cachePct = Number.isFinite(rawCache) ? Math.round(rawCache) : 0
    const hasRoom = Boolean(data && data.ok === true)
    const closed = Boolean(hasRoom && (data.status || {}).closed)
    const open = Boolean(hasRoom && !closed)
    const { paused, runStatus } = deriveStatusBarPauseState(data, open)
    const cur = $statusBarSummary.get() || {}
    const nextEntry = {
      open,
      hasRoom,
      closed,
      active: Number(counts.active) || 0,
      total: Number(counts.members) || 0,
      epoch: camp ? Number(camp.current_epoch) || 0 : 0,
      cachePct,
      paused,
      runStatus
    }
    const keys = [viewer, storedSessionId].filter(Boolean)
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
    const mappedMotion = rawMotion === 'reduced' ? 'lite' : rawMotion
    const mascotMotion = mappedMotion === 'off' || mappedMotion === 'minimal' || mappedMotion === 'lite' ? mappedMotion : 'smooth'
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

/**
 * Single canonical prop builder for `<Panel>` so Composer, Sidecar, and Chat Overlay
 * never silently drop `offline`, `onToggleLocale`, `onRefresh`, or direction metadata.
 */
function buildPanelProps(s, { t, ctx, viewer, storedSessionId = '', uiKey, height, surface, dir, locale, localeState, onClose }) {
  return {
    t,
    ctx,
    viewer,
    scopeId: s.scopeId,
    data: s.data,
    ui: s.ui,
    uiKey,
    tab: s.tab,
    height,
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
    offline: Boolean(s.query && s.query.isError),
    onToggleLocale: localeState ? localeState.toggleLocale : null,
    onRefresh: () => {
      if (typeof s.refetchRef.current === 'function') s.refetchRef.current()
    }
  }
}

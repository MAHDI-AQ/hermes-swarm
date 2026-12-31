// ── data hooks & ref-counted transport lease (+250ms grace timer, REST polling + ctx.onEvent) ──

const WS_LEASE_GRACE_MS = 250
const _wsLeases = new Map()

function makeTransportLeaseKey({ viewer = '', scopeId = 'all', storedSessionId = '' } = {}) {
  const v = String(viewer || '').trim()
  const sc = String(scopeId || 'all').trim() || 'all'
  const st = String(storedSessionId || '').trim()
  return `${v}|${sc}|${st && st !== v ? st : ''}`
}

// Pure REST transport: state/telemetry/lane data always flows through useQuery polling
// (document.hidden-aware). Live push is optional and rides the host's ctx.onEvent pump
// (14-index.js), never a socket or server-sent stream, so the plugin stays isolation-host ready.
let _liveEventSeen = false
export function noteLiveEventSeen() {
  if (_liveEventSeen) return
  _liveEventSeen = true
  for (const entry of _wsLeases.values()) entry.markLive()
}

function createTransportLeaseEntry(ctx, key, { viewer, storedSessionId }) {
  const listeners = new Set()
  let closed = false
  let transport = _liveEventSeen ? 'live' : 'poll'
  let live = _liveEventSeen
  let graceTimer = null

  const emit = payload => {
    for (const fn of listeners) {
      try {
        fn({ ...payload, live, transport })
      } catch (err) {
        console.warn('[hermes-swarm] transport listener failed:', err)
      }
    }
  }

  const setStatus = (nextLive, nextTransport) => {
    const norm = normalizeTransport(nextTransport)
    live = Boolean(nextLive)
    transport = norm
    if (_wsLeases.size <= 1) {
      if ($transport.get() !== norm) $transport.set(norm)
    } else {
      const readAtom = a => (a && typeof a.get === 'function' ? String(a.get() || '').trim() : String(a || '').trim())
      const hs = typeof host !== 'undefined' && host && host.state ? host.state : null
      const fStored = hs ? readAtom(hs.focusedStoredSessionId) : ''
      const fSid = hs ? readAtom(hs.focusedSessionId) : ''
      const matchesFocused =
        (fStored && (fStored === viewer || fStored === storedSessionId)) ||
        (fSid && (fSid === viewer || fSid === storedSessionId))
      if (matchesFocused && $transport.get() !== norm) $transport.set(norm)
    }
    emit({ kind: 'status' })
  }

  const teardown = () => {
    if (closed) return
    closed = true
    if (graceTimer) {
      clearTimeout(graceTimer)
      graceTimer = null
    }
    if (_wsLeases.get(key) === entry) _wsLeases.delete(key)
  }

  const entry = {
    key,
    listeners,
    addListener: fn => {
      if (graceTimer) {
        clearTimeout(graceTimer)
        graceTimer = null
      }
      if (typeof fn === 'function') {
        listeners.add(fn)
        try {
          fn({ kind: 'status', live, transport })
        } catch (err) {
          console.warn('[hermes-swarm] lease replay listener failed:', err)
        }
      }
    },
    removeListener: fn => {
      if (fn) listeners.delete(fn)
      if (listeners.size === 0 && !graceTimer && !closed) {
        graceTimer = setTimeout(() => {
          graceTimer = null
          if (listeners.size === 0) teardown()
        }, WS_LEASE_GRACE_MS)
      }
    },
    markLive: () => {
      if (!closed && transport !== 'live') setStatus(true, 'live')
    },
    retry: () => {
      if (!closed) emit({ kind: 'msg', msg: null })
    },
    teardown
  }
  if (!closed && ($transport.get() !== transport) && _wsLeases.size === 0) $transport.set(transport)
  return entry
}

export function acquireTransportLease(ctx, { viewer, scopeId = 'all', storedSessionId = '' } = {}, listener = null) {
  const key = makeTransportLeaseKey({ viewer, scopeId, storedSessionId })
  let entry = _wsLeases.get(key)
  if (!entry) {
    entry = createTransportLeaseEntry(ctx, key, { viewer: String(viewer || ''), scopeId: String(scopeId || 'all'), storedSessionId: String(storedSessionId || '') })
    _wsLeases.set(key, entry)
  }
  entry.addListener(listener)
  let released = false
  return () => {
    if (released) return
    released = true
    entry.removeListener(listener)
  }
}

function releaseTransportLease(keyOrOpts, listener = null) {
  const key = typeof keyOrOpts === 'string' ? keyOrOpts : makeTransportLeaseKey(keyOrOpts || {})
  const entry = _wsLeases.get(key)
  if (entry) entry.removeListener(listener)
}

function retryTransportLease(keyOrOpts) {
  const key = typeof keyOrOpts === 'string' ? keyOrOpts : makeTransportLeaseKey(keyOrOpts || {})
  const entry = _wsLeases.get(key)
  if (entry && typeof entry.retry === 'function') entry.retry()
}

export function getTransportLeaseStats() {
  let totalRefs = 0
  for (const entry of _wsLeases.values()) totalRefs += entry.listeners.size
  return { activeLeases: _wsLeases.size, totalRefs }
}

function useSwarmEvents(ctx, viewer, alive, onHint, { scopeId = 'all', storedSessionId = '', mountId = '', rootSwarmId = '', scopeIds = null, onPushPatch = null, onLaneDelta = null, onScopeReopened = null } = {}) {
  const [live, setLive] = useState(false)
  const [transport, setTransport] = useState(() => $transport.get() || 'poll')
  const onHintRef = useRef(onHint)
  const onPatchRef = useRef(onPushPatch)
  const onLaneRef = useRef(onLaneDelta)
  const onReopenRef = useRef(onScopeReopened)
  const bindingRef = useRef({ viewer: '', storedSessionId: '', rootSwarmId: '', scopeIds: null })
  onHintRef.current = onHint
  onPatchRef.current = onPushPatch
  onLaneRef.current = onLaneDelta
  onReopenRef.current = onScopeReopened
  bindingRef.current = { viewer: String(viewer || ''), storedSessionId: String(storedSessionId || ''), rootSwarmId: String(rootSwarmId || ''), scopeIds }

  useEffect(() => {
    if (!alive || !viewer || !ctx?.rest) {
      setLive(false)
      setTransport('poll')
      return undefined
    }
    let closed = false
    let fallbackTimer = null

    const releaseLease = acquireTransportLease(ctx, { viewer, scopeId, storedSessionId }, ev => {
      if (closed || !ev) return
      if (ev.kind === 'status') {
        setLive(Boolean(ev.live))
        setTransport(normalizeTransport(ev.transport))
        return
      }
      const msg = ev.msg
      if (!msg || typeof msg !== 'object') {
        if (onHintRef.current) onHintRef.current(null)
        return
      }
      if (msg.type === 'hello' || msg.type === 'patch') {
        if (onPatchRef.current) onPatchRef.current(msg)
        return
      }
      if (msg.type === 'activity.update' || msg.type === 'activity.clear') {
        const actPayload = msg.payload && typeof msg.payload === 'object' ? msg.payload : msg
        const liveBinding = (mountId && mountedSessions.get(mountId)) || bindingRef.current
        if (payloadMatchesBinding(liveBinding, msg.type, actPayload, { isStream: true })) {
          applyLiveActivityEvent(msg.type, actPayload)
        }
        return
      }
      if (msg.type === 'lane_delta') {
        const liveBinding = (mountId && mountedSessions.get(mountId)) || bindingRef.current
        if (!payloadMatchesBinding(liveBinding, msg.type, msg, { isStream: true })) return
        if (msg.session_id) {
          setLiveStreamSnapshot(msg.session_id, msg.live_stream || null, Number(msg.ts) || 0)
        }
        if (onLaneRef.current) onLaneRef.current(msg)
        return
      }
      if (isScopeReopenEvent(msg.type) || isScopeReopenEvent(msg.event)) {
        if (onReopenRef.current) onReopenRef.current(msg.payload && typeof msg.payload === 'object' ? msg.payload : msg)
        if (onHintRef.current) onHintRef.current({ ...msg, forceRefresh: true })
        return
      }
      if (onHintRef.current) onHintRef.current(msg)
    })

    const handler = (evtName, payload) => {
      if (closed) return
      const liveBinding = (mountId && mountedSessions.get(mountId)) || bindingRef.current
      if (!payloadMatchesBinding(liveBinding, evtName, payload, { isStream: false })) return
      const isLifecycle = isScopeLifecycleEvent(evtName)
      const isReopen = isScopeReopenEvent(evtName)
      if (isReopen) {
        setLive(true)
        if (onReopenRef.current) onReopenRef.current(payload)
        if (fallbackTimer) {
          clearTimeout(fallbackTimer)
          fallbackTimer = null
        }
        if (onHintRef.current) onHintRef.current({ type: 'scope_reopened', forceRefresh: true, scope_id: (payload && payload.scope_id) || '' })
        return
      }
      if (fallbackTimer) return
      fallbackTimer = setTimeout(() => {
        fallbackTimer = null
        if (!closed && onHintRef.current) onHintRef.current(isLifecycle ? { type: evtName, forceRefresh: true } : null)
      }, 120)
    }
    boardFallbackListeners.add(handler)

    return () => {
      closed = true
      boardFallbackListeners.delete(handler)
      if (fallbackTimer) {
        clearTimeout(fallbackTimer)
        fallbackTimer = null
      }
      releaseLease()
    }
  }, [ctx, viewer, alive, scopeId, storedSessionId])

  return { live, transport }
}

const stateQueryKey = (viewer, scopeId = '', storedSessionId = '') => [
  ID,
  'state',
  viewer,
  scopeId || '',
  storedSessionId || ''
]

const telemetryQueryKey = (viewer, scopeId = '', storedSessionId = '') => [
  ID,
  'telemetry',
  viewer,
  scopeId || '',
  storedSessionId || ''
]

function useSwarm(ctx, viewer, scopeId, expanded, streaming = false, storedSessionId = '') {
  const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
  const storedParam = storedSessionQueryParam(viewer, storedSessionId)
  return useQuery({
    queryKey: stateQueryKey(viewer, scopeId, storedSessionId),
    queryFn: () => ctx.rest(`/state?viewer=${encodeURIComponent(viewer)}${scopeParam}${storedParam}&board_limit=100`),
    enabled: Boolean(viewer),
    refetchInterval: () =>
      typeof document !== 'undefined' && document.hidden
        ? false
        : streaming
          ? STATE_ACTIVE_MS
          : expanded
            ? STATE_MS
            : STATE_SLOW_MS,
    refetchOnWindowFocus: !streaming,
    staleTime: streaming ? 10000 : 1500,
    retry: 0,
    placeholderData: (prev, prevQuery) =>
      prevQuery &&
      prevQuery.queryKey[2] === viewer &&
      prevQuery.queryKey[3] === (scopeId || '') &&
      prevQuery.queryKey[4] === (storedSessionId || '')
        ? prev
        : undefined
  })
}

function useTelemetry(ctx, viewer, scopeId, enabled, streaming = false, storedSessionId = '') {
  const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
  const storedParam = storedSessionQueryParam(viewer, storedSessionId)
  return useQuery({
    queryKey: telemetryQueryKey(viewer, scopeId, storedSessionId),
    queryFn: () => ctx.rest(`/telemetry?viewer=${encodeURIComponent(viewer)}${scopeParam}${storedParam}`),
    enabled: Boolean(viewer && enabled),
    refetchInterval: () =>
      typeof document !== 'undefined' && document.hidden ? false : streaming ? TELEMETRY_STREAM_MS : 15000,
    refetchOnWindowFocus: !streaming,
    staleTime: 8000,
    retry: 0
  })
}

const laneCacheKey = (viewer, member, scopeId = '', storedSessionId = '') => {
  const effStored = resolveStoredSessionForViewer(viewer, storedSessionId)
  return `${viewer || ''}|${member || ''}|${scopeId || ''}|${effStored || ''}`
}

const laneQueryKey = (viewer, member, scopeId = '', storedSessionId = '') => {
  const effStored = resolveStoredSessionForViewer(viewer, storedSessionId)
  return [ID, 'lane', viewer, member, scopeId || '', effStored || '']
}

function useLane(ctx, viewer, member, effectiveScopeId, tipSessionId, enabled, streaming = false, storedSessionId = '') {
  const scopeParam = effectiveScopeId ? `&scope_id=${encodeURIComponent(effectiveScopeId)}` : ''
  const effStored = resolveStoredSessionForViewer(viewer, storedSessionId)
  const storedParam = storedSessionQueryParam(viewer, effStored)
  const cacheKey = laneCacheKey(viewer, member, effectiveScopeId, effStored)
  const qKey = laneQueryKey(viewer, member, effectiveScopeId, effStored)
  const [loadingOlder, setLoadingOlder] = useState(false)
  const [pageOverride, setPageOverride] = useState({ key: '', data: null })
  const activeKeyRef = useRef(cacheKey)
  activeKeyRef.current = cacheKey

  useEffect(() => {
    setLoadingOlder(false)
  }, [cacheKey])

  const query = useQuery({
    queryKey: qKey,
    queryFn: async () => {
      const cached = txCacheByKey.get(cacheKey)
      const afterId = cached && cached.ok && Number(cached.head) > 0 ? Number(cached.head) : 0
      const afterParam = afterId > 0 ? `&after=${afterId}` : ''
      const res = await ctx.rest(
        `/transcript?viewer=${encodeURIComponent(viewer)}&member=${encodeURIComponent(member)}${scopeParam}${storedParam}&limit=${FEED_LIMIT}${afterParam}&include_tools=true`
      )
      return mergeTranscriptData(cached, res, cacheKey, { isIncremental: afterId > 0 })
    },
    enabled: Boolean(enabled && viewer && member),
    refetchInterval: () =>
      typeof document !== 'undefined' && document.hidden ? false : streaming ? LANE_LIVE_MS : LANE_MS,
    refetchOnWindowFocus: !streaming,
    staleTime: streaming ? 8000 : 4000,
    retry: 0
  })

  const refetchRef = useRef(null)
  refetchRef.current = query && typeof query.refetch === 'function' ? query.refetch : null

  useEffect(() => {
    if (!enabled || !member) return undefined
    let timer = null
    const trigger = () => {
      if (timer) return
      timer = setTimeout(() => {
        timer = null
        if (refetchRef.current) refetchRef.current()
      }, 120)
    }
    addLaneSyncListener(member, trigger)
    if (tipSessionId && tipSessionId !== member) addLaneSyncListener(tipSessionId, trigger)
    return () => {
      if (timer) clearTimeout(timer)
      removeLaneSyncListener(member, trigger)
      if (tipSessionId && tipSessionId !== member) removeLaneSyncListener(tipSessionId, trigger)
    }
  }, [enabled, member, tipSessionId])

  const cachedCur = txCacheByKey.get(cacheKey)
  const qItems = query.data && Array.isArray(query.data.items) ? query.data.items : []
  const oData = pageOverride.key === cacheKey ? pageOverride.data : cachedCur && cachedCur.ok ? cachedCur : null
  const oItems = oData && Array.isArray(oData.items) ? oData.items : []
  const effData = oItems.length > qItems.length || (!qItems.length && oData) ? oData : query.data

  const loadOlder = useCallback(async () => {
    if (loadingOlder || !viewer || !member) return null
    const cur = txCacheByKey.get(cacheKey) || effData
    if (!cur || cur.has_more_older === false) return null
    const items = Array.isArray(cur.items) ? cur.items : []
    const oldestId = Number(cur.oldest_id || (items[0] && items[0].id)) || 0
    if (!oldestId) return null
    const reqKey = cacheKey
    setLoadingOlder(true)
    try {
      const res = await ctx.rest(
        `/transcript?viewer=${encodeURIComponent(viewer)}&member=${encodeURIComponent(member)}${scopeParam}${storedParam}&limit=${FEED_LIMIT}&before=${oldestId}&include_tools=true`
      )
      if (!res || res.ok === false || activeKeyRef.current !== reqKey) return res
      const latest = txCacheByKey.get(reqKey) || cur
      const merged = mergeTranscriptData(latest, res, reqKey, { isOlderPage: true })
      setPageOverride({ key: reqKey, data: merged })
      if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
        SdkQueryClient.setQueryData(qKey, merged)
      }
      return merged
    } finally {
      if (activeKeyRef.current === reqKey) setLoadingOlder(false)
    }
  }, [loadingOlder, viewer, member, cacheKey, effData, ctx, scopeParam, storedParam, qKey])

  const effQuery = useMemo(
    () => (effData !== query.data ? { ...query, data: effData } : query),
    [query, effData]
  )

  return { query: effQuery, cacheKey, qKey, loadOlder, loadingOlder }
}

// ── v0.40.0 parity: swarm run history, artifact inspector & dashboard /control channel ──

const _controlErrorMessage = res => {
  if (!res) return 'Control action failed'
  const d = res.detail || res.error || res.message
  return typeof d === 'string' && d.trim() ? d.trim() : 'Control action failed'
}

export async function controlSwarmRun(ctx, action, { runId = '', sessionId = '', extra = null } = {}) {
  if (!ctx || typeof ctx.rest !== 'function') {
    return { ok: false, status: 0, error: 'Dashboard REST client unavailable' }
  }
  const payload = { action, run_id: runId || undefined, session_id: sessionId || undefined }
  if (extra && typeof extra === 'object') {
    if (Array.isArray(extra.itemIds) && extra.itemIds.length > 0) payload.item_ids = extra.itemIds
    if (extra.note) payload.note = String(extra.note)
  }
  try {
    const res = await ctx.rest('/control', { method: 'POST', body: payload })
    const status = Number((res && (res.status || res.statusCode)) || 0)
    if (status >= 400 || (res && res.ok === false)) {
      return { ok: false, status: status || 400, error: _controlErrorMessage(res), data: res }
    }
    return { ok: true, status: status || 200, data: res }
  } catch (err) {
    return { ok: false, status: Number((err && (err.status || err.statusCode)) || 0), error: _controlErrorMessage(err) }
  }
}

export async function fetchSwarmRuns(ctx, limit = 15, sessionId = '') {
  if (!ctx || typeof ctx.rest !== 'function') return []
  const qs = [`limit=${encodeURIComponent(String(limit))}`]
  if (sessionId) qs.push(`session_id=${encodeURIComponent(sessionId)}`)
  try {
    const res = await ctx.rest(`/runs?${qs.join('&')}`)
    return res && Array.isArray(res.runs) ? res.runs : []
  } catch {
    return []
  }
}

export async function fetchSwarmArtifact(ctx, runId, kind = 'handover', workerId = '') {
  if (!ctx || typeof ctx.rest !== 'function' || !runId) return null
  const qs = [`run_id=${encodeURIComponent(runId)}`, `kind=${encodeURIComponent(kind)}`]
  if (workerId) qs.push(`worker_id=${encodeURIComponent(workerId)}`)
  try {
    const res = await ctx.rest(`/artifact?${qs.join('&')}`)
    return res && res.ok ? res : null
  } catch {
    return null
  }
}


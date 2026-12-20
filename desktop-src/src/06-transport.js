// ── data hooks & ref-counted WS transport lease (+250ms grace timer) ───────

const WS_LEASE_GRACE_MS = 250
const _wsLeases = new Map()

function makeTransportLeaseKey({ viewer = '', scopeId = 'all', storedSessionId = '' } = {}) {
  const v = String(viewer || '').trim()
  const sc = String(scopeId || 'all').trim() || 'all'
  const st = String(storedSessionId || '').trim()
  return `${v}|${sc}|${st && st !== v ? st : ''}`
}

function resolveGatewayHttpBase(ctx) {
  const cands = [
    ctx && ctx.gatewayUrl,
    ctx && ctx.apiBaseUrl,
    ctx && ctx.restBaseUrl,
    typeof host !== 'undefined' && host && host.gatewayUrl,
    typeof host !== 'undefined' && host && host.apiUrl,
    typeof window !== 'undefined' && window.__HERMES_GATEWAY_URL__,
    typeof window !== 'undefined' && window.__HERMES_API_BASE__
  ]
  for (const cand of cands) {
    const s = String(cand || '').trim()
    if (/^https?:\/\/[^/\s]+/i.test(s)) return s.replace(/\/+$/, '')
  }
  if (typeof window !== 'undefined' && /^https?:$/i.test(String((window.location && window.location.protocol) || ''))) {
    return ''
  }
  return null
}

function createTransportLeaseEntry(ctx, key, { viewer, scopeId, storedSessionId }) {
  const listeners = new Set()
  const storedParam = storedSessionQueryParam(viewer, storedSessionId)
  const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
  let closed = false
  let wsOpened = false
  let wsFrameSeen = false
  let wsFailCount = 0
  let roomReady = false
  let transport = 'poll'
  let live = false
  let lastHello = null
  let fallbackProbe = null
  let fallbackPollTimer = null
  let stream = null
  let disposeSocket = null
  let graceTimer = null

  const emitStatus = () => {
    for (const fn of listeners) {
      try {
        fn({ kind: 'status', live, transport })
      } catch {
        /* isolate subscriber */
      }
    }
  }

  const emitMsg = msg => {
    for (const fn of listeners) {
      try {
        fn({ kind: 'msg', msg, live, transport })
      } catch {
        /* isolate subscriber */
      }
    }
  }

  const setStatus = (nextLive, nextTransport) => {
    const norm = nextTransport !== undefined ? normalizeTransport(nextTransport) : transport
    live = Boolean(nextLive)
    transport = norm
    if ($transport.get() !== norm) $transport.set(norm)
    emitStatus()
  }

  const closeStreamOnly = () => {
    if (stream) {
      try {
        stream.close()
      } catch {
        /* already gone */
      }
      stream = null
    }
  }

  const closeFallbackSse = () => {
    if (fallbackProbe) {
      clearTimeout(fallbackProbe)
      fallbackProbe = null
    }
    if (fallbackPollTimer) {
      clearInterval(fallbackPollTimer)
      fallbackPollTimer = null
    }
    closeStreamOnly()
  }

  const startHttpPollFallback = () => {
    if (closed || fallbackPollTimer || wsFrameSeen) return
    setStatus(false, 'poll')
    emitMsg(null)
    fallbackPollTimer = setInterval(() => {
      if (!closed && !wsFrameSeen) emitMsg(null)
    }, 3500)
  }

  const startFallbackSse = () => {
    if (closed || stream) return
    const gwBase = resolveGatewayHttpBase(ctx)
    if (typeof EventSource === 'undefined' || gwBase === null) {
      startHttpPollFallback()
      return
    }
    try {
      stream = new EventSource(`${gwBase}/api/plugins/${ID}${EVENTS_PATH}?viewer=${encodeURIComponent(viewer)}${scopeParam}${storedParam}`)
      const bump = ev => {
        if (closed || wsFrameSeen) return
        let parsed = null
        if (ev && typeof ev.data === 'string' && ev.data) {
          try {
            parsed = JSON.parse(ev.data)
          } catch {
            parsed = null
          }
        }
        setStatus(true, 'sse')
        emitMsg(parsed)
      }
      stream.onopen = () => {
        if (!closed && !wsFrameSeen) setStatus(true, 'sse')
      }
      stream.onmessage = bump
      if (typeof stream.addEventListener === 'function') stream.addEventListener('state', bump)
      stream.onerror = () => {
        closeStreamOnly()
        if (!closed && !wsFrameSeen) {
          setStatus(false, 'poll')
          startHttpPollFallback()
        }
      }
    } catch {
      closeStreamOnly()
      if (!wsFrameSeen) {
        setStatus(false, 'poll')
        startHttpPollFallback()
      }
    }
  }

  const teardown = () => {
    if (closed) return
    closed = true
    if (graceTimer) {
      clearTimeout(graceTimer)
      graceTimer = null
    }
    closeFallbackSse()
    if (typeof disposeSocket === 'function') {
      try {
        disposeSocket()
      } catch {
        /* already gone */
      }
      disposeSocket = null
    }
    if (_wsLeases.get(key) === entry) _wsLeases.delete(key)
  }

  const start = () => {
    if (ctx && typeof ctx.socket === 'function') {
      fallbackProbe = setTimeout(() => {
        if (!closed && !wsFrameSeen) startFallbackSse()
      }, WS_FALLBACK_PROBE_MS)

      try {
        disposeSocket = ctx.socket(`${WS_PATH}?viewer=${encodeURIComponent(viewer)}${scopeParam}${storedParam}`, msg => {
          if (closed || !msg || typeof msg !== 'object') return
          if (msg.type === 'error' || msg.type === 'close') {
            wsFailCount += 1
            roomReady = false
            setStatus(false, transport)
            if (!wsOpened || wsFailCount >= 5) {
              wsFrameSeen = false
              startFallbackSse()
            }
            if (wsFailCount >= 5 && typeof disposeSocket === 'function') {
              try {
                disposeSocket()
              } catch {
                /* already closed */
              }
              disposeSocket = null
            }
            return
          }
          wsFailCount = 0
          wsOpened = true
          wsFrameSeen = true
          closeFallbackSse()

          if (msg.type === 'ready') {
            roomReady = msg.ok !== false
            setStatus(roomReady, 'ws')
            return
          }
          if (msg.type === 'heartbeat' || msg.type === 'ping') {
            if (roomReady) setStatus(true, 'ws')
            return
          }
          if (msg.type === 'hello' || msg.type === 'patch') {
            const stOk = msg.state ? msg.state.ok !== false : true
            roomReady = stOk
            if (msg.type === 'hello') lastHello = msg
            setStatus(stOk, 'ws')
            emitMsg(msg)
            return
          }
          setStatus(true, 'ws')
          emitMsg(msg)
        })
      } catch {
        roomReady = false
        setStatus(false, 'poll')
        startFallbackSse()
      }
      return
    }
    startFallbackSse()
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
          if (lastHello && roomReady) fn({ kind: 'msg', msg: lastHello, live, transport })
        } catch {
          /* isolate subscriber */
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
    isStreamLive: () => Boolean(stream),
    isWsFrameSeen: () => wsFrameSeen,
    isRoomReady: () => roomReady,
    teardown
  }

  start()
  return entry
}

function acquireTransportLease(ctx, { viewer, scopeId = 'all', storedSessionId = '' } = {}, listener = null) {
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

function getTransportLeaseStats() {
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
    const leaseKey = makeTransportLeaseKey({ viewer, scopeId, storedSessionId })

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
        applyLiveActivityEvent(msg.type, msg.payload && typeof msg.payload === 'object' ? msg.payload : msg)
        return
      }
      if (msg.type === 'lane_delta') {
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
      const entry = _wsLeases.get(leaseKey)
      if (entry && entry.isRoomReady() && (entry.isStreamLive() || entry.isWsFrameSeen()) && !isLifecycle) return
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

function useSwarm(ctx, viewer, scopeId, expanded, streaming = false, storedSessionId = '') {
  const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
  const storedParam = storedSessionQueryParam(viewer, storedSessionId)
  return useQuery({
    queryKey: [ID, 'state', viewer, scopeId || ''],
    queryFn: () => ctx.rest(`/state?viewer=${encodeURIComponent(viewer)}${scopeParam}${storedParam}&board_limit=100`),
    enabled: Boolean(viewer),
    refetchInterval: () =>
      typeof document !== 'undefined' && document.hidden
        ? false
        : streaming
          ? STREAM_FALLBACK_MS
          : expanded
            ? STATE_MS
            : STATE_SLOW_MS,
    refetchOnWindowFocus: !streaming,
    staleTime: streaming ? 10000 : 1500,
    retry: 0,
    placeholderData: (prev, prevQuery) => (prevQuery && prevQuery.queryKey[2] === viewer ? prev : undefined)
  })
}

function useTelemetry(ctx, viewer, scopeId, enabled, streaming = false, storedSessionId = '') {
  const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
  const storedParam = storedSessionQueryParam(viewer, storedSessionId)
  return useQuery({
    queryKey: [ID, 'telemetry', viewer, scopeId || ''],
    queryFn: () => ctx.rest(`/telemetry?viewer=${encodeURIComponent(viewer)}${scopeParam}${storedParam}`),
    enabled: Boolean(viewer && enabled),
    refetchInterval: () =>
      typeof document !== 'undefined' && document.hidden ? false : streaming ? TELEMETRY_STREAM_MS : 15000,
    refetchOnWindowFocus: !streaming,
    staleTime: 8000,
    retry: 0
  })
}

function useLane(ctx, viewer, member, effectiveScopeId, tipSessionId, enabled, streaming = false, storedSessionId = '') {
  const scopeParam = effectiveScopeId ? `&scope_id=${encodeURIComponent(effectiveScopeId)}` : ''
  const storedParam = storedSessionQueryParam(viewer, resolveStoredSessionForViewer(viewer, storedSessionId))
  const cacheKey = `${viewer || ''}|${member || ''}|${effectiveScopeId || ''}`
  const qKey = [ID, 'lane', viewer, member, effectiveScopeId || '']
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

  useEffect(() => {
    if (!enabled || !member) return undefined
    let timer = null
    const trigger = () => {
      if (timer) return
      timer = setTimeout(() => {
        timer = null
        if (typeof query.refetch === 'function') query.refetch()
      }, 120)
    }
    laneSyncListeners.set(member, trigger)
    if (tipSessionId && tipSessionId !== member) laneSyncListeners.set(tipSessionId, trigger)
    return () => {
      if (timer) clearTimeout(timer)
      if (laneSyncListeners.get(member) === trigger) laneSyncListeners.delete(member)
      if (tipSessionId && laneSyncListeners.get(tipSessionId) === trigger) laneSyncListeners.delete(tipSessionId)
    }
  }, [enabled, member, tipSessionId, query])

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
  }, [loadingOlder, viewer, member, cacheKey, effData, ctx, scopeParam, qKey])

  const effQuery = useMemo(
    () => (effData !== query.data ? { ...query, data: effData } : query),
    [query, effData]
  )

  return { query: effQuery, cacheKey, qKey, loadOlder, loadingOlder }
}


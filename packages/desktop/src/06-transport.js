// ── data hooks ─────────────────────────────────────────────────────────────

function useSwarmEvents(ctx, viewer, alive, onHint, { scopeId = 'all', storedSessionId = '', mountId = '', rootSwarmId = '', scopeIds = null, onPushPatch = null, onLaneDelta = null, onScopeReopened = null } = {}) {
  const [live, setLive] = useState(false)
  const [transport, setTransport] = useState('poll')
  // Every channel transition goes through here so the shared $transport store (Band/Head badges)
  // can never drift from this hook's local state.
  const markTransport = mode => {
    const next = normalizeTransport(mode)
    setTransport(next)
    if ($transport.get() !== next) $transport.set(next)
  }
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
      markTransport('poll')
      return undefined
    }
    let closed = false
    let wsOpened = false
    let wsFrameSeen = false
    let wsFailCount = 0
    let roomReady = false
    let fallbackProbe = null
    let fallbackPollTimer = null
    let stream = null
    let fallbackTimer = null
    const storedParam = storedSessionQueryParam(viewer, storedSessionId)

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
      markTransport('poll')
      if (onHintRef.current) onHintRef.current(null)
      fallbackPollTimer = setInterval(() => {
        if (!closed && !wsFrameSeen && onHintRef.current) onHintRef.current(null)
      }, 3500)
    }

    const resolveGatewayHttpBase = () => {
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

    const startFallbackSse = () => {
      if (closed || stream) return
      const gwBase = resolveGatewayHttpBase()
      if (typeof EventSource === 'undefined' || gwBase === null) {
        startHttpPollFallback()
        return
      }
      try {
        const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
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
          setLive(true)
          markTransport('sse')
          if (onHintRef.current) onHintRef.current(parsed)
        }
        stream.onopen = () => {
          if (!closed && !wsFrameSeen) {
            setLive(true)
            markTransport('sse')
          }
        }
        stream.onmessage = bump
        if (typeof stream.addEventListener === 'function') stream.addEventListener('state', bump)
        stream.onerror = () => {
          closeStreamOnly()
          if (!closed && !wsFrameSeen) {
            setLive(false)
            markTransport('poll')
            startHttpPollFallback()
          }
        }
      } catch {
        closeStreamOnly()
        if (!wsFrameSeen) {
          setLive(false)
          markTransport('poll')
          startHttpPollFallback()
        }
      }
    }

    const unsubFallbackBoard = () => {
      const handler = (evtName, payload) => {
        if (closed) return
        const liveBinding = (mountId && mountedSessions.get(mountId)) || bindingRef.current
        if (!payloadMatchesBinding(liveBinding, evtName, payload, { isStream: false })) return
        const isLifecycle = isScopeLifecycleEvent(evtName)
        const isReopen = isScopeReopenEvent(evtName)
        if (isReopen) {
          roomReady = true
          setLive(true)
          if (onReopenRef.current) onReopenRef.current(payload)
          if (fallbackTimer) {
            clearTimeout(fallbackTimer)
            fallbackTimer = null
          }
          if (onHintRef.current) onHintRef.current({ type: 'scope_reopened', forceRefresh: true, scope_id: (payload && payload.scope_id) || '' })
          return
        }
        if (roomReady && stream && !isLifecycle) return
        if (roomReady && wsFrameSeen && !isLifecycle) return
        if (fallbackTimer) return
        fallbackTimer = setTimeout(() => {
          fallbackTimer = null
          if (!closed && onHintRef.current) onHintRef.current(isLifecycle ? { type: evtName, forceRefresh: true } : null)
        }, 120)
      }
      boardFallbackListeners.add(handler)
      return () => {
        boardFallbackListeners.delete(handler)
        if (fallbackTimer) {
          clearTimeout(fallbackTimer)
          fallbackTimer = null
        }
      }
    }
    const disposeFallbackEv = unsubFallbackBoard()

    if (typeof ctx.socket === 'function') {
      let dispose = null
      const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
      fallbackProbe = setTimeout(() => {
        if (!closed && !wsFrameSeen) startFallbackSse()
      }, WS_FALLBACK_PROBE_MS)

      try {
        dispose = ctx.socket(`${WS_PATH}?viewer=${encodeURIComponent(viewer)}${scopeParam}${storedParam}`, msg => {
          if (closed || !msg || typeof msg !== 'object') return
          if (msg.type === 'error' || msg.type === 'close') {
            wsFailCount += 1
            roomReady = false
            setLive(false)
            if (!wsOpened || wsFailCount >= 5) {
              wsFrameSeen = false
              startFallbackSse()
            }
            if (wsFailCount >= 5 && typeof dispose === 'function') {
              try {
                dispose()
              } catch {
                /* already closed */
              }
              dispose = null
            }
            return
          }
          wsFailCount = 0
          wsOpened = true
          wsFrameSeen = true
          closeFallbackSse()
          markTransport('ws')

          if (msg.type === 'ready') {
            roomReady = msg.ok !== false
            setLive(roomReady)
            return
          }
          if (msg.type === 'heartbeat' || msg.type === 'ping') {
            if (roomReady) setLive(true)
            return
          }
          if (msg.type === 'hello' || msg.type === 'patch') {
            const stOk = msg.state ? msg.state.ok !== false : true
            roomReady = stOk
            setLive(stOk)
            if (onPatchRef.current) onPatchRef.current(msg)
            return
          }
          if (msg.type === 'activity.update' || msg.type === 'activity.clear') {
            roomReady = true
            setLive(true)
            applyLiveActivityEvent(msg.type, msg.payload && typeof msg.payload === 'object' ? msg.payload : msg)
            return
          }
          if (msg.type === 'lane_delta') {
            roomReady = true
            setLive(true)
            if (msg.session_id) {
              setLiveStreamSnapshot(msg.session_id, msg.live_stream || null, Number(msg.ts) || 0)
            }
            if (onLaneRef.current) onLaneRef.current(msg)
            return
          }
          if (isScopeReopenEvent(msg.type) || isScopeReopenEvent(msg.event)) {
            roomReady = true
            setLive(true)
            if (onReopenRef.current) onReopenRef.current(msg.payload && typeof msg.payload === 'object' ? msg.payload : msg)
            if (onHintRef.current) onHintRef.current({ ...msg, forceRefresh: true })
            return
          }
          setLive(true)
          if (onHintRef.current) onHintRef.current(msg)
        })
      } catch {
        roomReady = false
        setLive(false)
        startFallbackSse()
      }
      return () => {
        closed = true
        setLive(false)
        disposeFallbackEv()
        closeFallbackSse()
        try {
          if (typeof dispose === 'function') dispose()
        } catch {
          /* already gone */
        }
      }
    }

    startFallbackSse()
    return () => {
      closed = true
      setLive(false)
      disposeFallbackEv()
      closeFallbackSse()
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


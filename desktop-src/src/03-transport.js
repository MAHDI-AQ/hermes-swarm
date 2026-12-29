// ── pure SDK REST transport (zero EventSource, zero window globals) ────────

const SWARM_QUERY_KEY_PREFIX = 'hermes-swarm:state'

const resolveSessionKey = () => {
  try {
    if (SdkNs && SdkNs.host && SdkNs.host.state) {
      const stored =
        SdkNs.host.state.focusedStoredSessionId &&
        typeof SdkNs.host.state.focusedStoredSessionId.get === 'function'
          ? SdkNs.host.state.focusedStoredSessionId.get()
          : ''
      const focused =
        SdkNs.host.state.focusedSessionId &&
        typeof SdkNs.host.state.focusedSessionId.get === 'function'
          ? SdkNs.host.state.focusedSessionId.get()
          : ''
      return String(stored || focused || '').trim()
    }
  } catch {
    /* fall through */
  }
  return ''
}

const useActiveSessionKey = () => {
  const composer =
    SdkNs && typeof SdkNs.useComposerSession === 'function' ? SdkNs.useComposerSession() : null
  const fromComposer =
    composer && (composer.storedSessionId || composer.sessionId)
      ? String(composer.storedSessionId || composer.sessionId).trim()
      : ''
  return fromComposer || resolveSessionKey()
}

const fetchSwarmState = async (ctx, sessionKey) => {
  if (!ctx || typeof ctx.rest !== 'function') return { no_room: true }
  const suffix = sessionKey ? `/state?session_id=${encodeURIComponent(sessionKey)}` : '/state'
  try {
    const res = await ctx.rest(suffix)
    return res && typeof res === 'object' ? res : { no_room: true }
  } catch (err) {
    const status = Number((err && (err.status || err.statusCode)) || 0)
    if (status === 404 || status === 204) return { no_room: true }
    throw err
  }
}

const useSwarmState = (ctx, sessionKey) => {
  const queryKey = useMemo(
    () => [SWARM_QUERY_KEY_PREFIX, sessionKey || 'active'],
    [sessionKey]
  )
  const query =
    SdkNs && typeof SdkNs.useQuery === 'function'
      ? SdkNs.useQuery({
          queryKey,
          enabled: Boolean(ctx && typeof ctx.rest === 'function'),
          queryFn: () => fetchSwarmState(ctx, sessionKey),
          refetchInterval: q => {
            const raw = q && q.state ? q.state.data : null
            if (!raw || raw.no_room) return 10000
            const st = String((raw.run && raw.run.status) || '').toLowerCase()
            return st === 'running' || st === 'paused' ? 3000 : 12000
          }
        })
      : { data: null, isError: false, isLoading: false, refetch: () => {} }

  const state = useMemo(() => normalizeSwarmState(query && query.data), [query && query.data])
  return {
    state,
    isLoading: Boolean(query && query.isLoading),
    isError: Boolean(query && query.isError),
    refetch: query && typeof query.refetch === 'function' ? query.refetch : () => {}
  }
}

const extractControlError = errOrRes => {
  if (!errOrRes) return 'Control request failed'
  const tryErrorPage = input => {
    if (!SdkNs || typeof SdkNs.errorPageText !== 'function' || !input) return null
    try {
      return SdkNs.errorPageText(input) || null
    } catch {
      return null
    }
  }
  if (typeof errOrRes === 'string') return tryErrorPage(errOrRes) || errOrRes
  const pageFromErr = tryErrorPage(errOrRes)
  if (pageFromErr) return pageFromErr
  const status = Number(errOrRes.status || errOrRes.statusCode || 0)
  const detail =
    errOrRes.detail ||
    errOrRes.error ||
    (errOrRes.body && (errOrRes.body.detail || errOrRes.body.error)) ||
    (errOrRes.data && (errOrRes.data.detail || errOrRes.data.error)) ||
    errOrRes.message ||
    ''
  if (typeof detail === 'string') {
    const pageFromDetail = tryErrorPage(status >= 400 ? `${status}: ${detail}` : detail)
    if (pageFromDetail) return pageFromDetail
  }
  if (detail && status >= 400) return `HTTP ${status}: ${detail}`
  if (detail) return String(detail)
  if (status >= 400) return `Control request failed (HTTP ${status})`
  return 'Control request failed'
}

const sendSwarmControl = async (ctx, action, runId, sessionId, extra = null) => {
  if (!ctx || typeof ctx.rest !== 'function') {
    return { ok: false, status: 0, error: 'Dashboard REST client unavailable' }
  }
  const payload = {
    action,
    run_id: runId || undefined,
    session_id: sessionId || undefined
  }
  if (extra && typeof extra === 'object') {
    if (Array.isArray(extra.itemIds) && extra.itemIds.length > 0) payload.item_ids = extra.itemIds
    if (extra.note) payload.note = String(extra.note)
  }
  try {
    const res = await ctx.rest('/control', {
      method: 'POST',
      body: payload
    })
    const status = Number((res && (res.status || res.statusCode)) || 0)
    if (status >= 400 || (res && res.ok === false)) {
      return { ok: false, status: status || 400, error: extractControlError(res), data: res }
    }
    if (SdkNs && SdkNs.queryClient && typeof SdkNs.queryClient.invalidateQueries === 'function') {
      SdkNs.queryClient.invalidateQueries({ queryKey: [SWARM_QUERY_KEY_PREFIX] })
    }
    return { ok: true, status: status || 200, data: res }
  } catch (err) {
    const status = Number((err && (err.status || err.statusCode)) || 0)
    return { ok: false, status, error: extractControlError(err) }
  }
}

const fetchSwarmRuns = async (ctx, limit = 15, sessionId = '') => {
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

const fetchSwarmArtifact = async (ctx, runId, kind = 'handover', workerId = '') => {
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

// ── formatters & identity helpers ──────────────────────────────────────────

const ago = seconds => {
  const n = Number(seconds)
  if (!Number.isFinite(n) || n < 0) return ''
  if (n < 45) return `${Math.round(n)}s`
  if (n < 3600) return `${Math.round(n / 60)}m`
  if (n < 86400) return `${Math.round(n / 3600)}h`
  return `${Math.round(n / 86400)}d`
}

const num = n => {
  const v = Number(n) || 0
  const av = Math.abs(v)
  if (av < 1000) return String(Math.round(v))
  if (av < 10000) {
    try {
      return new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 }).format(Math.round(v))
    } catch {
      return String(Math.round(v)).replace(/\B(?=(\d{3})+(?!\d))/g, ',')
    }
  }
  const digits = av >= 1000000 ? 3 : 2
  try {
    return new Intl.NumberFormat(undefined, {
      notation: 'compact',
      minimumFractionDigits: digits,
      maximumFractionDigits: digits
    }).format(v)
  } catch {
    if (av >= 1000000) return `${(v / 1000000).toFixed(3)}M`
    return `${(v / 1000).toFixed(2)}K`
  }
}

const clockOf = ts => {
  const ms = Number(ts) > 1e12 ? Number(ts) : Number(ts) * 1000
  if (!Number.isFinite(ms) || ms <= 0) return ''
  try {
    return new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' }).format(new Date(ms))
  } catch {
    return ''
  }
}

const money = cost => {
  const v = Number(cost) || 0
  if (!v) return ''
  return v < 100 ? `$${v.toFixed(2)}` : `$${v.toFixed(1)}`
}

const shortModel = model => {
  const s = String(model || '').trim()
  if (!s) return ''
  const parts = s.split('/')
  return parts[parts.length - 1]
}

const TONE = {
  active: 'good',
  working: 'good',
  done: 'good',
  dormant: 'good',
  review: 'review',
  waiting: 'parked',
  idle: 'parked',
  sleeping: 'parked',
  waiting_escalation: 'warn',
  cancelled: 'cancelled',
  canceled: 'cancelled',
  stopped: 'cancelled',
  skipped: 'cancelled',
  pending: 'muted',
  queued: 'muted',
  blocked: 'bad',
  failed: 'bad',
  error: 'bad'
}

const isParkedState = state => ['waiting', 'idle', 'sleeping'].includes(String(state || '').toLowerCase())

const isWorkingState = state => ['active', 'working'].includes(String(state || '').toLowerCase())

const isCancelledState = state => ['cancelled', 'canceled', 'stopped', 'skipped'].includes(String(state || '').toLowerCase())

const memberFinalStepState = m => {
  if (!m || typeof m !== 'object') return ''
  const explicit = String(m.final_step_state || '').trim().toLowerCase()
  if (explicit) return explicit
  const hist = Array.isArray(m.task_history) ? m.task_history : []
  for (let i = hist.length - 1; i >= 0; i--) {
    const h = hist[i]
    if (!h || typeof h !== 'object') continue
    const st = String(h.status || h.state || '').trim().toLowerCase()
    if (st) return st
  }
  return ''
}

const isSwarmCancelled = data => {
  if (!data || typeof data !== 'object') return false
  const st = data.status || {}
  const ov = data.overview || {}
  const sp = ov.summary_progress || {}
  const rs = data.root_swarm || data.swarm || {}
  const asc = data.active_scope || {}
  const runSt = String(st.run_status || '').toLowerCase()
  return Boolean(
    st.cancelled ||
      st.scope_cancelled ||
      ov.scope_cancelled ||
      sp.scope_cancelled ||
      runSt === 'cancelled' ||
      runSt === 'canceled' ||
      runSt === 'stopped' ||
      String(st.closed_by || asc.closed_by || rs.closed_by || '').toLowerCase() === 'cancelled'
  )
}

const isOrphanedMember = m =>
  Boolean(m && !isRetiredMember(m) && !isDormantMember(m) && (m.orphaned || (m.runtime_liveness && m.runtime_liveness.orphaned)))

const isMonitoringMember = m =>
  Boolean(
    m &&
      !isRetiredMember(m) &&
      !isDormantMember(m) &&
      !isSettledMember(m) &&
      !isWorkingState(m.display_state || m.state) &&
      Array.isArray(m.waiting_on_workers) &&
      m.waiting_on_workers.length > 0
  )

const toneOf = m => {
  if (isRetiredMember(m)) {
    return isCancelledState(memberFinalStepState(m)) ? 'cancelled' : 'muted'
  }
  if (isDormantMember(m)) return 'good'
  if (isOrphanedMember(m)) return 'warn'
  if (isMonitoringMember(m)) return 'warn'
  const ds = String((m && m.display_state) || '').toLowerCase()
  if (ds && TONE[ds]) return TONE[ds]
  const s = String((m && (m.state || m.status)) || '').toLowerCase()
  return TONE[s] || 'muted'
}

function StateDot({ m, state, className = '', title = '' }) {
  const effective = state || (m && (m.display_state || m.state || m.status)) || ''
  const tone =
    !state && isRetiredMember(m) && isCancelledState(memberFinalStepState(m))
      ? 'cancelled'
      : !state && isDormantMember(m)
        ? 'good'
        : !state && isOrphanedMember(m)
          ? 'warn'
          : !state && isMonitoringMember(m)
            ? 'warn'
            : TONE[String(effective).toLowerCase()] || 'muted'
  if (tone === 'cancelled') {
    return jsx('span', {
      className: cn('hsw-dot-cancelled', className),
      title: title || 'Cancelled',
      'aria-hidden': 'true',
      children: '⊘'
    })
  }
  if (tone === 'parked') {
    return jsx('span', {
      className: cn('hsw-dot-parked', className),
      title: title || undefined,
      'aria-hidden': 'true'
    })
  }
  if (tone === 'review') {
    return jsx('span', {
      className: cn('hsw-dot-review', className),
      title: title || undefined,
      'aria-hidden': 'true'
    })
  }
  return jsx(StatusDot, {
    tone,
    className: cn(isWorkingState(effective) && 'hsw-dot-pulse', className),
    title: title || undefined,
    'aria-hidden': 'true'
  })
}

const cleanHandle = v => String(v || '').trim().replace(/^@+/, '')

const stripSwarmMarkers = s =>
  String(s || '')
    .replace(/<!--\s*swarm\b[\s\S]*?-->/gi, '')
    .replace(/^\s*\[(?:Watchdog\s*Pause|NEEDS_INFO|DECISION)\]\s*/gim, '')
    .replace(/\s*\((?:id|seq|scope)=[a-z0-9_.:-]+\)/gi, '')
    .trim()

const cleanUiText = s => stripSwarmMarkers(s).replace(/\s+/g, ' ').trim()

const EVIDENCE_SLUG_RE = /^evidence:[0-9a-f]{4,}$/i

const cleanCmdPreview = (raw, max = 96) => {
  let s = cleanUiText(raw)
  if (!s) return ''
  s = s.replace(/^\s*(?:\$|>\s*)+/, '').trim()
  s = s.replace(/^evidence:[0-9a-f]{4,}\s*[:\-–—]?\s*/i, '').trim()
  s = s.replace(/^cd\s+(?:"[^"]+"|'[^']+'|[^\s&;]+)\s*(?:&&|;)\s*/i, '').trim()
  if (!s) return ''
  return s.length <= max ? s : `${s.slice(0, max - 1).trimEnd()}…`
}

const humanizeCheckDisplay = (item, t) => {
  if (!item || typeof item !== 'object') return { title: '', detail: '', isSlug: false }
  const rawName = cleanUiText(item.title || item.key || item.name || '')
  const isSlug = EVIDENCE_SLUG_RE.test(rawName)
  const rawCmd = cleanCmdPreview(item.cmd || item.command || '', 96)
  const rawBody = cleanCmdPreview(item.body || '', 96)
  const rawSummary = cleanUiText(item.summary ?? item.statement ?? '')
  if (isSlug) {
    const title = rawCmd || rawSummary || rawBody || (typeof t === 'function' ? t('blackboard.checkFallback') : 'Verification check')
    const detail = rawSummary && rawSummary !== title ? rawSummary : ''
    return { title, detail, isSlug: true }
  }
  const title = rawName || rawCmd || rawBody || ''
  const valTxt =
    item.value !== undefined && item.value !== null
      ? cleanUiText(typeof item.value === 'object' ? JSON.stringify(item.value) : String(item.value))
      : ''
  const detailCandidate = rawSummary || valTxt || rawCmd || rawBody || ''
  const detail = detailCandidate && detailCandidate !== title ? detailCandidate : ''
  return { title, detail, isSlug: false }
}

const ACRONYMS = new Set(['ui', 'ux', 'qa', 'ci', 'cd', 'sre', 'api', 'db', 'pr', 'ws', 'sse'])

const friendlyRoleLabel = raw => {
  const s = String(raw || '').trim()
  if (!s) return ''
  return s
    .replace(/[_-]+/g, ' ')
    .replace(/\s+/g, ' ')
    .split(' ')
    .filter(Boolean)
    .map(w => (ACRONYMS.has(w.toLowerCase()) ? w.toUpperCase() : w.charAt(0).toUpperCase() + w.slice(1)))
    .join(' ')
}

const friendlyArtifactType = (t, raw, item = null) => {
  if (item && isNoteFileEntry(item)) {
    const nm = String(item.name || item.path || '').toLowerCase().trim()
    const tp = String(item.type || item.kind || '').toLowerCase().trim()
    const fk = String(item.friendly_kind || '').toLowerCase().trim()
    if (fk === 'report' || nm === 'submit' || nm === 'report' || tp === 'report') return t('files.typeReport')
    if (fk === 'summary' || tp === 'summary' || nm === 'summary') return t('files.typeSummary')
    return t('files.typeNotes')
  }
  const k = String(raw || 'file').toLowerCase().trim()
  if (k === 'diff' || k === 'patch') return t('files.typeDiff')
  if (k === 'summary') return t('files.typeSummary')
  if (k === 'report' || k === 'submit') return t('files.typeReport')
  if (k === 'notes' || k === 'note') return t('files.typeNotes')
  if (k === 'image' || k === 'screenshot') return t('attachments.image')
  if (k === 'evidence' || k === 'check' || k === 'test') return t('files.typeCheck')
  if (k === 'log' || k === 'stdout' || k === 'stderr') return t('files.typeLog')
  if (k === 'file' || k === 'artifact') return t('attachments.file')
  return friendlyRoleLabel(k)
}

const clipText = (s, max = 52) => {
  const txt = cleanUiText(s)
  if (!txt || txt.length <= max) return txt
  return `${txt.slice(0, max - 1).trimEnd()}…`
}

const kindLabel = (t, kind) => {
  const k = String(kind || 'info').toLowerCase()
  if (k === 'steer') return t('feed.kindSteer')
  if (k === 'need_decision') return t('feed.kindDecision')
  if (k === 'verdict_pass') return t('feed.kindPass')
  if (k === 'verdict_fail') return t('feed.kindFail')
  if (k === 'verdict') return t('feed.kindVerdict')
  return t('feed.kindInfo')
}

const statusLabel = (t, runSt) => {
  const s = String(runSt || 'empty').toLowerCase()
  if (s === 'running') return t('foot.statusRunning')
  if (s === 'idle') return t('foot.statusIdle')
  if (s === 'done') return t('foot.statusDone')
  if (s === 'cancelled' || s === 'canceled') return t('foot.statusCancelled')
  if (s === 'stopped') return t('foot.statusStopped')
  if (s === 'closed') return t('foot.statusClosed')
  if (s === 'empty') return t('foot.statusEmpty')
  return t('foot.status', runSt)
}

const stateWord = (t, m) => {
  const ds = String((m && m.display_state) || '').toLowerCase()
  const state = String((m && m.state) || '').toLowerCase()
  const status = String((m && m.status) || '').toLowerCase()
  const finalStep = memberFinalStepState(m)
  if (ds === 'cancelled' || ds === 'canceled' || state === 'cancelled' || state === 'canceled' || status === 'cancelled' || status === 'canceled') return t('state.cancelled')
  if (ds === 'stopped' || state === 'stopped' || status === 'stopped') return t('state.stopped')
  if (ds === 'skipped' || state === 'skipped' || status === 'skipped') return t('state.stopped')
  if (ds === 'retired' || status === 'departed' || state === 'retired') {
    if (isCancelledState(finalStep)) return t('state.stopped')
    return t('state.departed')
  }
  if (isOrphanedMember(m)) return t('members.orphanedBadge')
  if (ds === 'error' || state === 'error') return t('state.error')
  if (ds === 'working' || state === 'active' || state === 'working') return t('state.active')
  if (ds === 'waiting_escalation') return t('state.needsReply')
  if (ds === 'paused' || state === 'paused') return t('state.paused')
  if (ds === 'waiting' || isParkedState(state)) {
    if (isMonitoringMember(m)) return t('mascot.state.waiting_tool')
    return t('state.waiting')
  }
  if (ds === 'dormant' || state === 'dormant' || status === 'dormant' || ds === 'done' || status === 'done' || state === 'done') return t('state.done')
  if (state === 'blocked') return t('state.blocked')
  if (state === 'failed') return t('state.failed')
  if (state === 'review') return t('state.review')
  if (state === 'queued' || state === 'pending') return t('state.queued')
  const rawFallback = String(status || state || '').trim()
  if (rawFallback) {
    const clean = rawFallback.replace(/[_-]+/g, ' ').replace(/\s+/g, ' ').trim()
    return clean ? clean.charAt(0).toUpperCase() + clean.slice(1) : t('state.unknown')
  }
  return t('state.unknown')
}

const label = m => String((m && (m.name || m.role || m.child || m.session)) || '').trim()

const memberStepsCount = tel => {
  if (!tel || typeof tel !== 'object') return 0
  const steps = Number(tel.steps) || 0
  const toolCalls = Number(tel.tool_calls) || 0
  const calls = Number(tel.calls ?? tel.api_calls) || 0
  return Math.max(steps, toolCalls, calls)
}

const memberToolCallsCount = tel => {
  if (!tel || typeof tel !== 'object') return 0
  return Number(tel.tool_calls) || 0
}


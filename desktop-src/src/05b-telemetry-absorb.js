// ── instant metric updates with crisp 240ms CSS pulse/flash (zero portal/reflow) ──

const ABSORB_IMPACT_MS = 0
const ABSORB_CLASS_MS = 240
const ABSORB_FLASH_COOLDOWN_MS = 220
const _activeChips = new Set()
const TONE_PALETTE = {
  // 7 Distinct Semantic Metric Categories (theme-adaptive --hsw-* tokens; zero hardcoded dark hex)
  tokens: {
    fg: 'var(--hsw-warn-fg)',
    glow: 'color-mix(in srgb, var(--hsw-warn-fg) 42%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-warn-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-warn-fg) 14%, var(--hsw-chip-bg-mix, #0b0b0c))',
    border: 'color-mix(in srgb, var(--hsw-warn-fg) var(--hsw-tone-bd-mix, 42%), transparent)'
  },
  tools: {
    fg: 'var(--hsw-info-fg)',
    glow: 'color-mix(in srgb, var(--hsw-info-fg) 44%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-info-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-info-fg) 14%, var(--hsw-chip-bg-mix, #0b0b0c))',
    border: 'color-mix(in srgb, var(--hsw-info-fg) var(--hsw-tone-bd-mix, 44%), transparent)'
  },
  posts: {
    fg: 'var(--hsw-violet-fg)',
    glow: 'color-mix(in srgb, var(--hsw-violet-fg) 44%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-violet-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-violet-fg) 14%, var(--hsw-chip-bg-mix, #0b0b0c))',
    border: 'color-mix(in srgb, var(--hsw-violet-fg) var(--hsw-tone-bd-mix, 44%), transparent)'
  },
  activated: {
    fg: 'var(--hsw-good-fg)',
    glow: 'color-mix(in srgb, var(--hsw-good-fg) 46%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-good-fg) var(--hsw-tone-bg-mix, 15%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-good-fg) 14%, var(--hsw-chip-bg-mix, #0b0b0c))',
    border: 'color-mix(in srgb, var(--hsw-good-fg) var(--hsw-tone-bd-mix, 44%), transparent)'
  },
  standby: {
    fg: 'var(--hsw-blue-fg)',
    glow: 'color-mix(in srgb, var(--hsw-blue-fg) 36%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-blue-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-blue-fg) 14%, var(--hsw-chip-bg-mix, #0b0b0c))',
    border: 'color-mix(in srgb, var(--hsw-blue-fg) var(--hsw-tone-bd-mix, 40%), transparent)'
  },
  retiring: {
    fg: 'var(--hsw-rose-fg)',
    glow: 'color-mix(in srgb, var(--hsw-rose-fg) 40%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-rose-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-rose-fg) 14%, var(--hsw-chip-bg-mix, #0b0b0c))',
    border: 'color-mix(in srgb, var(--hsw-rose-fg) var(--hsw-tone-bd-mix, 42%), transparent)'
  },
  attention: {
    fg: 'var(--hsw-bad-fg)',
    glow: 'color-mix(in srgb, var(--hsw-bad-fg) 48%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-bad-fg) var(--hsw-tone-bg-mix, 16%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-bad-fg) 15%, var(--hsw-chip-bg-mix, #0b0b0c))',
    border: 'color-mix(in srgb, var(--hsw-bad-fg) var(--hsw-tone-bd-mix, 48%), transparent)'
  },
  good: {
    fg: 'var(--hsw-good-fg)',
    glow: 'color-mix(in srgb, var(--hsw-good-fg) 46%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-good-fg) var(--hsw-tone-bg-mix, 15%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-good-fg) 14%, var(--hsw-chip-bg-mix, #0b0b0c))',
    border: 'color-mix(in srgb, var(--hsw-good-fg) var(--hsw-tone-bd-mix, 44%), transparent)'
  },
  cyan: {
    fg: 'var(--hsw-info-fg)',
    glow: 'color-mix(in srgb, var(--hsw-info-fg) 44%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-info-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-info-fg) 14%, var(--hsw-chip-bg-mix, #0b0b0c))',
    border: 'color-mix(in srgb, var(--hsw-info-fg) var(--hsw-tone-bd-mix, 44%), transparent)'
  },
  info: {
    fg: 'var(--hsw-blue-fg)',
    glow: 'color-mix(in srgb, var(--hsw-blue-fg) 40%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-blue-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-blue-fg) 14%, var(--hsw-chip-bg-mix, #0b0b0c))',
    border: 'color-mix(in srgb, var(--hsw-blue-fg) var(--hsw-tone-bd-mix, 42%), transparent)'
  },
  warn: {
    fg: 'var(--hsw-warn-fg)',
    glow: 'color-mix(in srgb, var(--hsw-warn-fg) 42%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-warn-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-warn-fg) 14%, var(--hsw-chip-bg-mix, #0b0b0c))',
    border: 'color-mix(in srgb, var(--hsw-warn-fg) var(--hsw-tone-bd-mix, 42%), transparent)'
  },
  bad: {
    fg: 'var(--hsw-bad-fg)',
    glow: 'color-mix(in srgb, var(--hsw-bad-fg) 48%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-bad-fg) var(--hsw-tone-bg-mix, 16%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-bad-fg) 15%, var(--hsw-chip-bg-mix, #0b0b0c))',
    border: 'color-mix(in srgb, var(--hsw-bad-fg) var(--hsw-tone-bd-mix, 48%), transparent)'
  },
  neutral: {
    fg: 'var(--hsw-blue-fg)',
    glow: 'color-mix(in srgb, var(--hsw-blue-fg) 36%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-blue-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-blue-fg) 12%, var(--hsw-chip-bg-mix, #0b0b0c))',
    border: 'color-mix(in srgb, var(--hsw-blue-fg) var(--hsw-tone-bd-mix, 40%), transparent)'
  }
}

let fxLayerEl = null
const getFxLayer = () => null
const trimFxLayer = () => {}
const disposeFxLayer = () => {
  _activeChips.clear()
  if (!fxLayerEl) return
  try {
    fxLayerEl.remove()
  } catch {
    /* ignore */
  }
  fxLayerEl = null
}
const retainFxLayer = () => () => {}

const lastAbsorbByKey = new Map()
const ABSORB_CACHE_CAP = 512
const readAbsorbKey = key => (key ? lastAbsorbByKey.get(key) : undefined)
const writeAbsorbKey = (key, val) => {
  if (!key) return
  if (lastAbsorbByKey.size >= ABSORB_CACHE_CAP && !lastAbsorbByKey.has(key)) {
    const oldest = lastAbsorbByKey.keys().next().value
    if (oldest !== undefined) lastAbsorbByKey.delete(oldest)
  }
  lastAbsorbByKey.set(key, val)
}

const scopeMetricKey = (data, slot) => {
  const root = (data && (data.root_swarm || data.swarm)) || {}
  const active = (data && data.active_scope) || {}
  const rId = root.scope_id || root.short || 'room'
  const aId = active.scope_id || 'all'
  return `${rId}|${aId}:${slot}`
}
const quantizeCents = v => Math.round((Number(v) || 0) * 100)

const useZeroOrigin = () => false

const AbsorbMetric = memo(function AbsorbMetric({
  rawValue,
  format,
  deltaFormat = null,
  quantize = Math.round,
  tone = 'neutral',
  gainTone = 'good',
  dropTone = 'warn',
  bidirectional = false,
  placement = 'above',
  animate = true,
  animateFrom = null,
  metricKey = '',
  minCh = 0,
  title = '',
  className = ''
}) {
  void deltaFormat
  void animateFrom
  const qTarget = quantize(Number(rawValue) || 0)
  const fxMode = useFxMode()
  const [impact, setImpact] = useState({ seq: 0, tone, flash: false })
  const prevRef = useRef(qTarget)
  const prevKeyRef = useRef(metricKey)
  const flashTimerRef = useRef(0)
  const lastFlashTsRef = useRef(0)

  useEffect(() => () => {
    if (flashTimerRef.current) {
      clearTimeout(flashTimerRef.current)
      flashTimerRef.current = 0
    }
  }, [])

  useEffect(() => {
    if (prevKeyRef.current !== metricKey) {
      prevKeyRef.current = metricKey
      prevRef.current = qTarget
      if (flashTimerRef.current) {
        clearTimeout(flashTimerRef.current)
        flashTimerRef.current = 0
      }
      writeAbsorbKey(metricKey, qTarget)
      setImpact(s => (s.flash ? { ...s, flash: false } : s))
      return
    }
    const prev = prevRef.current
    if (prev === qTarget) return
    prevRef.current = qTarget
    writeAbsorbKey(metricKey, qTarget)
    const diff = qTarget - prev
    if (!animate || typeof window === 'undefined' || fxMode === 'lite' || prefersReducedMotion()) return
    if (diff < 0 && !bidirectional) return
    const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
    if (now - lastFlashTsRef.current < ABSORB_FLASH_COOLDOWN_MS) return
    lastFlashTsRef.current = now
    const chipTone = diff > 0 ? gainTone : dropTone
    if (flashTimerRef.current) clearTimeout(flashTimerRef.current)
    setImpact(s => ({ seq: s.seq + 1, tone: chipTone, flash: true }))
    flashTimerRef.current = setTimeout(() => {
      flashTimerRef.current = 0
      setImpact(s => (s.flash ? { ...s, flash: false } : s))
    }, ABSORB_CLASS_MS)
  }, [qTarget, animate, bidirectional, gainTone, dropTone, metricKey, fxMode])

  const impClass = impact.seq ? (impact.seq % 2 === 1 ? 'is-impact-a' : 'is-impact-b') : ''
  return jsx('span', {
    className: cn('hsw-stat-wrap hsw-absorb', `is-${tone}`, `is-place-${placement}`, impact.flash && `is-imp-${impact.tone}`, impClass, className),
    title: title || undefined,
    children: jsx(
      'span',
      {
        className: 'hsw-stat-val hsw-absorb-val',
        style: minCh ? { minWidth: `${minCh}ch`, textAlign: 'end' } : undefined,
        children: format(qTarget)
      },
      'val'
    )
  })
})

const DualAbsorbMetric = memo(function DualAbsorbMetric({
  primary,
  secondary,
  format,
  primaryDeltaFormat = null,
  secondaryDeltaFormat = null,
  tone = 'neutral',
  primaryGainTone = 'good',
  primaryDropTone = 'warn',
  secondaryGainTone = 'info',
  secondaryDropTone = primaryDropTone,
  bidirectional = false,
  placement = 'above',
  animate = true,
  metricKey = '',
  title = '',
  className = ''
}) {
  void primaryDeltaFormat
  void secondaryDeltaFormat
  const qA = Math.round(Number(primary) || 0)
  const qB = Math.round(Number(secondary) || 0)
  const fxMode = useFxMode()
  const [impact, setImpact] = useState({ seq: 0, tone, flash: false })
  const prevRef = useRef({ a: qA, b: qB })
  const prevKeyRef = useRef(metricKey)
  const flashTimerRef = useRef(0)
  const lastFlashTsRef = useRef(0)

  useEffect(() => () => {
    if (flashTimerRef.current) {
      clearTimeout(flashTimerRef.current)
      flashTimerRef.current = 0
    }
  }, [])

  useEffect(() => {
    if (prevKeyRef.current !== metricKey) {
      prevKeyRef.current = metricKey
      prevRef.current = { a: qA, b: qB }
      if (flashTimerRef.current) {
        clearTimeout(flashTimerRef.current)
        flashTimerRef.current = 0
      }
      writeAbsorbKey(metricKey, { a: qA, b: qB })
      setImpact(s => (s.flash ? { ...s, flash: false } : s))
      return
    }
    const prev = prevRef.current
    const diffA = qA - prev.a
    const diffB = qB - prev.b
    if (diffA === 0 && diffB === 0) return
    prevRef.current = { a: qA, b: qB }
    writeAbsorbKey(metricKey, { a: qA, b: qB })
    const canA = diffA > 0 || (bidirectional && diffA < 0)
    const canB = diffB > 0 || (bidirectional && diffB < 0)
    if (!animate || typeof window === 'undefined' || fxMode === 'lite' || prefersReducedMotion() || (!canA && !canB)) return
    const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
    if (now - lastFlashTsRef.current < ABSORB_FLASH_COOLDOWN_MS) return
    lastFlashTsRef.current = now
    const impTone = canA && diffA !== 0 ? (diffA > 0 ? primaryGainTone : primaryDropTone) : diffB > 0 ? secondaryGainTone : secondaryDropTone
    if (flashTimerRef.current) clearTimeout(flashTimerRef.current)
    setImpact(s => ({ seq: s.seq + 1, tone: impTone, flash: true }))
    flashTimerRef.current = setTimeout(() => {
      flashTimerRef.current = 0
      setImpact(s => (s.flash ? { ...s, flash: false } : s))
    }, ABSORB_CLASS_MS)
  }, [qA, qB, animate, bidirectional, primaryGainTone, primaryDropTone, secondaryGainTone, secondaryDropTone, metricKey, fxMode])

  const impClass = impact.seq ? (impact.seq % 2 === 1 ? 'is-impact-a' : 'is-impact-b') : ''
  return jsx('span', {
    className: cn('hsw-stat-wrap hsw-absorb', `is-${tone}`, `is-place-${placement}`, impact.flash && `is-imp-${impact.tone}`, impClass, className),
    title: title || undefined,
    children: jsx('span', { className: 'hsw-stat-val hsw-absorb-val', children: format(qA, qB) }, 'val')
  })
})

const StatusPulse = memo(function StatusPulse({ runSt, label, title }) {
  const prevRef = useRef(runSt)
  const [pulseSeq, setPulseSeq] = useState(0)
  const timerRef = useRef(0)

  useEffect(() => () => {
    if (timerRef.current) {
      clearTimeout(timerRef.current)
      timerRef.current = 0
    }
  }, [])

  useEffect(() => {
    if (prevRef.current === runSt) return
    prevRef.current = runSt
    if (typeof window === 'undefined' || $fxMode.get() === 'lite' || prefersReducedMotion()) return
    setPulseSeq(n => n + 1)
    if (timerRef.current) clearTimeout(timerRef.current)
    timerRef.current = setTimeout(() => {
      timerRef.current = 0
    }, ABSORB_CLASS_MS)
  }, [runSt])

  const stLower = String(runSt || '').toLowerCase()
  const impClass = pulseSeq ? (pulseSeq % 2 === 1 ? 'is-impact-a' : 'is-impact-b') : ''
  return jsx('span', {
    className: cn(
      'hsw-stat-val hsw-absorb-val hsw-foot-status',
      stLower === 'running' && 'is-running',
      (stLower === 'cancelled' || stLower === 'canceled' || stLower === 'stopped') && 'is-cancelled',
      impClass
    ),
    title,
    children: label
  })
})

const fmtDurationShort = (sec, isAr = false) => {
  const s = Math.max(0, Math.floor(Number(sec) || 0))
  if (s < 60) return isAr ? `${s} ث` : `${s}s`
  if (s < 3600) {
    const m = Math.floor(s / 60)
    return isAr ? `${m} د` : `${m}m`
  }
  if (s < 86400) {
    const h = Math.floor(s / 3600)
    const m = Math.floor((s % 3600) / 60)
    if (isAr) return m > 0 ? `${h} س ${m} د` : `${h} س`
    return m > 0 ? `${h}h ${m}m` : `${h}h`
  }
  const d = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  if (isAr) return h > 0 ? `${d} ي ${h} س` : `${d} ي`
  return h > 0 ? `${d}d ${h}h` : `${d}d`
}

const useLiveAgeSeconds = (anchorMs, fallbackSec = 0) => {
  const safeAnchor = Number(anchorMs) > 0 ? Number(anchorMs) : 0
  const safeFallback = Math.max(0, Math.floor(Number(fallbackSec) || 0))
  const [ago, setAgo] = useState(() =>
    safeAnchor > 0 && typeof window !== 'undefined'
      ? Math.max(1, Math.floor((Date.now() - safeAnchor) / 1000))
      : safeFallback
  )
  useEffect(() => {
    if (!safeAnchor || typeof window === 'undefined') {
      setAgo(safeFallback)
      return undefined
    }
    let timer = null
    let disposed = false
    const tick = () => {
      if (disposed) return
      const cur = Math.max(1, Math.floor((Date.now() - safeAnchor) / 1000))
      if (!(typeof document !== 'undefined' && document.hidden)) setAgo(cur)
      timer = setTimeout(tick, cur >= 60 ? 15000 : 1000)
    }
    tick()
    return () => {
      disposed = true
      if (timer) clearTimeout(timer)
    }
  }, [safeAnchor, safeFallback])
  return ago
}

const FootUpdated = memo(function FootUpdated({ t, lastSyncMs, initialNow = 0 }) {
  const ago = useLiveAgeSeconds(lastSyncMs, initialNow)
  if (ago <= 0) return null
  const isAr = typeof t === 'function' && String(t('panel.live') || '').includes('مباشر')
  const dur = fmtDurationShort(ago, isAr)
  const rawShort = typeof t === 'function' ? t('foot.updatedShort', dur) : ''
  const text = rawShort && rawShort !== 'foot.updatedShort' ? rawShort : isAr ? `حُدّث قبل ${dur}` : `updated ${dur} ago`
  return jsxs('span', {
    className: 'hsw-foot-now-wrap',
    children: [
      jsx('span', { className: 'hsw-sep hsw-foot-sep-now', 'aria-hidden': 'true', children: ' · ' }, 'sep'),
      jsx('span', { className: 'hsw-foot-updated', 'data-updated-ago': String(ago), children: jsx('bdi', { dir: isAr ? 'rtl' : 'ltr', children: text }, 'ub') }, 'txt')
    ]
  })
})

const FootMetric = AbsorbMetric

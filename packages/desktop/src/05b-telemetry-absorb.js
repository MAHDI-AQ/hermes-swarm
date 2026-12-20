// ── instant metric updates with crisp 240ms CSS pulse/flash (zero portal/reflow) ──

const ABSORB_IMPACT_MS = 0
const ABSORB_CLASS_MS = 240
const ABSORB_FLASH_COOLDOWN_MS = 220
const _activeChips = new Set()
const TONE_PALETTE = {
  // 7 Distinct Semantic Metric Categories (translucent glass pills, zero #hex)
  tokens: {
    fg: 'rgb(252, 211, 77)',
    glow: 'rgba(245, 158, 11, 0.42)',
    bg: 'rgba(245, 158, 11, 0.16)',
    pillBg: 'rgba(42, 30, 10, 0.58)',
    border: 'rgba(251, 191, 36, 0.48)'
  },
  tools: {
    fg: 'rgb(56, 218, 255)',
    glow: 'rgba(6, 182, 212, 0.44)',
    bg: 'rgba(6, 182, 212, 0.16)',
    pillBg: 'rgba(10, 32, 42, 0.58)',
    border: 'rgba(56, 218, 255, 0.5)'
  },
  posts: {
    fg: 'rgb(196, 155, 255)',
    glow: 'rgba(168, 85, 247, 0.44)',
    bg: 'rgba(168, 85, 247, 0.16)',
    pillBg: 'rgba(30, 18, 48, 0.58)',
    border: 'rgba(192, 132, 252, 0.5)'
  },
  activated: {
    fg: 'rgb(52, 232, 166)',
    glow: 'rgba(16, 185, 129, 0.46)',
    bg: 'rgba(16, 185, 129, 0.17)',
    pillBg: 'rgba(10, 36, 28, 0.58)',
    border: 'rgba(52, 211, 153, 0.52)'
  },
  standby: {
    fg: 'rgb(147, 197, 253)',
    glow: 'rgba(100, 149, 237, 0.36)',
    bg: 'rgba(100, 116, 139, 0.18)',
    pillBg: 'rgba(20, 29, 44, 0.58)',
    border: 'rgba(148, 184, 235, 0.44)'
  },
  retiring: {
    fg: 'rgb(253, 164, 175)',
    glow: 'rgba(244, 114, 146, 0.4)',
    bg: 'rgba(244, 114, 146, 0.16)',
    pillBg: 'rgba(44, 20, 28, 0.58)',
    border: 'rgba(251, 133, 152, 0.48)'
  },
  attention: {
    fg: 'rgb(255, 122, 92)',
    glow: 'rgba(239, 68, 68, 0.48)',
    bg: 'rgba(239, 68, 68, 0.18)',
    pillBg: 'rgba(48, 16, 16, 0.62)',
    border: 'rgba(249, 115, 86, 0.56)'
  },
  good: {
    fg: 'rgb(52, 232, 166)',
    glow: 'rgba(16, 185, 129, 0.46)',
    bg: 'rgba(16, 185, 129, 0.17)',
    pillBg: 'rgba(10, 36, 28, 0.58)',
    border: 'rgba(52, 211, 153, 0.52)'
  },
  cyan: {
    fg: 'rgb(56, 218, 255)',
    glow: 'rgba(6, 182, 212, 0.44)',
    bg: 'rgba(6, 182, 212, 0.16)',
    pillBg: 'rgba(10, 32, 42, 0.58)',
    border: 'rgba(56, 218, 255, 0.5)'
  },
  info: {
    fg: 'rgb(147, 197, 253)',
    glow: 'rgba(96, 165, 250, 0.4)',
    bg: 'rgba(96, 165, 250, 0.16)',
    pillBg: 'rgba(17, 28, 46, 0.58)',
    border: 'rgba(96, 165, 250, 0.48)'
  },
  warn: {
    fg: 'rgb(252, 211, 77)',
    glow: 'rgba(245, 158, 11, 0.42)',
    bg: 'rgba(245, 158, 11, 0.16)',
    pillBg: 'rgba(42, 30, 10, 0.58)',
    border: 'rgba(251, 191, 36, 0.48)'
  },
  bad: {
    fg: 'rgb(255, 122, 92)',
    glow: 'rgba(239, 68, 68, 0.48)',
    bg: 'rgba(239, 68, 68, 0.18)',
    pillBg: 'rgba(48, 16, 16, 0.62)',
    border: 'rgba(249, 115, 86, 0.56)'
  },
  neutral: {
    fg: 'rgb(147, 197, 253)',
    glow: 'rgba(100, 149, 237, 0.36)',
    bg: 'rgba(100, 116, 139, 0.16)',
    pillBg: 'rgba(20, 29, 44, 0.56)',
    border: 'rgba(148, 184, 235, 0.42)'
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
        style: minCh ? { minWidth: `${minCh}ch`, textAlign: 'right' } : undefined,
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

const FootUpdated = memo(function FootUpdated({ t, lastSyncMs, initialNow = 0 }) {
  const [ago, setAgo] = useState(initialNow)
  useEffect(() => {
    if (!lastSyncMs || typeof window === 'undefined') {
      setAgo(initialNow)
      return undefined
    }
    const update = () => {
      if (typeof document !== 'undefined' && document.hidden) return
      setAgo(Math.max(1, Math.floor((Date.now() - lastSyncMs) / 1000)))
    }
    update()
    const id = setInterval(update, 1000)
    return () => clearInterval(id)
  }, [lastSyncMs, initialNow])

  if (ago <= 0) return null
  return jsxs('span', {
    className: 'hsw-foot-now-wrap',
    children: [
      jsx('span', { className: 'hsw-sep hsw-foot-sep-now', 'aria-hidden': 'true', children: ' · ' }, 'sep'),
      jsx('span', { className: 'hsw-foot-updated', children: t('foot.updated', ago) }, 'txt')
    ]
  })
})

const FootMetric = AbsorbMetric

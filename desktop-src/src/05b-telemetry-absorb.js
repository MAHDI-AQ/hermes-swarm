// ── gamified flying delta chips, odometer count-up & impact glow (semantic Dark+Light AA tokens) ──

const MAX_ABSORB_CHIPS = 4
const MAX_GLOBAL_FX_NODES = 64
const ABSORB_IMPACT_MS = 650
const ABSORB_CHIP_LIFE_MS = 690
const ABSORB_COUNT_MS = 340
const ABSORB_POP_MS = 360
const ABSORB_FLASH_MS = 420
const ABSORB_CLASS_MS = 250
const ABSORB_RING_MS = 340
const ABSORB_FLASH_COOLDOWN_MS = 220
const ABSORB_STAGGER_X = [0, -10, 10, -5]
const FX_LAYER_ID = 'hermes-swarm-fx-layer'
const _activeChips = new Set()
const TONE_PALETTE = {
  // 7 Distinct Semantic Metric Categories (theme-adaptive --hsw-* tokens; zero hardcoded dark hex)
  tokens: {
    fg: 'var(--hsw-warn-fg)',
    glow: 'color-mix(in srgb, var(--hsw-warn-fg) 42%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-warn-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-warn-fg) 14%, var(--hsw-chip-bg-mix))',
    border: 'color-mix(in srgb, var(--hsw-warn-fg) var(--hsw-tone-bd-mix, 42%), transparent)'
  },
  tools: {
    fg: 'var(--hsw-info-fg)',
    glow: 'color-mix(in srgb, var(--hsw-info-fg) 44%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-info-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-info-fg) 14%, var(--hsw-chip-bg-mix))',
    border: 'color-mix(in srgb, var(--hsw-info-fg) var(--hsw-tone-bd-mix, 44%), transparent)'
  },
  posts: {
    fg: 'var(--hsw-violet-fg)',
    glow: 'color-mix(in srgb, var(--hsw-violet-fg) 44%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-violet-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-violet-fg) 14%, var(--hsw-chip-bg-mix))',
    border: 'color-mix(in srgb, var(--hsw-violet-fg) var(--hsw-tone-bd-mix, 44%), transparent)'
  },
  activated: {
    fg: 'var(--hsw-good-fg)',
    glow: 'color-mix(in srgb, var(--hsw-good-fg) 46%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-good-fg) var(--hsw-tone-bg-mix, 15%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-good-fg) 14%, var(--hsw-chip-bg-mix))',
    border: 'color-mix(in srgb, var(--hsw-good-fg) var(--hsw-tone-bd-mix, 44%), transparent)'
  },
  standby: {
    fg: 'var(--hsw-blue-fg)',
    glow: 'color-mix(in srgb, var(--hsw-blue-fg) 36%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-blue-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-blue-fg) 14%, var(--hsw-chip-bg-mix))',
    border: 'color-mix(in srgb, var(--hsw-blue-fg) var(--hsw-tone-bd-mix, 40%), transparent)'
  },
  retiring: {
    fg: 'var(--hsw-rose-fg)',
    glow: 'color-mix(in srgb, var(--hsw-rose-fg) 40%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-rose-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-rose-fg) 14%, var(--hsw-chip-bg-mix))',
    border: 'color-mix(in srgb, var(--hsw-rose-fg) var(--hsw-tone-bd-mix, 42%), transparent)'
  },
  attention: {
    fg: 'var(--hsw-bad-fg)',
    glow: 'color-mix(in srgb, var(--hsw-bad-fg) 48%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-bad-fg) var(--hsw-tone-bg-mix, 16%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-bad-fg) 15%, var(--hsw-chip-bg-mix))',
    border: 'color-mix(in srgb, var(--hsw-bad-fg) var(--hsw-tone-bd-mix, 48%), transparent)'
  },
  good: {
    fg: 'var(--hsw-good-fg)',
    glow: 'color-mix(in srgb, var(--hsw-good-fg) 46%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-good-fg) var(--hsw-tone-bg-mix, 15%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-good-fg) 14%, var(--hsw-chip-bg-mix))',
    border: 'color-mix(in srgb, var(--hsw-good-fg) var(--hsw-tone-bd-mix, 44%), transparent)'
  },
  cyan: {
    fg: 'var(--hsw-info-fg)',
    glow: 'color-mix(in srgb, var(--hsw-info-fg) 44%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-info-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-info-fg) 14%, var(--hsw-chip-bg-mix))',
    border: 'color-mix(in srgb, var(--hsw-info-fg) var(--hsw-tone-bd-mix, 44%), transparent)'
  },
  info: {
    fg: 'var(--hsw-blue-fg)',
    glow: 'color-mix(in srgb, var(--hsw-blue-fg) 40%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-blue-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-blue-fg) 14%, var(--hsw-chip-bg-mix))',
    border: 'color-mix(in srgb, var(--hsw-blue-fg) var(--hsw-tone-bd-mix, 42%), transparent)'
  },
  warn: {
    fg: 'var(--hsw-warn-fg)',
    glow: 'color-mix(in srgb, var(--hsw-warn-fg) 42%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-warn-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-warn-fg) 14%, var(--hsw-chip-bg-mix))',
    border: 'color-mix(in srgb, var(--hsw-warn-fg) var(--hsw-tone-bd-mix, 42%), transparent)'
  },
  bad: {
    fg: 'var(--hsw-bad-fg)',
    glow: 'color-mix(in srgb, var(--hsw-bad-fg) 48%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-bad-fg) var(--hsw-tone-bg-mix, 16%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-bad-fg) 15%, var(--hsw-chip-bg-mix))',
    border: 'color-mix(in srgb, var(--hsw-bad-fg) var(--hsw-tone-bd-mix, 48%), transparent)'
  },
  neutral: {
    fg: 'var(--hsw-blue-fg)',
    glow: 'color-mix(in srgb, var(--hsw-blue-fg) 36%, transparent)',
    bg: 'color-mix(in srgb, var(--hsw-blue-fg) var(--hsw-tone-bg-mix, 14%), transparent)',
    pillBg: 'color-mix(in srgb, var(--hsw-blue-fg) 12%, var(--hsw-chip-bg-mix))',
    border: 'color-mix(in srgb, var(--hsw-blue-fg) var(--hsw-tone-bd-mix, 40%), transparent)'
  }
}

let fxLayerEl = null
let fxMountRefs = 0

const isAnyModalOpen = () => {
  if (typeof document === 'undefined' || typeof document.querySelector !== 'function') return false
  try {
    return Boolean(document.querySelector('[aria-modal="true"]'))
  } catch {
    return false
  }
}

const getFxLayer = () => {
  if (typeof document === 'undefined' || !document.body || isAnyModalOpen()) return null
  if (fxLayerEl && fxLayerEl.isConnected) {
    if (typeof fxLayerEl.showPopover === 'function') {
      try {
        if (!fxLayerEl.matches || !fxLayerEl.matches(':popover-open')) fxLayerEl.showPopover()
      } catch {
        /* fallback to fixed top overlay */
      }
    }
    return fxLayerEl
  }
  const existing = document.getElementById(FX_LAYER_ID)
  const el = existing || document.createElement('div')
  el.id = FX_LAYER_ID
  el.className = 'hsw-fx-layer'
  el.setAttribute('aria-hidden', 'true')
  if (!existing) {
    try {
      el.setAttribute('popover', 'manual')
    } catch {
      /* ignore */
    }
    document.body.appendChild(el)
  }
  if (typeof el.showPopover === 'function') {
    try {
      el.showPopover()
    } catch {
      /* fixed fallback stays at z-index 2147483000 */
    }
  }
  fxLayerEl = el
  return el
}

const disposeFxLayer = () => {
  fxMountRefs = 0
  _activeChips.clear()
  if (!fxLayerEl) return
  try {
    if (typeof fxLayerEl.hidePopover === 'function') fxLayerEl.hidePopover()
  } catch {
    /* ignore */
  }
  try {
    fxLayerEl.remove()
  } catch {
    /* ignore */
  }
  fxLayerEl = null
}

const retainFxLayer = () => {
  fxMountRefs += 1
  return () => {
    fxMountRefs = Math.max(0, fxMountRefs - 1)
    if (fxMountRefs === 0) disposeFxLayer()
  }
}

const trimFxLayer = layer => {
  if (!layer) return
  while (layer.childNodes.length >= MAX_GLOBAL_FX_NODES && layer.firstChild) {
    layer.removeChild(layer.firstChild)
  }
}

const measureAnchor = el => {
  if (!el || typeof el.getBoundingClientRect !== 'function' || typeof window === 'undefined') return null
  const rect = el.getBoundingClientRect()
  if (!rect || (rect.width <= 0 && rect.height <= 0)) return null
  const vw = window.innerWidth || 1280
  const vh = window.innerHeight || 720
  if (rect.bottom < -40 || rect.top > vh + 40 || rect.right < -40 || rect.left > vw + 40) return null
  if (typeof el.closest === 'function') {
    const scroller = el.closest('.hsw-rows, .hsw-feed-body')
    if (scroller && typeof scroller.getBoundingClientRect === 'function') {
      const sr = scroller.getBoundingClientRect()
      if (rect.bottom <= sr.top + 4 || rect.top >= sr.bottom - 4) return null
    }
  }
  const cx = Math.max(24, Math.min(vw - 24, rect.left + rect.width / 2))
  const cy = Math.max(12, Math.min(vh - 12, rect.top + rect.height / 2))
  const nearTop = rect.top < 40
  return { cx, cy, nearTop, width: rect.width, height: rect.height }
}

const spawnAbsorbFlight = ({ targetEl, text, tone, dx = 0, metricKey = '', ownedNodes, ownedTimers }) => {
  if (isAnyModalOpen()) return
  const layer = getFxLayer()
  const pt = measureAnchor(targetEl)
  if (!layer || !pt || typeof document === 'undefined') return
  trimFxLayer(layer)

  const pal = TONE_PALETTE[tone] || TONE_PALETTE.activated
  const estW = Math.max(20, Math.round(String(text || '').length * 5.2 + 11))
  const chipX = pt.cx + dx
  let chosenTier = 0
  let apexY = pt.nearTop ? 18 : -28
  for (let tier = 0; tier <= 3; tier++) {
    const rawApex = pt.nearTop ? 18 + tier * 16 : -28 - tier * 16
    const candAbsY = pt.nearTop
      ? Math.min((window.innerHeight || 720) - 14, pt.cy + rawApex)
      : Math.max(12, pt.cy + rawApex)
    let overlaps = false
    for (const a of _activeChips) {
      if (Math.abs(chipX - a.x) < (estW + a.estW) / 2 + 6 && Math.abs(candAbsY - a.y) < 15) {
        overlaps = true
        break
      }
    }
    chosenTier = tier
    apexY = candAbsY - pt.cy
    if (!overlaps) break
  }

  const chipEntry = { x: chipX, y: pt.cy + apexY, estW, tier: chosenTier }
  _activeChips.add(chipEntry)

  const chipEl = document.createElement('span')
  chipEl.className = `hsw-stat-delta hsw-absorb-chip is-fx-overlay is-tone-${tone}`
  chipEl.setAttribute('data-hsw-fx-chip', '1')
  chipEl.setAttribute('data-tone', tone)
  if (metricKey) chipEl.setAttribute('data-fx-key', metricKey)
  chipEl.setAttribute('aria-hidden', 'true')
  chipEl.textContent = text
  chipEl.style.left = `${pt.cx.toFixed(1)}px`
  chipEl.style.top = `${pt.cy.toFixed(1)}px`
  chipEl.style.color = pal.fg
  chipEl.style.backgroundColor = pal.pillBg
  chipEl.style.borderColor = pal.border
  chipEl.style.boxShadow = `inset 0 0.5px 0 rgba(255, 255, 255, 0.16), 0 2px 8px rgba(0, 0, 0, 0.28), 0 0 7px ${pal.glow}`
  layer.appendChild(chipEl)
  if (ownedNodes) ownedNodes.add(chipEl)

  const spawnY = pt.nearTop ? 6 : -6
  const hangY = pt.nearTop ? apexY + 2 : apexY - 2
  let cleaned = false
  const removeChip = () => {
    if (cleaned) return
    cleaned = true
    _activeChips.delete(chipEntry)
    if (ownedNodes) ownedNodes.delete(chipEl)
    try {
      chipEl.remove()
    } catch {
      /* ignore */
    }
  }

  if (typeof chipEl.animate === 'function') {
    const anim = chipEl.animate(
      [
        {
          transform: `translate3d(calc(-50% + ${(dx * 0.35).toFixed(1)}px), calc(-50% + ${spawnY}px), 0) scale(0.76)`,
          opacity: 0,
          offset: 0,
          easing: 'cubic-bezier(0.18, 0.96, 0.32, 1)'
        },
        {
          transform: `translate3d(calc(-50% + ${dx}px), calc(-50% + ${apexY}px), 0) scale(1)`,
          opacity: 0.96,
          offset: 0.18,
          easing: 'ease-in-out'
        },
        {
          transform: `translate3d(calc(-50% + ${dx}px), calc(-50% + ${hangY}px), 0) scale(0.96)`,
          opacity: 0.94,
          offset: 0.42,
          easing: 'cubic-bezier(0.32, 0.04, 0.62, 0.96)'
        },
        {
          transform: `translate3d(calc(-50% + ${(dx * 0.25).toFixed(1)}px), calc(-50% + ${(apexY * 0.36).toFixed(1)}px), 0) scale(0.74)`,
          opacity: 0.72,
          offset: 0.78,
          easing: 'cubic-bezier(0.45, 0, 0.75, 0.85)'
        },
        {
          transform: 'translate3d(-50%, -50%, 0) scale(0.55)',
          opacity: 0,
          offset: 1
        }
      ],
      { duration: ABSORB_IMPACT_MS, fill: 'forwards' }
    )
    anim.onfinish = removeChip
    anim.oncancel = removeChip
  }

  const safetyId = setTimeout(() => {
    if (ownedTimers) ownedTimers.delete(safetyId)
    removeChip()
  }, ABSORB_CHIP_LIFE_MS)
  if (ownedTimers) ownedTimers.add(safetyId)
}

const triggerImpactFx = ({ valEl, tone, lite = false, ownedNodes, ownedTimers }) => {
  if (!valEl || typeof valEl.animate !== 'function') return
  const pal = TONE_PALETTE[tone] || TONE_PALETTE.good
  let restCol = 'inherit'
  let restBg = 'transparent'
  try {
    if (typeof getComputedStyle === 'function') {
      const cs = getComputedStyle(valEl)
      if (cs && cs.color) restCol = cs.color
      if (cs && cs.backgroundColor) restBg = cs.backgroundColor
    }
  } catch {
    /* ignore */
  }

  try {
    valEl.animate(
      [
        { color: restCol, textShadow: '0 0 0 transparent', backgroundColor: restBg, boxShadow: '0 0 0 0 transparent', offset: 0 },
        { color: pal.fg, textShadow: `0 0 12px ${pal.glow}`, backgroundColor: pal.bg, boxShadow: `0 0 10px 1px ${pal.bg}`, offset: 0.16 },
        { color: pal.fg, textShadow: `0 0 8px ${pal.glow}`, backgroundColor: pal.bg, boxShadow: '0 0 6px 0 transparent', offset: 0.48 },
        { color: restCol, textShadow: '0 0 0 transparent', backgroundColor: restBg, boxShadow: '0 0 0 0 transparent', offset: 1 }
      ],
      { duration: ABSORB_FLASH_MS, easing: 'ease-out', fill: 'none' }
    )
  } catch {
    /* ignore unsupported WAAPI */
  }

  if (lite) return

  try {
    valEl.animate(
      [
        { transform: 'scale(1)', offset: 0 },
        { transform: 'scale(1.14)', offset: 0.24, easing: 'cubic-bezier(0.22, 1.35, 0.36, 1)' },
        { transform: 'scale(0.96)', offset: 0.56, easing: 'ease-in-out' },
        { transform: 'scale(1.03)', offset: 0.8, easing: 'ease-out' },
        { transform: 'scale(1)', offset: 1 }
      ],
      { duration: ABSORB_POP_MS, fill: 'none' }
    )
  } catch {
    /* ignore */
  }

  const layer = getFxLayer()
  const pt = measureAnchor(valEl)
  if (!layer || !pt || typeof document === 'undefined') return
  trimFxLayer(layer)

  const ringEl = document.createElement('span')
  ringEl.className = `hsw-fx-ring is-tone-${tone}`
  ringEl.setAttribute('data-hsw-fx-ring', '1')
  ringEl.setAttribute('aria-hidden', 'true')
  const ringW = Math.min(Math.max(Math.round(pt.width + 6), 24), 84)
  const ringH = Math.max(Math.round(pt.height + 4), 16)
  ringEl.style.left = `${pt.cx.toFixed(1)}px`
  ringEl.style.top = `${pt.cy.toFixed(1)}px`
  ringEl.style.width = `${ringW}px`
  ringEl.style.height = `${ringH}px`
  ringEl.style.borderWidth = '1px'
  ringEl.style.borderColor = pal.border
  ringEl.style.boxShadow = `0 0 8px ${pal.glow}`
  layer.appendChild(ringEl)
  if (ownedNodes) ownedNodes.add(ringEl)

  let ringDone = false
  const removeRing = () => {
    if (ringDone) return
    ringDone = true
    if (ownedNodes) ownedNodes.delete(ringEl)
    try {
      ringEl.remove()
    } catch {
      /* ignore */
    }
  }
  const rAnim = ringEl.animate(
    [
      { transform: 'translate3d(-50%, -50%, 0) scale(0.88)', opacity: 0.64 },
      { transform: 'translate3d(-50%, -50%, 0) scale(1.3)', opacity: 0 }
    ],
    { duration: ABSORB_RING_MS, easing: 'cubic-bezier(0.16, 1, 0.3, 1)', fill: 'forwards' }
  )
  rAnim.onfinish = removeRing
  rAnim.oncancel = removeRing
  const rSafety = setTimeout(() => {
    if (ownedTimers) ownedTimers.delete(rSafety)
    removeRing()
  }, ABSORB_RING_MS + 100)
  if (ownedTimers) ownedTimers.add(rSafety)
}

const ABSORB_CACHE_CAP = 512
const lastAbsorbByKey = new Map()
const readAbsorbKey = key => (key && lastAbsorbByKey.has(key) ? lastAbsorbByKey.get(key) : undefined)
const writeAbsorbKey = (key, val) => {
  if (!key) return
  if (lastAbsorbByKey.has(key)) lastAbsorbByKey.delete(key)
  lastAbsorbByKey.set(key, val)
  if (lastAbsorbByKey.size > ABSORB_CACHE_CAP) {
    const oldest = lastAbsorbByKey.keys().next().value
    if (oldest !== undefined) lastAbsorbByKey.delete(oldest)
  }
}

const scopeMetricKey = (data, slot) => {
  const root = (data && (data.root_swarm || data.swarm)) || {}
  const active = (data && data.active_scope) || {}
  const rId = root.scope_id || root.short || 'room'
  const aId = active.scope_id || 'all'
  return `${rId}|${aId}:${slot}`
}
const quantizeCents = v => Math.round((Number(v) || 0) * 100)

function useZeroOrigin(val) {
  const n = Number(val) || 0
  const sawZeroRef = useRef(n === 0)
  const originRef = useRef(null)
  if (n === 0) {
    sawZeroRef.current = true
    originRef.current = null
  } else if (sawZeroRef.current) {
    originRef.current = 0
    sawZeroRef.current = false
  }
  return originRef.current
}

const clearTimerSet = set => {
  if (!set) return
  for (const id of set) clearTimeout(id)
  set.clear()
}

const clearOwnedNodes = set => {
  if (!set) return
  for (const node of set) {
    try {
      node.remove()
    } catch {
      /* ignore */
    }
  }
  set.clear()
}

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
  const qTarget = quantize(Number(rawValue) || 0)
  const storedOnMount = animate ? readAbsorbKey(metricKey) : undefined
  const initial =
    animate && storedOnMount !== undefined
      ? storedOnMount
      : animateFrom != null
        ? quantize(Number(animateFrom) || 0)
        : qTarget
  const fxMode = useFxMode()
  const [display, setDisplay] = useState(initial)
  const [impact, setImpact] = useState({ seq: 0, tone, flash: false })

  const wrapRef = useRef(null)
  const valRef = useRef(null)
  const displayRef = useRef(initial)
  const dispatchedRef = useRef(initial)
  const committedRef = useRef(initial)
  const prevKeyRef = useRef(metricKey)
  const rafRef = useRef(0)
  const timersRef = useRef(new Set())
  const impactTimersRef = useRef(new Set())
  const ownedNodesRef = useRef(new Set())
  const activeCountRef = useRef(0)
  const flashTimerRef = useRef(0)
  const nextIdRef = useRef(1)
  const lastFlashTsRef = useRef(0)
  const flightGenRef = useRef(0)
  const committedWaveRef = useRef(0)
  const nextWaveRef = useRef(1)
  const prevFxModeRef = useRef(fxMode)
  const latestTargetRef = useRef(qTarget)
  latestTargetRef.current = qTarget

  const cancelPendingFx = useCallback(() => {
    if (rafRef.current && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(rafRef.current)
      rafRef.current = 0
    }
    for (const id of impactTimersRef.current) {
      clearTimeout(id)
      timersRef.current.delete(id)
    }
    impactTimersRef.current.clear()
    clearOwnedNodes(ownedNodesRef.current)
    activeCountRef.current = 0
  }, [])

  const runCountUp = useCallback((toVal, ms) => {
    if (rafRef.current && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(rafRef.current)
    const fromVal = displayRef.current
    if (fromVal === toVal || typeof requestAnimationFrame !== 'function') {
      displayRef.current = toVal
      setDisplay(toVal)
      return
    }
    const startTs = typeof performance !== 'undefined' ? performance.now() : Date.now()
    const tick = now => {
      const p = Math.min(1, ((typeof now === 'number' ? now : Date.now()) - startTs) / ms)
      const val = p >= 1 ? toVal : fromVal + (toVal - fromVal) * (1 - (1 - p) ** 3)
      displayRef.current = val
      setDisplay(val)
      if (p < 1) rafRef.current = requestAnimationFrame(tick)
    }
    rafRef.current = requestAnimationFrame(tick)
  }, [])

  const deltaFormatRef = useRef(deltaFormat)
  deltaFormatRef.current = deltaFormat
  const runCountUpRef = useRef(runCountUp)
  runCountUpRef.current = runCountUp

  useEffect(
    () => () => {
      flightGenRef.current += 1
      cancelPendingFx()
      clearTimerSet(timersRef.current)
      flashTimerRef.current = 0
      dispatchedRef.current = committedRef.current
    },
    [cancelPendingFx]
  )

  useEffect(() => {
    if (prevKeyRef.current !== metricKey) {
      prevKeyRef.current = metricKey
      flightGenRef.current += 1
      cancelPendingFx()
      if (flashTimerRef.current) {
        clearTimeout(flashTimerRef.current)
        timersRef.current.delete(flashTimerRef.current)
        flashTimerRef.current = 0
      }
      const nextStored = animate ? readAbsorbKey(metricKey) : undefined
      const resetVal = nextStored !== undefined ? nextStored : qTarget
      displayRef.current = resetVal
      dispatchedRef.current = resetVal
      committedRef.current = resetVal
      setDisplay(resetVal)
      setImpact(s => (s.flash ? { ...s, flash: false } : s))
      if (nextStored === undefined) writeAbsorbKey(metricKey, qTarget)
    } else if (metricKey && !lastAbsorbByKey.has(metricKey)) {
      writeAbsorbKey(metricKey, initial)
    }

    const prev = dispatchedRef.current
    if (prev === qTarget) return
    dispatchedRef.current = qTarget
    const diff = qTarget - prev

    if (!animate || typeof window === 'undefined' || (diff < 0 && !bidirectional)) {
      flightGenRef.current += 1
      cancelPendingFx()
      committedRef.current = qTarget
      writeAbsorbKey(metricKey, qTarget)
      displayRef.current = qTarget
      setDisplay(qTarget)
      return
    }

    const chipTone = diff > 0 ? gainTone : dropTone
    const absD = Math.abs(diff)
    const df = deltaFormatRef.current
    const fmt = df ? df(absD, diff) : num(absD)
    if (fmt === '' || fmt === null || fmt === undefined) {
      flightGenRef.current += 1
      cancelPendingFx()
      committedRef.current = qTarget
      writeAbsorbKey(metricKey, qTarget)
      displayRef.current = qTarget
      setDisplay(qTarget)
      return
    }

    const lite = $fxMode.get() === 'lite'
    if (lite) {
      flightGenRef.current += 1
      cancelPendingFx()
      committedWaveRef.current = nextWaveRef.current++
      committedRef.current = qTarget
      writeAbsorbKey(metricKey, qTarget)
      displayRef.current = qTarget
      setDisplay(qTarget)
      if (flashTimerRef.current) {
        clearTimeout(flashTimerRef.current)
        timersRef.current.delete(flashTimerRef.current)
      }
      setImpact(s => ({ seq: s.seq + 1, tone: chipTone, flash: true }))
      triggerImpactFx({
        valEl: valRef.current || wrapRef.current,
        tone: chipTone,
        lite: true,
        ownedNodes: ownedNodesRef.current,
        ownedTimers: timersRef.current
      })
      const tFlash = setTimeout(() => {
        timersRef.current.delete(tFlash)
        if (flashTimerRef.current === tFlash) flashTimerRef.current = 0
        setImpact(s => (s.flash ? { ...s, flash: false } : s))
      }, ABSORB_CLASS_MS)
      flashTimerRef.current = tFlash
      timersRef.current.add(tFlash)
      return
    }

    const id = nextIdRef.current++
    const targetGen = flightGenRef.current
    const waveSeq = nextWaveRef.current++
    if (activeCountRef.current >= MAX_ABSORB_CHIPS) {
      for (const existing of ownedNodesRef.current) {
        if (existing.getAttribute && existing.getAttribute('data-hsw-fx-chip') === '1') {
          try {
            existing.remove()
          } catch {
            /* ignore */
          }
          ownedNodesRef.current.delete(existing)
          activeCountRef.current = Math.max(0, activeCountRef.current - 1)
          break
        }
      }
    }
    activeCountRef.current += 1
    spawnAbsorbFlight({
      targetEl: valRef.current || wrapRef.current,
      text: `${diff > 0 ? '+' : '-'}${fmt}`,
      tone: chipTone,
      dx: ABSORB_STAGGER_X[id % ABSORB_STAGGER_X.length],
      metricKey,
      ownedNodes: ownedNodesRef.current,
      ownedTimers: timersRef.current
    })

    const tDec = setTimeout(() => {
      timersRef.current.delete(tDec)
      activeCountRef.current = Math.max(0, activeCountRef.current - 1)
    }, ABSORB_CHIP_LIFE_MS)
    timersRef.current.add(tDec)

    const tImpact = setTimeout(() => {
      timersRef.current.delete(tImpact)
      impactTimersRef.current.delete(tImpact)
      if (flightGenRef.current !== targetGen || $fxMode.get() === 'lite') return
      if (waveSeq < committedWaveRef.current) return
      committedWaveRef.current = waveSeq
      committedRef.current = qTarget
      writeAbsorbKey(metricKey, qTarget)
      runCountUpRef.current(qTarget, ABSORB_COUNT_MS)
      const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
      if (now - lastFlashTsRef.current >= ABSORB_FLASH_COOLDOWN_MS) {
        lastFlashTsRef.current = now
        if (flashTimerRef.current) {
          clearTimeout(flashTimerRef.current)
          timersRef.current.delete(flashTimerRef.current)
        }
        setImpact(s => ({ seq: s.seq + 1, tone: chipTone, flash: true }))
        triggerImpactFx({
          valEl: valRef.current || wrapRef.current,
          tone: chipTone,
          lite: false,
          ownedNodes: ownedNodesRef.current,
          ownedTimers: timersRef.current
        })
        const tFlash = setTimeout(() => {
          timersRef.current.delete(tFlash)
          if (flashTimerRef.current === tFlash) flashTimerRef.current = 0
          setImpact(s => (s.flash ? { ...s, flash: false } : s))
        }, ABSORB_CLASS_MS)
        flashTimerRef.current = tFlash
        timersRef.current.add(tFlash)
      }
    }, ABSORB_IMPACT_MS)

    impactTimersRef.current.add(tImpact)
    timersRef.current.add(tImpact)
  }, [qTarget, animate, bidirectional, gainTone, dropTone, metricKey, cancelPendingFx])

  useEffect(() => {
    const wasLite = prevFxModeRef.current === 'lite'
    prevFxModeRef.current = fxMode
    if (wasLite || fxMode !== 'lite') return
    flightGenRef.current += 1
    cancelPendingFx()
    const latest = latestTargetRef.current
    if (committedRef.current !== latest || displayRef.current !== latest) {
      committedWaveRef.current = nextWaveRef.current++
      committedRef.current = latest
      dispatchedRef.current = latest
      writeAbsorbKey(metricKey, latest)
      displayRef.current = latest
      setDisplay(latest)
    }
  }, [fxMode, metricKey, cancelPendingFx])

  const impClass = impact.seq ? (impact.seq % 2 === 1 ? 'is-impact-a' : 'is-impact-b') : ''
  return jsxs('span', {
    ref: wrapRef,
    className: cn('hsw-stat-wrap hsw-absorb', `is-${tone}`, `is-place-${placement}`, impact.flash && `is-imp-${impact.tone}`, impClass, className),
    title: title || undefined,
    children: [
      jsx(
        'span',
        {
          ref: valRef,
          className: 'hsw-stat-val hsw-absorb-val',
          style: minCh ? { minWidth: `${minCh}ch`, textAlign: 'end' } : undefined,
          children: format(display)
        },
        'val'
      )
    ]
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
  const qA = Math.round(Number(primary) || 0)
  const qB = Math.round(Number(secondary) || 0)
  const storedOnMount = animate ? readAbsorbKey(metricKey) : undefined
  const initial =
    storedOnMount && typeof storedOnMount === 'object' ? { a: storedOnMount.a, b: storedOnMount.b } : { a: qA, b: qB }
  const fxMode = useFxMode()
  const [display, setDisplay] = useState(initial)
  const [impact, setImpact] = useState({ seq: 0, tone, flash: false })

  const wrapRef = useRef(null)
  const valRef = useRef(null)
  const displayRef = useRef(initial)
  const dispatchedRef = useRef(initial)
  const committedRef = useRef(initial)
  const prevKeyRef = useRef(metricKey)
  const rafRef = useRef(0)
  const timersRef = useRef(new Set())
  const impactTimersRef = useRef(new Set())
  const ownedNodesRef = useRef(new Set())
  const flashTimerRef = useRef(0)
  const nextIdRef = useRef(1)
  const lastFlashTsRef = useRef(0)
  const flightGenRef = useRef(0)
  const committedWaveRef = useRef(0)
  const nextWaveRef = useRef(1)
  const prevFxModeRef = useRef(fxMode)
  const latestPairRef = useRef({ a: qA, b: qB })
  latestPairRef.current = { a: qA, b: qB }

  const cancelPendingFx = useCallback(() => {
    if (rafRef.current && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(rafRef.current)
      rafRef.current = 0
    }
    for (const id of impactTimersRef.current) {
      clearTimeout(id)
      timersRef.current.delete(id)
    }
    impactTimersRef.current.clear()
    clearOwnedNodes(ownedNodesRef.current)
  }, [])

  const runDualCount = useCallback((toA, toB, ms) => {
    if (rafRef.current && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(rafRef.current)
    const from = displayRef.current
    if ((from.a === toA && from.b === toB) || typeof requestAnimationFrame !== 'function') {
      displayRef.current = { a: toA, b: toB }
      setDisplay({ a: toA, b: toB })
      return
    }
    const startTs = typeof performance !== 'undefined' ? performance.now() : Date.now()
    const tick = now => {
      const p = Math.min(1, ((typeof now === 'number' ? now : Date.now()) - startTs) / ms)
      const e = 1 - (1 - p) ** 3
      const next = p >= 1 ? { a: toA, b: toB } : { a: from.a + (toA - from.a) * e, b: from.b + (toB - from.b) * e }
      displayRef.current = next
      setDisplay(next)
      if (p < 1) rafRef.current = requestAnimationFrame(tick)
    }
    rafRef.current = requestAnimationFrame(tick)
  }, [])

  const primaryDeltaFormatRef = useRef(primaryDeltaFormat)
  primaryDeltaFormatRef.current = primaryDeltaFormat
  const secondaryDeltaFormatRef = useRef(secondaryDeltaFormat)
  secondaryDeltaFormatRef.current = secondaryDeltaFormat
  const runDualCountRef = useRef(runDualCount)
  runDualCountRef.current = runDualCount

  useEffect(
    () => () => {
      flightGenRef.current += 1
      cancelPendingFx()
      clearTimerSet(timersRef.current)
      flashTimerRef.current = 0
      dispatchedRef.current = committedRef.current
    },
    [cancelPendingFx]
  )

  useEffect(() => {
    if (prevKeyRef.current !== metricKey) {
      prevKeyRef.current = metricKey
      flightGenRef.current += 1
      cancelPendingFx()
      if (flashTimerRef.current) {
        clearTimeout(flashTimerRef.current)
        timersRef.current.delete(flashTimerRef.current)
        flashTimerRef.current = 0
      }
      const nextStored = animate ? readAbsorbKey(metricKey) : undefined
      const resetVal = nextStored && typeof nextStored === 'object' ? { a: nextStored.a, b: nextStored.b } : { a: qA, b: qB }
      displayRef.current = resetVal
      dispatchedRef.current = resetVal
      committedRef.current = resetVal
      setDisplay(resetVal)
      setImpact(s => (s.flash ? { ...s, flash: false } : s))
      if (nextStored === undefined) writeAbsorbKey(metricKey, { a: qA, b: qB })
    } else if (metricKey && !lastAbsorbByKey.has(metricKey)) {
      writeAbsorbKey(metricKey, initial)
    }

    const prev = dispatchedRef.current
    const diffA = qA - prev.a
    const diffB = qB - prev.b
    if (diffA === 0 && diffB === 0) return
    dispatchedRef.current = { a: qA, b: qB }

    const canAnimA = diffA > 0 || (bidirectional && diffA < 0)
    const canAnimB = diffB > 0 || (bidirectional && diffB < 0)
    if (!animate || typeof window === 'undefined' || (!canAnimA && !canAnimB)) {
      flightGenRef.current += 1
      cancelPendingFx()
      committedRef.current = { a: qA, b: qB }
      writeAbsorbKey(metricKey, { a: qA, b: qB })
      displayRef.current = { a: qA, b: qB }
      setDisplay({ a: qA, b: qB })
      return
    }

    const newChips = []
    let impTone = tone
    const pdf = primaryDeltaFormatRef.current
    const sdf = secondaryDeltaFormatRef.current
    if (canAnimA && diffA !== 0) {
      const cTone = diffA > 0 ? primaryGainTone : primaryDropTone
      impTone = cTone
      const absA = Math.abs(diffA)
      const fmtA = pdf ? pdf(absA, diffA) : num(absA)
      if (fmtA !== '' && fmtA !== null && fmtA !== undefined) {
        const idA = nextIdRef.current++
        newChips.push({ text: `${diffA > 0 ? '+' : '-'}${fmtA}`, tone: cTone, dx: ABSORB_STAGGER_X[idA % ABSORB_STAGGER_X.length] })
      }
    }
    if (canAnimB && diffB !== 0) {
      const cTone = diffB > 0 ? secondaryGainTone : secondaryDropTone
      if (diffA === 0) impTone = cTone
      const absB = Math.abs(diffB)
      const fmtB = sdf ? sdf(absB, diffB) : num(absB)
      if (fmtB !== '' && fmtB !== null && fmtB !== undefined) {
        const idB = nextIdRef.current++
        newChips.push({ text: `${diffB > 0 ? '+' : '-'}${fmtB}`, tone: cTone, dx: ABSORB_STAGGER_X[idB % ABSORB_STAGGER_X.length] })
      }
    }

    if (!newChips.length) {
      flightGenRef.current += 1
      cancelPendingFx()
      committedRef.current = { a: qA, b: qB }
      writeAbsorbKey(metricKey, { a: qA, b: qB })
      displayRef.current = { a: qA, b: qB }
      setDisplay({ a: qA, b: qB })
      return
    }

    const lite = $fxMode.get() === 'lite'
    if (lite) {
      flightGenRef.current += 1
      cancelPendingFx()
      committedWaveRef.current = nextWaveRef.current++
      committedRef.current = { a: qA, b: qB }
      writeAbsorbKey(metricKey, { a: qA, b: qB })
      displayRef.current = { a: qA, b: qB }
      setDisplay({ a: qA, b: qB })
      if (flashTimerRef.current) {
        clearTimeout(flashTimerRef.current)
        timersRef.current.delete(flashTimerRef.current)
      }
      setImpact(s => ({ seq: s.seq + 1, tone: impTone, flash: true }))
      triggerImpactFx({
        valEl: valRef.current || wrapRef.current,
        tone: impTone,
        lite: true,
        ownedNodes: ownedNodesRef.current,
        ownedTimers: timersRef.current
      })
      const tFlash = setTimeout(() => {
        timersRef.current.delete(tFlash)
        if (flashTimerRef.current === tFlash) flashTimerRef.current = 0
        setImpact(s => (s.flash ? { ...s, flash: false } : s))
      }, ABSORB_CLASS_MS)
      flashTimerRef.current = tFlash
      timersRef.current.add(tFlash)
      return
    }

    const targetGen = flightGenRef.current
    const waveSeq = nextWaveRef.current++
    const anchorEl = valRef.current || wrapRef.current
    for (const c of newChips.slice(-MAX_ABSORB_CHIPS)) {
      spawnAbsorbFlight({
        targetEl: anchorEl,
        text: c.text,
        tone: c.tone,
        dx: c.dx,
        metricKey,
        ownedNodes: ownedNodesRef.current,
        ownedTimers: timersRef.current
      })
    }

    const tImpact = setTimeout(() => {
      timersRef.current.delete(tImpact)
      impactTimersRef.current.delete(tImpact)
      if (flightGenRef.current !== targetGen || $fxMode.get() === 'lite') return
      if (waveSeq < committedWaveRef.current) return
      committedWaveRef.current = waveSeq
      committedRef.current = { a: qA, b: qB }
      writeAbsorbKey(metricKey, { a: qA, b: qB })
      runDualCountRef.current(qA, qB, ABSORB_COUNT_MS)
      const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
      if (now - lastFlashTsRef.current >= ABSORB_FLASH_COOLDOWN_MS) {
        lastFlashTsRef.current = now
        if (flashTimerRef.current) {
          clearTimeout(flashTimerRef.current)
          timersRef.current.delete(flashTimerRef.current)
        }
        setImpact(s => ({ seq: s.seq + 1, tone: impTone, flash: true }))
        triggerImpactFx({
          valEl: valRef.current || wrapRef.current,
          tone: impTone,
          lite: false,
          ownedNodes: ownedNodesRef.current,
          ownedTimers: timersRef.current
        })
        const tFlash = setTimeout(() => {
          timersRef.current.delete(tFlash)
          if (flashTimerRef.current === tFlash) flashTimerRef.current = 0
          setImpact(s => (s.flash ? { ...s, flash: false } : s))
        }, ABSORB_CLASS_MS)
        flashTimerRef.current = tFlash
        timersRef.current.add(tFlash)
      }
    }, ABSORB_IMPACT_MS)

    impactTimersRef.current.add(tImpact)
    timersRef.current.add(tImpact)
  }, [
    qA,
    qB,
    animate,
    bidirectional,
    tone,
    primaryGainTone,
    primaryDropTone,
    secondaryGainTone,
    secondaryDropTone,
    metricKey,
    cancelPendingFx
  ])

  useEffect(() => {
    const wasLite = prevFxModeRef.current === 'lite'
    prevFxModeRef.current = fxMode
    if (wasLite || fxMode !== 'lite') return
    flightGenRef.current += 1
    cancelPendingFx()
    const latest = latestPairRef.current
    if (
      committedRef.current.a !== latest.a ||
      committedRef.current.b !== latest.b ||
      displayRef.current.a !== latest.a ||
      displayRef.current.b !== latest.b
    ) {
      committedWaveRef.current = nextWaveRef.current++
      committedRef.current = latest
      dispatchedRef.current = latest
      writeAbsorbKey(metricKey, latest)
      displayRef.current = latest
      setDisplay(latest)
    }
  }, [fxMode, metricKey, cancelPendingFx])

  const impClass = impact.seq ? (impact.seq % 2 === 1 ? 'is-impact-a' : 'is-impact-b') : ''
  return jsxs('span', {
    ref: wrapRef,
    className: cn('hsw-stat-wrap hsw-absorb', `is-${tone}`, `is-place-${placement}`, impact.flash && `is-imp-${impact.tone}`, impClass, className),
    title: title || undefined,
    children: [
      jsx('span', { ref: valRef, className: 'hsw-stat-val hsw-absorb-val', children: format(display.a, display.b) }, 'val')
    ]
  })
})

const StatusPulse = memo(function StatusPulse({ runSt, label, title }) {
  const valRef = useRef(null)
  const prevRef = useRef(runSt)
  const nodesRef = useRef(new Set())
  const timersRef = useRef(new Set())

  useEffect(
    () => () => {
      for (const id of timersRef.current) clearTimeout(id)
      timersRef.current.clear()
      for (const node of nodesRef.current) {
        try {
          node.remove()
        } catch {
          /* ignore */
        }
      }
      nodesRef.current.clear()
    },
    []
  )

  useEffect(() => {
    if (prevRef.current === runSt) return
    prevRef.current = runSt
    if (typeof window === 'undefined' || !valRef.current) return
    const tone =
      runSt === 'running'
        ? 'activated'
        : runSt === 'done' || runSt === 'closed'
          ? 'standby'
          : runSt === 'error' || runSt === 'failed' || runSt === 'blocked' || runSt === 'cancelled' || runSt === 'stopped'
            ? 'attention'
            : runSt === 'waiting' || runSt === 'idle'
              ? 'standby'
              : 'info'
    triggerImpactFx({
      valEl: valRef.current,
      tone,
      lite: $fxMode.get() === 'lite',
      ownedNodes: nodesRef.current,
      ownedTimers: timersRef.current
    })
  }, [runSt])

  const stLower = String(runSt || '').toLowerCase()
  return jsx('span', {
    ref: valRef,
    className: cn(
      'hsw-stat-val hsw-absorb-val hsw-foot-status',
      stLower === 'running' && 'is-running',
      (stLower === 'cancelled' || stLower === 'canceled' || stLower === 'stopped') && 'is-cancelled'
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

/**
 * hermes-swarm v7 — the fractal swarm cockpit of a session, inside that session.
 *
 * One contribution: `composer.top`. The host mounts one instance per composer
 * (main pane and every split/tile) and `useComposerSession()` answers for the
 * session that composer IS, so each chat draws its own swarm and nothing else.
 *
 * Antigravity-parity 4-tab cockpit:
 *   - Overview: NeedsYou banner, concise Goal card, collapsible "X of Y tasks done"
 *     accordion (+ active file locks), grouped Workstream cards with green/amber/red
 *     progress bars & inline drilldown, and "The team" preview cards;
 *   - Board: dark search & custom filter popover (no native <select>), resolved
 *     @sender -> @recipient headers, #seq · time, safe markdown rendering, and
 *     explicit expand/collapse + clean Reply footer;
 *   - Members: full-width TEAM + collapsible RETIRED cards with role-coded SVG
 *     avatars, full readable @name, objective, model, #seq, last-message preview,
 *     and smooth full-width Conversation Drawer on click;
 *   - Graph: Hive hex cluster / Mentions flow / interactive Timeline Scrubber.
 */

import {
  atom,
  PanelEmpty,
  PALETTE_AREA,
  KEYBINDS_AREA,
  SearchField,
  StatusDot,
  cn,
  host,
  useComposerSession,
  usePluginI18n,
  useQuery,
  useValue
} from '@hermes/plugin-sdk'
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const useSafeLayoutEffect = typeof window !== 'undefined' && typeof document !== 'undefined' ? useLayoutEffect : useEffect

const prefersReducedMotion = () =>
  typeof window !== 'undefined' &&
  typeof window.matchMedia === 'function' &&
  window.matchMedia('(prefers-reduced-motion: reduce)').matches

// JSX children given as an array need keys; this stamps them in one place.
const K = (...items) =>
  items
    .flat()
    .filter(item => item !== null && item !== undefined && item !== false)
    .map((item, index) =>
      item && typeof item === 'object' ? { ...item, key: item.key ?? `hsw-${index}` } : item
    )

const ID = 'hermes-swarm'
const WS_PATH = '/ws'
const EVENTS_PATH = '/events'
const STATE_MS = 4000
const STATE_SLOW_MS = 20000
const STREAM_FALLBACK_MS = 12000
const LANE_MS = 8000
const FEED_LIMIT = 60
const MD_CACHE_MAX = 250
const UI_KEY = 'ui.v3'
const UI_CAP = 40
const MIN_H = 180
const DEFAULT_H = 440
const MAX_FRACTION = 0.72

const TABS = ['overview', 'board', 'members', 'graph']

const $ui = atom({ expanded: {}, tab: {}, height: {}, scopeId: {}, openSteps: {} })

// Older persisted blobs may predate a key; read through defaults, never index raw.
const uiAt = (ui, key, field) => (ui && ui[field] && ui[field][key]) || undefined

const prune = state => {
  const keys = Object.keys((state && state.expanded) || {})
  if (keys.length <= UI_CAP) return state
  const keep = new Set(keys.slice(-UI_CAP))
  const grab = src => Object.fromEntries(Object.entries(src || {}).filter(([k]) => keep.has(k)))
  return {
    expanded: grab(state.expanded),
    tab: grab(state.tab),
    height: grab(state.height),
    scopeId: grab(state.scopeId),
    openSteps: state.openSteps || {}
  }
}

const patchUi = (_key, value) => {
  const cur = $ui.get()
  $ui.set(prune({ ...cur, ...value }))
}

const setExpanded = (key, on) => patchUi(key, { expanded: { ...($ui.get().expanded || {}), [key]: on } })
const setTab = (key, tab) => patchUi(key, { tab: { ...($ui.get().tab || {}), [key]: tab } })
const setHeight = (key, px) => patchUi(key, { height: { ...($ui.get().height || {}), [key]: px } })
const setScopeId = (key, scopeId) => patchUi(key, { scopeId: { ...($ui.get().scopeId || {}), [key]: scopeId } })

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
  if (v < 1000) return String(v)
  try {
    return new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 }).format(v)
  } catch {
    return `${Math.round(v / 100) / 10}k`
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
  review: 'review',
  waiting: 'parked',
  idle: 'parked',
  sleeping: 'parked',
  waiting_escalation: 'warn',
  pending: 'muted',
  queued: 'muted',
  blocked: 'bad',
  failed: 'bad',
  error: 'bad'
}

const isParkedState = state => ['waiting', 'idle', 'sleeping'].includes(String(state || '').toLowerCase())

const isWorkingState = state => ['active', 'working'].includes(String(state || '').toLowerCase())

const toneOf = m => {
  const ds = String((m && m.display_state) || '').toLowerCase()
  if (ds && TONE[ds]) return TONE[ds]
  const s = String((m && (m.state || m.status)) || '').toLowerCase()
  return TONE[s] || 'muted'
}

function StateDot({ m, state, className = '', title = '' }) {
  const effective = state || (m && (m.display_state || m.state || m.status)) || ''
  const tone = TONE[String(effective).toLowerCase()] || 'muted'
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

const stateWord = (t, m) => {
  const ds = String((m && m.display_state) || '').toLowerCase()
  const state = String((m && m.state) || '').toLowerCase()
  const status = String((m && m.status) || '').toLowerCase()
  if (ds === 'retired' || status === 'departed' || state === 'retired') return t('state.departed')
  if (ds === 'error' || state === 'error') return t('state.error')
  if (ds === 'working' || state === 'active' || state === 'working') return t('state.active')
  if (ds === 'waiting_escalation') return t('state.waiting')
  if (ds === 'waiting' || isParkedState(state)) return t('state.waiting')
  if (status === 'done' || state === 'done') return t('state.done')
  if (state === 'blocked') return t('state.blocked')
  if (state === 'failed') return t('state.failed')
  if (state === 'review') return t('state.review')
  if (state === 'queued' || state === 'pending') return t('state.queued')
  return status || state || t('state.unknown')
}

const label = m => String((m && (m.name || m.role || m.child || m.session)) || '').trim()

const normalizeAvatarRole = (explicit, roleProfile, name) => {
  const raw = String(explicit || '').toLowerCase().trim()
  if (['coordinator', 'lead', 'briefer', 'coder', 'documenter', 'verifier', 'refinery'].includes(raw)) {
    return raw
  }
  const combined = `${roleProfile || ''} ${name || ''}`.toLowerCase()
  if (/\b(coordinator|primary|orchestrator)\b/.test(combined)) return 'coordinator'
  if (/\b(lead|architect|manager|cto)\b/.test(combined)) return 'lead'
  if (/\b(briefer|brief|planner|research)\b/.test(combined)) return 'briefer'
  if (/\b(verifier|verify|tester|qa|audit|skeptic|review)\b/.test(combined)) return 'verifier'
  if (/\b(documenter|doc|docs|readme|writer)\b/.test(combined)) return 'documenter'
  if (/\b(refinery|merge|integrat)\b/.test(combined)) return 'refinery'
  return 'coder'
}

const isRetiredMember = m => {
  if (!m) return false
  if (m.group === 'retired') return true
  if (m.group === 'team') return false
  const st = String(m.state || '').toLowerCase()
  const status = String(m.status || '').toLowerCase()
  return st === 'retired' || status === 'departed' || st === 'closed'
}

const splitGoalFallback = goalText => {
  const raw = String(goalText || '').trim()
  if (!raw) return { title: '', subtitle: '' }
  const firstBreak = raw.search(/[\n.?!]\s|:\s/)
  if (firstBreak > 12 && firstBreak < 100) {
    return {
      title: raw.slice(0, firstBreak).trim(),
      subtitle: raw.slice(firstBreak + 1).trim()
    }
  }
  if (raw.length <= 96) return { title: raw, subtitle: '' }
  const cut = raw.lastIndexOf(' ', 92)
  const idx = cut > 40 ? cut : 92
  return { title: `${raw.slice(0, idx).trim()}…`, subtitle: raw.slice(idx).trim() }
}

// ── shared role-coded SVG avatars ──────────────────────────────────────────

function RoleAvatarGlyph({ role }) {
  const props = {
    viewBox: '0 0 24 24',
    width: '62%',
    height: '62%',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: '1.85',
    strokeLinecap: 'round',
    strokeLinejoin: 'round',
    'aria-hidden': 'true'
  }
  if (role === 'coordinator') {
    return jsxs('svg', {
      ...props,
      children: K(
        jsx('path', { d: 'M4 17h16l-1.5-8.5-4.2 3.5L12 6l-2.3 6-4.2-3.5L4 17z' }),
        jsx('path', { d: 'M6 20h12' })
      )
    })
  }
  if (role === 'lead') {
    return jsxs('svg', {
      ...props,
      children: K(
        jsx('circle', { cx: '12', cy: '12', r: '8.5' }),
        jsx('polygon', { points: '14.8 9.2 13 13 9.2 14.8 11 11 14.8 9.2' })
      )
    })
  }
  if (role === 'briefer') {
    return jsxs('svg', {
      ...props,
      children: K(
        jsx('path', { d: 'M12 3l1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9L12 3z' }),
        jsx('path', { d: 'M18 16v5' }),
        jsx('path', { d: 'M15.5 18.5h5' })
      )
    })
  }
  if (role === 'verifier') {
    return jsxs('svg', {
      ...props,
      children: K(
        jsx('path', { d: 'M12 3l7 3v5.5c0 4.5-3 8.1-7 9.5-4-1.4-7-5-7-9.5V6l7-3z' }),
        jsx('path', { d: 'M9 12.2l2.1 2.1 4-4.1' })
      )
    })
  }
  if (role === 'documenter') {
    return jsxs('svg', {
      ...props,
      children: K(
        jsx('path', { d: 'M7 3h7l5 5v13H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z' }),
        jsx('path', { d: 'M14 3v5h5' }),
        jsx('path', { d: 'M9 13h6' }),
        jsx('path', { d: 'M9 17h4' })
      )
    })
  }
  if (role === 'refinery') {
    return jsxs('svg', {
      ...props,
      children: K(
        jsx('circle', { cx: '7', cy: '6', r: '2.2' }),
        jsx('circle', { cx: '17', cy: '8', r: '2.2' }),
        jsx('circle', { cx: '7', cy: '18', r: '2.2' }),
        jsx('path', { d: 'M7 8.2v7.6' }),
        jsx('path', { d: 'M17 10.2c0 3.5-3 4.3-10 4.3' })
      )
    })
  }
  // coder (default)
  return jsxs('svg', {
    ...props,
    children: K(
      jsx('path', { d: 'M8.5 8L4.5 12l4 4' }),
      jsx('path', { d: 'M15.5 8l4 4-4 4' }),
      jsx('path', { d: 'M13.2 6.5l-2.4 11' })
    )
  })
}

export function RoleAvatar({ role = 'coder', size = 28, retired = false, className = '' }) {
  const norm = normalizeAvatarRole(role)
  return jsx('span', {
    className: cn('hsw-avatar', `is-${norm}`, retired && 'is-retired', className),
    style: { width: `${size}px`, height: `${size}px`, minWidth: `${size}px` },
    'aria-hidden': 'true',
    children: jsx(RoleAvatarGlyph, { role: norm })
  })
}

// ── lightweight safe markdown renderer ────────────────────────────────────

function renderInlineMd(text, keyPrefix = 'in') {
  const parts = String(text || '').split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g)
  return parts
    .filter(p => p !== '')
    .map((part, idx) => {
      const k = `${keyPrefix}-${idx}`
      if (part.startsWith('`') && part.endsWith('`') && part.length >= 2) {
        return jsx('code', { className: 'hsw-md-code', children: part.slice(1, -1) }, k)
      }
      if (part.startsWith('**') && part.endsWith('**') && part.length >= 4) {
        return jsx('strong', { className: 'hsw-md-bold', children: part.slice(2, -2) }, k)
      }
      // Highlight @mentions and #seq tokens gently inside plain runs
      const tokens = part.split(/(@[a-zA-Z0-9_-]+|#[0-9]+\b)/g)
      if (tokens.length === 1) return part
      return tokens
        .filter(Boolean)
        .map((tok, j) => {
          const tk = `${k}-${j}`
          if (tok.startsWith('@')) return jsx('span', { className: 'hsw-md-mention', children: tok }, tk)
          if (tok.startsWith('#') && /^#\d+$/.test(tok)) return jsx('span', { className: 'hsw-md-seq', children: tok }, tk)
          return tok
        })
    })
}

const _mdParseCache = new Map()

function parseMdBlocks(raw) {
  if (_mdParseCache.has(raw)) {
    const cached = _mdParseCache.get(raw)
    _mdParseCache.delete(raw)
    _mdParseCache.set(raw, cached)
    return cached
  }
  const blocks = []
  const segments = raw.split(/(```[\s\S]*?```)/g)
  segments.forEach((seg, segIdx) => {
    if (!seg) return
    if (seg.startsWith('```') && seg.endsWith('```') && seg.length >= 6) {
      const inner = seg.slice(3, -3).replace(/^[a-zA-Z0-9_-]+\r?\n/, '')
      blocks.push({ type: 'pre', key: `pre-${segIdx}`, text: inner.trimEnd() })
      return
    }
    const lines = seg.split(/\r?\n/)
    let listItems = []
    const flushList = tag => {
      if (!listItems.length) return
      blocks.push({ type: 'list', key: `ul-${segIdx}-${tag}`, items: listItems })
      listItems = []
    }
    lines.forEach((line, lineIdx) => {
      const trimmed = line.trim()
      if (!trimmed) {
        flushList(lineIdx)
        return
      }
      const bullet = trimmed.match(/^(?:[-*•])\s+(.*)$/)
      if (bullet) {
        listItems.push(bullet[1])
        return
      }
      flushList(lineIdx)
      const heading = trimmed.match(/^#{1,3}\s+(.*)$/)
      if (heading) {
        blocks.push({ type: 'h', key: `h-${segIdx}-${lineIdx}`, text: heading[1] })
        return
      }
      blocks.push({ type: 'p', key: `p-${segIdx}-${lineIdx}`, text: line })
    })
    flushList('end')
  })
  if (_mdParseCache.size >= MD_CACHE_MAX) {
    const oldest = _mdParseCache.keys().next().value
    if (oldest !== undefined) _mdParseCache.delete(oldest)
  }
  _mdParseCache.set(raw, blocks)
  return blocks
}

const MdText = memo(function MdText({ text }) {
  const raw = String(text || '')
  if (!raw.trim()) return null
  const parsed = useMemo(() => parseMdBlocks(raw), [raw])
  const blocks = parsed.map(b => {
    if (b.type === 'pre') {
      return jsx('pre', { className: 'hsw-md-pre', children: jsx('code', { children: b.text }) }, b.key)
    }
    if (b.type === 'list') {
      return jsx(
        'ul',
        {
          className: 'hsw-md-list',
          children: b.items.map((li, i) => jsx('li', { children: renderInlineMd(li, `${b.key}-${i}`) }, i))
        },
        b.key
      )
    }
    if (b.type === 'h') {
      return jsx('div', { className: 'hsw-md-h', children: renderInlineMd(b.text, b.key) }, b.key)
    }
    return jsx('p', { className: 'hsw-md-p', children: renderInlineMd(b.text, b.key) }, b.key)
  })
  return jsxs('div', { className: 'hsw-md', children: blocks })
})

// ── live activity & animated telemetry helpers ─────────────────────────────

function ActivityIcon({ kind }) {
  const k = String(kind || 'think').toLowerCase()
  const svgProps = {
    viewBox: '0 0 16 16',
    width: 12,
    height: 12,
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: '1.5',
    strokeLinecap: 'round',
    strokeLinejoin: 'round',
    className: 'hsw-act-ico',
    'aria-hidden': 'true'
  }
  if (k === 'read') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('path', { d: 'M1.5 8s2.4-4 6.5-4 6.5 4 6.5 4-2.4 4-6.5 4-6.5-4-6.5-4z' }, 'p1'),
        jsx('circle', { cx: '8', cy: '8', r: '1.8' }, 'c1')
      ]
    })
  }
  if (k === 'edit') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('path', { d: 'M11.2 2.3l2.5 2.5-7.7 7.7H3.5v-2.5l7.7-7.7z' }, 'p1'),
        jsx('path', { d: 'M9.6 3.9l2.5 2.5' }, 'p2')
      ]
    })
  }
  if (k === 'write') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('path', { d: 'M3.5 2.2h6l3 3v8.6h-9V2.2z' }, 'p1'),
        jsx('path', { d: 'M8 7v4' }, 'p2'),
        jsx('path', { d: 'M6 9h4' }, 'p3')
      ]
    })
  }
  if (k === 'run') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('path', { d: 'M3 4.5l3.5 3.5L3 11.5' }, 'p1'),
        jsx('path', { d: 'M8 11.5h5' }, 'p2')
      ]
    })
  }
  if (k === 'search') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('circle', { cx: '7', cy: '7', r: '4.2' }, 'c1'),
        jsx('path', { d: 'M10.2 10.2l3.3 3.3' }, 'p1')
      ]
    })
  }
  if (k === 'browser') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('circle', { cx: '8', cy: '8', r: '5.5' }, 'c1'),
        jsx('path', { d: 'M2.5 8h11' }, 'p1'),
        jsx('path', { d: 'M8 2.5c1.8 2 1.8 9 0 11' }, 'p2'),
        jsx('path', { d: 'M8 2.5c-1.8 2-1.8 9 0 11' }, 'p3')
      ]
    })
  }
  if (k === 'post') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('path', { d: 'M2.5 3.5h11v7.2H6.5l-3 2.5v-2.5h-1V3.5z' }, 'p1')
      ]
    })
  }
  if (k === 'spawn') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('circle', { cx: '4.5', cy: '3.5', r: '1.5' }, 'c1'),
        jsx('circle', { cx: '4.5', cy: '12.5', r: '1.5' }, 'c2'),
        jsx('circle', { cx: '11.5', cy: '6', r: '1.5' }, 'c3'),
        jsx('path', { d: 'M4.5 5v6M4.5 8c0-2 3-2 7-2' }, 'p1')
      ]
    })
  }
  if (k === 'submit') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('circle', { cx: '8', cy: '8', r: '5.5' }, 'c1'),
        jsx('path', { d: 'M5.5 8.2l1.8 1.8 3.4-3.6' }, 'p1')
      ]
    })
  }
  if (k === 'escalate') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('path', { d: 'M8 2.4L14 13H2L8 2.4z' }, 'p1'),
        jsx('path', { d: 'M8 6.5v3' }, 'p2'),
        jsx('circle', { cx: '8', cy: '11.2', r: '.6', fill: 'currentColor', stroke: 'none' }, 'c1')
      ]
    })
  }
  if (k === 'wait') {
    return jsxs('svg', {
      ...svgProps,
      children: [
        jsx('circle', { cx: '8', cy: '8', r: '5.5' }, 'c1'),
        jsx('path', { d: 'M8 5v3.2l2.2 1.3' }, 'p1')
      ]
    })
  }
  return jsxs('svg', {
    ...svgProps,
    children: [
      jsx('circle', { cx: '8', cy: '8', r: '2.4' }, 'c1'),
      jsx('path', { d: 'M8 2.2v1.6M8 12.2v1.6M2.2 8h1.6M12.2 8h1.6' }, 'p1')
    ]
  })
}

const LiveActivityPill = memo(function LiveActivityPill({ activity, working }) {
  if (!activity || !activity.label) return null
  const kind = String(activity.kind || 'think').toLowerCase()
  return jsxs('span', {
    className: cn('hsw-activity-pill', `is-${kind}`),
    title: activity.detail || activity.label,
    children: [
      jsx(ActivityIcon, { kind }, 'ico'),
      jsx('span', { className: 'hsw-activity-label', children: activity.label }, 'lbl'),
      working
        ? jsxs(
            'span',
            {
              className: 'hsw-eq-bars',
              'aria-hidden': 'true',
              children: [
                jsx('span', { className: 'hsw-eq-bar' }, 'b1'),
                jsx('span', { className: 'hsw-eq-bar' }, 'b2'),
                jsx('span', { className: 'hsw-eq-bar' }, 'b3')
              ]
            },
            'eq'
          )
        : null
    ]
  })
})

function useCountUp(target, durationMs = 450) {
  const numTarget = Number(target) || 0
  const [state, setState] = useState(() => ({ display: numTarget, delta: 0, bumpId: 0 }))
  const prevRef = useRef(numTarget)

  useEffect(() => {
    const prev = prevRef.current
    if (prev === numTarget) return undefined
    prevRef.current = numTarget
    const diff = numTarget - prev

    if (typeof window === 'undefined' || typeof requestAnimationFrame !== 'function' || prefersReducedMotion()) {
      setState(s => ({
        display: numTarget,
        delta: diff > 0 ? diff : 0,
        bumpId: diff > 0 ? s.bumpId + 1 : s.bumpId
      }))
      return undefined
    }

    let rafId = 0
    let clearTimer = 0
    const startTs = typeof performance !== 'undefined' ? performance.now() : Date.now()

    setState(s => ({
      display: prev,
      delta: diff > 0 ? diff : 0,
      bumpId: diff > 0 ? s.bumpId + 1 : s.bumpId
    }))

    if (diff > 0) {
      clearTimer = setTimeout(() => {
        setState(s => (s.delta ? { ...s, delta: 0 } : s))
      }, 1050)
    }

    const tick = now => {
      const elapsed = (typeof now === 'number' ? now : Date.now()) - startTs
      const progress = Math.min(1, elapsed / durationMs)
      const eased = 1 - (1 - progress) ** 3
      const nextVal = prev + diff * eased
      setState(s => ({ ...s, display: progress >= 1 ? numTarget : nextVal }))
      if (progress < 1) rafId = requestAnimationFrame(tick)
    }
    rafId = requestAnimationFrame(tick)

    return () => {
      if (rafId) cancelAnimationFrame(rafId)
      if (clearTimer) clearTimeout(clearTimer)
    }
  }, [numTarget, durationMs])

  return state
}

const FootMetric = memo(function FootMetric({ rawValue, format, deltaFormat, tone = 'neutral', className = '' }) {
  const { display, delta, bumpId } = useCountUp(rawValue, 450)
  const [bumping, setBumping] = useState(false)

  useEffect(() => {
    if (!bumpId || prefersReducedMotion()) return undefined
    setBumping(true)
    const timer = setTimeout(() => setBumping(false), 600)
    return () => clearTimeout(timer)
  }, [bumpId])

  return jsxs('span', {
    className: cn('hsw-stat-wrap', `is-${tone}`, bumping && 'is-bump', className),
    children: [
      jsx('span', { className: 'hsw-stat-val', children: format(display) }, 'val'),
      delta > 0
        ? jsx(
            'span',
            {
              className: 'hsw-stat-delta',
              'aria-hidden': 'true',
              children: `+${deltaFormat ? deltaFormat(delta) : num(delta)}`
            },
            `d-${bumpId}`
          )
        : null
    ]
  })
})

// ── data hooks ─────────────────────────────────────────────────────────────

function useSwarmEvents(ctx, viewer, alive, onHint) {
  const [live, setLive] = useState(false)
  const onHintRef = useRef(onHint)
  onHintRef.current = onHint

  useEffect(() => {
    if (!alive || !viewer || !ctx?.rest) {
      setLive(false)
      return undefined
    }
    let closed = false
    let rafId = 0
    let pendingMsg = null

    const scheduleFlush = () => {
      if (closed || rafId) return
      const run = () => {
        rafId = 0
        if (closed) return
        const msg = pendingMsg
        pendingMsg = null
        if (onHintRef.current) onHintRef.current(msg)
      }
      if (typeof requestAnimationFrame === 'function') {
        rafId = requestAnimationFrame(run)
      } else {
        rafId = setTimeout(run, 0)
      }
    }

    const cancelFlush = () => {
      if (!rafId) return
      if (typeof cancelAnimationFrame === 'function' && typeof requestAnimationFrame === 'function') {
        cancelAnimationFrame(rafId)
      } else {
        clearTimeout(rafId)
      }
      rafId = 0
    }

    if (typeof ctx.socket === 'function') {
      let dispose = null
      try {
        dispose = ctx.socket(`${WS_PATH}?viewer=${encodeURIComponent(viewer)}`, msg => {
          if (closed) return
          if (msg && msg.type === 'error') {
            setLive(false)
            return
          }
          setLive(true)
          pendingMsg = msg || null
          scheduleFlush()
        })
      } catch {
        setLive(false)
      }
      return () => {
        closed = true
        setLive(false)
        cancelFlush()
        try {
          if (typeof dispose === 'function') dispose()
        } catch {
          /* already gone */
        }
      }
    }

    if (typeof EventSource === 'undefined') {
      setLive(false)
      return undefined
    }

    let stream = null
    const bump = ev => {
      if (closed) return
      let parsed = null
      if (ev && typeof ev.data === 'string' && ev.data) {
        try {
          parsed = JSON.parse(ev.data)
        } catch {
          parsed = null
        }
      }
      pendingMsg = parsed
      scheduleFlush()
    }
    try {
      stream = new EventSource(`/api/plugins/${ID}${EVENTS_PATH}?viewer=${encodeURIComponent(viewer)}`)
      stream.onopen = () => !closed && setLive(true)
      stream.onmessage = bump
      if (typeof stream.addEventListener === 'function') stream.addEventListener('state', bump)
      stream.onerror = () => !closed && setLive(false)
    } catch {
      setLive(false)
    }
    return () => {
      closed = true
      setLive(false)
      cancelFlush()
      try {
        stream?.close()
      } catch {
        /* already gone */
      }
    }
  }, [ctx, viewer, alive])

  return { live }
}

function useSwarm(ctx, viewer, scopeId, expanded, streaming = false) {
  const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
  return useQuery({
    queryKey: [ID, 'state', viewer, scopeId || ''],
    queryFn: () => ctx.rest(`/state?viewer=${encodeURIComponent(viewer)}${scopeParam}`),
    enabled: Boolean(viewer),
    refetchInterval: () =>
      typeof document !== 'undefined' && document.hidden
        ? false
        : streaming
          ? STREAM_FALLBACK_MS
          : expanded
            ? STATE_MS
            : STATE_SLOW_MS,
    refetchOnWindowFocus: true,
    staleTime: 1500,
    retry: 0,
    placeholderData: (prev, prevQuery) => (prevQuery && prevQuery.queryKey[2] === viewer ? prev : undefined)
  })
}

function useTelemetry(ctx, viewer, scopeId, enabled) {
  const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
  return useQuery({
    queryKey: [ID, 'telemetry', viewer, scopeId || ''],
    queryFn: () => ctx.rest(`/telemetry?viewer=${encodeURIComponent(viewer)}${scopeParam}`),
    enabled: Boolean(viewer && enabled),
    refetchInterval: 15000,
    staleTime: 8000,
    retry: 0
  })
}

function useLane(ctx, viewer, member, scopeId, enabled) {
  const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
  return useQuery({
    queryKey: [ID, 'lane', viewer, member, scopeId || ''],
    queryFn: () =>
      ctx.rest(
        `/transcript?viewer=${encodeURIComponent(viewer)}&member=${encodeURIComponent(member)}${scopeParam}&limit=${FEED_LIMIT}`
      ),
    enabled: Boolean(enabled && viewer && member),
    refetchInterval: LANE_MS,
    staleTime: 4000,
    retry: 0
  })
}

// ── the band (collapsed composer strip) ────────────────────────────────────

function Band({ t, data, expanded, onToggle, offline }) {
  const counts = data.tree_counts || data.counts || {}
  const active = Number(counts.active) || 0
  const total = Number(counts.members) || 0
  const unread = Number((data.viewer || {}).unread) || 0
  const swarmInfo = data.root_swarm || data.swarm || {}
  const short = swarmInfo.short || ''
  const closed = Boolean((data.status || {}).closed)
  const needsYou = !closed && Boolean((data.awaiting || {}).needs_you ?? (data.overview || {}).needs_you)
  const awaiting = closed ? 0 : Number((data.awaiting || {}).total) || 0

  return jsxs('button', {
    type: 'button',
    className: 'hsw-band',
    'aria-expanded': expanded,
    'aria-controls': `hsw-panel-${short}`,
    'aria-label': t('band.label', short, active, total),
    onClick: onToggle,
    'data-state': expanded ? 'open' : 'closed',
    children: K(
      jsx(StatusDot, {
        tone: closed ? 'muted' : needsYou ? 'warn' : active > 0 ? 'good' : 'muted',
        className: 'hsw-band-dot',
        'aria-hidden': 'true'
      }),
      jsx('span', { className: 'hsw-band-title', children: t('band.title') }),
      jsx('span', { className: 'hsw-mono hsw-band-room', children: short }),
      jsx('span', {
        className: 'hsw-band-count',
        children: closed
          ? t('band.closed')
          : active > 0
            ? t('band.active', active, total)
            : t('band.idle', total)
      }),
      needsYou
        ? jsx('span', {
            className: 'hsw-pill hsw-pill-wait',
            title: t('overview.needsYou'),
            children: `? ${t('overview.needsYouBadge')}`
          })
        : null,
      unread > 0 ? jsx('span', { className: 'hsw-pill', title: t('band.unread', unread), children: unread }) : null,
      !needsYou && awaiting > 0
        ? jsx('span', {
            className: 'hsw-pill hsw-pill-wait',
            title: t('await', awaiting),
            children: `⏳ ${awaiting}`
          })
        : null,
      offline ? jsx('span', { className: 'hsw-band-offline', children: t('band.offline') }) : null,
      jsx('span', { className: 'hsw-band-caret', 'aria-hidden': 'true', children: expanded ? '⌄' : '⌃' })
    )
  })
}

// ── panel chrome & scope selector ──────────────────────────────────────────

const Head = memo(function Head({ t, data, tab, onTab, onClose }) {
  const counts = data.counts || {}
  const headerCounts = data.tree_counts || counts
  const closed = Boolean((data.status || {}).closed)
  const overview = data.overview || {}
  const needsYou = !closed && Boolean((data.awaiting || {}).needs_you ?? overview.needs_you)
  const swarmInfo = data.root_swarm || data.swarm || {}
  const activeScope = data.active_scope || {}
  const goalTitle = overview.goal_title || splitGoalFallback(overview.goal).title
  const panelHeading = goalTitle || `${t('panel.title')} ${swarmInfo.short || ''}`.trim()
  const activeMembers = Number(headerCounts.active) || 0

  const tabCount = name => {
    if (name === 'board') return Number(counts.messages) || (data.messages || []).length || 0
    if (name === 'members') return Number(counts.members) || (data.members || []).length || 0
    return 0
  }

  return jsxs('header', {
    className: 'hsw-head-wrap',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-head',
          children: [
            jsx('span', { className: 'hsw-head-title', title: overview.goal || panelHeading, children: panelHeading }, 'title'),
            activeScope.scope_id && activeScope.scope_id !== 'all' && activeScope.label
              ? jsx('span', { className: 'hsw-head-scope', children: activeScope.label }, 'scope')
              : null,
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            jsxs(
              'span',
              {
                className: cn('hsw-live-badge', closed ? 'is-closed' : activeMembers > 0 ? 'is-live' : 'is-idle'),
                children: [
                  jsx('span', { className: 'hsw-live-dot', 'aria-hidden': 'true' }, 'dot'),
                  jsx('span', { children: closed ? t('band.closed') : t('panel.live') }, 'lbl')
                ]
              },
              'live'
            ),
            jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-icon-btn',
                onClick: onClose,
                'aria-label': t('panel.close'),
                title: t('panel.close'),
                children: '✕'
              },
              'close'
            )
          ]
        },
        'top'
      ),
      jsx(
        'div',
        {
          className: 'hsw-tabs',
          role: 'tablist',
          'aria-label': t('panel.tabs'),
          children: TABS.map(name => {
            const cnt = tabCount(name)
            return jsx(
              'button',
              {
                type: 'button',
                role: 'tab',
                'aria-selected': tab === name,
                className: cn('hsw-tab', tab === name && 'is-on', name === 'overview' && needsYou && 'has-alert'),
                onClick: () => onTab(name),
                children: [
                  jsx('span', { children: t(`tab.${name}`) }, 'lbl'),
                  name === 'overview' && needsYou
                    ? jsx('span', { className: 'hsw-tab-alert', children: '!' }, 'alert')
                    : cnt > 0
                      ? jsx('span', { className: 'hsw-tab-n', children: num(cnt) }, 'cnt')
                      : null
                ]
              },
              name
            )
          })
        },
        'tabs'
      )
    ]
  })
})

function Breadcrumbs({ t, data, onSelectScope }) {
  const activeScope = data.active_scope || {}
  const tree = data.scopes_tree || []
  if (tree.length <= 1) return null

  const treeCounts = data.tree_counts || data.counts || {}
  const isAll = activeScope.scope_id === 'all'
  const allTotal = Number(treeCounts.members ?? tree.reduce((acc, s) => acc + (Number(s.member_count) || 0), 0)) || 0

  return jsxs('nav', {
    className: 'hsw-breadcrumbs',
    'aria-label': t('scope.breadcrumbs'),
    children: K(
      jsxs('button', {
        type: 'button',
        className: cn('hsw-crumb', isAll && 'is-active'),
        'aria-current': isAll ? 'page' : undefined,
        onClick: () => onSelectScope('all'),
        children: K(
          jsx('span', { children: t('scope.all') }),
          jsx('span', { className: 'hsw-crumb-count', children: `(${allTotal})` })
        )
      }),
      jsx('span', { className: 'hsw-crumb-sep', 'aria-hidden': 'true', children: '|' }),
      ...tree.map((s, idx) => {
        const isCurrent = activeScope.scope_id === s.scope_id
        const showIter = Number(s.max_attempts) > 1 || Number(s.attempt) > 1 || Number(s.depth) > 0
        const countLabel =
          Number(s.active_count) > 0
            ? `${Number(s.active_count)}/${Number(s.member_count) || 0}`
            : String(Number(s.member_count) || 0)
        return jsxs(
          'span',
          {
            className: 'hsw-crumb-group',
            children: K(
              idx > 0 ? jsx('span', { className: 'hsw-crumb-sep', 'aria-hidden': 'true', children: '▸' }) : null,
              jsxs('button', {
                type: 'button',
                className: cn('hsw-crumb', isCurrent && 'is-active'),
                'aria-current': isCurrent ? 'page' : undefined,
                onClick: () => onSelectScope(s.scope_id),
                children: K(
                  jsx('span', { children: s.label || s.scope_id }),
                  jsx('span', { className: 'hsw-crumb-count', children: `(${countLabel})` }),
                  showIter
                    ? jsx('span', {
                        className: 'hsw-crumb-iter',
                        children: `[iter ${Number(s.attempt) || 1}/${Number(s.max_attempts) || 1}]`
                      })
                    : null
                )
              })
            )
          },
          s.scope_id
        )
      })
    )
  })
}

const Foot = memo(function Foot({ t, data, telemetry, now }) {
  const status = data.status || {}
  const totals = (telemetry || {}).totals || {}
  const counts = data.tree_counts || data.counts || {}
  const headSeq = Number(data.board_head_seq ?? data.head_seq) || 0
  const callsVal = Number(totals.tool_calls || totals.calls) || 0
  const tokVal = Number(totals.proc) || 0
  const costVal = Number(totals.cost) || 0
  const hasCost = Boolean(money(costVal))
  const runSt = status.run_status || 'empty'

  return jsxs('footer', {
    className: 'hsw-foot',
    children: [
      jsx('span', { className: 'hsw-stat-wrap', children: t('panel.counts', Number(counts.active) || 0, Number(counts.members) || 0) }, 'counts'),
      jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }, 'sep-seq'),
      jsx(
        FootMetric,
        {
          rawValue: headSeq,
          tone: 'info',
          format: v => t('foot.head', Math.round(v)),
          deltaFormat: d => Math.round(d)
        },
        'seq'
      ),
      callsVal ? jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }, 'sep-calls') : null,
      callsVal
        ? jsx(
            FootMetric,
            {
              rawValue: callsVal,
              tone: 'good',
              format: v => t('panel.calls', num(Math.round(v))),
              deltaFormat: d => num(Math.round(d))
            },
            'calls'
          )
        : null,
      tokVal ? jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }, 'sep-tok') : null,
      tokVal
        ? jsx(
            FootMetric,
            {
              rawValue: tokVal,
              tone: 'neutral',
              format: v => `${num(Math.round(v))} tok`,
              deltaFormat: d => num(Math.round(d))
            },
            'tok'
          )
        : null,
      hasCost ? jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }, 'sep-cost') : null,
      hasCost
        ? jsx(
            FootMetric,
            {
              rawValue: costVal,
              tone: 'warn',
              format: v => money(v) || '$0.00',
              deltaFormat: d => (d >= 0.01 ? `$${d.toFixed(2)}` : '')
            },
            'cost'
          )
        : null,
      totals.cacheHitRate
        ? jsx('span', { className: 'hsw-foot-right', children: t('foot.cache', Math.round(totals.cacheHitRate * 100)) }, 'cache')
        : null,
      jsx(
        'span',
        {
          className: cn('hsw-foot-status', totals.cacheHitRate ? '' : 'hsw-foot-right', runSt === 'running' && 'is-running'),
          children: t('foot.status', runSt)
        },
        'status'
      ),
      now > 0 ? jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }, 'sep-now') : null,
      now > 0 ? jsx('span', { children: t('foot.updated', now) }, 'updated') : null
    ]
  })
})

// ── overview ──────────────────────────────────────────────────────────────

function deriveWorkstreamsFallback(data) {
  const overview = data.overview || {}
  if (Array.isArray(overview.workstreams) && overview.workstreams.length) {
    return overview.workstreams
  }
  const threads = overview.threads || []
  if (threads.length && threads.length <= 6) {
    return threads.map(th => ({
      id: String(th.id || th.title),
      title: String(th.title || th.id || ''),
      description: th.owner ? `@${th.owner}` : '',
      state: th.state || 'queued',
      done: Number(th.done) || (th.state === 'done' ? 1 : 0),
      total: Number(th.total) || 1,
      scope_id: th.scope_id || '',
      is_child_scope: Boolean(th.scope_id && th.scope_id !== (data.root_swarm || {}).id && th.total != null),
      step_ids: []
    }))
  }
  const steps = data.steps || []
  if (!steps.length) return []
  const done = steps.filter(s => ['done', 'skipped'].includes(String(s.status || s.state || '').toLowerCase())).length
  const blocked = steps.some(s => ['failed', 'blocked', 'error'].includes(String(s.status || s.state || '').toLowerCase()))
  const active = steps.some(s => isWorkingState(s.status || s.state))
  return [
    {
      id: 'all-work',
      title: 'Swarm workstream',
      description: `${done} of ${steps.length} steps completed`,
      state: blocked ? 'blocked' : active ? 'active' : done === steps.length ? 'done' : 'queued',
      done,
      total: steps.length,
      scope_id: (data.active_scope || {}).scope_id || '',
      is_child_scope: false,
      step_ids: steps.map(s => s.id)
    }
  ]
}

function progressTone(state, done, total) {
  const s = String(state || '').toLowerCase()
  if (s === 'blocked' || s === 'failed' || s === 'error') return 'bad'
  if (s === 'done' || (total > 0 && done >= total)) return 'good'
  if (s === 'active' || s === 'working') return 'active'
  if (s === 'review') return 'review'
  if (s === 'waiting_escalation') return 'warn'
  return 'muted'
}

function WorkstreamDetail({ t, data, workstream, onBack, onSelectScope }) {
  const [showRawEvidence, setShowRawEvidence] = useState(false)
  const allSteps = data.steps || []
  const stepIdSet = new Set((workstream.step_ids || []).map(Number))
  const scopedSteps = stepIdSet.size
    ? allSteps.filter(s => stepIdSet.has(Number(s.id || s.step_id)))
    : workstream.scope_id
      ? allSteps.filter(s => s.scope_id === workstream.scope_id)
      : allSteps

  const claimsSummary = (data.overview || {}).claims_summary || {}
  const allDeliverables = claimsSummary.deliverables || (data.artifacts || []).filter(a => a.type !== 'evidence')
  const deliverables = allDeliverables.filter(
    a => !workstream.scope_id || !a.scope_id || a.scope_id === workstream.scope_id || stepIdSet.has(Number(a.step_id))
  )
  const rawEvidence = (data.artifacts || []).filter(
    a => a.type === 'evidence' && (!workstream.scope_id || !a.scope_id || a.scope_id === workstream.scope_id)
  )
  const rawCount = workstream.raw_evidence_count ?? rawEvidence.length
  const done = Number(workstream.done) || 0
  const total = Number(workstream.total) || scopedSteps.length || 0
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0
  const pTone = progressTone(workstream.state, done, total)

  return jsxs('div', {
    className: 'hsw-rows hsw-overview',
    children: K(
      jsxs('div', {
        className: 'hsw-drill-head',
        children: K(
          jsx('button', {
            type: 'button',
            className: 'hsw-back-btn',
            onClick: onBack,
            children: `‹ ${t('overview.back')}`
          }),
          jsx('span', { className: 'hsw-spacer' }),
          workstream.is_child_scope && workstream.scope_id
            ? jsx('button', {
                type: 'button',
                className: 'hsw-link-btn',
                onClick: () => onSelectScope(workstream.scope_id),
                children: t('scope.open')
              })
            : null
        )
      }),
      jsxs('div', {
        className: 'hsw-card hsw-drill-summary',
        children: K(
          jsxs('div', {
            className: 'hsw-ws-top',
            children: K(
              jsx(StateDot, { state: workstream.state }),
              jsx('span', { className: 'hsw-ws-title', children: workstream.title }),
              jsx('span', { className: cn('hsw-ws-state', `is-${pTone}`), children: stateWord(t, { state: workstream.state }) }),
              jsx('span', { className: 'hsw-spacer' }),
              jsx('div', {
                className: 'hsw-prog-wrap',
                children: K(
                  jsx('div', {
                    className: 'hsw-prog-track',
                    children: jsx('div', {
                      className: cn('hsw-prog-fill', `is-${pTone}`),
                      style: { transform: `scaleX(${(pct / 100).toFixed(3)})` }
                    })
                  }),
                  jsx('span', { className: 'hsw-mono', children: `${done}/${total}` })
                )
              })
            )
          }),
          workstream.description ? jsx('div', { className: 'hsw-ws-desc', children: workstream.description }) : null
        )
      }),
      scopedSteps.length
        ? jsxs('section', {
            className: 'hsw-section',
            children: K(
              jsx('div', { className: 'hsw-section-label', children: `${t('overview.tasks')} · ${scopedSteps.length}` }),
              ...scopedSteps.map(s => {
                const sub = s.sub_progress || null
                return jsxs(
                  'div',
                  {
                    className: 'hsw-task-row',
                    title: s.goal || '',
                    children: K(
                      jsx(StateDot, { m: s }),
                      jsx('span', { className: 'hsw-task-name', children: s.name || s.role || `#${s.id}` }),
                      s.role_profile ? jsx('span', { className: 'hsw-chip', children: s.role_profile }) : null,
                      s.attempt > 1 ? jsx('span', { className: 'hsw-mono hsw-muted', children: `×${s.attempt}` }) : null,
                      sub && sub.frozen ? jsx('span', { className: 'hsw-freeze-badge', children: t('steps.freeze') }) : null,
                      jsx('span', { className: 'hsw-spacer' }),
                      jsx('span', { className: 'hsw-task-state', children: stateWord(t, s) })
                    )
                  },
                  String(s.id || s.step_id)
                )
              })
            )
          })
        : null,
      deliverables.length
        ? jsxs('section', {
            className: 'hsw-section',
            children: K(
              jsx('div', { className: 'hsw-section-label', children: `${t('overview.deliverables')} · ${deliverables.length}` }),
              ...deliverables.slice(0, 12).map(a =>
                jsxs(
                  'div',
                  {
                    className: 'hsw-task-row',
                    children: K(
                      jsx('span', { className: 'hsw-chip', children: String(a.type || 'artifact') }),
                      jsx('span', { className: 'hsw-task-name', children: String(a.name || '') }),
                      jsx('span', { className: 'hsw-spacer' }),
                      a.producer_label ? jsx('span', { className: 'hsw-muted', children: `@${a.producer_label}` }) : null
                    )
                  },
                  String(a.id || a.name)
                )
              )
            )
          })
        : null,
      rawCount > 0
        ? jsxs('div', {
            className: 'hsw-evidence-collapse',
            children: K(
              jsxs('button', {
                type: 'button',
                className: 'hsw-accordion-btn',
                'aria-expanded': showRawEvidence,
                onClick: () => setShowRawEvidence(v => !v),
                children: K(
                  jsx('span', { className: 'hsw-muted', children: t('overview.rawEvidence', rawCount) }),
                  jsx('span', { className: 'hsw-spacer' }),
                  jsx('span', { className: 'hsw-dim', children: showRawEvidence ? '⌄' : '›' })
                )
              }),
              showRawEvidence && rawEvidence.length
                ? jsx('div', {
                    className: 'hsw-accordion-body',
                    children: rawEvidence.slice(0, 20).map(a =>
                      jsxs(
                        'div',
                        {
                          className: 'hsw-task-row',
                          children: K(
                            jsx('span', { className: 'hsw-mono hsw-muted', children: a.name }),
                            jsx('span', { className: 'hsw-spacer' }),
                            a.producer_label ? jsx('span', { className: 'hsw-muted', children: `@${a.producer_label}` }) : null
                          )
                        },
                        String(a.id || a.name)
                      )
                    )
                  })
                : null
            )
          })
        : null
    )
  })
}

function wsChipTone(mm) {
  if (isRetiredMember(mm)) return 'retired'
  const s = String((mm && (mm.display_state || mm.state)) || '').toLowerCase()
  if (s === 'working' || s === 'active') return 'working'
  if (s === 'review') return 'review'
  if (s === 'waiting_escalation' || (mm && mm.waiting_on_label)) return 'warn'
  if (s === 'blocked' || s === 'failed' || s === 'error') return 'bad'
  if (isParkedState(s)) return 'parked'
  return 'muted'
}

const WorkstreamCard = memo(function WorkstreamCard({ t, ws, onSelectWorkstream, onSelectMember }) {
  const done = Number(ws.done) || 0
  const total = Number(ws.total) || 0
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0
  const pTone = progressTone(ws.state, done, total)
  const wsMembers = Array.isArray(ws.members) ? ws.members : []
  const isLive = ws.state === 'active' || wsMembers.some(mm => isWorkingState(mm.display_state || mm.state))
  const tele = ws.telemetry || {}
  const calls = Number(tele.tool_calls || tele.calls) || 0
  const tok = Number(tele.tokens || tele.proc) || 0
  const teleLabel = calls || tok ? [calls ? `${num(calls)}c` : '', tok ? `${num(tok)} tok` : ''].filter(Boolean).join(' · ') : ''
  const activeAct = ws.active_activity && ws.active_activity.label ? ws.active_activity : null
  const shownMembers = wsMembers.slice(0, 6)
  const overflowMembers = Math.max(0, wsMembers.length - 6)

  return jsxs('div', {
    role: 'button',
    tabIndex: 0,
    className: cn('hsw-card hsw-ws-card', isLive && 'is-live'),
    onClick: () => onSelectWorkstream(ws.id),
    onKeyDown: e => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault()
        onSelectWorkstream(ws.id)
      }
    },
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-ws-top',
          children: [
            jsx(StateDot, { state: ws.state }, 'dot'),
            jsx('span', { className: 'hsw-ws-title', children: ws.title }, 'title'),
            jsx('span', { className: cn('hsw-ws-state', `is-${pTone}`), children: stateWord(t, { state: ws.state }) }, 'st'),
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            teleLabel ? jsx('span', { className: 'hsw-mono hsw-ws-tele', children: teleLabel }, 'tele') : null,
            jsxs(
              'div',
              {
                className: 'hsw-prog-wrap',
                children: [
                  jsx(
                    'div',
                    {
                      className: 'hsw-prog-track',
                      children: jsx('div', {
                        className: cn('hsw-prog-fill', `is-${pTone}`),
                        style: { transform: `scaleX(${(pct / 100).toFixed(3)})` }
                      })
                    },
                    'track'
                  ),
                  jsx('span', { className: 'hsw-mono hsw-muted', children: `${done}/${total}` }, 'cnt'),
                  jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: '›' }, 'chev')
                ]
              },
              'prog'
            )
          ]
        },
        'top'
      ),
      shownMembers.length
        ? jsxs(
            'div',
            {
              className: 'hsw-ws-members',
              children: [
                ...shownMembers.map(mm => {
                  const chipName = String(mm.name || mm.role || mm.session || 'agent').trim()
                  const chipTone = wsChipTone(mm)
                  return jsxs(
                    'span',
                    {
                      role: mm.session ? 'button' : undefined,
                      tabIndex: mm.session ? 0 : undefined,
                      className: cn('hsw-ws-chip', `is-${chipTone}`),
                      title: mm.waiting_on_label
                        ? `${chipName} · ${t('overview.waitingOn', mm.waiting_on_label)}`
                        : `${chipName} · ${stateWord(t, mm)}`,
                      onClick: e => {
                        e.stopPropagation()
                        if (mm.session && onSelectMember) onSelectMember(mm.session)
                      },
                      onKeyDown: e => {
                        if ((e.key === 'Enter' || e.key === ' ') && mm.session && onSelectMember) {
                          e.stopPropagation()
                          e.preventDefault()
                          onSelectMember(mm.session)
                        }
                      },
                      children: [
                        jsx('span', { className: cn('hsw-ws-chip-dot', `is-${chipTone}`), 'aria-hidden': 'true' }, 'd'),
                        jsx('span', { children: `@${chipName}` }, 'n')
                      ]
                    },
                    String(mm.session || chipName)
                  )
                }),
                overflowMembers > 0
                  ? jsx('span', { className: 'hsw-ws-chip-more', children: `+${overflowMembers}` }, 'more')
                  : null
              ]
            },
            'members'
          )
        : null,
      activeAct
        ? jsxs(
            'div',
            {
              className: 'hsw-ws-whisper',
              title: activeAct.detail || activeAct.label,
              children: [
                jsx(ActivityIcon, { kind: activeAct.kind }, 'ico'),
                jsx('span', { className: 'hsw-ellipsis', children: activeAct.label }, 'lbl')
              ]
            },
            'whisper'
          )
        : ws.description
          ? jsx('div', { className: 'hsw-ws-desc', children: ws.description }, 'desc')
          : null
    ]
  })
})

const TeamCard = memo(function TeamCard({ t, tm, onSelectMember }) {
  const name = String(tm.name || tm.role || 'Coordinator').trim()
  const retired = isRetiredMember(tm)
  const working = !retired && isWorkingState(tm.display_state || tm.state)
  const parked = !retired && !working && isParkedState(tm.display_state || tm.state)
  const liveAct = working && tm.live_activity && tm.live_activity.label ? tm.live_activity : null
  const preview = String(tm.last_message_preview || tm.objective || '').trim()

  return jsxs('button', {
    type: 'button',
    className: cn('hsw-card hsw-team-card', working && 'is-live'),
    onClick: () => tm.session && onSelectMember(tm.session),
    children: [
      jsx(
        RoleAvatar,
        {
          role: normalizeAvatarRole(tm.avatar_role, tm.role_profile, name),
          size: 32,
          retired
        },
        'av'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-team-info',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-team-top',
                children: [
                  jsx('span', { className: 'hsw-team-name', children: name }, 'name'),
                  tm.state || tm.display_state ? jsx(StateDot, { m: tm }, 'dot') : null,
                  parked && !liveAct
                    ? jsx('span', { className: 'hsw-parked-chip', title: t('members.parkedHint'), children: t('overview.parkedZero') }, 'pk')
                    : null,
                  tm.waiting_on_label
                    ? jsx('span', { className: 'hsw-handoff-chip', children: t('overview.waitingOn', tm.waiting_on_label) }, 'wo')
                    : null,
                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                  tm.last_seq ? jsx('span', { className: 'hsw-mono hsw-dim', children: `#${tm.last_seq}` }, 'seq') : null
                ]
              },
              'top'
            ),
            liveAct ? jsx(LiveActivityPill, { activity: liveAct, working: true }, 'act') : null,
            preview ? jsx('div', { className: 'hsw-team-preview', children: preview }, 'prev') : null
          ]
        },
        'info'
      )
    ]
  })
})

const Overview = memo(function Overview({
  t,
  data,
  activeWorkstreamId,
  onSelectWorkstream,
  onSelectScope,
  onSelectMember,
  onOpenBoardSeq
}) {
  const [tasksOpen, setTasksOpen] = useState(false)
  const [goalExpanded, setGoalExpanded] = useState(false)

  const overview = data.overview || {}
  const isClosed = Boolean((data.status || {}).closed)
  const awaiting = data.awaiting || {}
  const needsYou = !isClosed && Boolean(awaiting.needs_you ?? overview.needs_you)
  const humanEscalations = useMemo(() => {
    if (isClosed) return []
    const explicit = Array.isArray(awaiting.human_escalations) ? awaiting.human_escalations : []
    if (explicit.length) return explicit.slice(-2).reverse()
    return (awaiting.escalations_resolved || [])
      .filter(e => e.audience === 'human' && !e.resolved)
      .slice(-2)
      .reverse()
  }, [isClosed, awaiting.human_escalations, awaiting.escalations_resolved])
  const internalEscalations = useMemo(() => {
    if (isClosed) return []
    return Array.isArray(awaiting.internal_escalations) ? awaiting.internal_escalations.slice(-3).reverse() : []
  }, [isClosed, awaiting.internal_escalations])
  const workstreams = useMemo(() => deriveWorkstreamsFallback(data), [data])
  const steps = data.steps || []
  const claims = (overview.claims_summary && overview.claims_summary.active) || data.claims || []

  const teamPreview = useMemo(() => {
    if (Array.isArray(overview.team_preview) && overview.team_preview.length) return overview.team_preview
    const members = data.members || []
    if (!members.length) return []
    const preferred = members.filter(m =>
      ['coordinator', 'lead', 'primary'].includes(normalizeAvatarRole(m.avatar_role, m.role_profile, m.name))
    )
    return (preferred.length ? preferred : members).slice(0, 3)
  }, [overview.team_preview, data.members])

  const selectedWs = activeWorkstreamId ? workstreams.find(w => w.id === activeWorkstreamId) || null : null
  if (selectedWs) {
    return jsx(WorkstreamDetail, {
      t,
      data,
      workstream: selectedWs,
      onBack: () => onSelectWorkstream(null),
      onSelectScope
    })
  }

  const anchor = overview.vision_anchor || (data.active_scope || {}).vision_anchor || {}
  const anchorTitle = typeof anchor === 'object' ? String(anchor.title || anchor.anchor || '').trim() : ''
  const fallbackGoal = splitGoalFallback(overview.goal)
  const goalTitle = String(overview.goal_title || fallbackGoal.title || '').trim()
  const goalSubtitle = String(overview.goal_subtitle !== undefined ? overview.goal_subtitle : fallbackGoal.subtitle || '').trim()

  const summaryProg = overview.summary_progress || {}
  const totalTasks = Number(summaryProg.total ?? steps.length) || 0
  const doneTasks =
    Number(
      summaryProg.done ??
        steps.filter(s => ['done', 'skipped'].includes(String(s.status || s.state || '').toLowerCase())).length
    ) || 0

  if (!goalTitle && !workstreams.length && !steps.length && !teamPreview.length && !needsYou) {
    return jsx(PanelEmpty, {
      icon: 'compass',
      title: t('tab.overview'),
      description: t('overview.empty')
    })
  }

  const longSubtitle = goalSubtitle.length > 180
  const shownSubtitle = longSubtitle && !goalExpanded ? `${goalSubtitle.slice(0, 178).trim()}…` : goalSubtitle

  return jsxs('div', {
    className: 'hsw-rows hsw-overview',
    children: [
      needsYou
        ? jsxs(
            'div',
            {
              className: 'hsw-needs-you',
              role: 'status',
              children: [
                jsx('span', { className: 'hsw-pill hsw-pill-wait', children: '?' }, 'q'),
                jsxs(
                  'div',
                  {
                    className: 'hsw-needs-you-body',
                    children: [
                      jsx('strong', { children: t('overview.needsYou') }, 'ttl'),
                      humanEscalations.length
                        ? jsx(
                            'div',
                            {
                              className: 'hsw-needs-you-list',
                              children: humanEscalations.map(esc =>
                                jsxs(
                                  'button',
                                  {
                                    type: 'button',
                                    className: 'hsw-esc-chip',
                                    onClick: () => onOpenBoardSeq(esc.seq),
                                    children: [
                                      jsx('span', { className: 'hsw-mono', children: `#${esc.seq}` }, 'seq'),
                                      jsx('span', { children: `@${esc.sender_label || 'primary'}` }, 'snd'),
                                      esc.summary ? jsx('span', { className: 'hsw-muted', children: `· ${esc.summary}` }, 'sum') : null
                                    ]
                                  },
                                  String(esc.seq)
                                )
                              )
                            },
                            'list'
                          )
                        : jsx('span', { className: 'hsw-muted', children: t('overview.needsYouHint') }, 'hint')
                    ]
                  },
                  'body'
                ),
                jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link-btn',
                    onClick: () => onOpenBoardSeq(humanEscalations[0] ? humanEscalations[0].seq : null),
                    children: t('overview.viewBoard')
                  },
                  'btn'
                )
              ]
            },
            'needs-you'
          )
        : null,

      goalTitle || shownSubtitle
        ? jsxs(
            'div',
            {
              className: 'hsw-card hsw-goal-card',
              children: [
                jsxs(
                  'div',
                  {
                    className: 'hsw-goal-head',
                    children: [
                      jsx('span', { className: 'hsw-section-label-inline', children: t('overview.goal') }, 'lbl'),
                      anchorTitle && anchorTitle.toLowerCase() !== goalTitle.toLowerCase()
                        ? jsx('span', { className: 'hsw-vision-chip', title: anchorTitle, children: anchorTitle }, 'vis')
                        : null
                    ]
                  },
                  'head'
                ),
                goalTitle ? jsx('div', { className: 'hsw-goal-title', children: goalTitle }, 'title') : null,
                shownSubtitle
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-goal-sub',
                        children: [
                          jsx('span', { children: shownSubtitle }, 'txt'),
                          longSubtitle
                            ? jsx(
                                'button',
                                {
                                  type: 'button',
                                  className: 'hsw-inline-toggle',
                                  onClick: () => setGoalExpanded(v => !v),
                                  children: goalExpanded ? t('feed.collapse') : t('feed.showMore')
                                },
                                'tgl'
                              )
                            : null
                        ]
                      },
                      'sub'
                    )
                  : null
              ]
            },
            'goal'
          )
        : null,

      internalEscalations.length > 0
        ? jsxs(
            'div',
            {
              className: 'hsw-handoff-strip',
              children: [
                jsx('span', { className: 'hsw-section-label-inline', children: t('overview.internalHandoffs') }, 'lbl'),
                ...internalEscalations.map(esc =>
                  jsxs(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-handoff-chip',
                      title: esc.summary || '',
                      onClick: () => onOpenBoardSeq(esc.seq),
                      children: [
                        jsx('span', { children: t('overview.waitingOn', esc.waiting_on_label || 'coordinator') }, 'wo'),
                        jsx('span', { className: 'hsw-mono hsw-muted', children: `· #${esc.seq}` }, 'seq')
                      ]
                    },
                    String(esc.seq)
                  )
                )
              ]
            },
            'handoffs'
          )
        : null,

      totalTasks > 0
        ? jsxs(
            'div',
            {
              className: 'hsw-card hsw-tasks-bar',
              children: [
                jsxs(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-accordion-btn',
                    'aria-expanded': tasksOpen,
                    onClick: () => setTasksOpen(v => !v),
                    children: [
                      jsx(
                        'span',
                        {
                          className: cn('hsw-check-ring', doneTasks === totalTasks && 'is-done'),
                          'aria-hidden': 'true',
                          children: doneTasks === totalTasks ? '✓' : '·'
                        },
                        'ring'
                      ),
                      jsx(
                        'span',
                        {
                          className: 'hsw-tasks-summary',
                          children: t('overview.tasksDone', doneTasks, totalTasks)
                        },
                        'sum'
                      ),
                      claims.length > 0
                        ? jsx('span', { className: 'hsw-chip', children: t('overview.locksBadge', claims.length) }, 'locks')
                        : null,
                      jsx('span', { className: 'hsw-spacer' }, 'sp'),
                      jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: tasksOpen ? '⌄' : '›' }, 'chv')
                    ]
                  },
                  'btn'
                ),
                tasksOpen
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-accordion-body',
                        children: [
                          ...steps.map(s => {
                            const sub = s.sub_progress || null
                            return jsxs(
                              'div',
                              {
                                className: 'hsw-task-row',
                                title: s.goal || '',
                                children: [
                                  jsx(StateDot, { m: s }, 'dot'),
                                  jsx('span', { className: 'hsw-task-name', children: s.name || s.role || `#${s.id}` }, 'nm'),
                                  s.role_profile ? jsx('span', { className: 'hsw-chip', children: s.role_profile }, 'rp') : null,
                                  s.attempt > 1 ? jsx('span', { className: 'hsw-mono hsw-muted', children: `×${s.attempt}` }, 'att') : null,
                                  sub && sub.frozen ? jsx('span', { className: 'hsw-freeze-badge', children: t('steps.freeze') }, 'frz') : null,
                                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                                  jsx('span', { className: 'hsw-task-state', children: stateWord(t, s) }, 'st')
                                ]
                              },
                              String(s.id || s.step_id)
                            )
                          }),
                          claims.length > 0
                            ? jsxs(
                                'div',
                                {
                                  className: 'hsw-locks-strip',
                                  children: [
                                    jsx('span', { className: 'hsw-section-label-inline', children: t('overview.locksBadge', claims.length) }, 'lbl'),
                                    ...claims.map(c =>
                                      jsxs(
                                        'span',
                                        {
                                          className: 'hsw-lock-pill',
                                          children: [
                                            jsx('span', { 'aria-hidden': 'true', children: '🔒' }, 'ico'),
                                            jsx('span', { className: 'hsw-mono', children: c.item }, 'it'),
                                            c.holder_label ? jsx('span', { className: 'hsw-muted', children: `@${c.holder_label}` }, 'hl') : null
                                          ]
                                        },
                                        String(c.item)
                                      )
                                    )
                                  ]
                                },
                                'locks'
                              )
                            : null
                        ]
                      },
                      'body'
                    )
                  : null
              ]
            },
            'tasks'
          )
        : null,

      workstreams.length
        ? jsxs(
            'section',
            {
              className: 'hsw-section',
              children: [
                jsx('div', { className: 'hsw-section-label', children: t('overview.threads') }, 'lbl'),
                ...workstreams.map(ws =>
                  jsx(
                    WorkstreamCard,
                    { t, ws, onSelectWorkstream, onSelectMember },
                    String(ws.id)
                  )
                )
              ]
            },
            'threads'
          )
        : null,

      teamPreview.length
        ? jsxs(
            'section',
            {
              className: 'hsw-section',
              children: [
                jsx('div', { className: 'hsw-section-label', children: t('overview.team') }, 'lbl'),
                ...teamPreview.map(tm =>
                  jsx(
                    TeamCard,
                    { t, tm, onSelectMember },
                    String(tm.session || tm.name || tm.role || 'Coordinator')
                  )
                )
              ]
            },
            'team'
          )
        : null
    ]
  })
})

// ── board (replaces Inbox; zero native <select>, markdown, full names) ──────

const KIND_FILTERS = [
  { id: 'all', key: 'feed.filterAll' },
  { id: 'need_decision', key: 'feed.filterDecisions' },
  { id: 'steer', key: 'feed.filterSteers' },
  { id: 'verdict', key: 'feed.filterVerdicts' }
]

function resolveSenderLabel(m, memberBySession) {
  if (m.sender_label) return String(m.sender_label)
  const mem = m.sender_session ? memberBySession.get(String(m.sender_session)) : null
  if (mem && (mem.name || mem.role)) return String(mem.name || mem.role)
  return String(m.sender_name || m.sender_role || m.sender || 'agent')
}

function resolveToLabel(m, memberBySession) {
  if (m.to_label) return String(m.to_label)
  const mem = m.to_session ? memberBySession.get(String(m.to_session)) : null
  if (mem && (mem.name || mem.role)) return String(mem.name || mem.role)
  return m.to ? String(m.to) : ''
}

const BoardCard = memo(function BoardCard({
  t,
  m,
  senderLabel,
  toLabel,
  avatarRole,
  retired,
  isAllView,
  isHighlighted,
  isExpanded,
  onSelectScope,
  onToggleExpand,
  onAsk,
  onClearHighlight
}) {
  const boardSeq = m.board_seq ?? m.seq
  const bodyText = String(m.body || '')
  const isLong = bodyText.length > 560 || bodyText.split('\n').length > 10
  const shownBody =
    isLong && !isExpanded
      ? `${bodyText.split('\n').slice(0, 9).join('\n').slice(0, 520).trimEnd()}…`
      : bodyText
  const kind = String(m.kind || 'info')

  return jsxs('article', {
    'data-board-seq': String(boardSeq),
    className: cn('hsw-board-card', `is-${kind}`, isHighlighted && 'is-highlighted'),
    onClick: isHighlighted && onClearHighlight ? onClearHighlight : undefined,
    children: [
      jsx(RoleAvatar, { role: avatarRole, size: 28, retired }, 'av'),
      jsxs(
        'div',
        {
          className: 'hsw-board-main',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-feed-meta',
                children: [
                  jsx('span', { className: 'hsw-feed-from', children: `@${senderLabel}` }, 'from'),
                  toLabel ? jsx('span', { className: 'hsw-feed-to', children: `→ @${toLabel}` }, 'to') : null,
                  m.reply_to_seq ? jsx('span', { className: 'hsw-chip hsw-mono', children: `↩ #${m.reply_to_seq}` }, 'rep') : null,
                  kind && kind !== 'info'
                    ? jsx('span', { className: cn('hsw-chip', `is-kind-${kind}`), children: kind }, 'kind')
                    : null,
                  m.woke_recipient ? jsx('span', { className: 'hsw-chip is-kind-woke', children: t('feed.woke') }, 'woke') : null,
                  m.channel && m.channel !== 'main' ? jsx('span', { className: 'hsw-chip', children: `#${m.channel}` }, 'ch') : null,
                  isAllView && m.scope_label && m.scope_id
                    ? jsx(
                        'button',
                        {
                          type: 'button',
                          className: 'hsw-chip hsw-scope-chip',
                          onClick: () => onSelectScope(m.scope_id),
                          children: m.scope_label
                        },
                        'scope'
                      )
                    : null,
                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                  jsx(
                    'span',
                    {
                      className: 'hsw-mono hsw-feed-time',
                      children: `#${boardSeq}${clockOf(m.ts) ? ` · ${clockOf(m.ts)}` : ''}`
                    },
                    'time'
                  )
                ]
              },
              'meta'
            ),
            jsx('div', { className: 'hsw-feed-body-text', children: jsx(MdText, { text: shownBody }) }, 'body'),
            jsxs(
              'div',
              {
                className: 'hsw-board-actions',
                children: [
                  isLong
                    ? jsx(
                        'button',
                        {
                          type: 'button',
                          className: 'hsw-link',
                          onClick: () => onToggleExpand(boardSeq),
                          children: isExpanded ? t('feed.collapse') : t('feed.showMore')
                        },
                        'more'
                      )
                    : null,
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-link',
                      onClick: () => onAsk({ name: senderLabel, role: senderLabel }),
                      children: t('feed.reply')
                    },
                    'reply'
                  )
                ]
              },
              'actions'
            )
          ]
        },
        'main'
      )
    ]
  })
})

const Board = memo(function Board({ t, data, onAsk, onSelectScope, highlightSeq, onClearHighlight }) {
  const [query, setQuery] = useState('')
  const [filterOpen, setFilterOpen] = useState(false)
  const [kindFilter, setKindFilter] = useState('all')
  const [senderFilter, setSenderFilter] = useState('all')
  const [expandedSeqs, setExpandedSeqs] = useState({})
  const searchWrapRef = useRef(null)
  const feedBodyRef = useRef(null)
  const prevScrollRef = useRef({ scrollHeight: 0, count: 0 })

  const messages = data.messages || []
  const members = data.members || []
  const isAllView = (data.scopes_tree || []).length > 1

  const memberBySession = useMemo(() => {
    const map = new Map()
    for (const mem of members) {
      if (mem.session) map.set(String(mem.session), mem)
    }
    return map
  }, [members])

  const senders = useMemo(() => {
    const seen = new Map()
    for (const m of messages) {
      const lbl = resolveSenderLabel(m, memberBySession)
      const key = String(m.sender_session || lbl)
      if (!key || seen.has(key)) continue
      seen.set(key, lbl)
    }
    return [...seen.entries()]
  }, [messages, memberBySession])

  useEffect(() => {
    const onKey = event => {
      const inField = event.target && /INPUT|TEXTAREA/.test(event.target.tagName || '')
      if (event.key === '/' && !inField) {
        const input = searchWrapRef.current && searchWrapRef.current.querySelector('input')
        if (input) {
          event.preventDefault()
          input.focus()
        }
      }
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('keydown', onKey)
      return () => window.removeEventListener('keydown', onKey)
    }
    return undefined
  }, [])

  useEffect(() => {
    if (!highlightSeq) return
    setKindFilter('all')
    setSenderFilter('all')
    setQuery('')
    if (typeof document !== 'undefined') {
      const el = document.querySelector(`[data-board-seq="${Number(highlightSeq)}"]`)
      if (el && typeof el.scrollIntoView === 'function') {
        el.scrollIntoView({ block: 'center', behavior: 'smooth' })
      }
    }
  }, [highlightSeq])

  const toggleExpandSeq = useCallback(seq => {
    setExpandedSeqs(prev => ({ ...prev, [seq]: !prev[seq] }))
  }, [])

  const q = query.trim().toLowerCase()
  const rows = useMemo(() => {
    return messages.filter(m => {
      if (kindFilter !== 'all' && String(m.kind || 'info') !== kindFilter) return false
      const sLabel = resolveSenderLabel(m, memberBySession)
      const sKey = String(m.sender_session || sLabel)
      if (senderFilter !== 'all' && sKey !== senderFilter) return false
      if (!q) return true
      const toLabel = resolveToLabel(m, memberBySession)
      const seqNum = m.board_seq ?? m.seq
      return `${sLabel} ${toLabel} ${m.channel || ''} ${m.kind || ''} ${m.body || ''} #${seqNum}`
        .toLowerCase()
        .includes(q)
    })
  }, [messages, kindFilter, senderFilter, q, memberBySession])

  const reversedRows = useMemo(() => rows.slice().reverse(), [rows])

  useSafeLayoutEffect(() => {
    const node = feedBodyRef.current
    if (!node) return
    const prev = prevScrollRef.current
    if (prev.count > 0 && reversedRows.length > prev.count && node.scrollTop > 12) {
      const dh = node.scrollHeight - prev.scrollHeight
      if (dh > 0) node.scrollTop += dh
    }
    prevScrollRef.current = { scrollHeight: node.scrollHeight, count: reversedRows.length }
  }, [reversedRows.length])

  const hasActiveFilter = kindFilter !== 'all' || senderFilter !== 'all'

  return jsxs('div', {
    className: 'hsw-feed',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-toolbar',
          children: [
            jsx(
              'div',
              {
                ref: searchWrapRef,
                className: 'hsw-search-wrap',
                children: jsx(SearchField, {
                  value: query,
                  onChange: setQuery,
                  variant: 'box',
                  placeholder: t('feed.search'),
                  'aria-label': t('feed.search'),
                  containerClassName: 'hsw-search'
                })
              },
              'search'
            ),
            jsxs(
              'button',
              {
                type: 'button',
                className: cn('hsw-filter-btn', (filterOpen || hasActiveFilter) && 'is-on'),
                'aria-expanded': filterOpen,
                'aria-label': t('feed.filter'),
                title: t('feed.filter'),
                onClick: () => setFilterOpen(v => !v),
                children: [
                  jsx('span', { 'aria-hidden': 'true', children: '≡' }, 'ico'),
                  hasActiveFilter ? jsx('span', { className: 'hsw-filter-dot', 'aria-hidden': 'true' }, 'dot') : null
                ]
              },
              'filter-btn'
            )
          ]
        },
        'toolbar'
      ),
      filterOpen
        ? jsxs(
            'div',
            {
              className: 'hsw-filter-bar',
              children: [
                jsxs(
                  'div',
                  {
                    className: 'hsw-filter-group',
                    children: [
                      jsx('span', { className: 'hsw-filter-label', children: t('feed.kind') }, 'lbl'),
                      ...KIND_FILTERS.map(kf =>
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: cn('hsw-filter-pill', kindFilter === kf.id && 'is-on'),
                            onClick: () => setKindFilter(kf.id),
                            children: t(kf.key)
                          },
                          kf.id
                        )
                      )
                    ]
                  },
                  'kind-grp'
                ),
                senders.length > 1
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-filter-group',
                        children: [
                          jsx('span', { className: 'hsw-filter-label', children: t('feed.sender') }, 'lbl'),
                          jsx(
                            'button',
                            {
                              type: 'button',
                              className: cn('hsw-filter-pill', senderFilter === 'all' && 'is-on'),
                              onClick: () => setSenderFilter('all'),
                              children: t('feed.all')
                            },
                            'all'
                          ),
                          ...senders.map(([sid, sName]) =>
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: cn('hsw-filter-pill', senderFilter === sid && 'is-on'),
                                onClick: () => setSenderFilter(sid === senderFilter ? 'all' : sid),
                                children: `@${sName}`
                              },
                              sid
                            )
                          )
                        ]
                      },
                      'snd-grp'
                    )
                  : null
              ]
            },
            'filter-bar'
          )
        : null,
      jsx(
        'div',
        {
          ref: feedBodyRef,
          className: 'hsw-feed-body',
          children: reversedRows.length
            ? reversedRows.map(m => {
                const senderLabel = resolveSenderLabel(m, memberBySession)
                const toLabel = resolveToLabel(m, memberBySession)
                const senderMem = m.sender_session ? memberBySession.get(String(m.sender_session)) : null
                const avatarRole = normalizeAvatarRole(
                  senderMem && senderMem.avatar_role,
                  senderMem && senderMem.role_profile,
                  senderLabel
                )
                const seqNum = m.board_seq ?? m.seq
                return jsx(
                  BoardCard,
                  {
                    t,
                    m,
                    senderLabel,
                    toLabel,
                    avatarRole,
                    retired: isRetiredMember(senderMem),
                    isAllView,
                    isHighlighted: Boolean(highlightSeq && Number(highlightSeq) === Number(seqNum)),
                    isExpanded: Boolean(expandedSeqs[seqNum]),
                    onSelectScope,
                    onToggleExpand: toggleExpandSeq,
                    onAsk,
                    onClearHighlight
                  },
                  String(m.db_id || seqNum)
                )
              })
            : jsx(PanelEmpty, { icon: 'comment', title: t('feed.empty'), description: t('feed.emptyHint') }, 'empty')
        },
        'feed-body'
      ),
      jsx('div', { className: 'hsw-sr', 'aria-live': 'polite', children: t('feed.live', reversedRows.length) }, 'sr')
    ]
  })
})

// ── members & slide-over conversation drawer ──────────────────────────────

function LaneSay({ t, ctx, viewer, scopeId, member, closed, onMutate, onTranscriptMutate }) {
  const [text, setText] = useState('')
  const [state, setState] = useState('')
  const name = label(member)
  const retired = isRetiredMember(member)
  const parked = !retired && !closed && (isParkedState(member.state) || String(member.state || '').toLowerCase() === 'error')

  const send = useCallback(async () => {
    const body = text.trim()
    if (!body || !viewer || closed || retired) return
    setState(parked ? 'waking' : 'sending')
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: {
          viewer,
          scope_id: scopeId || '',
          to: member.session || name,
          action: parked ? 'wake' : 'say',
          wake: true,
          kind: 'steer',
          body
        }
      })
      if (out && out.ok) {
        setText('')
        setState(out.woke ? 'woke' : 'sent')
        if (onTranscriptMutate) onTranscriptMutate()
        if (onMutate) onMutate()
      } else {
        setState(String((out && out.error) || t('say.failed')))
      }
    } catch (err) {
      setState(String(err && err.message ? err.message : t('say.failed')))
    }
  }, [ctx, viewer, scopeId, member, name, text, parked, closed, retired, onMutate, onTranscriptMutate, t])

  if (closed || retired) {
    return jsx('div', {
      className: 'hsw-say is-archived',
      children: jsx('span', {
        className: 'hsw-say-archived',
        children: retired ? t('say.retiredNote', name) : t('say.closedNote')
      })
    })
  }

  const statusText =
    state === 'waking'
      ? t('say.waking', name)
      : state === 'woke'
        ? t('say.woke')
        : state === 'sent'
          ? t('say.sent')
          : state

  return jsxs('div', {
    className: 'hsw-say',
    children: K(
      jsx('input', {
        className: 'hsw-say-input',
        value: text,
        placeholder: parked ? t('say.wakePlaceholder', name) : t('say.steerPlaceholder', name),
        'aria-label': parked ? t('say.wakePlaceholder', name) : t('say.steerPlaceholder', name),
        onChange: event => {
          setText(event.target.value)
          if (state && state !== 'sending' && state !== 'waking') setState('')
        },
        onKeyDown: event => {
          if (event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault()
            send()
          }
        }
      }),
      jsx('button', {
        type: 'button',
        className: cn('hsw-say-send', parked && 'is-wake'),
        onClick: send,
        disabled: state === 'sending' || state === 'waking' || !text.trim(),
        children: parked ? t('say.wakeSend') : t('say.steer')
      }),
      statusText ? jsx('span', { className: 'hsw-say-state', children: statusText }) : null
    )
  })
}

function LaneItem({ t, item }) {
  const [open, setOpen] = useState(false)
  const text = String(item.text || '')
  const isTool = item.role === 'tool'
  const isJson = /^\s*[{\[]/.test(text)
  const long = text.length > 700 || text.split('\n').length > 8
  const collapsible = isTool || isJson || long
  const firstLine = (text.split('\n')[0] || '').trim()
  const head = collapsible ? firstLine.slice(0, 180) : text

  return jsxs('div', {
    className: cn(
      'hsw-item',
      isTool && 'is-tool',
      isJson && 'is-json',
      item.role === 'user' && 'is-user',
      collapsible && 'is-collapsible'
    ),
    children: K(
      jsx('button', {
        type: 'button',
        className: 'hsw-item-head',
        onClick: collapsible ? () => setOpen(v => !v) : undefined,
        'aria-expanded': collapsible ? open : undefined,
        title: collapsible ? t(open ? 'lane.collapse' : 'lane.expand') : item.tool || item.role || '',
        children: K(
          jsx('span', { className: 'hsw-item-glyph', 'aria-hidden': 'true', children: isTool ? '\u2699' : item.role === 'user' ? '\u203a' : '\u00b7' }),
          jsx('span', { className: 'hsw-item-text', children: head || (isTool ? item.tool : '') || '\u2014' }),
          collapsible
            ? jsx('span', { className: 'hsw-item-caret', 'aria-hidden': 'true', children: open ? '\u2304' : '\u203a' })
            : null
        )
      }),
      collapsible && open ? jsx('pre', { className: 'hsw-item-body', children: text }) : null
    )
  })
}

export function LaneDetail({ t, ctx, viewer, scopeId, member, telemetry, closed, isRootOwner, onBack, onAsk, onOpenSession, onMutate }) {
  const [retiring, setRetiring] = useState(false)
  const [tasksExpanded, setTasksExpanded] = useState(false)
  const laneBodyRef = useRef(null)
  const prevLaneScrollRef = useRef({ scrollHeight: 0, count: 0 })
  const effectiveScopeId = member.scope_id || (scopeId === 'all' ? '' : scopeId || '')
  const q = useLane(ctx, viewer, member.session, effectiveScopeId, true)
  const items = useMemo(() => ((q.data || {}).items || []).slice().reverse(), [q.data])
  const name = (q.data || {}).name || label(member)
  const tel = telemetry || member.telemetry || {}
  const avatarRole = normalizeAvatarRole(member.avatar_role, member.role_profile || member.kind, name)
  const retired = isRetiredMember(member)
  const working = !retired && isWorkingState(member.display_state || member.state)
  const liveAct = working && member.live_activity && member.live_activity.label ? member.live_activity : null
  const claims = member.active_claims || []
  const modelName = shortModel(member.model)
  const taskHistory = Array.isArray(member.task_history) ? member.task_history : []
  const tasksTotal = Number(member.tasks_total ?? taskHistory.length) || 0
  const tasksDone = Number(member.tasks_done ?? taskHistory.filter(x => x.status === 'done' || x.status === 'skipped').length) || 0
  const apiError = q.data && q.data.ok === false ? String(q.data.error || t('lane.errorHint')) : ''
  const laneCalls = Number(tel.tool_calls || tel.calls) || 0
  const laneTokens = Number(tel.proc || tel.tokens) || 0

  const laneLiveVersion = `${member.session || ''}:${member.last_seq || 0}:${(member.live_activity && member.live_activity.since_ts) || 0}:${(member.live_activity && member.live_activity.label) || ''}:${laneCalls}`
  const prevLaneVerRef = useRef(laneLiveVersion)
  useEffect(() => {
    if (prevLaneVerRef.current !== laneLiveVersion) {
      prevLaneVerRef.current = laneLiveVersion
      if (typeof q.refetch === 'function') q.refetch()
    }
  }, [laneLiveVersion, q])

  useSafeLayoutEffect(() => {
    const node = laneBodyRef.current
    if (!node) return
    const prev = prevLaneScrollRef.current
    if (prev.count > 0 && items.length > prev.count && node.scrollTop > 12) {
      const dh = node.scrollHeight - prev.scrollHeight
      if (dh > 0) node.scrollTop += dh
    }
    prevLaneScrollRef.current = { scrollHeight: node.scrollHeight, count: items.length }
  }, [items.length])

  const handleRetire = useCallback(async () => {
    if (retiring || retired || closed || isRootOwner || !viewer) return
    setRetiring(true)
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: { viewer, scope_id: effectiveScopeId, to: member.session || name, action: 'retire' }
      })
      if (out && out.ok && onMutate) onMutate()
    } finally {
      setRetiring(false)
    }
  }, [retiring, retired, closed, isRootOwner, viewer, ctx, effectiveScopeId, member, name, onMutate])

  return jsxs('section', {
    className: 'hsw-drawer',
    'aria-label': name,
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-drawer-head',
          children: [
            jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-back-btn',
                onClick: onBack,
                'aria-label': t('lane.back'),
                title: t('lane.back'),
                children: `‹ ${t('members.back')}`
              },
              'back'
            ),
            jsx(RoleAvatar, { role: avatarRole, size: 28, retired }, 'av'),
            jsxs(
              'div',
              {
                className: 'hsw-drawer-ident',
                children: [
                  jsxs(
                    'div',
                    {
                      className: 'hsw-drawer-title-row',
                      children: [
                        jsx('span', { className: 'hsw-lane-name', children: `@${name}` }, 'nm'),
                        jsx(StateDot, { m: member }, 'dot'),
                        jsx('span', { className: 'hsw-muted', children: stateWord(t, member) }, 'st'),
                        member.waiting_on_label
                          ? jsx('span', { className: 'hsw-handoff-chip', children: t('overview.waitingOn', member.waiting_on_label) }, 'wo')
                          : null
                      ]
                    },
                    'trow'
                  ),
                  liveAct
                    ? jsx(LiveActivityPill, { activity: liveAct, working: true }, 'act')
                    : member.objective || (q.data || {}).goal
                      ? jsx('div', { className: 'hsw-drawer-obj', children: member.objective || (q.data || {}).goal }, 'obj')
                      : null
                ]
              },
              'ident'
            ),
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            modelName ? jsx('span', { className: 'hsw-mono hsw-dim', children: modelName }, 'mdl') : null,
            laneCalls ? jsx('span', { className: 'hsw-mono hsw-muted', children: `${num(laneCalls)}c` }, 'calls') : null,
            laneTokens ? jsx('span', { className: 'hsw-mono hsw-muted', children: `${num(laneTokens)} tok` }, 'tok') : null,
            !closed && !retired && !isRootOwner
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-retire-btn',
                    disabled: retiring,
                    onClick: handleRetire,
                    title: t('lane.retireHint'),
                    children: retiring ? '…' : t('lane.retire')
                  },
                  'retire'
                )
              : null,
            jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-icon-btn',
                onClick: () => onAsk(member),
                title: t('lane.ask'),
                'aria-label': t('lane.ask'),
                children: '@'
              },
              'ask'
            ),
            jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-icon-btn',
                onClick: () => onOpenSession(member),
                title: t('lane.open'),
                'aria-label': t('lane.open'),
                children: '↗'
              },
              'open'
            )
          ]
        },
        'head'
      ),
      taskHistory.length > 1
        ? jsxs(
            'div',
            {
              className: 'hsw-drawer-tasks',
              children: [
                jsxs(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-drawer-tasks-toggle',
                    'aria-expanded': tasksExpanded,
                    onClick: () => setTasksExpanded(v => !v),
                    children: [
                      jsx('span', { className: 'hsw-section-label-inline', children: t('members.tasksLabel', tasksDone, tasksTotal) }, 'lbl'),
                      jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: tasksExpanded ? '⌄' : '›' }, 'chv')
                    ]
                  },
                  'tgl'
                ),
                tasksExpanded
                  ? jsx(
                      'div',
                      {
                        className: 'hsw-drawer-tasks-list',
                        children: taskHistory.map(th =>
                          jsxs(
                            'span',
                            {
                              className: 'hsw-task-pill',
                              children: [
                                jsx(StateDot, { state: th.status }, 'dot'),
                                jsx('span', { children: th.name || `#${th.step_id}` }, 'nm'),
                                th.attempt > 1 ? jsx('span', { className: 'hsw-mono hsw-dim', children: `×${th.attempt}` }, 'att') : null
                              ]
                            },
                            String(th.step_id)
                          )
                        )
                      },
                      'list'
                    )
                  : null
              ]
            },
            'tasks'
          )
        : null,
      claims.length
        ? jsx(
            'div',
            {
              className: 'hsw-drawer-claims',
              children: claims.map(item =>
                jsxs(
                  'span',
                  {
                    className: 'hsw-lock-pill',
                    children: [
                      jsx('span', { 'aria-hidden': 'true', children: '🔒' }, 'ico'),
                      jsx('span', { className: 'hsw-mono', children: item }, 'it')
                    ]
                  },
                  item
                )
              )
            },
            'claims'
          )
        : null,
      jsx(
        LaneSay,
        {
          t,
          ctx,
          viewer,
          scopeId: effectiveScopeId,
          member,
          closed,
          onMutate,
          onTranscriptMutate: () => typeof q.refetch === 'function' && q.refetch()
        },
        'say'
      ),
      jsx(
        'div',
        {
          ref: laneBodyRef,
          className: 'hsw-lane-body',
          children:
            q.isLoading && !q.data
              ? jsx('div', { className: 'hsw-lane-loading', children: t('lane.loading') }, 'loading')
              : q.isError || apiError
                ? jsx(PanelEmpty, { icon: 'warning', title: t('lane.error'), description: apiError || t('lane.errorHint') }, 'err')
                : items.length
                  ? items.map(item => jsx(LaneItem, { t, item }, String(item.id)))
                  : jsx(PanelEmpty, { icon: 'comment-discussion', title: t('lane.empty'), description: t('lane.emptyHint') }, 'empty')
        },
        'body'
      )
    ]
  })
}

const MemberCard = memo(function MemberCard({ t, m, tel, isAllView, active, onSelect, onSelectScope }) {
  const name = label(m)
  const retired = isRetiredMember(m)
  const avatarRole = normalizeAvatarRole(m.avatar_role, m.role_profile || m.kind, name)
  const objective = String(m.objective || m.role_profile || m.kind || '').trim()
  const modelStr = shortModel(m.model)
  const lastSeq = m.last_seq
  const rawPreview = String(m.last_message_preview || '').trim()
  const activeTaskName = String((m.active_task && m.active_task.name) || '').trim()
  const preview =
    rawPreview ||
    (activeTaskName && activeTaskName.toLowerCase() !== name.toLowerCase() && activeTaskName !== objective
      ? activeTaskName
      : t('members.noPostsYet'))
  const activeClaims = m.active_claims || []
  const stateTone = toneOf(m)
  const working = !retired && isWorkingState(m.display_state || m.state)
  const parked = !retired && !working && isParkedState(m.display_state || m.state)
  const liveAct = working && m.live_activity && m.live_activity.label ? m.live_activity : null
  const wakeCount = Number(m.wake_count) || 0
  const tasksTotal = Number(m.tasks_total) || 0
  const tasksDone = Number(m.tasks_done) || 0
  const mTel = tel || m.telemetry || {}
  const callsCount = Number(mTel.tool_calls || mTel.calls) || 0

  const metaParts = []
  if (tasksTotal > 1) metaParts.push(`${tasksDone}/${tasksTotal} ${t('members.tasksShort')}`)
  if (wakeCount > 1) metaParts.push(`×${wakeCount}`)
  if (modelStr) metaParts.push(modelStr)
  if (lastSeq) metaParts.push(`#${lastSeq}`)
  else if (m.last_seen_s != null) metaParts.push(ago(m.last_seen_s))
  if (callsCount && !lastSeq) metaParts.push(`${num(callsCount)}c`)

  return jsxs('button', {
    type: 'button',
    className: cn('hsw-member-card', retired && 'is-retired', working && 'is-live', active && 'is-selected'),
    onClick: () => onSelect(m),
    children: [
      jsx(RoleAvatar, { role: avatarRole, size: 32, retired }, 'av'),
      jsxs(
        'div',
        {
          className: 'hsw-member-body',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-member-top',
                children: [
                  jsx('span', { className: 'hsw-member-name', children: `@${name}` }, 'nm'),
                  jsxs(
                    'span',
                    {
                      className: cn('hsw-member-state', `is-${stateTone}`),
                      title: parked ? t('members.parkedHint') : undefined,
                      children: [
                        jsx(StateDot, { m }, 'dot'),
                        jsx(
                          'span',
                          {
                            children: m.waiting_on_label ? t('overview.waitingOn', m.waiting_on_label) : stateWord(t, m)
                          },
                          'txt'
                        )
                      ]
                    },
                    'state'
                  ),
                  objective ? jsx('span', { className: 'hsw-member-obj', title: objective, children: objective }, 'obj') : null,
                  isAllView && m.scope_label && m.scope_id
                    ? jsx(
                        'span',
                        {
                          role: 'button',
                          tabIndex: 0,
                          className: 'hsw-chip hsw-scope-chip',
                          onClick: e => {
                            e.stopPropagation()
                            onSelectScope(m.scope_id)
                          },
                          onKeyDown: e => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.stopPropagation()
                              e.preventDefault()
                              onSelectScope(m.scope_id)
                            }
                          },
                          children: m.scope_label
                        },
                        'scope'
                      )
                    : null,
                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                  activeClaims.length
                    ? jsx(
                        'span',
                        {
                          className: 'hsw-lock-pill',
                          title: activeClaims.join(', '),
                          children: `🔒 ${activeClaims.length === 1 ? activeClaims[0] : activeClaims.length}`
                        },
                        'claims'
                      )
                    : null,
                  Number(m.unread) > 0 ? jsx('span', { className: 'hsw-pill', children: Number(m.unread) }, 'unread') : null,
                  metaParts.length ? jsx('span', { className: 'hsw-mono hsw-member-meta', children: metaParts.join(' · ') }, 'meta') : null
                ]
              },
              'top'
            ),
            liveAct ? jsx(LiveActivityPill, { activity: liveAct, working: true }, 'act') : null,
            preview ? jsx('div', { className: 'hsw-member-preview', children: preview }, 'prev') : null
          ]
        },
        'body'
      )
    ]
  })
})

const Members = memo(function Members({ t, ctx, viewer, scopeId, data, telemetry, selected, onSelect, onSelectScope, onAsk, onOpenSession, onMutate }) {
  const [query, setQuery] = useState('')
  const [cursorSession, setCursorSession] = useState(null)
  const [retiredOpen, setRetiredOpen] = useState(null)
  const searchWrapRef = useRef(null)

  const members = data.members || []
  const isAllView = (data.scopes_tree || []).length > 1

  const telFor = useMemo(() => {
    const map = {}
    for (const entry of (telemetry || {}).members || []) if (entry.session) map[entry.session] = entry.telemetry || {}
    return map
  }, [telemetry])

  const q = query.trim().toLowerCase()
  const filtered = useMemo(() => {
    if (!q) return members
    return members.filter(m =>
      [label(m), m.role, m.kind, m.role_profile, m.objective, m.goal, m.last_message_preview, m.model]
        .some(v => String(v || '').toLowerCase().includes(q))
    )
  }, [members, q])

  const teamRows = useMemo(() => filtered.filter(m => !isRetiredMember(m)), [filtered])
  const retiredRows = useMemo(() => filtered.filter(m => isRetiredMember(m)), [filtered])
  const showRetired = retiredOpen !== null ? retiredOpen : teamRows.length === 0 || Boolean(q)
  const navRows = useMemo(() => (showRetired ? [...teamRows, ...retiredRows] : teamRows), [teamRows, retiredRows, showRetired])

  useEffect(() => {
    const onKey = event => {
      if (selected) return
      const inField = event.target && /INPUT|TEXTAREA/.test(event.target.tagName || '')
      if (event.key === '/' && !inField) {
        const input = searchWrapRef.current && searchWrapRef.current.querySelector('input')
        if (input) {
          event.preventDefault()
          input.focus()
        }
        return
      }
      if (inField) return
      if (event.key !== 'j' && event.key !== 'k' && event.key !== 'Enter') return
      if (!navRows.length) return
      if (event.key === 'Enter') {
        const hit = navRows.find(m => m.session === cursorSession) || navRows[0]
        if (hit) {
          event.preventDefault()
          onSelect(hit)
        }
        return
      }
      event.preventDefault()
      const idx = navRows.findIndex(m => m.session === cursorSession)
      const next = event.key === 'j' ? Math.min(navRows.length - 1, idx + 1) : Math.max(0, idx - 1)
      if (navRows[next]) setCursorSession(navRows[next].session)
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('keydown', onKey)
      return () => window.removeEventListener('keydown', onKey)
    }
    return undefined
  }, [navRows, cursorSession, selected, onSelect])

  const selectedMember = selected
    ? members.find(m => m.session === selected) ||
      (data.overview && Array.isArray(data.overview.team_preview)
        ? data.overview.team_preview.find(tm => tm.session === selected)
        : null) ||
      null
    : null
  const closed = Boolean((data.status || {}).closed)
  const rootOwner = (data.root_swarm || data.swarm || {}).owner || (data.viewer || {}).session || ''
  if (selectedMember) {
    return jsx(LaneDetail, {
      t,
      ctx,
      viewer,
      scopeId,
      member: selectedMember,
      telemetry: telFor[selectedMember.session],
      closed,
      isRootOwner: Boolean(rootOwner && selectedMember.session === rootOwner),
      onBack: () => onSelect(null),
      onAsk,
      onOpenSession,
      onMutate
    })
  }

  return jsxs('div', {
    className: 'hsw-members-wrap',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-toolbar',
          children: [
            jsx(
              'div',
              {
                ref: searchWrapRef,
                className: 'hsw-search-wrap',
                children: jsx(SearchField, {
                  value: query,
                  onChange: setQuery,
                  variant: 'box',
                  placeholder: t('agents.search'),
                  'aria-label': t('agents.search'),
                  containerClassName: 'hsw-search'
                })
              },
              'search'
            )
          ]
        },
        'toolbar'
      ),
      jsx(
        'div',
        {
          className: 'hsw-rows',
          children: !filtered.length
            ? jsx(PanelEmpty, { icon: 'search', title: t('agents.noMatch'), description: t('agents.noMatchHint') }, 'empty')
            : [
                teamRows.length
                  ? jsxs(
                      'section',
                      {
                        className: 'hsw-section',
                        children: [
                          jsxs(
                            'div',
                            {
                              className: 'hsw-group-head',
                              children: [
                                jsx('span', { className: 'hsw-section-label-inline', children: t('members.team') }, 'lbl'),
                                jsx('span', { className: 'hsw-mono hsw-dim', children: String(teamRows.length) }, 'cnt')
                              ]
                            },
                            'head'
                          ),
                          ...teamRows.map(m =>
                            jsx(
                              MemberCard,
                              {
                                t,
                                m,
                                tel: telFor[m.session],
                                isAllView,
                                active: m.session === cursorSession,
                                onSelect,
                                onSelectScope
                              },
                              m.session
                            )
                          )
                        ]
                      },
                      'team-sec'
                    )
                  : null,
                retiredRows.length
                  ? jsxs(
                      'section',
                      {
                        className: 'hsw-section',
                        children: [
                          jsxs(
                            'button',
                            {
                              type: 'button',
                              className: 'hsw-group-toggle',
                              'aria-expanded': showRetired,
                              onClick: () => setRetiredOpen(!showRetired),
                              children: [
                                jsx('span', { className: 'hsw-section-label-inline', children: t('members.retired') }, 'lbl'),
                                jsx('span', { className: 'hsw-mono hsw-dim', children: String(retiredRows.length) }, 'cnt'),
                                jsx('span', { className: 'hsw-spacer' }, 'sp'),
                                jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: showRetired ? '⌄' : '›' }, 'chv')
                              ]
                            },
                            'tgl'
                          ),
                          showRetired
                            ? retiredRows.map(m =>
                                jsx(
                                  MemberCard,
                                  {
                                    t,
                                    m,
                                    tel: telFor[m.session],
                                    isAllView,
                                    active: m.session === cursorSession,
                                    onSelect,
                                    onSelectScope
                                  },
                                  m.session
                                )
                              )
                            : null
                        ]
                      },
                      'retired-sec'
                    )
                  : null
              ]
        },
        'rows'
      )
    ]
  })
})

// ── GRAPH_TAB_START ───────────────────────────────────────────────────────
const HEX_ANGLES = [0, 60, 120, 180, 240, 300]

function hexPath(cx, cy, r, corner = 6) {
  const pts = HEX_ANGLES.map(deg => {
    const rad = (deg * Math.PI) / 180
    return [cx + r * Math.cos(rad), cy + r * Math.sin(rad)]
  })
  if (corner <= 0) {
    return pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ') + ' Z'
  }
  const cmds = []
  for (let i = 0; i < pts.length; i++) {
    const prev = pts[(i + pts.length - 1) % pts.length]
    const curr = pts[i]
    const next = pts[(i + 1) % pts.length]
    const v1x = prev[0] - curr[0]
    const v1y = prev[1] - curr[1]
    const v2x = next[0] - curr[0]
    const v2y = next[1] - curr[1]
    const l1 = Math.hypot(v1x, v1y) || 1
    const l2 = Math.hypot(v2x, v2y) || 1
    const c = Math.min(corner, l1 * 0.28, l2 * 0.28)
    const p1x = curr[0] + (v1x / l1) * c
    const p1y = curr[1] + (v1y / l1) * c
    const p2x = curr[0] + (v2x / l2) * c
    const p2y = curr[1] + (v2y / l2) * c
    cmds.push(`${i === 0 ? 'M' : 'L'}${p1x.toFixed(1)},${p1y.toFixed(1)}`)
    cmds.push(`Q${curr[0].toFixed(1)},${curr[1].toFixed(1)} ${p2x.toFixed(1)},${p2y.toFixed(1)}`)
  }
  return cmds.join(' ') + ' Z'
}

function formatSpan(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0))
  if (!s) return ''
  if (s < 60) return `${s}s`
  const m = Math.round(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  const rem = m % 60
  return rem ? `${h}h ${rem}m` : `${h}h`
}

function inferGraphAvatarRole(profile, name) {
  const p = String(profile || '').toLowerCase()
  const n = String(name || '').toLowerCase()
  if (p === 'coordinator' || p === 'primary') return 'coordinator'
  if (p === 'lead') return 'lead'
  if (p === 'briefer' || n.includes('brief') || n.includes('arch')) return 'briefer'
  if (p === 'verifier' || n.includes('verify') || n.includes('verifier') || n.includes('audit')) return 'verifier'
  if (p === 'documenter' || n.includes('doc') || n.includes('readme')) return 'documenter'
  if (p === 'refinery' || n.includes('merge') || n.includes('refinery')) return 'refinery'
  return 'coder'
}

function normalizeGraphData(state) {
  if (!state || typeof state !== 'object') return null
  if (state.graph && typeof state.graph === 'object') {
    const g = state.graph
    return {
      center: g.center || { id: 'coordinator', label: 'Coordinator', avatar_role: 'coordinator', done: 0, total: 0, state: 'idle' },
      clusters: Array.isArray(g.clusters) ? g.clusters : [],
      nodes: Array.isArray(g.nodes) ? g.nodes : [],
      edges: Array.isArray(g.edges) ? g.edges : [],
      timeline: g.timeline || { total_posts: 0, start_ts: 0, end_ts: 0, span_seconds: 0, events: [] }
    }
  }

  // Graceful fallback when viewing legacy/fixture state without precomputed `state.graph`
  const members = Array.isArray(state.members) ? state.members : []
  const steps = Array.isArray(state.steps) ? state.steps : []
  const messages = Array.isArray(state.messages) ? state.messages : []
  if (!members.length && !steps.length && !messages.length) return null

  const doneCount = steps.filter(s => s.status === 'done' || s.status === 'skipped').length
  const centerNode = members.find(m => (m.role_profile || m.kind || m.role) === 'coordinator')
  const centerId = centerNode ? centerNode.session : 'coordinator'
  const nodes = members
    .filter(m => m.session !== centerId)
    .map(m => ({
      id: m.session,
      session: m.session,
      label: m.name || m.role || m.child || 'agent',
      role_profile: m.role_profile || m.kind || 'coder',
      avatar_role: m.avatar_role || inferGraphAvatarRole(m.role_profile || m.kind, m.name || m.role),
      cluster_id: m.scope_id || 'other',
      state: m.state || m.status || 'active',
      final_step_state: m.status || 'done',
      retired: m.state === 'retired' || m.status === 'departed',
      started_ts: m.started_ts || 0,
      ended_ts: m.stopped_ts || 0,
      last_seq: m.last_seq || null
    }))

  const byScope = new Map()
  for (const n of nodes) {
    const cid = n.cluster_id || 'other'
    if (!byScope.has(cid)) byScope.set(cid, [])
    byScope.get(cid).push(n)
  }
  const clusters = [...byScope.entries()].slice(0, 6).map(([cid, list]) => {
    const scopeSteps = steps.filter(s => (s.scope_id || 'other') === cid)
    const cDone = scopeSteps.length
      ? scopeSteps.filter(s => s.status === 'done' || s.status === 'skipped').length
      : list.filter(x => x.retired || x.state === 'done').length
    const cTotal = scopeSteps.length || list.length
    const hasWait = scopeSteps.some(s => s.status === 'waiting' || s.status === 'failed')
    const hasActive = scopeSteps.some(s => s.status === 'active') || list.some(x => x.state === 'active')
    return {
      id: cid,
      title: (members.find(m => (m.scope_id || 'other') === cid) || {}).scope_label || 'Workstream',
      state: cTotal && cDone >= cTotal ? 'done' : hasWait ? 'waiting' : hasActive ? 'active' : 'queued',
      done: cDone,
      total: cTotal,
      scope_id: cid,
      member_ids: list.map(x => x.id),
      step_ids: scopeSteps.map(s => s.id)
    }
  })

  const events = messages.map(m => ({
    seq: m.seq,
    ts: m.ts || 0,
    from_id: m.sender_session || centerId,
    from_label: m.sender_label || m.sender_name || m.sender_role || 'agent',
    to_id: m.to_session || centerId,
    to_label: m.to_label || 'coordinator',
    kind: m.kind === 'verdict' ? (/^fail/i.test(m.body || '') ? 'verdict_fail' : 'verdict_pass') : (m.kind || 'info'),
    step_id: m.verdict_of_step || 0,
    summary: String(m.body || '').replace(/\s+/g, ' ').slice(0, 120)
  }))
  const tsList = events.map(e => e.ts).filter(Boolean)
  const startTs = tsList.length ? Math.min(...tsList) : 0
  const endTs = tsList.length ? Math.max(...tsList) : 0

  return {
    center: {
      id: centerId,
      session: centerNode ? centerNode.session : '',
      label: centerNode ? (centerNode.name || 'Coordinator') : 'Coordinator',
      avatar_role: 'coordinator',
      done: doneCount,
      total: steps.length,
      state: steps.length && doneCount >= steps.length ? 'done' : 'active'
    },
    clusters,
    nodes,
    edges: [],
    timeline: {
      total_posts: events.length,
      start_ts: startTs,
      end_ts: endTs,
      span_seconds: Math.max(0, endTs - startTs),
      events
    }
  }
}

function clusterTone(state) {
  const s = String(state || '').toLowerCase()
  if (s === 'done') return 'done'
  if (s === 'waiting' || s === 'failed' || s === 'blocked' || s === 'review') return 'wait'
  if (s === 'active') return 'active'
  return 'muted'
}

function nodeDotKind(state, retired, waitingOn) {
  const s = String(state || '').toLowerCase()
  if (retired || s === 'retired' || s === 'departed') return 'retired'
  if (waitingOn || s === 'waiting_escalation' || s === 'failed' || s === 'blocked' || s === 'error') return 'wait'
  if (s === 'active' || s === 'working') return 'working'
  if (s === 'waiting' || s === 'idle' || s === 'sleeping' || s === 'done') return 'parked'
  return 'retired'
}

function eventTargets(ev) {
  if (!ev) return []
  if (Array.isArray(ev.to_ids) && ev.to_ids.length) return ev.to_ids.filter(Boolean)
  return ev.to_id ? [ev.to_id] : []
}

function formatEventTargetsLabel(ev) {
  if (!ev) return ''
  if (Array.isArray(ev.to_labels) && ev.to_labels.length > 1) {
    return ev.to_labels.filter(Boolean).map(l => `@${l}`).join(', ')
  }
  return `@${ev.to_label || 'coordinator'}`
}

function edgeTone(kind) {
  if (kind === 'verdict_pass') return 'pass'
  if (kind === 'need_decision' || kind === 'verdict_fail') return 'wait'
  return 'info'
}

function computeHiveLayout(clusterCount) {
  const R = 94
  const H = R * Math.sqrt(3)
  const gap = 12
  const dxDiag = 1.5 * R + gap * 0.866
  const dyDiag = H / 2 + gap * 0.5
  const dyVert = H + gap

  if (clusterCount <= 4) {
    const cx = 310
    const cy = 192
    const slots = [
      [cx - dxDiag, cy - dyDiag],
      [cx + dxDiag, cy - dyDiag],
      [cx - dxDiag, cy + dyDiag],
      [cx + dxDiag, cy + dyDiag]
    ]
    return { viewW: 620, viewH: 384, cx, cy, R, slots }
  }
  const cx = 310
  const cy = 276
  const slots = [
    [cx, cy - dyVert],
    [cx + dxDiag, cy - dyDiag],
    [cx + dxDiag, cy + dyDiag],
    [cx, cy + dyVert],
    [cx - dxDiag, cy + dyDiag],
    [cx - dxDiag, cy - dyDiag]
  ]
  return { viewW: 620, viewH: 552, cx, cy, R, slots }
}

const HiveCanvas = memo(function HiveCanvas({
  graph,
  replay,
  selectedClusterId,
  onSelectCluster,
  onSelectMember,
  t
}) {
  const nonEmptyClusters = useMemo(() => {
    const centerId = graph.center && graph.center.id
    return (graph.clusters || []).filter(c => {
      const ids = Array.isArray(c.member_ids) ? c.member_ids : []
      return ids.some(id => id !== centerId)
    })
  }, [graph.clusters, graph.center])
  const clusters = nonEmptyClusters.slice(0, 6)
  const layout = useMemo(() => computeHiveLayout(clusters.length), [clusters.length])
  const { viewW, viewH, cx, cy, R, slots } = layout

  const nodeById = useMemo(() => {
    const map = new Map()
    for (const n of replay.nodes) map.set(n.id, n)
    return map
  }, [replay.nodes])

  const activeEvent = replay.activeEvent
  const activeTargets = useMemo(() => new Set(eventTargets(activeEvent)), [activeEvent])
  const pulseCenter =
    activeEvent && (activeEvent.from_id === graph.center.id || activeTargets.has(graph.center.id))
  const centerTone = clusterTone(replay.centerState)

  return jsxs('div', {
    className: 'hsw-graph-stage',
    children: [
      jsxs(
        'svg',
        {
          className: 'hsw-hive-svg',
          viewBox: `0 0 ${viewW} ${viewH}`,
          preserveAspectRatio: 'xMidYMid meet',
          role: 'img',
          'aria-label': t('graph.hive'),
          children: [
            ...clusters.map((c, idx) => {
              const pos = slots[idx]
              if (!pos) return null
              const cNodeIds = new Set(c.member_ids || [])
              const isSentPulse =
                activeEvent &&
                (cNodeIds.has(activeEvent.from_id) || [...activeTargets].some(tid => cNodeIds.has(tid)))
              const cNodes = (c.member_ids || []).map(id => nodeById.get(id)).filter(Boolean)
              const cState = replay.clusterMap.get(c.id)?.state
              const isWaitingEsc =
                cState === 'blocked' ||
                cNodes.some(n => nodeDotKind(n.replayState, n.replayRetired, n.waiting_on) === 'wait')
              return jsx(
                'line',
                {
                  x1: cx,
                  y1: cy,
                  x2: pos[0],
                  y2: pos[1],
                  className: cn(
                    'hsw-hex-link',
                    isSentPulse && 'is-pulse',
                    isWaitingEsc && 'is-wait'
                  )
                },
                `link-${c.id}`
              )
            }),

            ...clusters.map((c, idx) => {
              const pos = slots[idx]
              if (!pos) return null
              const [hx, hy] = pos
              const cInfo = replay.clusterMap.get(c.id) || c
              const cNodes = (c.member_ids || []).map(id => nodeById.get(id)).filter(Boolean)
              const hasEsc = cNodes.some(n => nodeDotKind(n.replayState, n.replayRetired, n.waiting_on) === 'wait')
              const hasWorking = cNodes.some(n => nodeDotKind(n.replayState, n.replayRetired, n.waiting_on) === 'working')
              const rawTone = clusterTone(cInfo.state)
              const tone = rawTone === 'done' ? 'done' : hasEsc ? 'wait' : hasWorking ? 'active' : rawTone
              const cNodeIds = new Set(c.member_ids || [])
              const isSentPulse =
                activeEvent &&
                (cNodeIds.has(activeEvent.from_id) || [...activeTargets].some(tid => cNodeIds.has(tid)))
              const isSelected = selectedClusterId === c.id
              const isDimmed = Boolean(selectedClusterId && !isSelected)
              const visibleNodes = cNodes.slice(0, 6)
              const overflow = Math.max(0, cNodes.length - 6)
              const boxW = Math.round(R * 1.56)
              const boxH = Math.round(R * 1.46)

              return jsxs(
                'g',
                {
                  className: cn('hsw-hex-group', isSelected && 'is-selected', isDimmed && 'is-dimmed'),
                  children: [
                    jsx(
                      'path',
                      {
                        d: hexPath(hx, hy, R, 7),
                        className: cn('hsw-hex', `is-${tone}`, isSentPulse && 'is-sent', isSelected && 'is-selected'),
                        onClick: () => onSelectCluster && onSelectCluster(c)
                      },
                      'path'
                    ),
                    jsx(
                      'foreignObject',
                      {
                        x: hx - boxW / 2,
                        y: hy - boxH / 2,
                        width: boxW,
                        height: boxH,
                        className: 'hsw-hex-fo',
                        children: jsxs('div', {
                          className: 'hsw-hex-inner',
                          children: [
                            jsxs(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-hex-head',
                                onClick: () => onSelectCluster && onSelectCluster(c),
                                title: `${c.title} (${cInfo.done}/${cInfo.total})`,
                                children: [
                                  jsx('span', { className: 'hsw-hex-title', children: c.title }, 'ttl'),
                                  jsx('span', { className: 'hsw-hex-count', children: `${cInfo.done}/${cInfo.total}` }, 'cnt')
                                ]
                              },
                              'head'
                            ),
                            jsxs(
                              'div',
                              {
                                className: cn('hsw-hex-members', visibleNodes.length <= 2 && 'is-few'),
                                children: [
                                  ...visibleNodes.map(n => {
                                    const isHot =
                                      activeEvent && (activeEvent.from_id === n.id || activeTargets.has(n.id))
                                    const dotKind = nodeDotKind(n.replayState, n.replayRetired, n.waiting_on)
                                    const wakeCount = Number(n.wake_count) || 0
                                    const clickable = Boolean(n.session)
                                    const waitLabel = n.waiting_on ? ` · waiting on @${n.waiting_on}` : ''
                                    const wakeLabel = wakeCount > 1 ? ` · ×${wakeCount} wakes` : ''
                                    return jsxs(
                                      'button',
                                      {
                                        type: 'button',
                                        className: cn(
                                          'hsw-hex-member',
                                          n.replayRetired && 'is-retired',
                                          n.replayQueued && 'is-queued',
                                          dotKind === 'working' && 'is-working',
                                          isHot && 'is-hot'
                                        ),
                                        disabled: !clickable,
                                        title: `@${n.label} · ${n.role_profile || n.avatar_role} · ${n.replayState}${waitLabel}${wakeLabel}`,
                                        'aria-label': t('graph.openMember', n.label),
                                        onClick: e => {
                                          e.stopPropagation()
                                          if (clickable && onSelectMember) onSelectMember(n.session)
                                        },
                                        children: [
                                          jsxs(
                                            'span',
                                            {
                                              className: 'hsw-hex-av-wrap',
                                              children: [
                                                jsx(
                                                  RoleAvatar,
                                                  {
                                                    role: n.avatar_role,
                                                    size: 24,
                                                    retired: n.replayRetired
                                                  },
                                                  'av'
                                                ),
                                                jsx('span', { className: cn('hsw-hex-dot', `is-${dotKind}`) }, 'dot'),
                                                wakeCount > 1
                                                  ? jsx('span', { className: 'hsw-hex-wake', children: `×${wakeCount}` }, 'wake')
                                                  : null
                                              ]
                                            },
                                            'avw'
                                          ),
                                          jsx('span', { className: 'hsw-hex-mname', children: n.label }, 'nm')
                                        ]
                                      },
                                      n.id
                                    )
                                  }),
                                  overflow > 0
                                    ? jsx('span', { className: 'hsw-hex-more', children: `+${overflow}` }, 'more')
                                    : null
                                ]
                              },
                              'members'
                            )
                          ]
                        })
                      },
                      'fo'
                    )
                  ]
                },
                c.id
              )
            }),

            jsxs(
              'g',
              {
                className: 'hsw-hex-group is-center',
                children: [
                  jsx(
                    'path',
                    {
                      d: hexPath(cx, cy, R, 7),
                      className: cn('hsw-hex is-center-hex', `is-${centerTone}`, pulseCenter && 'is-sent')
                    },
                    'path'
                  ),
                  jsx(
                    'foreignObject',
                    {
                      x: cx - Math.round(R * 1.48) / 2,
                      y: cy - Math.round(R * 1.36) / 2,
                      width: Math.round(R * 1.48),
                      height: Math.round(R * 1.36),
                      className: 'hsw-hex-fo',
                      children: jsxs('button', {
                        type: 'button',
                        className: 'hsw-hex-center-btn',
                        disabled: !graph.center.session,
                        title: graph.center.session ? t('graph.openMember', graph.center.label) : graph.center.label,
                        onClick: () => graph.center.session && onSelectMember && onSelectMember(graph.center.session),
                        children: [
                          jsx(RoleAvatar, { role: graph.center.avatar_role || 'coordinator', size: 36, retired: false }, 'av'),
                          jsx('span', { className: 'hsw-hex-center-name', children: graph.center.label || t('graph.coordinator') }, 'nm'),
                          jsx(
                            'span',
                            {
                              className: 'hsw-hex-center-sub',
                              children: t('graph.doneOf', replay.centerDone, replay.centerTotal)
                            },
                            'sub'
                          )
                        ]
                      })
                    },
                    'fo'
                  )
                ]
              },
              'center-hex'
            )
          ]
        },
        'svg'
      )
    ]
  })
})

const MentionsSvgDefs = memo(function MentionsSvgDefs() {
  return jsxs('defs', {
    children: [
      jsx(
        'marker',
        {
          id: 'hsw-arr-info',
          viewBox: '0 0 10 10',
          refX: '8',
          refY: '5',
          markerWidth: '5',
          markerHeight: '5',
          orient: 'auto-start-reverse',
          children: jsx('path', { d: 'M0,1 L9,5 L0,9 z', className: 'hsw-arr is-info' })
        },
        'info'
      ),
      jsx(
        'marker',
        {
          id: 'hsw-arr-pass',
          viewBox: '0 0 10 10',
          refX: '8',
          refY: '5',
          markerWidth: '5.5',
          markerHeight: '5.5',
          orient: 'auto-start-reverse',
          children: jsx('path', { d: 'M0,1 L9,5 L0,9 z', className: 'hsw-arr is-pass' })
        },
        'pass'
      ),
      jsx(
        'marker',
        {
          id: 'hsw-arr-wait',
          viewBox: '0 0 10 10',
          refX: '8',
          refY: '5',
          markerWidth: '5.5',
          markerHeight: '5.5',
          orient: 'auto-start-reverse',
          children: jsx('path', { d: 'M0,1 L9,5 L0,9 z', className: 'hsw-arr is-wait' })
        },
        'wait'
      ),
      jsx(
        'marker',
        {
          id: 'hsw-arr-hot',
          viewBox: '0 0 10 10',
          refX: '8',
          refY: '5',
          markerWidth: '6',
          markerHeight: '6',
          orient: 'auto-start-reverse',
          children: jsx('path', { d: 'M0,1 L9,5 L0,9 z', className: 'hsw-arr is-hot' })
        },
        'hot'
      )
    ]
  })
})

const MentionsCanvas = memo(function MentionsCanvas({ graph, replay, selectedClusterId, onSelectMember, onOpenBoardSeq, t }) {
  const [hoverId, setHoverId] = useState(null)
  const viewW = 620
  const viewH = 384
  const cx = viewW / 2

  const selectedMemberSet = useMemo(() => {
    if (!selectedClusterId) return null
    const cl = (graph.clusters || []).find(c => c.id === selectedClusterId)
    return cl ? new Set(cl.member_ids || []) : null
  }, [graph.clusters, selectedClusterId])

  const { nodePos, placedNodes, authorityNodes, ringCy, ringRx, ringRy } = useMemo(() => {
    const pos = new Map()
    const auth = replay.nodes.filter(
      n => n.id !== graph.center.id && (n.is_authority || n.cluster_id === '__authority__')
    )
    const hasAuth = auth.length > 0
    const rCy = hasAuth ? 218 : viewH / 2 - 4
    const rRx = 228
    const rRy = hasAuth ? 118 : 140

    pos.set(graph.center.id, { x: cx, y: rCy, isCenter: true, isAuthority: false, data: graph.center })

    if (hasAuth) {
      const span = Math.min(180, (auth.length - 1) * 110)
      auth.forEach((an, idx) => {
        const ax = auth.length === 1 ? cx : cx - span / 2 + (idx * span) / (auth.length - 1)
        pos.set(an.id, { x: ax, y: 44, isCenter: false, isAuthority: true, data: an })
      })
    }

    const clusterOrder = new Map(graph.clusters.map((c, idx) => [c.id, idx]))
    const ringNodes = replay.nodes
      .filter(n => n.id !== graph.center.id && !n.is_authority && n.cluster_id !== '__authority__')
      .slice()
      .sort((a, b) => {
        const ca = clusterOrder.get(a.cluster_id) ?? 99
        const cb = clusterOrder.get(b.cluster_id) ?? 99
        if (ca !== cb) return ca - cb
        return (a.started_ts || 0) - (b.started_ts || 0)
      })
      .slice(0, 20)

    const count = Math.max(1, ringNodes.length)
    ringNodes.forEach((n, idx) => {
      const theta = (hasAuth ? -Math.PI * 0.36 : -Math.PI / 2) + (idx * 2 * Math.PI) / count
      pos.set(n.id, {
        x: cx + rRx * Math.cos(theta),
        y: rCy + rRy * Math.sin(theta),
        isCenter: false,
        isAuthority: false,
        data: n
      })
    })
    return { nodePos: pos, placedNodes: ringNodes, authorityNodes: auth, ringCy: rCy, ringRx: rRx, ringRy: rRy }
  }, [graph.center, graph.clusters, replay.nodes, cx, viewH])

  const activeEvent = replay.activeEvent
  const activeTargets = useMemo(() => new Set(eventTargets(activeEvent)), [activeEvent])

  const edgePaths = useMemo(() => {
    const out = []
    for (const e of replay.edges) {
      const p1 = nodePos.get(e.from_id)
      const p2 = nodePos.get(e.to_id)
      if (!p1 || !p2 || e.from_id === e.to_id) continue
      const mx = (p1.x + p2.x) / 2
      const my = (p1.y + p2.y) / 2
      const dx = p2.x - p1.x
      const dy = p2.y - p1.y
      const len = Math.hypot(dx, dy) || 1
      const padStart = p1.isCenter ? 28 : 22
      const padEnd = p2.isCenter ? 32 : 25
      const sx = p1.x + (dx / len) * padStart
      const sy = p1.y + (dy / len) * padStart
      const ex = p2.x - (dx / len) * padEnd
      const ey = p2.y - (dy / len) * padEnd
      const curve = Math.min(34, len * 0.16)
      const qx = mx - (dy / len) * curve
      const qy = my + (dx / len) * curve
      const midX = 0.25 * sx + 0.5 * qx + 0.25 * ex
      const midY = 0.25 * sy + 0.5 * qy + 0.25 * ey
      const isHot =
        activeEvent &&
        activeEvent.from_id === e.from_id &&
        activeTargets.has(e.to_id) &&
        activeEvent.kind === e.kind
      const isHoverRelated = !hoverId || e.from_id === hoverId || e.to_id === hoverId
      const isClusterRelated = !selectedMemberSet || selectedMemberSet.has(e.from_id) || selectedMemberSet.has(e.to_id)
      out.push({
        key: `${e.from_id}->${e.to_id}:${e.kind}`,
        d: `M${sx.toFixed(1)},${sy.toFixed(1)} Q${qx.toFixed(1)},${qy.toFixed(1)} ${ex.toFixed(1)},${ey.toFixed(1)}`,
        midX,
        midY,
        tone: edgeTone(e.kind),
        isHot,
        dimmed: Boolean((hoverId && !isHoverRelated && !isHot) || (!hoverId && selectedMemberSet && !isClusterRelated && !isHot)),
        count: Number(e.count) || 1
      })
    }
    return out
  }, [replay.edges, nodePos, activeEvent, activeTargets, hoverId, selectedMemberSet])

  const allRenderNodes = useMemo(() => [...authorityNodes, ...placedNodes], [authorityNodes, placedNodes])

  return jsxs('div', {
    className: 'hsw-graph-stage hsw-mentions-stage',
    children: [
      jsxs(
        'svg',
        {
          className: 'hsw-mentions-svg',
          viewBox: `0 0 ${viewW} ${viewH}`,
          preserveAspectRatio: 'xMidYMid meet',
          role: 'img',
          'aria-label': t('graph.mentions'),
          children: [
            jsx(MentionsSvgDefs, {}, 'defs'),
            jsx('ellipse', { cx, cy: ringCy, rx: ringRx, ry: ringRy, className: 'hsw-mentions-ring' }, 'ring'),
            ...edgePaths.map(ep =>
              jsx(
                'path',
                {
                  d: ep.d,
                  className: cn(
                    'hsw-edge',
                    `is-${ep.tone}`,
                    ep.isHot && 'is-hot',
                    ep.dimmed && 'is-dimmed'
                  ),
                  markerEnd: `url(#hsw-arr-${ep.isHot ? 'hot' : ep.tone})`
                },
                ep.key
              )
            ),
            ...edgePaths.map(ep => {
              if (ep.count <= 1 || ep.dimmed) return null
              return jsxs(
                'g',
                {
                  className: cn('hsw-edge-badge', ep.isHot && 'is-hot'),
                  transform: `translate(${ep.midX.toFixed(1)}, ${ep.midY.toFixed(1)})`,
                  children: [
                    jsx(
                      'rect',
                      {
                        x: -11,
                        y: -7,
                        width: 22,
                        height: 14,
                        rx: 7,
                        className: 'hsw-edge-badge-bg'
                      },
                      'bg'
                    ),
                    jsx(
                      'text',
                      {
                        x: 0,
                        y: 3,
                        textAnchor: 'middle',
                        className: 'hsw-edge-badge-txt',
                        children: `×${ep.count}`
                      },
                      'txt'
                    )
                  ]
                },
                `cnt-${ep.key}`
              )
            }),
            jsx(
              'foreignObject',
              {
                x: cx - 54,
                y: ringCy - 26,
                width: 108,
                height: 52,
                className: 'hsw-hex-fo',
                children: jsxs('button', {
                  type: 'button',
                  className: cn(
                    'hsw-mnode is-center',
                    activeEvent && (activeEvent.from_id === graph.center.id || activeTargets.has(graph.center.id)) && 'is-hot'
                  ),
                  disabled: !graph.center.session,
                  onMouseEnter: () => setHoverId(graph.center.id),
                  onMouseLeave: () => setHoverId(null),
                  onClick: () => graph.center.session && onSelectMember && onSelectMember(graph.center.session),
                  children: [
                    jsx(RoleAvatar, { role: graph.center.avatar_role || 'coordinator', size: 22, retired: false }, 'av'),
                    jsx('span', { className: 'hsw-mnode-label', children: graph.center.label || t('graph.coordinator') }, 'lbl')
                  ]
                })
              },
              'center-node'
            ),
            ...allRenderNodes.map(n => {
              const p = nodePos.get(n.id)
              if (!p) return null
              const isHot = activeEvent && (activeEvent.from_id === n.id || activeTargets.has(n.id))
              const dotKind = nodeDotKind(n.replayState, n.replayRetired, n.waiting_on)
              const wakeCount = Number(n.wake_count) || 0
              const isDimmed = Boolean(selectedMemberSet && !p.isAuthority && !selectedMemberSet.has(n.id) && !isHot)
              return jsx(
                'foreignObject',
                {
                  x: p.x - 48,
                  y: p.y - 20,
                  width: 96,
                  height: 40,
                  className: 'hsw-hex-fo',
                  children: jsxs('button', {
                    type: 'button',
                    className: cn(
                      'hsw-mnode',
                      p.isAuthority && 'is-authority',
                      n.replayRetired && 'is-retired',
                      n.replayQueued && 'is-queued',
                      dotKind === 'working' && 'is-working',
                      isHot && 'is-hot',
                      isDimmed && 'is-dimmed'
                    ),
                    disabled: !n.session,
                    title: `@${n.label} · ${n.role_profile || n.avatar_role} · ${n.replayState}${wakeCount > 1 ? ` · ×${wakeCount}` : ''}`,
                    onMouseEnter: () => setHoverId(n.id),
                    onMouseLeave: () => setHoverId(null),
                    onClick: () => n.session && onSelectMember && onSelectMember(n.session),
                    children: [
                      jsxs(
                        'span',
                        {
                          className: 'hsw-hex-av-wrap',
                          children: [
                            jsx(RoleAvatar, { role: n.avatar_role, size: 18, retired: n.replayRetired }, 'av'),
                            jsx('span', { className: cn('hsw-hex-dot', `is-${dotKind}`) }, 'dot')
                          ]
                        },
                        'avw'
                      ),
                      jsx('span', { className: 'hsw-mnode-label', children: n.label }, 'lbl')
                    ]
                  })
                },
                n.id
              )
            })
          ]
        },
        'svg'
      ),
      activeEvent
        ? jsxs(
            'button',
            {
              type: 'button',
              className: 'hsw-event-callout',
              title: t('graph.openPost', activeEvent.seq),
              onClick: () => onOpenBoardSeq && onOpenBoardSeq(activeEvent.seq),
              children: [
                jsx('span', { className: 'hsw-mono hsw-callout-seq', children: `#${activeEvent.seq}` }, 'seq'),
                jsx(
                  'span',
                  {
                    className: 'hsw-callout-route',
                    children: `@${activeEvent.from_label} → ${formatEventTargetsLabel(activeEvent)}`
                  },
                  'route'
                ),
                jsx(
                  'span',
                  {
                    className: cn('hsw-callout-kind', `is-${edgeTone(activeEvent.kind)}`),
                    children: activeEvent.kind
                  },
                  'kind'
                ),
                jsx('span', { className: 'hsw-callout-text', children: activeEvent.summary }, 'txt')
              ]
            },
            'callout'
          )
        : jsx('div', { className: 'hsw-event-callout is-empty', children: t('graph.noEvents') }, 'callout-empty')
    ]
  })
})

function ScrubberTrack({ events, cursor, onScrub }) {
  const trackRef = useRef(null)
  const count = events.length

  const seekFromClientX = useCallback(
    clientX => {
      const node = trackRef.current
      if (!node || count <= 1) return
      const rect = node.getBoundingClientRect()
      if (!rect.width) return
      const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width))
      onScrub(Math.round(ratio * (count - 1)))
    },
    [count, onScrub]
  )

  const onPointerDown = useCallback(
    e => {
      if (count <= 1) return
      e.preventDefault()
      seekFromClientX(e.clientX)
      const onMove = ev => seekFromClientX(ev.clientX)
      const onUp = () => {
        window.removeEventListener('pointermove', onMove)
        window.removeEventListener('pointerup', onUp)
      }
      window.addEventListener('pointermove', onMove)
      window.addEventListener('pointerup', onUp)
    },
    [count, seekFromClientX]
  )

  const ratio = count > 1 ? Math.max(0, Math.min(1, cursor / (count - 1))) : 1
  const pct = ratio * 100

  return jsxs('div', {
    ref: trackRef,
    role: 'slider',
    tabIndex: count > 1 ? 0 : -1,
    className: cn('hsw-scrubber-track', count <= 1 && 'is-disabled'),
    'aria-label': 'Timeline position',
    'aria-valuemin': 0,
    'aria-valuemax': Math.max(0, count - 1),
    'aria-valuenow': Math.max(0, cursor),
    onPointerDown,
    onKeyDown: e => {
      if (count <= 1) return
      if (e.key === 'ArrowLeft') {
        e.preventDefault()
        onScrub(Math.max(0, cursor - 1))
      } else if (e.key === 'ArrowRight') {
        e.preventDefault()
        onScrub(Math.min(count - 1, cursor + 1))
      } else if (e.key === 'Home') {
        e.preventDefault()
        onScrub(0)
      } else if (e.key === 'End') {
        e.preventDefault()
        onScrub(count - 1)
      }
    },
    children: [
      jsx('div', { className: 'hsw-scrubber-rail' }, 'rail'),
      jsx('div', { className: 'hsw-scrubber-fill', style: { transform: `scaleX(${ratio.toFixed(4)})` } }, 'fill'),
      ...events.map((ev, idx) => {
        if (count <= 1) return null
        if (ev.kind !== 'need_decision' && ev.kind !== 'verdict_fail') return null
        const left = `${(idx / (count - 1)) * 100}%`
        return jsx('span', { className: 'hsw-scrubber-tick', style: { left } }, `tk-${ev.seq}`)
      }),
      jsx(
        'div',
        {
          className: 'hsw-scrubber-thumb-pos',
          style: { transform: `translate3d(${pct.toFixed(3)}%, 0, 0)` },
          children: jsx('span', { className: 'hsw-scrubber-thumb' })
        },
        'thumb'
      )
    ]
  })
}

export function GraphTab({ state, onSelectMember, onOpenBoardSeq, onSelectWorkstream, t, initialMode = 'hive' }) {
  const graphRev = state && (state.slice_revs?.graph || state.rev || '')
  const graph = useMemo(
    () => normalizeGraphData(state),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [graphRev, state?.graph, state?.members, state?.steps, state?.messages]
  )
  const events = (graph && graph.timeline && graph.timeline.events) || []

  const [mode, setMode] = useState(initialMode)
  const [isLive, setIsLive] = useState(true)
  const [cursorSeq, setCursorSeq] = useState(null)
  const [playing, setPlaying] = useState(false)
  const [speed, setSpeed] = useState(1)
  const [pacing, setPacing] = useState('even')
  const [selectedClusterId, setSelectedClusterId] = useState(null)

  const effCursor = useMemo(() => {
    if (isLive || events.length === 0) return Math.max(0, events.length - 1)
    if (cursorSeq != null) {
      const exact = events.findIndex(e => Number(e.seq) === Number(cursorSeq))
      if (exact >= 0) return exact
      const after = events.findIndex(e => Number(e.seq) >= Number(cursorSeq))
      if (after >= 0) return after
    }
    return Math.max(0, events.length - 1)
  }, [isLive, events, cursorSeq])

  useEffect(() => {
    if (!playing || events.length <= 1) return undefined
    const nextIdx = effCursor + 1
    if (nextIdx >= events.length) {
      setPlaying(false)
      setIsLive(true)
      setCursorSeq(events[events.length - 1]?.seq ?? null)
      return undefined
    }
    let delay = Math.round(900 / speed)
    if (pacing === 'realtime') {
      const dtMs = Math.max(0, ((events[nextIdx].ts || 0) - (events[effCursor].ts || 0)) * 1000)
      delay = Math.max(180, Math.min(2200, Math.round(dtMs / speed)))
    }
    const timer = setTimeout(() => {
      if (nextIdx >= events.length - 1) {
        setCursorSeq(events[events.length - 1]?.seq ?? null)
        setPlaying(false)
        setIsLive(true)
      } else {
        setIsLive(false)
        setCursorSeq(events[nextIdx]?.seq ?? null)
      }
    }, delay)
    return () => clearTimeout(timer)
  }, [playing, effCursor, events, speed, pacing])

  const replay = useMemo(() => {
    if (!graph) {
      return {
        nodes: [],
        clusterMap: new Map(),
        edges: [],
        activeEvent: null,
        centerDone: 0,
        centerTotal: 0,
        centerState: 'idle'
      }
    }
    const atLiveHead = isLive || events.length === 0 || effCursor >= events.length - 1
    const activeEvent = events.length ? events[effCursor] : null

    if (atLiveHead) {
      const clusterMap = new Map(graph.clusters.map(c => [c.id, c]))
      return {
        nodes: graph.nodes.map(n => ({
          ...n,
          replayState: n.state,
          replayRetired: Boolean(n.retired),
          replayQueued: false
        })),
        clusterMap,
        edges: graph.edges,
        activeEvent,
        centerDone: Number(graph.center.done) || 0,
        centerTotal: Number(graph.center.total) || 0,
        centerState: graph.center.state || 'idle'
      }
    }

    const slice = events.slice(0, effCursor + 1)
    const cutTs = activeEvent ? Number(activeEvent.ts) || 0 : 0
    const lastByNode = new Map()
    const edgeAgg = new Map()

    for (const ev of slice) {
      const targets = eventTargets(ev)
      if (ev.from_id) lastByNode.set(ev.from_id, { role: 'from', ev })
      for (const tid of targets) {
        lastByNode.set(tid, { role: 'to', ev })
        if (ev.from_id && ev.from_id !== tid) {
          const key = `${ev.from_id}->${tid}:${ev.kind}`
          const prev = edgeAgg.get(key)
          if (prev) {
            prev.count += 1
            prev.last_seq = ev.seq
          } else {
            edgeAgg.set(key, {
              from_id: ev.from_id,
              to_id: tid,
              kind: ev.kind,
              count: 1,
              last_seq: ev.seq
            })
          }
        }
      }
    }

    const nodes = graph.nodes.map(n => {
      const started = Number(n.started_ts) || 0
      const retiredAt = n.retired_ts ? Number(n.retired_ts) : (n.retired ? Number(n.ended_ts) || 0 : 0)
      if (started && cutTs && started > cutTs) {
        return { ...n, replayState: 'queued', replayRetired: false, replayQueued: true }
      }
      if (retiredAt && cutTs && retiredAt <= cutTs) {
        return {
          ...n,
          replayState: n.final_step_state === 'failed' ? 'failed' : 'retired',
          replayRetired: Boolean(n.retired),
          replayQueued: false
        }
      }
      const touch = lastByNode.get(n.id)
      let st = 'working'
      if (touch) {
        const k = touch.ev.kind
        if ((touch.role === 'from' && k === 'need_decision') || (touch.role === 'to' && k === 'verdict_fail')) {
          st = 'waiting_escalation'
        } else if (touch.role === 'to') {
          st = k === 'verdict_pass' ? 'waiting' : 'working'
        } else if (touch.role === 'from') {
          st = 'waiting'
        }
      }
      return { ...n, replayState: st, replayRetired: false, replayQueued: false }
    })

    const nodeLookup = new Map(nodes.map(n => [n.id, n]))
    const clusterMap = new Map()
    let totalDone = 0
    let totalSteps = 0

    for (const c of graph.clusters) {
      const cNodes = (c.member_ids || []).map(id => nodeLookup.get(id)).filter(Boolean)
      const cTotal = Number(c.total) || cNodes.length
      const doneMembers = cNodes.filter(n => n.replayState === 'done' || n.replayState === 'waiting' || n.replayRetired).length
      const ratioDone = cNodes.length ? Math.round((doneMembers / cNodes.length) * cTotal) : 0
      const cDone = Math.min(cTotal, ratioDone)
      const hasWait = cNodes.some(n => n.replayState === 'waiting_escalation' || n.replayState === 'failed')
      const hasActive = cNodes.some(n => n.replayState === 'working' || n.replayState === 'active')
      const cState =
        cTotal > 0 && cDone >= cTotal && !hasActive && !hasWait
          ? 'done'
          : hasWait
            ? 'blocked'
            : hasActive
              ? 'active'
              : 'waiting'
      clusterMap.set(c.id, { ...c, done: cDone, total: cTotal, state: cState })
      totalDone += cDone
      totalSteps += cTotal
    }

    const centerState =
      totalSteps > 0 && totalDone >= totalSteps
        ? 'done'
        : activeEvent && activeEvent.kind === 'need_decision'
          ? 'waiting'
          : 'active'

    return {
      nodes,
      clusterMap,
      edges: [...edgeAgg.values()],
      activeEvent,
      centerDone: totalDone,
      centerTotal: graph.center.total || totalSteps,
      centerState
    }
  }, [graph, events, isLive, effCursor])

  const scrubTo = useCallback(
    idx => {
      const max = Math.max(0, events.length - 1)
      const clamped = Math.max(0, Math.min(max, idx))
      setPlaying(false)
      setCursorSeq(events[clamped]?.seq ?? null)
      setIsLive(clamped >= max)
    },
    [events]
  )

  const togglePlay = useCallback(() => {
    if (events.length <= 1) return
    if (playing) {
      setPlaying(false)
      return
    }
    if (isLive || effCursor >= events.length - 1) {
      setIsLive(false)
      setCursorSeq(events[0]?.seq ?? null)
    }
    setPlaying(true)
  }, [events, playing, isLive, effCursor])

  const jumpLive = useCallback(() => {
    setPlaying(false)
    setIsLive(true)
    setCursorSeq(events[events.length - 1]?.seq ?? null)
  }, [events])

  const handleSelectCluster = useCallback(cluster => {
    setSelectedClusterId(prev => (prev === cluster.id ? null : cluster.id))
  }, [])

  const selectedCluster = useMemo(() => {
    if (!graph || !selectedClusterId) return null
    return replay.clusterMap.get(selectedClusterId) || (graph.clusters || []).find(c => c.id === selectedClusterId) || null
  }, [graph, replay.clusterMap, selectedClusterId])

  const selectedClusterNodes = useMemo(() => {
    if (!selectedCluster) return []
    const byId = new Map(replay.nodes.map(n => [n.id, n]))
    return (selectedCluster.member_ids || []).map(id => byId.get(id)).filter(Boolean)
  }, [selectedCluster, replay.nodes])

  if (!graph) {
    return jsx(PanelEmpty, { icon: 'graph', title: t('tab.graph'), description: t('graph.empty') })
  }

  const totalPosts = Number(graph.timeline?.total_posts ?? events.length) || 0
  const spanStr = formatSpan(graph.timeline?.span_seconds)
  const canStep = events.length > 1

  return jsxs('div', {
    className: 'hsw-graph',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-graph-scrubber',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-scrub-btns',
                children: [
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-scrub-btn',
                      disabled: !canStep || effCursor === 0,
                      title: t('graph.first'),
                      'aria-label': t('graph.first'),
                      onClick: () => scrubTo(0),
                      children: '|<'
                    },
                    'first'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-scrub-btn',
                      disabled: !canStep || effCursor === 0,
                      title: t('graph.prev'),
                      'aria-label': t('graph.prev'),
                      onClick: () => scrubTo(effCursor - 1),
                      children: '<'
                    },
                    'prev'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: cn('hsw-scrub-btn is-play', playing && 'is-on'),
                      disabled: !canStep,
                      title: t(playing ? 'graph.pause' : 'graph.play'),
                      'aria-label': t(playing ? 'graph.pause' : 'graph.play'),
                      onClick: togglePlay,
                      children: playing ? '||' : '▶'
                    },
                    'play'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-scrub-btn',
                      disabled: !canStep || effCursor >= events.length - 1,
                      title: t('graph.next'),
                      'aria-label': t('graph.next'),
                      onClick: () => scrubTo(effCursor + 1),
                      children: '>'
                    },
                    'next'
                  )
                ]
              },
              'btns'
            ),
            jsx(ScrubberTrack, { events, cursor: effCursor, onScrub: scrubTo }, 'track'),
            jsxs(
              'button',
              {
                type: 'button',
                className: cn('hsw-live-btn', isLive && 'is-live'),
                title: t('graph.goLive'),
                onClick: jumpLive,
                children: [
                  jsx('span', { className: 'hsw-live-dot', 'aria-hidden': 'true' }, 'dot'),
                  jsx('span', { children: isLive ? t('graph.live') : `${effCursor + 1}/${Math.max(1, events.length)}` }, 'lbl')
                ]
              },
              'live'
            )
          ]
        },
        'scrubber'
      ),

      jsxs(
        'div',
        {
          className: 'hsw-graph-bar',
          children: [
            jsx('span', { className: 'hsw-graph-stats', children: t('graph.postsOver', totalPosts, spanStr) }, 'stats'),
            jsxs(
              'div',
              {
                className: 'hsw-graph-controls',
                children: [
                  jsxs(
                    'div',
                    {
                      className: 'hsw-seg',
                      role: 'group',
                      'aria-label': 'Graph view mode',
                      children: [
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: cn('hsw-seg-btn', mode === 'hive' && 'is-on'),
                            'aria-pressed': mode === 'hive',
                            onClick: () => setMode('hive'),
                            children: t('graph.hive')
                          },
                          'hive'
                        ),
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: cn('hsw-seg-btn', mode === 'mentions' && 'is-on'),
                            'aria-pressed': mode === 'mentions',
                            onClick: () => setMode('mentions'),
                            children: t('graph.mentions')
                          },
                          'mentions'
                        )
                      ]
                    },
                    'seg'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-graph-pill',
                      onClick: () => setPacing(p => (p === 'even' ? 'realtime' : 'even')),
                      children: t(pacing === 'even' ? 'graph.evenPacing' : 'graph.realTime')
                    },
                    'pace'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-graph-pill hsw-mono',
                      onClick: () => setSpeed(s => (s === 1 ? 2 : s === 2 ? 4 : 1)),
                      children: `${speed}x`
                    },
                    'spd'
                  )
                ]
              },
              'ctrls'
            )
          ]
        },
        'bar'
      ),

      selectedCluster
        ? jsxs(
            'div',
            {
              className: 'hsw-graph-cluster-bar',
              children: [
                jsx('span', { className: 'hsw-cluster-bar-title', children: selectedCluster.title }, 'ttl'),
                jsx('span', { className: 'hsw-mono hsw-dim', children: `${selectedCluster.done}/${selectedCluster.total}` }, 'cnt'),
                selectedClusterNodes.length
                  ? jsx(
                      'div',
                      {
                        className: 'hsw-cluster-bar-members',
                        children: selectedClusterNodes.slice(0, 6).map(n =>
                          jsx(
                            'button',
                            {
                              type: 'button',
                              className: cn('hsw-ws-chip', `is-${wsChipTone(n)}`),
                              onClick: () => n.session && onSelectMember && onSelectMember(n.session),
                              children: `@${n.label}`
                            },
                            n.id
                          )
                        )
                      },
                      'mems'
                    )
                  : null,
                onSelectWorkstream
                  ? jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-cluster-bar-btn',
                        onClick: () => onSelectWorkstream(selectedCluster.id),
                        children: t('graph.openOverview')
                      },
                      'open'
                    )
                  : null,
                jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-cluster-bar-close',
                    'aria-label': t('feed.collapse'),
                    onClick: () => setSelectedClusterId(null),
                    children: '✕'
                  },
                  'x'
                )
              ]
            },
            'cluster-bar'
          )
        : null,

      mode === 'hive'
        ? jsx(
            HiveCanvas,
            {
              graph,
              replay,
              selectedClusterId,
              onSelectCluster: handleSelectCluster,
              onSelectMember,
              t
            },
            'hive-canvas'
          )
        : jsx(
            MentionsCanvas,
            {
              graph,
              replay,
              selectedClusterId,
              onSelectMember,
              onOpenBoardSeq,
              t
            },
            'mentions-canvas'
          ),

      jsxs(
        'div',
        {
          className: 'hsw-graph-legend',
          children: [
            jsxs(
              'span',
              {
                className: 'hsw-leg-item',
                children: [jsx('span', { className: 'hsw-leg-line is-done' }, 'l'), jsx('span', { children: t('graph.tasksDone') }, 't')]
              },
              'done'
            ),
            jsxs(
              'span',
              {
                className: 'hsw-leg-item',
                children: [jsx('span', { className: 'hsw-leg-line is-sent' }, 'l'), jsx('span', { children: t('graph.msgSent') }, 't')]
              },
              'sent'
            ),
            jsxs(
              'span',
              {
                className: 'hsw-leg-item',
                children: [jsx('span', { className: 'hsw-leg-dash' }, 'l'), jsx('span', { children: `▸ ${t('graph.waitingOn')}` }, 't')]
              },
              'wait'
            )
          ]
        },
        'legend'
      )
    ]
  })
}
// ── GRAPH_TAB_END ─────────────────────────────────────────────────────────

// ── the panel ─────────────────────────────────────────────────────────────

function Panel({ t, ctx, viewer, scopeId, data, ui, uiKey, tab, height, onTab, onSelectScope, onClose, onAsk, onOpenSession, onMutate, telemetry }) {
  const [selectedMember, setSelectedMember] = useState(null)
  const [activeWorkstreamId, setActiveWorkstreamId] = useState(null)
  const [highlightSeq, setHighlightSeq] = useState(null)
  const ref = useRef(null)
  const dragRef = useRef(null)

  useEffect(() => {
    if (tab !== 'members') setSelectedMember(null)
    if (tab !== 'overview') setActiveWorkstreamId(null)
  }, [tab])

  useEffect(() => {
    const onKey = event => {
      if (event.key !== 'Escape') return
      if (selectedMember) {
        event.stopPropagation()
        setSelectedMember(null)
        return
      }
      if (activeWorkstreamId) {
        event.stopPropagation()
        setActiveWorkstreamId(null)
        return
      }
      onClose()
    }
    const node = ref.current
    if (!node) return undefined
    node.addEventListener('keydown', onKey)
    return () => node.removeEventListener('keydown', onKey)
  }, [selectedMember, activeWorkstreamId, onClose])

  const onPointerDown = useCallback(
    event => {
      event.preventDefault()
      const startY = event.clientY
      const startH = ref.current ? ref.current.getBoundingClientRect().height : Number(height) || DEFAULT_H
      dragRef.current = { startY, startH }
      const move = e => {
        const delta = dragRef.current.startY - e.clientY
        const next = Math.max(MIN_H, Math.min(window.innerHeight * MAX_FRACTION, dragRef.current.startH + delta))
        if (uiKey) setHeight(uiKey, Math.round(next))
      }
      const up = () => {
        window.removeEventListener('pointermove', move)
        window.removeEventListener('pointerup', up)
      }
      window.addEventListener('pointermove', move)
      window.addEventListener('pointerup', up)
    },
    [height, uiKey]
  )

  const openMemberDrawer = useCallback(
    session => {
      if (!session) return
      onTab('members')
      setSelectedMember(session)
    },
    [onTab]
  )

  const openBoardSeq = useCallback(
    seq => {
      onTab('board')
      if (seq) setHighlightSeq(Number(seq))
    },
    [onTab]
  )

  const openWorkstream = useCallback(
    wsId => {
      onTab('overview')
      setActiveWorkstreamId(wsId || null)
    },
    [onTab]
  )

  const body =
    tab === 'overview'
      ? jsx(Overview, {
          t,
          data,
          activeWorkstreamId,
          onSelectWorkstream: setActiveWorkstreamId,
          onSelectScope,
          onSelectMember: openMemberDrawer,
          onOpenBoardSeq: openBoardSeq
        })
      : tab === 'board'
        ? jsx(Board, {
            t,
            data,
            onAsk,
            onSelectScope,
            highlightSeq,
            onClearHighlight: () => setHighlightSeq(null)
          })
        : tab === 'members'
          ? jsx(Members, {
              t,
              ctx,
              viewer,
              scopeId,
              data,
              telemetry,
              selected: selectedMember,
              onSelect: m => setSelectedMember(m ? m.session : null),
              onSelectScope,
              onAsk,
              onOpenSession,
              onMutate
            })
          : jsx(GraphTab, {
              state: data,
              onSelectMember: openMemberDrawer,
              onOpenBoardSeq: openBoardSeq,
              onSelectWorkstream: openWorkstream,
              t
            })

  const swarmShort = ((data.root_swarm || data.swarm || {}).short) || 'room'
  const panelHeight = height ? `${height}px` : `${DEFAULT_H}px`

  return jsxs('section', {
    ref,
    id: `hsw-panel-${swarmShort}`,
    className: 'hsw-panel',
    role: 'region',
    'aria-label': t('panel.label'),
    style: { height: panelHeight },
    children: [
      jsx(
        'div',
        {
          className: 'hsw-resize',
          role: 'separator',
          'aria-orientation': 'horizontal',
          'aria-label': t('panel.resize'),
          onPointerDown
        },
        'resize'
      ),
      jsx(Head, { t, data, tab, onTab, onClose }, 'head'),
      jsx(Breadcrumbs, { t, data, onSelectScope }, 'crumbs'),
      jsx('div', { className: 'hsw-body', children: body }, 'body'),
      jsx(Foot, { t, data, telemetry, now: 0 }, 'foot')
    ]
  })
}

// ── surface ───────────────────────────────────────────────────────────────

function SwarmSurface({ ctx }) {
  const t = usePluginI18n(ID)
  const { sessionId, storedSessionId } = useComposerSession()
  const viewer = sessionId || ''
  const uiKey = storedSessionId || viewer
  const ui = useValue($ui)
  const expanded = Boolean(uiKey && uiAt(ui, uiKey, 'expanded'))
  const rawTab = uiAt(ui, uiKey, 'tab')
  const tab = TABS.includes(rawTab) ? rawTab : 'overview'
  const rawScopeId = uiKey ? uiAt(ui, uiKey, 'scopeId') : undefined
  const scopeId = rawScopeId !== undefined ? String(rawScopeId || '') : 'all'
  const height = uiKey ? uiAt(ui, uiKey, 'height') || 0 : 0
  const scopeKey = `${viewer}|${scopeId || 'all'}`
  const committedRef = useRef({ key: '', headSeq: -1, liveRev: -1, rev: '', data: null })
  const refetchRef = useRef(null)

  const onStateHint = useCallback(msg => {
    if (msg && msg.rev && committedRef.current.rev && String(msg.rev) === committedRef.current.rev) {
      return
    }
    if (typeof refetchRef.current === 'function') refetchRef.current()
  }, [])

  const events = useSwarmEvents(ctx, viewer, Boolean(viewer), onStateHint)
  const query = useSwarm(ctx, viewer, scopeId, expanded, events.live)
  const rawData = query.data && query.data.ok === true ? query.data : null
  const data = useMemo(() => {
    if (!rawData) return committedRef.current.key === scopeKey ? committedRef.current.data : null
    const headSeq = Number(rawData.board_head_seq ?? rawData.head_seq ?? 0) || 0
    const liveRev = Number(rawData.live_rev ?? 0) || 0
    const rev = String(rawData.rev || '')
    const prev = committedRef.current
    if (prev.key === scopeKey && prev.data) {
      if (headSeq < prev.headSeq || (headSeq === prev.headSeq && liveRev < prev.liveRev)) {
        return prev.data
      }
      if (rev && prev.rev && rev === prev.rev) {
        return prev.data
      }
    }
    committedRef.current = { key: scopeKey, headSeq, liveRev, rev, data: rawData }
    return rawData
  }, [rawData, scopeKey])

  const telemetry = useTelemetry(ctx, viewer, scopeId, expanded && Boolean(data))
  const tele = telemetry.data && telemetry.data.ok === true ? telemetry.data : null

  refetchRef.current = () => {
    if (typeof query.refetch === 'function') query.refetch()
    if (expanded && typeof telemetry.refetch === 'function') telemetry.refetch()
  }

  const onMutate = useCallback(() => {
    if (typeof refetchRef.current === 'function') refetchRef.current()
  }, [])

  const onToggle = useCallback(() => {
    if (!uiKey) return
    setExpanded(uiKey, !expanded)
  }, [uiKey, expanded])

  const onClose = useCallback(() => {
    if (!uiKey) return
    setExpanded(uiKey, false)
  }, [uiKey])

  const onSelectScope = useCallback(
    nextScopeId => {
      if (!uiKey) return
      setScopeId(uiKey, String(nextScopeId || ''))
    },
    [uiKey]
  )

  const onAsk = useCallback(
    member => {
      if (!viewer) return
      const name = String(member.name || member.role || '').trim()
      if (!name) return
      host.composer.insertText(viewer, `@${name} `, { mode: 'prefix' })
      host.composer.focus(viewer)
    },
    [viewer]
  )

  const onOpenSession = useCallback(member => {
    const sid = String(member.session || '')
    if (!sid) return
    host.openSession(sid, { intent: 'open', tabTitle: String(member.name || member.role || '') })
  }, [])

  if (!viewer || !data) return null

  return jsxs('div', {
    className: 'hsw-root',
    'data-swarm-surface': (data.root_swarm || data.swarm || {}).short || '',
    children: [
      expanded
        ? jsx(
            Panel,
            {
              t,
              ctx,
              viewer,
              scopeId,
              data,
              ui,
              uiKey,
              tab,
              height,
              onTab: name => setTab(uiKey, name),
              onSelectScope,
              onClose,
              onAsk,
              onOpenSession,
              onMutate,
              telemetry: tele
            },
            'panel'
          )
        : null,
      jsx(Band, { t, data, expanded, onToggle, offline: Boolean(query.isError) }, 'band')
    ]
  })
}

function SwarmActionButton({ ctx }) {
  const t = usePluginI18n(ID)
  const { sessionId } = useComposerSession()
  const viewer = sessionId || ''
  const query = useSwarm(ctx, viewer, 'all', false)
  const data = query.data && query.data.ok === true ? query.data : null
  const hasOpenSwarm = Boolean(data && !(data.status || {}).closed)

  const onClick = useCallback(async () => {
    const target = viewer || null
    try {
      if (typeof host?.composer?.getDraft === 'function') {
        const cur = await host.composer.getDraft(target)
        if (typeof cur === 'string' && /^\s*\/swarm\b/i.test(cur)) {
          host.composer.focus?.(target)
          return
        }
      }
      await host?.composer?.insertText?.(target, '/swarm ', { mode: 'prefix' })
      host?.composer?.focus?.(target)
    } catch {
      /* host composer unavailable in stub/test */
    }
  }, [viewer])

  if (hasOpenSwarm) return null

  return jsxs('button', {
    type: 'button',
    className: 'hsw-composer-btn',
    onClick,
    title: t('composer.swarmTitle'),
    'aria-label': t('composer.swarmTitle'),
    children: K(
      jsxs('svg', {
        viewBox: '0 0 16 16',
        width: '13',
        height: '13',
        fill: 'none',
        stroke: 'currentColor',
        strokeWidth: '1.4',
        strokeLinejoin: 'round',
        'aria-hidden': 'true',
        children: K(
          jsx('polygon', { points: '8,1.5 13.5,4.7 13.5,11.3 8,14.5 2.5,11.3 2.5,4.7' }),
          jsx('circle', { cx: '8', cy: '8', r: '1.6', fill: 'currentColor', stroke: 'none' })
        )
      }),
      jsx('span', { children: t('composer.swarm') })
    )
  })
}

// ── styles (pure dark-mode surfaces; zero --ui-bg-input / native <select>) ──

const CSS = `
.hsw-root{display:flex;flex-direction:column;gap:6px;width:100%}
.hsw-mono{font-family:var(--dt-font-mono,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:.71rem;color:var(--ui-text-tertiary)}
.hsw-muted{color:var(--ui-text-tertiary)}
.hsw-dim{color:var(--ui-text-quaternary)}
.hsw-sep{color:var(--ui-text-quaternary)}
.hsw-spacer{flex:1 1 auto}
.hsw-ellipsis{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-sr{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}

.hsw-band{display:flex;align-items:center;gap:8px;width:100%;height:26px;padding:0 8px;border:1px solid transparent;border-radius:8px;background:transparent;color:var(--ui-text-tertiary);font-size:.72rem;line-height:1;text-align:left;cursor:pointer;transition:background-color .1s ease,color .1s ease,border-color .1s ease}
.hsw-band:hover{background:var(--ui-row-hover-background);color:var(--ui-text-secondary)}
.hsw-band:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-band[data-state="open"]{background:var(--ui-bg-elevated);border-color:var(--ui-stroke-tertiary);color:var(--ui-text-primary)}
.hsw-band-title{font-weight:600;letter-spacing:.01em;color:var(--ui-text-secondary)}
.hsw-band[data-state="open"] .hsw-band-title{color:var(--ui-text-primary)}
.hsw-band-count{flex:none}
.hsw-band-offline{color:var(--ui-yellow,#d9a441)}
.hsw-band-caret{margin-left:auto;color:var(--ui-text-quaternary);font-size:.8rem}
.hsw-pill{display:inline-flex;align-items:center;justify-content:center;min-width:1.1rem;height:1.1rem;padding:0 .35rem;border-radius:999px;background:var(--ui-accent);color:var(--ui-bg-base,#0b0b0c);font-size:.62rem;font-weight:700;line-height:1}
.hsw-pill-wait{background:var(--ui-yellow,#d9a441);color:#0b0b0c;font-weight:700}

.hsw-panel{position:relative;display:flex;flex-direction:column;min-height:180px;max-height:72vh;border:1px solid var(--ui-stroke-secondary);border-radius:12px;background:color-mix(in srgb,var(--ui-bg-chrome) 88%,#0b0b0c);box-shadow:0 16px 40px rgba(0,0,0,.38);overflow:hidden;container-type:inline-size}
.hsw-resize{position:absolute;inset:0 0 auto 0;height:7px;cursor:ns-resize;background:transparent;z-index:3}
.hsw-resize:hover{background:linear-gradient(to bottom,var(--ui-accent) 0 1px,transparent 1px)}

.hsw-head-wrap{display:flex;flex-direction:column;background:color-mix(in srgb,var(--ui-bg-elevated) 70%,#0b0b0c);border-bottom:1px solid var(--ui-stroke-tertiary)}
.hsw-head{display:flex;align-items:center;gap:8px;min-height:36px;padding:6px 10px 2px 14px}
.hsw-head-title{font-size:.84rem;font-weight:650;color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-head-scope{flex:none;padding:1px 7px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);font-size:.64rem;color:var(--ui-text-secondary)}
.hsw-live-badge{display:inline-flex;align-items:center;gap:5px;flex:none;font-size:.7rem;font-weight:550;color:var(--ui-text-tertiary);margin-right:4px}
.hsw-live-dot{width:6px;height:6px;border-radius:50%;background:var(--ui-text-quaternary)}
.hsw-live-badge.is-live{color:var(--ui-text-secondary)}
.hsw-live-badge.is-live .hsw-live-dot{background:var(--ui-green,rgb(31,138,101));box-shadow:0 0 6px color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 65%,transparent)}
.hsw-live-badge.is-idle .hsw-live-dot{background:var(--ui-green,rgb(31,138,101));opacity:.75}
.hsw-icon-btn{display:inline-flex;align-items:center;justify-content:center;width:24px;height:24px;border:0;border-radius:6px;background:transparent;color:var(--ui-text-tertiary);font-size:.75rem;cursor:pointer}
.hsw-icon-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-icon-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}

.hsw-tabs{display:flex;align-items:center;gap:14px;padding:0 14px}
.hsw-tab{position:relative;display:inline-flex;align-items:center;gap:6px;height:30px;padding:0 2px;border:0;border-bottom:2px solid transparent;background:transparent;color:var(--ui-text-tertiary);font-size:.76rem;font-weight:550;cursor:pointer;transition:color .12s ease,border-color .12s ease}
.hsw-tab:hover{color:var(--ui-text-secondary)}
.hsw-tab.is-on{color:var(--ui-text-primary);border-bottom-color:var(--ui-text-primary)}
.hsw-tab:focus-visible{outline:2px solid var(--ui-accent);outline-offset:-2px;border-radius:4px}
.hsw-tab-n{font-size:.7rem;font-weight:500;color:var(--ui-text-quaternary)}
.hsw-tab.is-on .hsw-tab-n{color:var(--ui-text-secondary)}
.hsw-tab-alert{display:inline-flex;align-items:center;justify-content:center;width:14px;height:14px;border-radius:999px;background:var(--ui-yellow,#d9a441);color:#0b0b0c;font-size:.62rem;font-weight:700}

.hsw-breadcrumbs{display:flex;align-items:center;flex-wrap:wrap;gap:4px;min-height:26px;padding:3px 14px;border-bottom:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.35);font-size:.68rem}
.hsw-crumb-group{display:inline-flex;align-items:center;gap:4px}
.hsw-crumb-sep{color:var(--ui-text-quaternary)}
.hsw-crumb{display:inline-flex;align-items:center;gap:4px;padding:2px 7px;border:0;border-radius:5px;background:transparent;color:var(--ui-text-tertiary);font-size:.68rem;cursor:pointer}
.hsw-crumb:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-crumb.is-active{background:var(--ui-bg-tertiary);color:var(--ui-text-primary);font-weight:600}
.hsw-crumb-iter,.hsw-crumb-count{font-family:var(--dt-font-mono,monospace);font-size:.62rem;color:var(--ui-text-quaternary)}
.hsw-scope-chip{border:0;cursor:pointer;text-transform:none}
.hsw-scope-chip:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}

.hsw-body{display:flex;min-height:0;flex:1;overflow:hidden}
.hsw-rows{display:flex;min-height:0;flex:1;flex-direction:column;gap:8px;overflow-y:auto;overscroll-behavior:contain;padding:12px 14px}
.hsw-overview{gap:10px}
.hsw-section{display:flex;flex-direction:column;gap:6px}
.hsw-section-label{font-size:.72rem;font-weight:600;color:var(--ui-text-primary);padding:2px 2px 0}
.hsw-section-label-inline{font-size:.62rem;font-weight:650;letter-spacing:.07em;text-transform:uppercase;color:var(--ui-text-quaternary)}

.hsw-card{border:1px solid var(--ui-stroke-tertiary);border-radius:10px;background:color-mix(in srgb,var(--ui-bg-secondary) 72%,rgba(11,11,12,.55));padding:10px 12px;text-align:left;color:var(--ui-text-primary)}
.hsw-needs-you{display:flex;align-items:center;gap:10px;padding:9px 12px;border:1px solid color-mix(in srgb,var(--ui-yellow,#d9a441) 55%,transparent);border-radius:10px;background:color-mix(in srgb,var(--ui-yellow,#d9a441) 10%,transparent);font-size:.74rem;color:var(--ui-text-primary)}
.hsw-needs-you-body{display:flex;flex-direction:column;gap:4px;flex:1;min-width:0}
.hsw-needs-you-list{display:flex;flex-wrap:wrap;gap:6px}
.hsw-esc-chip{display:inline-flex;align-items:center;gap:5px;padding:2px 7px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:rgba(11,11,12,.45);color:var(--ui-text-secondary);font-size:.68rem;cursor:pointer}
.hsw-esc-chip:hover{border-color:var(--ui-stroke-primary);color:var(--ui-text-primary)}
.hsw-link-btn{flex:none;border:1px solid var(--ui-stroke-secondary);border-radius:6px;background:var(--ui-bg-tertiary);color:var(--ui-text-primary);font-size:.68rem;font-weight:550;padding:3px 9px;cursor:pointer}
.hsw-link-btn:hover{background:var(--ui-row-hover-background)}

.hsw-goal-card{display:flex;flex-direction:column;gap:5px}
.hsw-goal-head{display:flex;align-items:center;justify-content:space-between;gap:8px}
.hsw-vision-chip{padding:1px 7px;border-radius:999px;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary);font-size:.62rem;color:var(--ui-text-tertiary);max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-goal-title{font-size:.82rem;font-weight:650;line-height:1.35;color:var(--ui-text-primary)}
.hsw-goal-sub{font-size:.74rem;line-height:1.45;color:var(--ui-text-tertiary)}
.hsw-inline-toggle{border:0;background:transparent;color:var(--ui-accent);font-size:.7rem;cursor:pointer;padding:0 0 0 6px}

.hsw-tasks-bar{padding:0;overflow:hidden}
.hsw-accordion-btn{display:flex;align-items:center;gap:8px;width:100%;padding:9px 12px;border:0;background:transparent;color:var(--ui-text-primary);font-size:.76rem;text-align:left;cursor:pointer}
.hsw-accordion-btn:hover{background:var(--ui-row-hover-background)}
.hsw-check-ring{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;border-radius:50%;background:var(--ui-bg-tertiary);color:var(--ui-text-tertiary);font-size:.66rem;font-weight:700;flex:none}
.hsw-check-ring.is-done{background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 20%,transparent);color:var(--ui-green,rgb(31,138,101))}
.hsw-tasks-summary{font-weight:550}
.hsw-accordion-body{display:flex;flex-direction:column;gap:4px;padding:6px 12px 10px;border-top:1px solid var(--ui-stroke-tertiary)}
.hsw-task-row{display:flex;align-items:center;gap:8px;min-height:24px;padding:2px 4px;border-radius:6px;font-size:.73rem;color:var(--ui-text-secondary)}
.hsw-task-row:hover{background:var(--ui-row-hover-background)}
.hsw-task-name{color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-task-state{flex:none;font-size:.68rem;color:var(--ui-text-tertiary)}
.hsw-locks-strip{display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin-top:4px;padding-top:6px;border-top:1px solid var(--ui-stroke-tertiary)}
.hsw-lock-pill{display:inline-flex;align-items:center;gap:4px;padding:1px 6px;border-radius:5px;border:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.45);font-size:.64rem;color:var(--ui-text-secondary)}

.hsw-ws-card{display:flex;flex-direction:column;gap:5px;width:100%;text-align:left;cursor:pointer;transition:background-color .12s ease,border-color .12s ease}
.hsw-ws-card:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary)}
.hsw-ws-card.is-live{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 36%,var(--ui-stroke-tertiary))}
.hsw-ws-top{display:flex;align-items:center;gap:8px;width:100%;min-width:0}
.hsw-ws-title{font-size:.78rem;font-weight:600;color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-ws-state{font-size:.7rem;color:var(--ui-text-tertiary);flex:none}
.hsw-ws-state.is-good{color:var(--ui-text-tertiary)}
.hsw-ws-state.is-active{color:var(--ui-green,rgb(31,138,101))}
.hsw-ws-state.is-review{color:var(--ui-cyan,rgb(76,127,140))}
.hsw-ws-state.is-warn{color:var(--ui-yellow,#d9a441)}
.hsw-ws-state.is-bad{color:var(--ui-red,rgb(207,45,86))}
.hsw-ws-tele{font-size:.66rem;color:var(--ui-text-tertiary);font-variant-numeric:tabular-nums;flex:none}
.hsw-ws-members{display:flex;flex-wrap:wrap;align-items:center;gap:4px;padding-left:15px}
.hsw-ws-chip{display:inline-flex;align-items:center;gap:4px;padding:1px 6px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.45);font-size:.64rem;line-height:1.35;color:var(--ui-text-secondary);cursor:pointer;transition:border-color .12s ease,background-color .12s ease}
.hsw-ws-chip:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary)}
.hsw-ws-chip.is-working{color:var(--ui-green,rgb(31,138,101));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 38%,transparent);background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 9%,transparent)}
.hsw-ws-chip.is-review{color:var(--ui-cyan,rgb(76,127,140));border-color:color-mix(in srgb,var(--ui-cyan,rgb(76,127,140)) 38%,transparent)}
.hsw-ws-chip.is-warn{color:var(--ui-yellow,#d9a441);border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 40%,transparent)}
.hsw-ws-chip.is-bad{color:var(--ui-red,rgb(207,45,86));border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 40%,transparent)}
.hsw-ws-chip.is-parked{color:var(--ui-text-secondary)}
.hsw-ws-chip.is-retired{color:var(--ui-text-quaternary);opacity:.65}
.hsw-ws-chip-dot{width:5px;height:5px;border-radius:50%;background:var(--ui-text-quaternary);flex:none}
.hsw-ws-chip-dot.is-working{background:var(--ui-green,rgb(31,138,101));animation:hsw-pulse 2s ease-in-out infinite}
.hsw-ws-chip-dot.is-review{background:var(--ui-cyan,rgb(76,127,140))}
.hsw-ws-chip-dot.is-warn{background:var(--ui-yellow,#d9a441)}
.hsw-ws-chip-dot.is-bad{background:var(--ui-red,rgb(207,45,86))}
.hsw-ws-chip-dot.is-parked{border:1px solid color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 60%,var(--ui-text-quaternary));background:transparent;box-sizing:border-box}
.hsw-ws-chip-more{font-size:.62rem;color:var(--ui-text-quaternary);padding:0 3px}
.hsw-ws-whisper{display:flex;align-items:center;gap:5px;padding-left:15px;font-size:.69rem;color:var(--ui-text-secondary);min-width:0}
.hsw-ws-desc{font-size:.72rem;line-height:1.4;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding-left:15px}
.hsw-prog-wrap{display:inline-flex;align-items:center;gap:8px;flex:none}
.hsw-prog-track{width:46px;height:4px;border-radius:999px;background:var(--ui-bg-quaternary);overflow:hidden}
.hsw-prog-fill{width:100%;height:100%;border-radius:999px;background:var(--ui-text-tertiary);transform-origin:left center;transition:transform .25s ease}
.hsw-prog-fill.is-good,.hsw-prog-fill.is-active{background:var(--ui-green,rgb(31,138,101))}
.hsw-prog-fill.is-review{background:var(--ui-cyan,rgb(76,127,140))}
.hsw-prog-fill.is-warn{background:var(--ui-yellow,#d9a441)}
.hsw-prog-fill.is-bad{background:var(--ui-red,rgb(207,45,86))}

.hsw-dot-parked{display:inline-block;width:7px;height:7px;border-radius:50%;border:1.5px solid color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 55%,var(--ui-text-quaternary));background:transparent;box-sizing:border-box;flex:none}
.hsw-dot-review{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--ui-cyan,rgb(76,127,140));flex:none}
.hsw-dot-pulse{animation:hsw-pulse 2s ease-in-out infinite}
@keyframes hsw-pulse{0%,100%{box-shadow:0 0 0 0 color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 45%,transparent)}50%{box-shadow:0 0 0 3px transparent}}

.hsw-handoff-strip{display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:6px 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:rgba(11,11,12,.35)}
.hsw-handoff-chip{display:inline-flex;align-items:center;gap:4px;padding:1px 7px;border:1px solid color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent);border-radius:999px;background:color-mix(in srgb,var(--ui-yellow,#d9a441) 10%,transparent);color:var(--ui-yellow,#d9a441);font-size:.66rem;cursor:pointer}
.hsw-handoff-chip:hover{background:color-mix(in srgb,var(--ui-yellow,#d9a441) 18%,transparent)}

.hsw-drill-head{display:flex;align-items:center;gap:8px}
.hsw-back-btn{display:inline-flex;align-items:center;gap:4px;padding:3px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.7rem;font-weight:550;cursor:pointer}
.hsw-back-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-drill-summary{display:flex;flex-direction:column;gap:6px}
.hsw-evidence-collapse{border:1px solid var(--ui-stroke-tertiary);border-radius:8px;overflow:hidden}

.hsw-team-card{display:flex;align-items:center;gap:10px;width:100%;cursor:pointer;transition:background-color .12s ease,border-color .12s ease}
.hsw-team-card:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary)}
.hsw-team-card.is-live,.hsw-member-card.is-live{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 28%,var(--ui-stroke-tertiary))}
.hsw-team-info{display:flex;flex-direction:column;gap:3px;min-width:0;flex:1}
.hsw-team-top{display:flex;align-items:center;gap:6px}
.hsw-team-name{font-size:.78rem;font-weight:600;color:var(--ui-text-primary)}
.hsw-team-preview{font-size:.72rem;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-parked-chip{display:inline-flex;align-items:center;padding:1px 6px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.4);font-size:.6rem;color:var(--ui-text-tertiary);flex:none}
.hsw-activity-pill{display:inline-flex;align-items:center;gap:5px;max-width:100%;padding:2px 7px;border-radius:6px;border:1px solid color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 28%,var(--ui-stroke-tertiary));background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 8%,rgba(11,11,12,.5));color:var(--ui-text-primary);font-size:.67rem;line-height:1.25;align-self:flex-start}
.hsw-activity-pill.is-escalate,.hsw-activity-pill.is-wait{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 8%,rgba(11,11,12,.5))}
.hsw-act-ico{flex:none;opacity:.9;color:var(--ui-green,rgb(31,138,101))}
.hsw-activity-pill.is-escalate .hsw-act-ico,.hsw-activity-pill.is-wait .hsw-act-ico{color:var(--ui-yellow,#d9a441)}
.hsw-activity-label{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-eq-bars{display:inline-flex;align-items:flex-end;gap:1.5px;height:10px;flex:none}
.hsw-eq-bar{width:2px;height:10px;border-radius:1px;background:var(--ui-green,rgb(31,138,101));transform-origin:bottom center;animation:hsw-eq .9s ease-in-out infinite}
.hsw-eq-bar:nth-child(2){animation-delay:.2s}
.hsw-eq-bar:nth-child(3){animation-delay:.4s}
@keyframes hsw-eq{0%,100%{transform:scaleY(.32)}50%{transform:scaleY(1)}}

.hsw-avatar{display:inline-flex;align-items:center;justify-content:center;border-radius:8px;border:1px solid var(--ui-stroke-tertiary);flex:none}
.hsw-avatar.is-coordinator{color:var(--ui-yellow,#d9a441);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 14%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 28%,transparent)}
.hsw-avatar.is-lead{color:var(--ui-blue,rgb(96,165,250));background:color-mix(in srgb,var(--ui-blue,rgb(96,165,250)) 14%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-blue,rgb(96,165,250)) 28%,transparent)}
.hsw-avatar.is-briefer{color:var(--ui-cyan,rgb(76,127,140));background:color-mix(in srgb,var(--ui-cyan,rgb(76,127,140)) 16%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-cyan,rgb(76,127,140)) 30%,transparent)}
.hsw-avatar.is-coder{color:var(--ui-orange,rgb(219,112,75));background:color-mix(in srgb,var(--ui-orange,rgb(219,112,75)) 14%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-orange,rgb(219,112,75)) 28%,transparent)}
.hsw-avatar.is-documenter{color:var(--ui-purple,rgb(158,148,213));background:color-mix(in srgb,var(--ui-purple,rgb(158,148,213)) 14%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-purple,rgb(158,148,213)) 28%,transparent)}
.hsw-avatar.is-verifier{color:var(--ui-green,rgb(31,138,101));background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 16%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 30%,transparent)}
.hsw-avatar.is-refinery{color:var(--ui-red,rgb(207,45,86));background:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 14%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 28%,transparent)}
.hsw-avatar.is-retired{opacity:.48;filter:grayscale(.75)}

.hsw-feed,.hsw-members-wrap{display:flex;min-height:0;flex:1;flex-direction:column}
.hsw-toolbar{display:flex;align-items:center;gap:8px;padding:10px 14px 6px}
.hsw-search-wrap{flex:1;min-width:0}
.hsw-search{width:100%;background:rgba(11,11,12,.55);border:1px solid var(--ui-stroke-tertiary);border-radius:8px;padding:4px 10px}
.hsw-search input{background:transparent;border:0;color:var(--ui-text-primary);font-size:.74rem;outline:none}
.hsw-filter-btn{position:relative;display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:rgba(11,11,12,.55);color:var(--ui-text-secondary);font-size:.9rem;cursor:pointer;flex:none}
.hsw-filter-btn:hover,.hsw-filter-btn.is-on{background:var(--ui-bg-tertiary);border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary)}
.hsw-filter-dot{position:absolute;top:5px;right:5px;width:5px;height:5px;border-radius:50%;background:var(--ui-accent)}
.hsw-filter-bar{display:flex;flex-direction:column;gap:6px;padding:6px 14px 8px;border-bottom:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.35)}
.hsw-filter-group{display:flex;align-items:center;flex-wrap:wrap;gap:5px}
.hsw-filter-label{font-size:.64rem;text-transform:uppercase;letter-spacing:.05em;color:var(--ui-text-quaternary);margin-right:4px}
.hsw-filter-pill{padding:2px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.68rem;cursor:pointer}
.hsw-filter-pill:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-filter-pill.is-on{background:var(--ui-accent);border-color:var(--ui-accent);color:var(--ui-bg-base,#0b0b0c);font-weight:600}

.hsw-feed-body{display:flex;min-height:0;flex:1;flex-direction:column;gap:10px;overflow-y:auto;overscroll-behavior:contain;padding:8px 14px 12px}
.hsw-board-card{display:flex;align-items:flex-start;gap:10px;padding:8px 10px;border-radius:10px;border:1px solid transparent;transition:background-color .1s ease,border-color .1s ease}
.hsw-board-card:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-tertiary)}
.hsw-board-card.is-need_decision{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 5%,transparent)}
.hsw-board-card.is-highlighted{border-color:var(--ui-accent);background:color-mix(in srgb,var(--ui-accent) 10%,transparent)}
.hsw-board-main{display:flex;flex-direction:column;gap:4px;flex:1;min-width:0}
.hsw-feed-meta{display:flex;align-items:center;flex-wrap:wrap;gap:6px;font-size:.74rem}
.hsw-feed-from{font-weight:650;color:var(--ui-text-primary)}
.hsw-feed-to{font-size:.7rem;color:var(--ui-text-tertiary)}
.hsw-chip{padding:1px 6px;border-radius:4px;background:var(--ui-bg-quaternary);border:1px solid var(--ui-stroke-tertiary);font-size:.6rem;letter-spacing:.02em;text-transform:uppercase;color:var(--ui-text-tertiary)}
.hsw-chip.is-kind-need_decision{color:var(--ui-yellow,#d9a441);border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent)}
.hsw-chip.is-kind-steer{color:var(--ui-accent)}
.hsw-chip.is-kind-verdict{color:var(--ui-green,rgb(31,138,101))}
.hsw-chip.is-kind-woke{color:var(--ui-green,rgb(31,138,101));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 32%,transparent)}
.hsw-feed-time{font-size:.68rem;color:var(--ui-text-quaternary)}
.hsw-feed-body-text{font-size:.75rem;line-height:1.48;color:var(--ui-text-secondary);word-break:break-word}
.hsw-board-actions{display:flex;align-items:center;gap:12px;margin-top:4px}
.hsw-link{border:0;background:transparent;color:var(--ui-accent);font-size:.68rem;cursor:pointer;padding:0}
.hsw-link:hover{text-decoration:underline}

.hsw-md{display:flex;flex-direction:column;gap:4px}
.hsw-md-p{margin:0}
.hsw-md-h{font-weight:650;color:var(--ui-text-primary);margin:2px 0 0}
.hsw-md-bold{font-weight:650;color:var(--ui-text-primary)}
.hsw-md-code{font-family:var(--dt-font-mono,monospace);font-size:.69rem;padding:1px 5px;border-radius:4px;background:var(--ui-bg-quaternary);border:1px solid var(--ui-stroke-tertiary);color:var(--ui-text-primary)}
.hsw-md-pre{margin:2px 0;padding:6px 8px;border-radius:6px;background:rgba(11,11,12,.55);border:1px solid var(--ui-stroke-tertiary);font-family:var(--dt-font-mono,monospace);font-size:.69rem;overflow-x:auto;color:var(--ui-text-secondary)}
.hsw-md-list{margin:2px 0;padding-left:16px;display:flex;flex-direction:column;gap:2px}
.hsw-md-mention{color:var(--ui-text-primary);font-weight:550}
.hsw-md-seq{font-family:var(--dt-font-mono,monospace);font-size:.69rem;color:var(--ui-text-secondary)}

.hsw-group-head{display:flex;align-items:center;gap:6px;padding:2px 2px 4px}
.hsw-group-toggle{display:flex;align-items:center;gap:6px;width:100%;padding:4px 2px;border:0;background:transparent;cursor:pointer;text-align:left}
.hsw-group-toggle:hover .hsw-section-label-inline{color:var(--ui-text-secondary)}
.hsw-member-card{display:flex;align-items:flex-start;gap:10px;width:100%;padding:9px 10px;border:1px solid transparent;border-radius:10px;background:transparent;text-align:left;cursor:pointer;transition:background-color .1s ease,border-color .1s ease}
.hsw-member-card:hover,.hsw-member-card.is-selected{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-tertiary)}
.hsw-member-card.is-retired{opacity:.78}
.hsw-member-body{display:flex;flex-direction:column;gap:3px;flex:1;min-width:0}
.hsw-member-top{display:flex;align-items:baseline;gap:8px;min-width:0;flex-wrap:wrap}
.hsw-member-name{font-size:.78rem;font-weight:650;color:var(--ui-text-primary);white-space:nowrap;flex:none}
.hsw-member-state{display:inline-flex;align-items:center;gap:5px;padding:1px 7px;border-radius:999px;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary);font-size:.64rem;font-weight:550;color:var(--ui-text-tertiary);white-space:nowrap;flex:none}
.hsw-member-state.is-good{color:var(--ui-green,rgb(31,138,101));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 32%,transparent)}
.hsw-member-state.is-parked{color:var(--ui-text-secondary)}
.hsw-member-state.is-warn{color:var(--ui-yellow,#d9a441);border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent)}
.hsw-member-state.is-bad{color:var(--ui-red,rgb(207,45,86));border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 35%,transparent)}
.hsw-member-obj{font-size:.73rem;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;flex:1 1 140px}
.hsw-member-meta{flex:none;font-size:.68rem;color:var(--ui-text-quaternary)}
.hsw-member-preview{font-size:.72rem;line-height:1.35;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

.hsw-drawer{display:flex;min-width:0;flex:1;flex-direction:column;background:color-mix(in srgb,var(--ui-bg-chrome) 92%,#0b0b0c)}
.hsw-drawer-head{display:flex;align-items:center;gap:8px;padding:8px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.35)}
.hsw-drawer-ident{display:flex;flex-direction:column;min-width:0;flex:1}
.hsw-drawer-title-row{display:flex;align-items:center;gap:7px;min-width:0;flex-wrap:wrap}
.hsw-lane-name{font-size:.8rem;font-weight:650;color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-drawer-obj{font-size:.7rem;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-retire-btn{flex:none;height:22px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--ui-bg-tertiary);color:var(--ui-text-tertiary);font-size:.66rem;font-weight:550;cursor:pointer}
.hsw-retire-btn:hover:not(:disabled){border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 45%,transparent);color:var(--ui-red,rgb(207,45,86));background:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 10%,transparent)}
.hsw-retire-btn:disabled{opacity:.45;cursor:default}
.hsw-drawer-tasks{display:flex;flex-direction:column;gap:5px;padding:5px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.2)}
.hsw-drawer-tasks-toggle{display:flex;align-items:center;gap:6px;border:0;background:transparent;padding:0;cursor:pointer;text-align:left}
.hsw-drawer-tasks-list{display:flex;flex-wrap:wrap;gap:5px}
.hsw-task-pill{display:inline-flex;align-items:center;gap:5px;padding:2px 7px;border-radius:6px;border:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.45);font-size:.66rem;color:var(--ui-text-secondary)}
.hsw-drawer-claims{display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:6px 12px;border-bottom:1px solid var(--ui-stroke-tertiary)}
.hsw-say{display:flex;align-items:center;gap:6px;padding:7px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);background:rgba(11,11,12,.3)}
.hsw-say.is-archived{justify-content:center;padding:6px 12px}
.hsw-say-archived{font-size:.69rem;color:var(--ui-text-quaternary)}
.hsw-say-input{flex:1;min-width:0;height:26px;padding:0 9px;border:1px solid var(--ui-stroke-secondary);border-radius:6px;background:rgba(11,11,12,.6);color:var(--ui-text-primary);font-size:.72rem}
.hsw-say-input:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-say-send{flex:none;height:26px;padding:0 11px;border:0;border-radius:6px;background:var(--ui-accent);color:var(--ui-bg-base,#0b0b0c);font-size:.7rem;font-weight:650;cursor:pointer}
.hsw-say-send.is-wake{background:var(--ui-green,rgb(31,138,101));color:var(--ui-text-primary)}
.hsw-say-send:disabled{opacity:.45;cursor:default}
.hsw-say-state{flex:none;font-size:.68rem;color:var(--ui-text-tertiary)}
.hsw-lane-body{display:flex;min-height:0;flex:1;flex-direction:column;gap:4px;overflow-y:auto;overscroll-behavior:contain;padding:8px 12px}
.hsw-lane-loading{padding:18px 12px;text-align:center;font-size:.73rem;color:var(--ui-text-tertiary)}
.hsw-composer-btn{display:inline-flex;align-items:center;gap:5px;height:26px;padding:0 9px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.71rem;font-weight:550;cursor:pointer;transition:background-color .12s ease,color .12s ease,border-color .12s ease}
.hsw-composer-btn:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary)}
.hsw-composer-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}

.hsw-item{display:flex;flex-direction:column;border-bottom:1px solid var(--ui-stroke-tertiary)}
.hsw-item-head{display:flex;align-items:flex-start;gap:6px;width:100%;padding:5px 6px;border:0;background:transparent;color:var(--ui-text-secondary);font:inherit;font-size:.74rem;text-align:left;border-radius:6px;cursor:default}
.hsw-item.is-collapsible .hsw-item-head{cursor:pointer}
.hsw-item.is-collapsible .hsw-item-head:hover{background:var(--ui-row-hover-background)}
.hsw-item.is-tool{color:var(--ui-text-tertiary)}
.hsw-item.is-user{color:var(--ui-text-primary)}
.hsw-item-glyph{flex:none;width:12px;text-align:center;opacity:.7}
.hsw-item-text{flex:1 1 auto;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-item.is-json .hsw-item-text{font-family:var(--dt-font-mono,monospace);font-size:.71rem}
.hsw-item-caret{flex:none;opacity:.5}
.hsw-item-body{margin:0 6px 6px;padding:6px 8px;max-height:280px;overflow:auto;white-space:pre-wrap;word-break:break-word;font-family:var(--dt-font-mono,monospace);font-size:.71rem;color:var(--ui-text-secondary);background:rgba(11,11,12,.55);border-radius:6px}

.hsw-freeze-badge{padding:1px 6px;border-radius:4px;background:var(--ui-yellow,#d9a441);color:#0b0b0c;font-size:.6rem;font-weight:700;text-transform:uppercase}

.hsw-graph{display:flex;flex-direction:column;min-height:0;flex:1;padding:8px 12px 6px;gap:6px;overflow:hidden}
.hsw-graph-scrubber{display:flex;align-items:center;gap:8px;min-height:26px}
.hsw-scrub-btns{display:inline-flex;align-items:center;gap:2px;flex:none}
.hsw-scrub-btn{display:inline-flex;align-items:center;justify-content:center;min-width:22px;height:22px;padding:0 5px;border:1px solid transparent;border-radius:6px;background:transparent;color:var(--ui-text-secondary);font-size:.66rem;font-weight:600;cursor:pointer}
.hsw-scrub-btn:hover:not(:disabled){background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-scrub-btn.is-play{background:var(--ui-bg-tertiary);border-color:var(--ui-stroke-tertiary)}
.hsw-scrub-btn.is-play.is-on{background:color-mix(in srgb,var(--ui-accent) 22%,var(--ui-bg-tertiary));color:var(--ui-accent)}
.hsw-scrub-btn:disabled{opacity:.35;cursor:default}
.hsw-scrub-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}

.hsw-scrubber-track{position:relative;flex:1;height:20px;display:flex;align-items:center;cursor:pointer;touch-action:none}
.hsw-scrubber-track.is-disabled{opacity:.45;cursor:default}
.hsw-scrubber-track:focus-visible{outline:2px solid var(--ui-accent);border-radius:4px}
.hsw-scrubber-rail{width:100%;height:3px;border-radius:999px;background:var(--ui-bg-quaternary)}
.hsw-scrubber-fill{position:absolute;left:0;width:100%;height:3px;border-radius:999px;background:var(--ui-text-primary);transform-origin:left center;pointer-events:none}
.hsw-scrubber-tick{position:absolute;top:50%;width:5px;height:5px;border-radius:50%;background:var(--ui-yellow,#d9a441);transform:translate(-50%,-50%);pointer-events:none;opacity:.85}
.hsw-scrubber-thumb-pos{position:absolute;top:50%;left:0;width:100%;height:0;pointer-events:none}
.hsw-scrubber-thumb{position:absolute;top:0;left:0;width:10px;height:10px;border-radius:50%;background:var(--ui-text-primary);border:2px solid var(--ui-bg-elevated);transform:translate(-50%,-50%);box-shadow:0 0 0 1px var(--ui-stroke-primary);pointer-events:none}

.hsw-live-btn{display:inline-flex;align-items:center;gap:5px;height:22px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-secondary);color:var(--ui-text-tertiary);font-size:.66rem;font-weight:550;cursor:pointer;flex:none}
.hsw-live-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-live-btn.is-live{color:var(--ui-green);border-color:color-mix(in srgb,var(--ui-green) 35%,transparent)}
.hsw-live-dot{width:6px;height:6px;border-radius:50%;background:var(--ui-text-quaternary)}
.hsw-live-btn.is-live .hsw-live-dot{background:var(--ui-green)}

.hsw-graph-bar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.hsw-graph-stats{font-size:.68rem;color:var(--ui-text-tertiary)}
.hsw-graph-controls{display:inline-flex;align-items:center;gap:6px;margin-left:auto}
.hsw-seg{display:inline-flex;align-items:center;padding:2px;border-radius:7px;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary)}
.hsw-seg-btn{height:20px;padding:0 9px;border:0;border-radius:5px;background:transparent;color:var(--ui-text-tertiary);font-size:.66rem;font-weight:550;cursor:pointer}
.hsw-seg-btn:hover{color:var(--ui-text-secondary)}
.hsw-seg-btn.is-on{background:var(--ui-bg-elevated);color:var(--ui-text-primary);box-shadow:0 1px 2px rgba(0,0,0,.22)}
.hsw-graph-pill{height:24px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--ui-bg-secondary);color:var(--ui-text-secondary);font-size:.66rem;cursor:pointer}
.hsw-graph-pill:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}

.hsw-graph-stage{position:relative;display:flex;flex-direction:column;min-height:0;flex:1;align-items:center;justify-content:center;overflow:hidden}
.hsw-hive-svg,.hsw-mentions-svg{width:100%;height:100%;max-height:100%;display:block}
.hsw-hex{fill:color-mix(in srgb,var(--ui-bg-card) 82%,var(--ui-bg-elevated));stroke:var(--ui-stroke-secondary);stroke-width:1.75;stroke-linejoin:round;cursor:pointer;transition:stroke .15s ease,fill .15s ease}
.hsw-hex.is-center-hex{cursor:default;fill:color-mix(in srgb,var(--ui-bg-secondary) 90%,var(--ui-bg-elevated))}
.hsw-hex.is-done{stroke:color-mix(in srgb,var(--ui-green) 78%,transparent)}
.hsw-hex.is-active{stroke:color-mix(in srgb,var(--ui-accent) 75%,transparent)}
.hsw-hex.is-wait{stroke:color-mix(in srgb,var(--ui-yellow,#d9a441) 82%,transparent)}
.hsw-hex.is-muted{stroke:var(--ui-stroke-secondary)}
.hsw-hex.is-sent{stroke:var(--ui-blue,var(--ui-accent));stroke-width:2.3}
.hsw-hex.is-selected{fill:color-mix(in srgb,var(--ui-bg-tertiary) 92%,var(--ui-bg-elevated));stroke-width:2.4}
.hsw-hex-link{stroke:var(--ui-stroke-tertiary);stroke-width:1;opacity:.45}
.hsw-hex-link.is-pulse{stroke:var(--ui-blue,var(--ui-accent));stroke-width:2;opacity:.95}
.hsw-hex-link.is-wait{stroke:var(--ui-yellow,#d9a441);stroke-dasharray:4 3;opacity:.75}
.hsw-hex-fo{overflow:visible}

.hsw-hex-inner{display:flex;flex-direction:column;align-items:center;justify-content:space-between;width:100%;height:100%;padding:4px 2px;box-sizing:border-box}
.hsw-hex-head{display:flex;flex-direction:column;align-items:center;gap:1px;border:0;background:transparent;padding:0;cursor:pointer;width:100%;color:inherit}
.hsw-hex-title{font-size:10px;line-height:1.18;font-weight:600;color:var(--ui-text-primary);text-align:center;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;max-width:126px}
.hsw-hex-count{font-size:9px;font-family:var(--dt-font-mono,monospace);color:var(--ui-text-tertiary)}
.hsw-hex-members{display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:4px 5px;width:100%;margin:auto 0}
.hsw-hex-member{display:flex;flex-direction:column;align-items:center;gap:2px;width:42px;padding:2px 1px;border:0;border-radius:6px;background:transparent;cursor:pointer;color:var(--ui-text-secondary)}
.hsw-hex-member:hover:not(:disabled){background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-hex-member:disabled{cursor:default}
.hsw-hex-member.is-retired{opacity:.42}
.hsw-hex-member.is-queued{opacity:.28}
.hsw-hex-member.is-working .hsw-hex-mname{color:var(--ui-text-primary);font-weight:600}
.hsw-hex-member.is-hot{background:color-mix(in srgb,var(--ui-blue,var(--ui-accent)) 18%,transparent);box-shadow:0 0 0 1px color-mix(in srgb,var(--ui-blue,var(--ui-accent)) 60%,transparent)}
.hsw-hex-av-wrap{position:relative;display:inline-flex}
.hsw-hex-dot{position:absolute;top:-2px;right:-3px;width:6px;height:6px;border-radius:50%;border:1px solid var(--ui-bg-elevated);background:var(--ui-text-quaternary);box-sizing:border-box}
.hsw-hex-dot.is-working{background:var(--ui-green);animation:hsw-pulse 2s ease-in-out infinite}
.hsw-hex-dot.is-parked{border-width:1.5px;border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 65%,var(--ui-text-quaternary));background:var(--ui-bg-elevated)}
.hsw-hex-dot.is-wait{background:var(--ui-yellow,#d9a441)}
.hsw-hex-dot.is-retired{background:var(--ui-text-quaternary)}
.hsw-hex-wake{position:absolute;bottom:-3px;right:-5px;padding:0 3px;border-radius:999px;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary);font-size:7px;line-height:1.25;font-family:var(--dt-font-mono,monospace);color:var(--ui-text-secondary)}
.hsw-hex-mname{font-size:8.2px;line-height:1.1;max-width:41px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-tertiary)}
.hsw-hex-more{padding:1px 5px;border-radius:999px;background:var(--ui-bg-tertiary);font-size:8.5px;color:var(--ui-text-tertiary)}

.hsw-hex-center-btn{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:4px;width:100%;height:100%;border:0;background:transparent;color:var(--ui-text-primary);cursor:pointer;padding:4px}
.hsw-hex-center-btn:disabled{cursor:default}
.hsw-hex-center-name{font-size:11.5px;font-weight:650;color:var(--ui-text-primary)}
.hsw-hex-center-sub{font-size:9.5px;color:var(--ui-text-tertiary)}

.hsw-mentions-ring{fill:none;stroke:var(--ui-stroke-tertiary);stroke-dasharray:3 5;opacity:.45}
.hsw-edge{fill:none;stroke:var(--ui-text-quaternary);stroke-width:1.3;opacity:.42;transition:opacity .15s ease,stroke-width .15s ease}
.hsw-edge.is-pass{stroke:var(--ui-green);opacity:.72}
.hsw-edge.is-wait{stroke:var(--ui-yellow,#d9a441);stroke-dasharray:4 3;opacity:.82}
.hsw-edge.is-hot{stroke:var(--ui-blue,var(--ui-accent));stroke-width:2.5;opacity:1}
.hsw-edge.is-dimmed{opacity:.12}
.hsw-arr.is-info{fill:var(--ui-text-quaternary)}
.hsw-arr.is-pass{fill:var(--ui-green)}
.hsw-arr.is-wait{fill:var(--ui-yellow,#d9a441)}
.hsw-arr.is-hot{fill:var(--ui-blue,var(--ui-accent))}

.hsw-mnode{display:flex;align-items:center;justify-content:center;gap:5px;width:100%;height:100%;padding:0 7px;border:1px solid var(--ui-stroke-secondary);border-radius:999px;background:var(--ui-bg-secondary);color:var(--ui-text-primary);font-size:9.5px;font-weight:550;cursor:pointer;box-sizing:border-box}
.hsw-mnode:hover:not(:disabled){background:var(--ui-row-hover-background);border-color:var(--ui-stroke-primary)}
.hsw-mnode.is-center{border-color:color-mix(in srgb,var(--ui-green) 50%,var(--ui-stroke-secondary));background:var(--ui-bg-elevated);font-weight:650}
.hsw-mnode.is-authority{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 52%,var(--ui-stroke-secondary));background:var(--ui-bg-elevated);font-weight:650}
.hsw-mnode.is-working{border-color:color-mix(in srgb,var(--ui-green) 42%,var(--ui-stroke-secondary))}
.hsw-mnode.is-retired{opacity:.42}
.hsw-mnode.is-queued{opacity:.28}
.hsw-mnode.is-hot{border-color:var(--ui-blue,var(--ui-accent));box-shadow:0 0 0 1px color-mix(in srgb,var(--ui-blue,var(--ui-accent)) 45%,transparent)}
.hsw-mnode-label{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-edge-badge{pointer-events:none}
.hsw-edge-badge-bg{fill:var(--ui-bg-elevated);stroke:var(--ui-stroke-secondary);stroke-width:1}
.hsw-edge-badge.is-hot .hsw-edge-badge-bg{stroke:var(--ui-blue,var(--ui-accent))}
.hsw-edge-badge-txt{fill:var(--ui-text-secondary);font-size:8px;font-family:var(--dt-font-mono,monospace);font-weight:600}

.hsw-event-callout{display:flex;align-items:center;gap:7px;width:100%;height:26px;padding:0 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:var(--ui-bg-secondary);color:var(--ui-text-secondary);font-size:.66rem;text-align:left;cursor:pointer;flex:none;margin-top:4px}
.hsw-event-callout:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary)}
.hsw-event-callout.is-empty{cursor:default;color:var(--ui-text-quaternary)}
.hsw-callout-seq{color:var(--ui-text-tertiary);flex:none}
.hsw-callout-route{font-weight:600;color:var(--ui-text-primary);white-space:nowrap;flex:none}
.hsw-callout-kind{padding:1px 5px;border-radius:4px;background:var(--ui-bg-quaternary);font-size:.58rem;text-transform:uppercase;flex:none}
.hsw-callout-kind.is-pass{color:var(--ui-green)}
.hsw-callout-kind.is-wait{color:var(--ui-yellow,#d9a441)}
.hsw-callout-text{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-tertiary);min-width:0}

.hsw-hex-group.is-dimmed{opacity:.38}
.hsw-mnode.is-dimmed{opacity:.3}
.hsw-graph-cluster-bar{display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:5px 9px;border:1px solid color-mix(in srgb,var(--ui-accent) 40%,var(--ui-stroke-tertiary));border-radius:8px;background:var(--ui-bg-secondary);flex:none}
.hsw-cluster-bar-title{font-size:.71rem;font-weight:650;color:var(--ui-text-primary)}
.hsw-cluster-bar-members{display:inline-flex;align-items:center;flex-wrap:wrap;gap:4px}
.hsw-cluster-bar-btn{margin-left:auto;border:0;background:transparent;color:var(--ui-accent);font-size:.67rem;font-weight:600;cursor:pointer;padding:0}
.hsw-cluster-bar-btn:hover{text-decoration:underline}
.hsw-cluster-bar-close{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;border:0;border-radius:4px;background:transparent;color:var(--ui-text-tertiary);font-size:.66rem;cursor:pointer}
.hsw-cluster-bar-close:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}

.hsw-graph-legend{display:flex;align-items:center;gap:14px;flex-wrap:wrap;padding:2px 2px 0;font-size:.64rem;color:var(--ui-text-tertiary);flex:none}
.hsw-leg-item{display:inline-flex;align-items:center;gap:5px}
.hsw-leg-line{display:inline-block;width:14px;height:2px;border-radius:1px}
.hsw-leg-line.is-done{background:var(--ui-green)}
.hsw-leg-line.is-sent{background:var(--ui-blue,var(--ui-accent))}
.hsw-leg-dash{display:inline-block;width:14px;height:0;border-top:2px dashed var(--ui-yellow,#d9a441)}

.hsw-foot{display:flex;align-items:center;gap:6px;min-height:24px;padding:0 14px;border-top:1px solid var(--ui-stroke-tertiary);font-size:.64rem;color:var(--ui-text-quaternary);background:rgba(11,11,12,.35)}
.hsw-foot-right{margin-left:auto}
.hsw-stat-wrap{position:relative;display:inline-flex;align-items:center;font-variant-numeric:tabular-nums;border-radius:4px;padding:0 2px;transition:color .2s ease}
.hsw-stat-wrap.is-bump.is-good{color:var(--ui-green,rgb(31,138,101))}
.hsw-stat-wrap.is-bump.is-warn{color:var(--ui-yellow,#d9a441)}
.hsw-stat-wrap.is-bump.is-info{color:var(--ui-accent)}
.hsw-stat-delta{position:absolute;left:50%;bottom:100%;transform:translate3d(-50%,0,0);pointer-events:none;font-size:.6rem;font-weight:700;color:var(--ui-green,rgb(31,138,101));white-space:nowrap;animation:hsw-float-up 1.05s cubic-bezier(.16,1,.3,1) forwards}
.hsw-stat-wrap.is-warn .hsw-stat-delta{color:var(--ui-yellow,#d9a441)}
.hsw-stat-wrap.is-info .hsw-stat-delta{color:var(--ui-accent)}
@keyframes hsw-float-up{0%{opacity:0;transform:translate3d(-50%,4px,0)}18%{opacity:1;transform:translate3d(-50%,-2px,0)}100%{opacity:0;transform:translate3d(-50%,-15px,0)}}
.hsw-foot-status.is-running{color:var(--ui-green,rgb(31,138,101))}

@container (max-width: 460px){
  .hsw-tabs{gap:10px}
  .hsw-tab-n{display:none}
  .hsw-member-obj{display:none}
}
@media (prefers-reduced-motion: reduce){ .hsw-band,.hsw-ws-card,.hsw-ws-chip,.hsw-team-card,.hsw-member-card,.hsw-tab,.hsw-prog-fill,.hsw-stat-wrap{transition:none} .hsw-dot-pulse,.hsw-hex-dot.is-working,.hsw-ws-chip-dot.is-working,.hsw-eq-bar,.hsw-stat-delta{animation:none} }
`

const STYLE_ID = 'hermes-swarm-surface'

function ensureStyle(onDispose) {
  if (typeof document === 'undefined') return
  if (document.getElementById(STYLE_ID)) return
  const el = document.createElement('style')
  el.id = STYLE_ID
  el.textContent = CSS
  document.head.appendChild(el)
  onDispose(() => el.remove())
}

// ── strings ───────────────────────────────────────────────────────────────

const EN = {
  band: {
    title: 'Swarm',
    label: (room, active, total) => `Swarm ${room}: ${active} of ${total} agents active. Open the swarm panel.`,
    active: (active, total) => `${active}/${total} active`,
    idle: total => `${total} idle`,
    closed: 'closed',
    unread: n => `${n} unread`,
    offline: 'offline'
  },
  panel: {
    title: 'Swarm',
    label: 'Swarm panel for this session',
    tabs: 'Swarm views',
    live: 'Live',
    counts: (active, total) => `${active}/${total} agents`,
    calls: n => `${n} calls`,
    close: 'Close the swarm panel',
    resize: 'Resize the swarm panel'
  },
  tab: { overview: 'Overview', board: 'Board', members: 'Members', graph: 'Graph' },
  scope: {
    all: 'All Scopes',
    breadcrumbs: 'Scope hierarchy',
    open: 'Open scope ↗'
  },
  overview: {
    empty: 'No goal or active workstreams in this scope yet.',
    goal: 'GOAL',
    threads: 'Threads',
    tasks: 'Tasks',
    team: 'The team',
    back: 'Back to Overview',
    deliverables: 'Deliverables',
    tasksDone: (done, total) => `${done} of ${total} tasks done`,
    locksBadge: n => (n === 1 ? '1 file lock' : `${n} file locks`),
    rawEvidence: n => `${n} raw evidence checks`,
    needsYou: 'Needs your decision',
    needsYouBadge: 'Needs you',
    needsYouHint: 'Primary ended its last message with a question.',
    internalHandoffs: 'Internal',
    waitingOn: name => `Waiting on @${name}`,
    viewBoard: 'View in Board →',
    parkedZero: 'Parked · $0'
  },
  await: n => `${n} waiting on you`,
  steps: {
    freeze: '2-Fail Freeze'
  },
  state: {
    active: 'Working',
    pending: 'Queued',
    queued: 'Queued',
    waiting: 'Waiting',
    review: 'Review',
    blocked: 'Blocked',
    failed: 'Failed',
    error: 'Error',
    skipped: 'Skipped',
    idle: 'Waiting',
    sleeping: 'Waiting',
    done: 'Done',
    departed: 'Retired',
    unknown: 'Unknown'
  },
  agents: {
    search: 'Filter members — / to focus, j/k to move',
    noMatch: 'No member matches',
    noMatchHint: 'Clear the filter to see everyone in this swarm.'
  },
  members: {
    team: 'TEAM',
    retired: 'RETIRED',
    back: 'Back to Members',
    parkedHint: 'Parked at $0 tokens — wakes on @mention or message',
    noPostsYet: 'No board posts yet',
    tasksShort: 'tasks',
    tasksLabel: (done, total) => `Tasks (${done}/${total})`
  },
  lane: {
    back: 'Back to Members',
    loading: 'Loading conversation…',
    empty: 'Nothing on this lane yet',
    emptyHint: 'This member has not written a message yet.',
    error: 'This lane could not be read',
    errorHint: 'The transcript is read from the session store; try again in a moment.',
    ask: 'Ask this member (puts @name in the composer)',
    open: 'Open this member as its own session',
    retire: 'Retire',
    retireHint: 'Retire this teammate (stops future wakes)',
    expand: 'Show the full text',
    collapse: 'Collapse'
  },
  say: {
    placeholder: 'Message this member — lands in its next turn',
    wakePlaceholder: name => `Wake @${name} with a task or follow-up…`,
    steerPlaceholder: name => `Message @${name} — delivers mid-turn`,
    send: 'Send',
    steer: 'Steer',
    wakeSend: 'Wake & Send',
    waking: name => `Waking @${name}…`,
    woke: 'Woke & sent',
    sent: 'sent',
    retiredNote: name => `@${name} is retired — archived transcript`,
    closedNote: 'Swarm closed — read-only transcript',
    failed: 'could not send'
  },
  feed: {
    search: 'Search',
    filter: 'Filter messages',
    kind: 'Type',
    filterAll: 'All',
    filterDecisions: 'Decisions',
    filterSteers: 'Steers',
    filterVerdicts: 'Verdicts',
    sender: 'Sender',
    all: 'Everyone',
    empty: 'No messages',
    emptyHint: 'Agents report here as the swarm runs.',
    live: n => `${n} messages in view`,
    reply: 'Reply',
    woke: 'woke',
    showMore: 'Show full message',
    collapse: 'Collapse'
  },
  graph: {
    empty: 'No graph data in this scope yet.',
    hive: 'Hive',
    mentions: 'Mentions',
    live: 'Live',
    paused: 'History',
    evenPacing: 'Even pacing',
    realTime: 'Real time',
    postsOver: (n, span) => (span ? `${n} posts over ${span}` : `${n} posts`),
    doneOf: (done, total) => `${done} of ${total} done`,
    tasksDone: 'Tasks done',
    msgSent: 'Message just sent',
    waitingOn: 'Waiting on',
    first: 'Jump to first post',
    prev: 'Previous post',
    play: 'Play timeline',
    pause: 'Pause timeline',
    next: 'Next post',
    goLive: 'Jump to live state',
    openMember: name => `Open @${name} conversation`,
    openPost: seq => `Open post #${seq} in Board`,
    openOverview: 'Open in Overview →',
    coordinator: 'Coordinator',
    primary: 'Primary',
    noEvents: 'No board messages recorded yet — showing current topology.'
  },
  foot: {
    head: seq => `seq ${seq}`,
    updated: ago => `updated ${ago}s ago`,
    cache: pct => `${pct}% cached`,
    status: status => String(status)
  },
  cmd: {
    toggle: 'Swarm: show or hide the panel',
    toggleKeywords: 'swarm overview board members graph panel'
  },
  composer: {
    swarm: 'Swarm',
    swarmTitle: 'Start a persistent multi-agent swarm (/swarm)'
  }
}

const AR = {
  band: {
    title: 'السرب',
    label: (room, active, total) => `السرب ${room}: ${active} من ${total} وكلاء نشطون. افتح لوحة السرب.`,
    active: (active, total) => `${active}/${total} نشط`,
    idle: total => `${total} خامل`,
    closed: 'مغلق',
    unread: n => `${n} غير مقروء`,
    offline: 'غير متصل'
  },
  panel: {
    title: 'السرب',
    label: 'لوحة السرب لهذه الجلسة',
    tabs: 'عروض السرب',
    live: 'مباشر',
    counts: (active, total) => `${active}/${total} وكلاء`,
    calls: n => `${n} استدعاء`,
    close: 'إغلاق لوحة السرب',
    resize: 'تغيير ارتفاع لوحة السرب'
  },
  tab: { overview: 'نظرة عامة', board: 'اللوحة', members: 'الأعضاء', graph: 'الرسم' },
  scope: {
    all: 'كل النطاقات',
    breadcrumbs: 'تسلسل النطاقات',
    open: 'فتح النطاق ↗'
  },
  overview: {
    empty: 'لا أهداف أو مسارات عمل في هذا النطاق بعد.',
    goal: 'الهدف',
    threads: 'مسارات العمل',
    tasks: 'المهام',
    team: 'الفريق',
    back: 'رجوع إلى النظرة العامة',
    deliverables: 'المخرجات',
    tasksDone: (done, total) => `أُنجزت ${done} من ${total} مهمة`,
    locksBadge: n => (n === 1 ? 'ملف محجوز واحد' : `${n} ملفات محجوزة`),
    rawEvidence: n => `${n} فحوصات أدلة أولية`,
    needsYou: 'بانتظار قرارك',
    needsYouBadge: 'بانتظارك',
    needsYouHint: 'اختتم الرئيسي رسالته الأخيرة بسؤال.',
    internalHandoffs: 'داخلي',
    waitingOn: name => `بانتظار @${name}`,
    viewBoard: 'عرض في اللوحة ←',
    parkedZero: 'متوقف · $0'
  },
  await: n => `${n} بانتظارك`,
  steps: {
    freeze: 'تجميد بعد فشلين'
  },
  state: {
    active: 'يعمل',
    pending: 'في الانتظار',
    queued: 'في الانتظار',
    waiting: 'بانتظار',
    review: 'مراجعة',
    blocked: 'معلّق',
    failed: 'فشل',
    error: 'خطأ',
    skipped: 'تخطّى',
    idle: 'بانتظار',
    sleeping: 'بانتظار',
    done: 'انتهى',
    departed: 'متقاعد',
    unknown: 'غير معروف'
  },
  agents: {
    search: 'تصفية الأعضاء — / للتركيز، j/k للتنقل',
    noMatch: 'لا عضو مطابق',
    noMatchHint: 'امسح التصفية لعرض جميع الأعضاء.'
  },
  members: {
    team: 'الفريق',
    retired: 'المتقاعدون',
    back: 'رجوع إلى الأعضاء',
    parkedHint: 'متوقف عند 0$ — يستيقظ عند الإشارة أو الإرسال',
    noPostsYet: 'لا توجد منشورات على اللوحة بعد',
    tasksShort: 'مهام',
    tasksLabel: (done, total) => `المهام (${done}/${total})`
  },
  lane: {
    back: 'رجوع إلى الأعضاء',
    loading: 'جارٍ تحميل المحادثة…',
    empty: 'لا شيء في هذا المسار بعد',
    emptyHint: 'لم يكتب هذا العضو أي رسالة بعد.',
    error: 'تعذّرت قراءة هذا المسار',
    errorHint: 'يُقرأ النص من مخزن الجلسات؛ حاول بعد لحظة.',
    ask: 'سؤال هذا العضو (يضع @الاسم في المحرر)',
    open: 'فتح هذا العضو كجلسة مستقلة',
    retire: 'تقاعد',
    retireHint: 'تقاعد هذا العضو (إيقاف الإيقاظات القادمة)',
    expand: 'اعرض النص كاملاً',
    collapse: 'اطوِ'
  },
  say: {
    placeholder: 'أرسل رسالة إلى هذا العضو — تصل في خطوته التالية',
    wakePlaceholder: name => `أيقظ @${name} بمهمة أو متابعة…`,
    steerPlaceholder: name => `أرسل توجيهاً إلى @${name} أثناء العمل`,
    send: 'إرسال',
    steer: 'توجيه',
    wakeSend: 'إيقاظ وإرسال',
    waking: name => `جارٍ إيقاظ @${name}…`,
    woke: 'تم الإيقاظ والإرسال',
    sent: 'أُرسلت',
    retiredNote: name => `@${name} متقاعد — سجل محادثة للقراءة فقط`,
    closedNote: 'السرب مغلق — سجل محادثة للقراءة فقط',
    failed: 'تعذّر الإرسال'
  },
  feed: {
    search: 'بحث',
    filter: 'تصفية الرسائل',
    kind: 'النوع',
    filterAll: 'الكل',
    filterDecisions: 'قرارات',
    filterSteers: 'توجيهات',
    filterVerdicts: 'أحكام',
    sender: 'المرسل',
    all: 'الجميع',
    empty: 'لا رسائل',
    emptyHint: 'يبلّغ الوكلاء هنا أثناء عمل السرب.',
    live: n => `${n} رسالة في العرض`,
    reply: 'رد',
    woke: 'أيقظ',
    showMore: 'عرض الرسالة كاملة',
    collapse: 'طيّ'
  },
  graph: {
    empty: 'لا توجد بيانات رسم بياني في هذا النطاق بعد.',
    hive: 'الخلية',
    mentions: 'الإشارات',
    live: 'مباشر',
    paused: 'سجل',
    evenPacing: 'وتيرة متساوية',
    realTime: 'الوقت الفعلي',
    postsOver: (n, span) => (span ? `${n} منشوراً خلال ${span}` : `${n} منشوراً`),
    doneOf: (done, total) => `أُنجز ${done} من ${total}`,
    tasksDone: 'المهام المنجزة',
    msgSent: 'رسالة مُرسلة',
    waitingOn: 'بانتظار',
    first: 'الانتقال لأول منشور',
    prev: 'المنشور السابق',
    play: 'تشغيل الخط الزمني',
    pause: 'إيقاف الخط الزمني',
    next: 'المنشور التالي',
    goLive: 'العودة للحالة المباشرة',
    openMember: name => `فتح محادثة @${name}`,
    openPost: seq => `فتح المنشور #${seq} في اللوحة`,
    openOverview: 'فتح في النظرة العامة ←',
    coordinator: 'المنسق',
    primary: 'الرئيسي',
    noEvents: 'لا توجد رسائل بعد — عرض البنية الحالية.'
  },
  foot: {
    head: seq => `تسلسل ${seq}`,
    updated: ago => `حُدّث قبل ${ago} ثانية`,
    cache: pct => `${pct}% مخزّن`,
    status: status => String(status)
  },
  cmd: {
    toggle: 'السرب: إظهار أو إخفاء اللوحة',
    toggleKeywords: 'سرب نظرة عامة لوحة أعضاء رسم'
  },
  composer: {
    swarm: 'سرب',
    swarmTitle: 'ابدأ سرب وكلاء متواصلاً (/swarm)'
  }
}

// ── registration ──────────────────────────────────────────────────────────

export default {
  id: ID,
  name: 'Hermes Swarm',
  description:
    'In-session swarm cockpit above this session’s composer: Overview, Board, Members, and interactive Graph.',
  defaultEnabled: true,

  register(ctx) {
    ensureStyle(fn => ctx.onDispose(fn))
    ctx.i18n.register({ en: EN, ar: AR })

    const saved = ctx.storage.get(UI_KEY, null)
    if (saved && typeof saved === 'object') $ui.set(prune(saved))
    const stopPersist = $ui.listen(state => ctx.storage.set(UI_KEY, state))
    ctx.onDispose(stopPersist)

    const toggleFocused = () => {
      const key = host.state.focusedStoredSessionId.get() || host.state.focusedSessionId.get()
      if (!key) return
      setExpanded(key, !$ui.get().expanded[key])
    }

    const labels = () =>
      ctx.registerMany([
        {
          id: 'toggle',
          area: PALETTE_AREA,
          data: {
            id: 'hermes-swarm.toggle',
            action: 'hermes-swarm.toggle',
            label: ctx.i18n.t('cmd.toggle'),
            keywords: ctx.i18n.t('cmd.toggleKeywords').split(' '),
            run: toggleFocused
          }
        },
        {
          id: 'toggle-key',
          area: KEYBINDS_AREA,
          data: {
            id: 'hermes-swarm.toggle',
            category: 'view',
            defaults: ['mod+alt+s'],
            label: ctx.i18n.t('cmd.toggle'),
            run: toggleFocused
          }
        }
      ])

    ctx.register({
      id: 'surface',
      area: 'composer.top',
      render: () => jsx(SwarmSurface, { ctx })
    })

    ctx.register({
      id: 'swarm-action',
      area: 'composer.actions',
      render: () => jsx(SwarmActionButton, { ctx })
    })

    ctx.register({
      id: 'swarm-middleware',
      area: 'composer.middleware',
      data: {
        handler: async draft => {
          const text = String((draft && draft.text) || '')
          const m = text.match(/^\s*\/swarm\s+(status|stop|sw-[a-z0-9_-]+)(\s[\s\S]*)?$/i)
          if (!m) return draft
          const rest = m[2] || ''
          return { ...draft, text: `/swarm-status ${m[1]}${rest}` }
        }
      }
    })

    let dispose = labels()
    ctx.i18n.onLocaleChange(() => {
      dispose()
      dispose = labels()
    })
    ctx.onDispose(() => dispose())
  }
}

/**
 * hermes-swarm v7 — the fractal swarm cockpit of a session, inside that session.
 *
 * One contribution: `composer.top`. The host mounts one instance per composer
 * (main pane and every split/tile) and `useComposerSession()` answers for the
 * session that composer IS, so each chat draws its own swarm and nothing else.
 *
 * v7.0 cockpit:
 *   - 5 clean tabs: Overview, Agents, Steps, Inbox, Claims;
 *   - Scope Breadcrumb Bar (`Primary ▸ Coordinator ▸ auth-team [iter 1/2]`) filtering `/state` & `/telemetry`;
 *   - Overview tab: goal + vision anchor chip, needs_you banner, threads/tasks with derived
 *     status pills (`queued|active|blocked|review|done`), and per-scope cost/cache strip;
 *   - Steps tab: expandable nested sub-swarm accordions with internal stage progress,
 *     cost, and 2-Fail Freeze badge;
 *   - Agents tab: live per-lane telemetry, transcript, and owner-only `/say` steering;
 *   - Inbox tab: scoped messages with channel & sender filters;
 *   - Claims tab: active path leases (`lease_gen`, TTL) + scope artifacts;
 *   - SSE via `EventSource` listening for `event: state` (with polling fallback).
 */

import {
  atom,
  PanelEmpty,
  PanelList,
  PanelListRow,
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
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

// JSX children given as an array need keys; this stamps them in one place.
const K = (...items) =>
  items
    .flat()
    .filter(item => item !== null && item !== undefined && item !== false)
    .map((item, index) =>
      item && typeof item === 'object' ? { ...item, key: item.key ?? `hsw-${index}` } : item
    )

const ID = 'hermes-swarm'
const EVENTS_PATH = '/events'
const STATE_MS = 4000
const STATE_SLOW_MS = 20000
const LANE_MS = 8000
const FEED_LIMIT = 60
const UI_KEY = 'ui.v3'
const UI_CAP = 40
const MIN_H = 180
const MAX_FRACTION = 0.72

const TABS = ['overview', 'agents', 'steps', 'inbox', 'claims']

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
const setStepOpen = (stepKey, on) =>
  patchUi(stepKey, { openSteps: { ...($ui.get().openSteps || {}), [stepKey]: on } })

// ── formatters (Intl, not string slicing) ──────────────────────────────────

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
    return new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' }).format(new Date(ms))
  } catch {
    return ''
  }
}

const money = cost => {
  const v = Number(cost) || 0
  if (!v) return ''
  return v < 100 ? `$${v.toFixed(2)}` : `$${v.toFixed(1)}`
}

// ── state vocabulary, mapped onto the app's status tones ──────────────────

const TONE = { active: 'good', pending: 'warn', queued: 'warn', waiting: 'warn', blocked: 'bad', failed: 'bad', review: 'warn' }
const toneOf = m => {
  const s = String(m.state || m.status || '').toLowerCase()
  return TONE[s] || 'muted'
}
const stateWord = (t, m) => {
  const state = String(m.state || '').toLowerCase()
  const status = String(m.status || '').toLowerCase()
  if (state === 'active') return t('state.active')
  if (status === 'done' || state === 'done') return t('state.done')
  if (state === 'idle') return t('state.idle')
  if (state === 'sleeping') return t('state.sleeping')
  if (status === 'departed' || state === 'retired') return t('state.departed')
  return status || state || t('state.unknown')
}
const label = m => String(m.name || m.role || m.child || m.session || '').trim()

// ── data ───────────────────────────────────────────────────────────────────

function useSwarmEvents(ctx, viewer, alive) {
  const [n, setN] = useState(0)
  const [live, setLive] = useState(false)
  const src = useRef(null)
  useEffect(() => {
    if (!alive || !viewer || typeof EventSource === 'undefined' || !ctx?.rest) {
      setLive(false)
      return undefined
    }
    let closed = false
    try {
      const stream = new EventSource(`/api/plugins/${ID}${EVENTS_PATH}?viewer=${encodeURIComponent(viewer)}`)
      src.current = stream
      const bump = () => !closed && setN(v => v + 1)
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
      try {
        src.current?.close()
      } catch {
        /* already gone */
      }
      src.current = null
    }
  }, [ctx, viewer, alive])
  return { tick: n, live }
}

function useSwarm(ctx, viewer, scopeId, expanded, tick = 0, streaming = false) {
  const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
  return useQuery({
    queryKey: [ID, 'state', viewer, scopeId || '', tick],
    queryFn: () => ctx.rest(`/state?viewer=${encodeURIComponent(viewer)}${scopeParam}`),
    enabled: Boolean(viewer),
    refetchInterval: () =>
      typeof document !== 'undefined' && document.hidden
        ? false
        : streaming
          ? STATE_SLOW_MS * 3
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

// ── the band ───────────────────────────────────────────────────────────────

function Band({ t, data, expanded, onToggle, offline }) {
  const counts = data.tree_counts || data.counts || {}
  const active = Number(counts.active) || 0
  const total = Number(counts.members) || 0
  const unread = Number((data.viewer || {}).unread) || 0
  const swarmInfo = data.root_swarm || data.swarm || {}
  const short = swarmInfo.short || ''
  const closed = Boolean((data.status || {}).closed)
  const needsYou = Boolean((data.overview || {}).needs_you)
  const awaiting = Number((data.awaiting || {}).total) || 0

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

// ── panel chrome & breadcrumbs ────────────────────────────────────────────

function Head({ t, data, tab, onTab, onClose, telemetry }) {
  const counts = data.counts || {}
  const headerCounts = data.tree_counts || counts
  const closed = Boolean((data.status || {}).closed)
  const overview = data.overview || {}
  const swarmInfo = data.root_swarm || data.swarm || {}
  const n = name => {
    if (name === 'overview') return (overview.tasks || []).length
    if (name === 'agents') return Number(counts.members) || 0
    if (name === 'steps') return Number(counts.steps ?? (data.steps || []).length) || 0
    if (name === 'inbox') return Number(counts.messages) || 0
    if (name === 'claims') return Number(counts.claims) || 0
    return 0
  }
  const totals = (telemetry || {}).totals || {}

  return jsxs('header', {
    className: 'hsw-head',
    children: K(
      jsx(StatusDot, {
        tone: closed ? 'muted' : Number(headerCounts.active) > 0 ? 'good' : 'muted',
        className: 'hsw-head-dot',
        'aria-hidden': 'true'
      }),
      jsx('span', { className: 'hsw-head-title', children: t('panel.title') }),
      jsx('span', { className: 'hsw-mono', children: swarmInfo.short || '' }),
      jsxs('span', {
        className: 'hsw-head-counts',
        children: K(
          t('panel.counts', Number(headerCounts.active) || 0, Number(headerCounts.members) || 0),
          totals.calls
            ? jsx('span', { className: 'hsw-dim', children: ` · ${t('panel.calls', num(totals.calls))}` })
            : null,
          totals.proc ? jsx('span', { className: 'hsw-dim', children: ` · ${num(totals.proc)} tok` }) : null,
          money(totals.cost) ? jsx('span', { className: 'hsw-dim', children: ` · ${money(totals.cost)}` }) : null
        )
      }),
      jsx('div', {
        className: 'hsw-tabs',
        role: 'tablist',
        'aria-label': t('panel.tabs'),
        children: TABS.map(name =>
          jsx(
            'button',
            {
              type: 'button',
              role: 'tab',
              'aria-selected': tab === name,
              className: cn('hsw-tab', tab === name && 'is-on', name === 'overview' && overview.needs_you && 'has-alert'),
              onClick: () => onTab(name),
              children: K(
                jsx('span', { children: t(`tab.${name}`) }),
                name === 'overview' && overview.needs_you
                  ? jsx('span', { className: 'hsw-tab-n hsw-pill-wait', children: '?' })
                  : n(name)
                    ? jsx('span', { className: 'hsw-tab-n', children: num(n(name)) })
                    : null
              )
            },
            name
          )
        )
      }),
      jsx('button', {
        type: 'button',
        className: 'hsw-icon-btn',
        onClick: onClose,
        'aria-label': t('panel.close'),
        title: t('panel.close'),
        children: '✕'
      })
    )
  })
}

function Breadcrumbs({ t, data, onSelectScope }) {
  const activeScope = data.active_scope || {}
  const tree = data.scopes_tree || []
  const treeCounts = data.tree_counts || data.counts || {}
  const crumbs = activeScope.breadcrumbs || []

  if (tree.length > 1) {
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

  if (!crumbs.length) return null

  return jsxs('nav', {
    className: 'hsw-breadcrumbs',
    'aria-label': t('scope.breadcrumbs'),
    children: K(
      crumbs.map((c, idx) => {
        const isLast = idx === crumbs.length - 1
        const showIter = Number(c.max_attempts) > 1 || Number(c.attempt) > 1 || Number(c.depth) > 0
        return jsxs(
          'span',
          {
            className: 'hsw-crumb-group',
            children: K(
              idx > 0 ? jsx('span', { className: 'hsw-crumb-sep', 'aria-hidden': 'true', children: '▸' }) : null,
              jsxs('button', {
                type: 'button',
                className: cn('hsw-crumb', isLast && 'is-active'),
                'aria-current': isLast ? 'page' : undefined,
                onClick: () => onSelectScope(c.scope_id),
                children: K(
                  jsx('span', { children: c.label || c.scope_id }),
                  showIter
                    ? jsx('span', {
                        className: 'hsw-crumb-iter',
                        children: `[iter ${Number(c.attempt) || 1}/${Number(c.max_attempts) || 1}]`
                      })
                    : null
                )
              })
            )
          },
          c.scope_id
        )
      })
    )
  })
}

function Foot({ t, data, telemetry, now }) {
  const status = data.status || {}
  const totals = (telemetry || {}).totals || {}
  return jsxs('footer', {
    className: 'hsw-foot',
    children: K(
      jsx('span', { children: t('foot.head', Number(data.head_seq) || 0) }),
      jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }),
      jsx('span', { children: t('foot.updated', now) }),
      totals.cacheHitRate
        ? jsx('span', { className: 'hsw-foot-right', children: t('foot.cache', Math.round(totals.cacheHitRate * 100)) })
        : null,
      jsx('span', { className: cn(totals.cacheHitRate ? '' : 'hsw-foot-right'), children: t('foot.status', status.run_status || 'empty') })
    )
  })
}

// ── overview ──────────────────────────────────────────────────────────────

function visionLabel(anchor) {
  if (!anchor || typeof anchor !== 'object') return ''
  return String(
    anchor.title || anchor.anchor || anchor.summary || anchor.scope || anchor.goal || anchor.id || ''
  ).trim()
}

function Overview({ t, data, telemetry, onSelectScope }) {
  const overview = data.overview || {}
  const activeScope = data.active_scope || {}
  const scopeId = activeScope.scope_id || (data.root_swarm || data.swarm || {}).id || ''
  const anchor = overview.vision_anchor || activeScope.vision_anchor || {}
  const anchorText = visionLabel(anchor)
  const threads = overview.threads || []
  const tasks = overview.tasks || []
  const needsYou = Boolean(overview.needs_you)

  const scopeTele = ((telemetry || {}).scopes || {})[scopeId] || (telemetry || {}).totals || {}
  const costVal = scopeTele.cost ?? activeScope.cost_usd ?? 0
  const cachePct = scopeTele.cacheHitRate ? Math.round(scopeTele.cacheHitRate * 100) : 0
  const callsVal = Number(scopeTele.calls) || 0
  const procVal = Number(scopeTele.proc) || 0

  if (!overview.goal && !threads.length && !tasks.length && !needsYou && !anchorText) {
    return jsx(PanelEmpty, {
      icon: 'compass',
      title: t('tab.overview'),
      description: t('overview.empty')
    })
  }

  return jsxs('div', {
    className: 'hsw-rows hsw-overview',
    children: K(
      needsYou
        ? jsxs('div', {
            className: 'hsw-needs-you',
            role: 'status',
            children: K(
              jsx('span', { className: 'hsw-pill hsw-pill-wait', children: '?' }),
              jsx('strong', { children: t('overview.needsYou') }),
              jsx('span', { className: 'hsw-muted', children: t('overview.needsYouHint') })
            )
          })
        : null,
      jsxs('div', {
        className: 'hsw-goal-card',
        children: K(
          jsxs('div', {
            className: 'hsw-goal-head',
            children: K(
              jsx('span', { className: 'hsw-section-label', children: t('overview.goal') }),
              anchorText
                ? jsx('span', {
                    className: 'hsw-vision-chip',
                    title: anchorText,
                    children: `${t('overview.vision')}: ${anchorText}`
                  })
                : null
            )
          }),
          overview.goal ? jsx('div', { className: 'hsw-goal-text', children: overview.goal }) : null,
          jsxs('div', {
            className: 'hsw-cost-strip',
            children: K(
              jsx('span', { className: 'hsw-mono', children: `${t('overview.scopeCost')}: ${money(costVal) || '$0.00'}` }),
              callsVal ? jsx('span', { className: 'hsw-mono hsw-muted', children: `${num(callsVal)} calls` }) : null,
              procVal ? jsx('span', { className: 'hsw-mono hsw-muted', children: `${num(procVal)} tok` }) : null,
              jsx('span', { className: 'hsw-mono hsw-muted', children: t('foot.cache', cachePct) })
            )
          })
        )
      }),
      threads.length
        ? jsxs('section', {
            className: 'hsw-section',
            children: K(
              jsx('div', { className: 'hsw-section-label', children: `${t('overview.threads')} · ${threads.length}` }),
              ...threads.map(th =>
                jsxs(
                  'div',
                  {
                    className: 'hsw-row',
                    children: K(
                      jsx(StatusDot, { tone: toneOf({ state: th.state }), 'aria-hidden': 'true' }),
                      jsx('span', { className: 'hsw-row-name', children: String(th.title || th.id || '') }),
                      jsx('span', { className: cn('hsw-status-pill', `is-${th.state || 'queued'}`), children: String(th.state || 'queued') }),
                      th.total != null
                        ? jsx('span', { className: 'hsw-mono hsw-muted', children: `${th.done || 0}/${th.total}` })
                        : null,
                      th.scope_id && th.scope_id !== scopeId
                        ? jsx('button', {
                            type: 'button',
                            className: 'hsw-link',
                            onClick: () => onSelectScope(th.scope_id),
                            children: t('scope.open')
                          })
                        : null
                    )
                  },
                  String(th.id || th.title)
                )
              )
            )
          })
        : null,
      tasks.length
        ? jsxs('section', {
            className: 'hsw-section',
            children: K(
              jsx('div', { className: 'hsw-section-label', children: `${t('overview.tasks')} · ${tasks.length}` }),
              ...tasks.map(task =>
                jsxs(
                  'div',
                  {
                    className: 'hsw-row',
                    title: task.goal || '',
                    children: K(
                      jsx(StatusDot, { tone: toneOf({ state: task.state }), 'aria-hidden': 'true' }),
                      jsx('span', { className: 'hsw-row-name', children: String(task.title || task.id || '') }),
                      task.role_profile ? jsx('span', { className: 'hsw-chip', children: task.role_profile }) : null,
                      jsx('span', { className: cn('hsw-status-pill', `is-${task.state || 'queued'}`), children: String(task.state || 'queued') }),
                      Number(task.attempt) > 1
                        ? jsx('span', { className: 'hsw-mono hsw-muted', children: `×${task.attempt}` })
                        : null,
                      task.child_scope_id
                        ? jsx('button', {
                            type: 'button',
                            className: 'hsw-link',
                            onClick: () => onSelectScope(task.child_scope_id),
                            children: t('scope.open')
                          })
                        : null
                    )
                  },
                  String(task.id || task.title)
                )
              )
            )
          })
        : null
    )
  })
}

// ── steps (with expandable nested sub-swarm accordions) ───────────────────

function Steps({ t, data, ui, uiKey, onSelectScope }) {
  const items = data.steps || []
  const openEsc = (data.messages || []).filter(m => m.kind === 'need_decision')
  const isAllView = (data.active_scope || {}).scope_id === 'all' || (data.scopes_tree || []).length > 1
  if (!items.length) {
    return jsx(PanelEmpty, {
      icon: 'list',
      title: t('tab.steps'),
      description: t('steps.empty')
    })
  }
  const m = data.metrics || {}
  const pct = v => (v == null ? null : `${Math.round(v * 100)}%`)
  const openSteps = (ui && ui.openSteps) || {}

  return jsxs('div', {
    className: 'hsw-steps',
    children: K(
      m.steps
        ? jsxs('div', {
            className: 'hsw-metrics',
            children: K(
              jsx('span', { children: `${m.steps.done}/${m.steps.total} ${t('steps.doneWord')}` }),
              pct(m.unverified_completion_rate)
                ? jsx('span', { className: 'hsw-mono', children: `${pct(m.unverified_completion_rate)} ${t('steps.unverified')}` })
                : null,
              pct(m.redundant_work_rate)
                ? jsx('span', { className: 'hsw-mono hsw-muted', children: `${pct(m.redundant_work_rate)} ${t('steps.repeat')}` })
                : null
            )
          })
        : null,
      openEsc.length
        ? jsxs('div', {
            className: 'hsw-steps-alert',
            children: K(
              jsx('span', { children: `${openEsc.length} ${t('steps.you')}` }),
              openEsc.slice(0, 3).map(e =>
                jsx('span', { className: 'hsw-mono hsw-muted', children: `#${e.seq} ${e.sender_name || ''}` }, String(e.seq))
              )
            )
          })
        : null,
      items.map(s => {
        const sub = s.sub_progress || null
        const hasChild = Boolean(s.child_scope_id)
        const stepKey = `${uiKey || 'room'}:${s.scope_id || ''}:${s.id}`
        const isOpen =
          openSteps[stepKey] !== undefined
            ? Boolean(openSteps[stepKey])
            : Boolean(hasChild && (sub?.frozen || s.state === 'active' || s.state === 'waiting'))
        const subCost = sub && sub.cost_usd ? money(sub.cost_usd) || `$${Number(sub.cost_usd).toFixed(2)}` : ''

        return jsxs(
          'div',
          {
            className: 'hsw-step-wrap',
            children: K(
              jsxs('div', {
                className: cn('hsw-step', s.state === 'waiting' && 'is-waiting'),
                title: s.goal || '',
                children: K(
                  jsx('span', { className: cn('hsw-step-dot', `is-${s.state}`), 'aria-hidden': 'true' }),
                  jsx('span', { className: 'hsw-step-role', children: s.name || s.role }),
                  isAllView && s.scope_label && s.scope_id
                    ? jsx('button', {
                        type: 'button',
                        className: 'hsw-chip hsw-scope-chip',
                        onClick: () => onSelectScope(s.scope_id),
                        children: s.scope_label
                      })
                    : null,
                  s.role_profile ? jsx('span', { className: 'hsw-chip', children: s.role_profile }) : null,
                  jsx('span', { className: 'hsw-step-state', children: t(`state.${s.state}`) }),
                  s.attempt > 1 ? jsx('span', { className: 'hsw-mono hsw-muted', children: `×${s.attempt}` }) : null,
                  sub
                    ? jsxs('span', {
                        className: 'hsw-subprog',
                        children: K(
                          jsx('span', { className: 'hsw-mono', children: `${sub.done}/${sub.total}` }),
                          jsx('span', { className: 'hsw-mono hsw-muted', children: `iter ${sub.attempt}/${sub.max_attempts}` }),
                          subCost ? jsx('span', { className: 'hsw-mono hsw-muted', children: subCost }) : null
                        )
                      })
                    : null,
                  sub && sub.frozen
                    ? jsx('span', { className: 'hsw-freeze-badge', children: t('steps.freeze') })
                    : null,
                  jsx('span', { className: 'hsw-spacer' }),
                  hasChild
                    ? jsx('button', {
                        type: 'button',
                        className: 'hsw-link',
                        onClick: () => onSelectScope(s.child_scope_id),
                        children: t('scope.open')
                      })
                    : null,
                  hasChild
                    ? jsx('button', {
                        type: 'button',
                        className: 'hsw-step-toggle',
                        'aria-expanded': isOpen,
                        'aria-label': t('steps.toggleSub'),
                        onClick: () => setStepOpen(stepKey, !isOpen),
                        children: isOpen ? '⌄' : '›'
                      })
                    : null,
                  jsx('span', {
                    className: cn('hsw-mono', s.gate ? 'hsw-muted' : 'hsw-dim'),
                    children: s.gate || t('steps.none')
                  })
                )
              }),
              hasChild && isOpen
                ? jsxs('div', {
                    className: 'hsw-substeps',
                    children: K(
                      (s.sub_steps || []).length
                        ? s.sub_steps.map(ss =>
                            jsxs(
                              'div',
                              {
                                className: 'hsw-substep',
                                children: K(
                                  jsx('span', { className: cn('hsw-step-dot', `is-${ss.status}`), 'aria-hidden': 'true' }),
                                  jsx('span', { className: 'hsw-row-name', children: ss.name || `#${ss.id}` }),
                                  ss.role_profile ? jsx('span', { className: 'hsw-chip', children: ss.role_profile }) : null,
                                  jsx('span', { className: 'hsw-step-state', children: t(`state.${ss.status}`) }),
                                  ss.attempt > 1
                                    ? jsx('span', { className: 'hsw-mono hsw-muted', children: `×${ss.attempt}` })
                                    : null
                                )
                              },
                              String(ss.id)
                            )
                          )
                        : jsx('div', { className: 'hsw-muted hsw-substep-empty', children: t('steps.subEmpty') })
                    )
                  })
                : null
            )
          },
          String(s.id || s.step_id)
        )
      })
    )
  })
}

// ── agents ────────────────────────────────────────────────────────────────

function LaneSay({ t, ctx, viewer, scopeId, member }) {
  const [text, setText] = useState('')
  const [state, setState] = useState('')
  const send = useCallback(async () => {
    const body = text.trim()
    if (!body || !viewer) return
    setState('sending')
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: { viewer, scope_id: scopeId || '', to: member.session || label(member), kind: 'steer', body }
      })
      if (out && out.ok) {
        setText('')
        setState('sent')
      } else {
        setState(String((out && out.error) || t('say.failed')))
      }
    } catch (err) {
      setState(String(err && err.message ? err.message : t('say.failed')))
    }
  }, [ctx, viewer, scopeId, member, text, t])

  return jsxs('div', {
    className: 'hsw-say',
    children: K(
      jsx('input', {
        className: 'hsw-say-input',
        value: text,
        placeholder: t('say.placeholder'),
        'aria-label': t('say.placeholder'),
        onChange: event => {
          setText(event.target.value)
          if (state && state !== 'sending') setState('')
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
        className: 'hsw-say-send',
        onClick: send,
        disabled: state === 'sending' || !text.trim(),
        children: t('say.send')
      }),
      state ? jsx('span', { className: 'hsw-say-state', children: state === 'sent' ? t('say.sent') : state }) : null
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

function LaneDetail({ t, ctx, viewer, scopeId, member, telemetry, onBack, onAsk, onOpenSession }) {
  const q = useLane(ctx, viewer, member.session, scopeId, true)
  const items = ((q.data || {}).items || []).slice().reverse()
  const name = (q.data || {}).name || label(member)
  const tel = telemetry || {}

  return jsxs('section', {
    className: 'hsw-lane',
    'aria-label': name,
    children: K(
      jsxs('div', {
        className: 'hsw-lane-head',
        children: K(
          jsx('button', {
            type: 'button',
            className: 'hsw-icon-btn',
            onClick: onBack,
            'aria-label': t('lane.back'),
            title: t('lane.back'),
            children: '‹'
          }),
          jsx('span', { className: 'hsw-lane-name', children: name }),
          jsx(StatusDot, { tone: toneOf(member), 'aria-hidden': 'true' }),
          jsx('span', { className: 'hsw-muted', children: stateWord(t, member) }),
          tel.calls ? jsx('span', { className: 'hsw-mono hsw-muted', children: `${num(tel.calls)} calls` }) : null,
          tel.proc ? jsx('span', { className: 'hsw-mono hsw-muted', children: `${num(tel.proc)} tok` }) : null,
          jsx('span', { className: 'hsw-spacer' }),
          jsx('button', {
            type: 'button',
            className: 'hsw-icon-btn',
            onClick: () => onAsk(member),
            title: t('lane.ask'),
            'aria-label': t('lane.ask'),
            children: '@'
          }),
          jsx('button', {
            type: 'button',
            className: 'hsw-icon-btn',
            onClick: () => onOpenSession(member),
            title: t('lane.open'),
            'aria-label': t('lane.open'),
            children: '↗'
          })
        )
      }),
      (q.data || {}).goal ? jsx('p', { className: 'hsw-lane-goal', children: (q.data || {}).goal }) : null,
      jsx(LaneSay, { t, ctx, viewer, scopeId, member }),
      jsx('div', {
        className: 'hsw-lane-body',
        children: q.isError
          ? jsx(PanelEmpty, { icon: 'warning', title: t('lane.error'), description: t('lane.errorHint') })
          : items.length
            ? items.map(item => jsx(LaneItem, { t, item }, String(item.id)))
            : jsx(PanelEmpty, { icon: 'comment-discussion', title: t('lane.empty'), description: t('lane.emptyHint') })
      })
    )
  })
}

function Agents({ t, ctx, viewer, scopeId, data, telemetry, selected, onSelect, onSelectScope, onAsk, onOpenSession }) {
  const [query, setQuery] = useState('')
  const searchRef = useRef(null)
  const members = data.members || []
  const isAllView = (data.active_scope || {}).scope_id === 'all' || (data.scopes_tree || []).length > 1
  const telFor = useMemo(() => {
    const map = {}
    for (const entry of (telemetry || {}).members || []) if (entry.session) map[entry.session] = entry.telemetry || {}
    return map
  }, [telemetry])

  const q = query.trim().toLowerCase()
  const rows = useMemo(() => {
    if (!q) return members
    return members.filter(m => [label(m), m.role, m.kind, m.goal].some(v => String(v || '').toLowerCase().includes(q)))
  }, [members, q])

  useEffect(() => {
    const node = searchRef.current
    if (!node) return undefined
    const onKey = event => {
      const inField = event.target && /INPUT|TEXTAREA|SELECT/.test(event.target.tagName || '')
      if (event.key === '/' && !inField) {
        event.preventDefault()
        node.focus()
        return
      }
      if (inField && event.key !== 'Escape') return
      if (event.key !== 'j' && event.key !== 'k' && event.key !== 'Enter') return
      const idx = rows.findIndex(m => m.session === selected)
      if (event.key === 'Enter') {
        if (selected) return
        event.preventDefault()
        if (rows[0]) onSelect(rows[0])
        return
      }
      event.preventDefault()
      const next = event.key === 'j' ? Math.min(rows.length - 1, idx + 1) : Math.max(0, idx - 1)
      if (rows[next]) onSelect(rows[next])
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [rows, selected, onSelect])

  const member = members.find(m => m.session === selected) || null

  return jsx('div', {
    className: 'hsw-agents',
    children: K(
      jsx(PanelList, {
        className: 'hsw-list',
        searchValue: query,
        onSearchChange: setQuery,
        searchPlaceholder: t('agents.search'),
        searchLabel: t('agents.search'),
        children: rows.length
          ? rows.map(m => {
              const tel = telFor[m.session] || {}
              return jsx(
                PanelListRow,
                {
                  active: m.session === selected,
                  lead: jsx(StatusDot, { tone: toneOf(m), 'aria-hidden': 'true' }),
                  title: jsxs('span', {
                    className: 'hsw-row-title',
                    children: K(
                      jsx('span', { className: 'hsw-row-name', children: label(m) }),
                      isAllView && m.scope_label && m.scope_id
                        ? jsx('button', {
                            type: 'button',
                            className: 'hsw-chip hsw-scope-chip',
                            onClick: e => {
                              e.stopPropagation()
                              onSelectScope(m.scope_id)
                            },
                            children: m.scope_label
                          })
                        : null,
                      jsx('span', { className: 'hsw-row-kind', children: m.kind || m.role || '' })
                    )
                  }),
                  meta: jsxs('span', {
                    className: 'hsw-row-meta',
                    children: K(
                      Number(m.unread) > 0 ? jsx('span', { className: 'hsw-pill', children: Number(m.unread) }) : null,
                      tel.calls ? jsx('span', { className: 'hsw-dim', children: `${num(tel.calls)}c` }) : null,
                      jsx('span', { children: m.last_seen_s != null ? ago(m.last_seen_s) : '' })
                    )
                  }),
                  onSelect: () => onSelect(m),
                  rowKey: m.session
                },
                m.session
              )
            })
          : jsx(PanelEmpty, { icon: 'search', title: t('agents.noMatch'), description: t('agents.noMatchHint') })
      }),
      member
        ? jsx(LaneDetail, {
            t,
            ctx,
            viewer,
            scopeId,
            member,
            telemetry: telFor[member.session],
            onBack: () => onSelect(null),
            onAsk,
            onOpenSession
          })
        : jsx('div', {
            className: 'hsw-detail',
            children: jsx(PanelEmpty, { icon: 'person', title: t('agents.pick'), description: t('agents.pickHint') })
          })
    )
  })
}

// ── inbox ─────────────────────────────────────────────────────────────────

function Inbox({ t, data, onAsk, onSelectScope }) {
  const [query, setQuery] = useState('')
  const [sender, setSender] = useState('all')
  const messages = data.messages || []
  const isAllView = (data.active_scope || {}).scope_id === 'all' || (data.scopes_tree || []).length > 1

  const senders = useMemo(() => {
    const seen = new Map()
    for (const m of messages) {
      const sid = String(m.sender_session || '')
      if (!sid || seen.has(sid)) continue
      seen.set(sid, String(m.sender_name || m.sender_role || m.sender || sid.slice(-6)))
    }
    return [...seen.entries()]
  }, [messages])

  const q = query.trim().toLowerCase()
  const rows = messages.filter(m => {
    if (sender !== 'all' && String(m.sender_session || '') !== sender) return false
    if (!q) return true
    return `${m.sender_name || ''} ${m.sender_role || ''} ${m.sender || ''} ${m.channel || ''} ${m.body || ''}`
      .toLowerCase()
      .includes(q)
  })

  return jsxs('div', {
    className: 'hsw-feed',
    children: K(
      jsxs('div', {
        className: 'hsw-toolbar',
        children: K(
          jsx(SearchField, {
            value: query,
            onChange: setQuery,
            placeholder: t('feed.search'),
            'aria-label': t('feed.search'),
            containerClassName: 'hsw-search'
          }),
          jsx('label', {
            className: 'hsw-filter',
            children: K(
              jsx('span', { className: 'hsw-sr', children: t('feed.sender') }),
              jsxs('select', {
                className: 'hsw-select',
                value: sender,
                onChange: e => setSender(e.target.value),
                children: K(
                  jsx('option', { value: 'all', children: t('feed.all') }),
                  senders.map(([sid, name]) => jsx('option', { value: sid, children: name }, sid))
                )
              })
            )
          })
        )
      }),
      jsx('div', {
        className: 'hsw-feed-body',
        children: rows.length
          ? rows
              .slice()
              .reverse()
              .map(m =>
                jsxs(
                  'article',
                  {
                    className: cn('hsw-feed-row', `is-${String(m.kind || 'info')}`),
                    children: K(
                      jsxs('div', {
                        className: 'hsw-feed-meta',
                        children: K(
                          jsx('span', { className: 'hsw-feed-from', children: String(m.sender_name || m.sender_role || m.sender || '') }),
                          isAllView && m.scope_label && m.scope_id
                            ? jsx('button', {
                                type: 'button',
                                className: 'hsw-chip hsw-scope-chip',
                                onClick: () => onSelectScope(m.scope_id),
                                children: m.scope_label
                              })
                            : null,
                          m.to_label || m.to ? jsx('span', { className: 'hsw-muted', children: `→ ${m.to_label || m.to}` }) : null,
                          m.kind ? jsx('span', { className: 'hsw-chip', children: String(m.kind) }) : null,
                          m.channel && m.channel !== 'main' ? jsx('span', { className: 'hsw-chip', children: `#${m.channel}` }) : null,
                          jsx('span', { className: 'hsw-muted hsw-feed-time', children: clockOf(m.ts) })
                        )
                      }),
                      jsx('div', { className: 'hsw-feed-text', children: String(m.body || '') }),
                      m.sender_name || m.sender_role
                        ? jsx('button', {
                            type: 'button',
                            className: 'hsw-link',
                            onClick: () => onAsk({ name: m.sender_name || m.sender_role, role: m.sender_name || m.sender_role }),
                            children: t('feed.reply')
                          })
                        : null
                    )
                  },
                  String(m.seq)
                )
              )
          : jsx(PanelEmpty, { icon: 'comment', title: t('feed.empty'), description: t('feed.emptyHint') })
      }),
      jsx('div', { className: 'hsw-sr', 'aria-live': 'polite', children: t('feed.live', rows.length) })
    )
  })
}

// ── claims & artifacts ────────────────────────────────────────────────────

function Claims({ t, data }) {
  const claims = data.claims || []
  const artifacts = data.artifacts || []

  if (!claims.length && !artifacts.length) {
    return jsx(PanelEmpty, { icon: 'lock', title: t('claims.empty'), description: t('claims.emptyHint') })
  }

  return jsxs('div', {
    className: 'hsw-rows',
    children: K(
      claims.length
        ? jsxs('section', {
            className: 'hsw-section',
            children: K(
              jsx('div', { className: 'hsw-section-label', children: `${t('claims.leases')} · ${claims.length}` }),
              ...claims.map(c =>
                jsxs(
                  'div',
                  {
                    className: 'hsw-row',
                    children: K(
                      jsx('span', { className: 'hsw-row-name hsw-mono', children: String(c.item || '') }),
                      jsx('span', { className: 'hsw-muted', children: String(c.holder_label || c.holder || '') }),
                      c.lease_gen ? jsx('span', { className: 'hsw-chip', children: `gen ${c.lease_gen}` }) : null,
                      jsx('span', { className: 'hsw-row-meta', children: ago(c.expires_in) })
                    )
                  },
                  String(c.item)
                )
              )
            )
          })
        : null,
      artifacts.length
        ? jsxs('section', {
            className: 'hsw-section',
            children: K(
              jsx('div', { className: 'hsw-section-label', children: `${t('claims.artifacts')} · ${artifacts.length}` }),
              ...artifacts.map(a =>
                jsxs(
                  'div',
                  {
                    className: 'hsw-row',
                    children: K(
                      jsx('span', { className: 'hsw-row-name', children: String(a.name || '') }),
                      jsx('span', { className: 'hsw-chip', children: String(a.type || '') }),
                      jsx('span', { className: 'hsw-muted', children: String(a.producer_label || a.producer_session || '') }),
                      a.git_tree_sha
                        ? jsx('span', { className: 'hsw-mono hsw-dim', children: String(a.git_tree_sha).slice(0, 7) })
                        : null
                    )
                  },
                  String(a.id || a.name)
                )
              )
            )
          })
        : null
    )
  })
}

// ── the panel ─────────────────────────────────────────────────────────────

function Panel({ t, ctx, viewer, scopeId, data, ui, uiKey, tab, height, onTab, onSelectScope, onClose, onAsk, onOpenSession, telemetry }) {
  const [selected, setSelected] = useState(null)
  const ref = useRef(null)
  const dragRef = useRef(null)

  useEffect(() => {
    if (tab !== 'agents') setSelected(null)
  }, [tab])

  useEffect(() => {
    const onKey = event => {
      if (event.key !== 'Escape') return
      if (selected) {
        event.stopPropagation()
        setSelected(null)
        return
      }
      onClose()
    }
    const node = ref.current
    if (!node) return undefined
    node.addEventListener('keydown', onKey)
    return () => node.removeEventListener('keydown', onKey)
  }, [selected, onClose])

  const onPointerDown = useCallback(
    event => {
      event.preventDefault()
      const startY = event.clientY
      const startH = ref.current ? ref.current.getBoundingClientRect().height : Number(height) || 320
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

  const body =
    tab === 'overview'
      ? jsx(Overview, { t, data, telemetry, onSelectScope })
      : tab === 'agents'
        ? jsx(Agents, {
            t,
            ctx,
            viewer,
            scopeId,
            data,
            telemetry,
            selected,
            onSelect: m => setSelected(m ? m.session : null),
            onSelectScope,
            onAsk,
            onOpenSession
          })
        : tab === 'steps'
          ? jsx(Steps, { t, data, ui, uiKey, onSelectScope })
          : tab === 'inbox'
            ? jsx(Inbox, { t, data, onAsk, onSelectScope })
            : jsx(Claims, { t, data })

  const swarmShort = ((data.root_swarm || data.swarm || {}).short) || 'room'

  return jsxs('section', {
    ref,
    id: `hsw-panel-${swarmShort}`,
    className: 'hsw-panel',
    role: 'region',
    'aria-label': t('panel.label'),
    style: { height: height ? `${height}px` : undefined },
    children: K(
      jsx('div', {
        className: 'hsw-resize',
        role: 'separator',
        'aria-orientation': 'horizontal',
        'aria-label': t('panel.resize'),
        onPointerDown
      }),
      jsx(Head, { t, data, tab, onTab, onClose, telemetry }),
      jsx(Breadcrumbs, { t, data, onSelectScope }),
      jsx('div', { className: 'hsw-body', children: body }),
      jsx(Foot, { t, data, telemetry, now: 0 })
    )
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
  const events = useSwarmEvents(ctx, viewer, Boolean(viewer))
  const query = useSwarm(ctx, viewer, scopeId, expanded, events.tick, events.live)
  const data = query.data && query.data.ok === true ? query.data : null
  const telemetry = useTelemetry(ctx, viewer, scopeId, expanded && Boolean(data))
  const tele = telemetry.data && telemetry.data.ok === true ? telemetry.data : null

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
    children: K(
      expanded
        ? jsx(Panel, {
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
            telemetry: tele
          })
        : null,
      jsx(Band, { t, data, expanded, onToggle, offline: Boolean(query.isError) })
    )
  })
}

// ── styles ────────────────────────────────────────────────────────────────

const CSS = `
.hsw-root{display:flex;flex-direction:column;gap:6px;width:100%}
.hsw-mono{font-family:var(--dt-font-mono,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:.72rem;color:var(--ui-text-tertiary)}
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

.hsw-panel{position:relative;display:flex;flex-direction:column;min-height:180px;max-height:72vh;border:1px solid var(--ui-stroke-secondary);border-radius:12px;background:var(--ui-bg-elevated);box-shadow:var(--shadow-nous,0 12px 32px rgba(0,0,0,.28));overflow:hidden;container-type:inline-size}
.hsw-resize{position:absolute;inset:0 0 auto 0;height:7px;cursor:ns-resize;background:transparent;z-index:3}
.hsw-resize:hover{background:linear-gradient(to bottom,var(--ui-accent) 0 1px,transparent 1px)}
.hsw-head{display:flex;align-items:center;gap:8px;min-height:34px;padding:0 8px 0 10px;border-bottom:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-card)}
.hsw-head-title{font-size:.76rem;font-weight:650;color:var(--ui-text-primary)}
.hsw-head-counts{font-size:.7rem;color:var(--ui-text-tertiary);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hsw-tabs{display:flex;align-items:center;gap:2px;margin-left:auto;padding:2px;border-radius:8px;background:var(--ui-bg-tertiary)}
.hsw-tab{display:inline-flex;align-items:center;gap:5px;height:22px;padding:0 8px;border:0;border-radius:6px;background:transparent;color:var(--ui-text-tertiary);font-size:.7rem;font-weight:550;cursor:pointer}
.hsw-tab:hover{color:var(--ui-text-secondary)}
.hsw-tab.is-on{background:var(--ui-bg-elevated);color:var(--ui-text-primary);box-shadow:0 1px 2px rgba(0,0,0,.18)}
.hsw-tab:focus-visible{outline:2px solid var(--ui-accent);outline-offset:-1px}
.hsw-tab-n{padding:0 .28rem;border-radius:5px;background:var(--ui-bg-quaternary);font-size:.62rem;color:var(--ui-text-tertiary)}
.hsw-tab.is-on .hsw-tab-n{background:var(--ui-bg-tertiary);color:var(--ui-text-secondary)}
.hsw-icon-btn{display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;border:0;border-radius:6px;background:transparent;color:var(--ui-text-tertiary);font-size:.72rem;cursor:pointer}
.hsw-icon-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-icon-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}

.hsw-breadcrumbs{display:flex;align-items:center;flex-wrap:wrap;gap:4px;min-height:26px;padding:2px 10px;border-bottom:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-secondary);font-size:.68rem}
.hsw-crumb-group{display:inline-flex;align-items:center;gap:4px}
.hsw-crumb-sep{color:var(--ui-text-quaternary)}
.hsw-crumb{display:inline-flex;align-items:center;gap:4px;padding:2px 6px;border:0;border-radius:5px;background:transparent;color:var(--ui-text-tertiary);font-size:.68rem;cursor:pointer}
.hsw-crumb:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-crumb.is-active{background:var(--ui-bg-elevated);color:var(--ui-text-primary);font-weight:600}
.hsw-crumb-iter{font-family:var(--dt-font-mono,monospace);font-size:.62rem;color:var(--ui-text-quaternary)}
.hsw-crumb-count{font-family:var(--dt-font-mono,monospace);font-size:.62rem;color:var(--ui-text-quaternary)}
.hsw-scope-chip{border:0;cursor:pointer;text-transform:none}
.hsw-scope-chip:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}

.hsw-body{display:flex;min-height:0;flex:1;overflow:hidden}
.hsw-overview{gap:8px}
.hsw-needs-you{display:flex;align-items:center;gap:8px;padding:7px 10px;border:1px solid var(--ui-yellow,#d9a441);border-radius:8px;background:color-mix(in srgb, var(--ui-yellow,#d9a441) 12%, transparent);font-size:.72rem;color:var(--ui-text-primary)}
.hsw-goal-card{display:flex;flex-direction:column;gap:6px;padding:8px 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:var(--ui-bg-secondary)}
.hsw-goal-head{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.hsw-vision-chip{padding:2px 7px;border-radius:999px;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary);font-size:.64rem;color:var(--ui-text-secondary);max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-goal-text{font-size:.76rem;line-height:1.45;color:var(--ui-text-primary)}
.hsw-cost-strip{display:flex;align-items:center;flex-wrap:wrap;gap:10px;padding-top:4px;border-top:1px solid var(--ui-stroke-tertiary)}
.hsw-status-pill{padding:1px 6px;border-radius:999px;font-size:.6rem;font-weight:600;text-transform:uppercase;background:var(--ui-bg-quaternary);color:var(--ui-text-tertiary)}
.hsw-status-pill.is-active{background:color-mix(in srgb, var(--ui-accent) 20%, transparent);color:var(--ui-accent)}
.hsw-status-pill.is-blocked{background:color-mix(in srgb, var(--ui-yellow,#d9a441) 20%, transparent);color:var(--ui-yellow,#d9a441)}
.hsw-status-pill.is-review{background:var(--ui-bg-tertiary);color:var(--ui-text-primary)}
.hsw-status-pill.is-done{opacity:.7}

.hsw-agents{display:flex;min-height:0;flex:1;gap:8px;padding:6px 8px}
.hsw-list{min-height:0}
.hsw-detail{display:flex;min-width:0;flex:1;align-items:center;justify-content:center;border-left:1px solid var(--ui-stroke-tertiary)}
.hsw-row-title{display:flex;align-items:baseline;gap:6px;min-width:0}
.hsw-row-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-primary)}
.hsw-row-kind{flex:none;font-size:.62rem;color:var(--ui-text-quaternary)}
.hsw-row-meta{display:inline-flex;align-items:center;gap:5px;font-size:.64rem;color:var(--ui-text-tertiary)}

.hsw-lane{display:flex;min-width:0;flex:1;flex-direction:column;padding-left:8px;border-left:1px solid var(--ui-stroke-tertiary)}
.hsw-lane-head{display:flex;align-items:center;gap:7px;min-height:28px;font-size:.72rem;color:var(--ui-text-secondary)}
.hsw-lane-name{font-weight:600;color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-say{display:flex;align-items:center;gap:6px;padding:6px 10px;border-top:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-card)}
.hsw-say-input{flex:1;min-width:0;height:24px;padding:0 8px;border:1px solid var(--ui-stroke-secondary);border-radius:6px;background:var(--ui-bg-base,#0b0b0c);color:var(--ui-text-primary);font-size:.72rem}
.hsw-say-input:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-say-send{flex:none;height:24px;padding:0 10px;border:0;border-radius:6px;background:var(--ui-accent);color:var(--ui-bg-base,#0b0b0c);font-size:.7rem;font-weight:650;cursor:pointer}
.hsw-say-send:disabled{opacity:.45;cursor:default}
.hsw-say-state{flex:none;font-size:.68rem;color:var(--ui-text-tertiary)}
.hsw-lane-goal{margin:0 0 6px;font-size:.7rem;line-height:1.4;color:var(--ui-text-tertiary);max-height:2.8em;overflow:hidden}
.hsw-lane-body{display:flex;min-height:0;flex:1;flex-direction:column;gap:6px;overflow-y:auto;overscroll-behavior:contain;padding:2px 2px 8px}

.hsw-feed{display:flex;min-height:0;flex:1;flex-direction:column}
.hsw-toolbar{display:flex;align-items:center;gap:6px;padding:6px 8px;border-bottom:1px solid var(--ui-stroke-tertiary)}
.hsw-search{flex:1;min-width:0}
.hsw-filter{display:inline-flex;flex:none}
.hsw-select{height:24px;max-width:11rem;padding:0 6px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--ui-bg-input);color:var(--ui-text-secondary);font-size:.7rem}
.hsw-select:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-feed-body{display:flex;min-height:0;flex:1;flex-direction:column;gap:4px;overflow-y:auto;overscroll-behavior:contain;padding:6px 8px 10px}
.hsw-feed-row{display:flex;flex-direction:column;gap:2px;padding:5px 7px;border-radius:7px;background:var(--ui-bg-secondary)}
.hsw-feed-meta{display:flex;align-items:center;gap:6px;font-size:.62rem;color:var(--ui-text-tertiary)}
.hsw-feed-from{font-family:var(--dt-font-mono,monospace);color:var(--ui-text-secondary)}
.hsw-chip{padding:0 .3rem;border-radius:4px;background:var(--ui-bg-quaternary);font-size:.58rem;letter-spacing:.02em;text-transform:uppercase;color:var(--ui-text-tertiary)}
.hsw-feed-time{margin-left:auto}
.hsw-feed-text{font-size:.7rem;line-height:1.4;color:var(--ui-text-secondary);white-space:pre-wrap;word-break:break-word;max-height:6.5em;overflow:hidden}
.hsw-link{border:0;background:transparent;color:var(--ui-accent);font-size:.64rem;cursor:pointer;padding:0}
.hsw-link:hover{text-decoration:underline}

.hsw-rows{display:flex;min-height:0;flex:1;flex-direction:column;gap:2px;overflow-y:auto;overscroll-behavior:contain;padding:6px 8px 10px}
.hsw-row{display:flex;align-items:center;gap:8px;min-height:26px;padding:0 7px;border-radius:6px;font-size:.72rem;color:var(--ui-text-secondary)}
.hsw-row:hover{background:var(--ui-row-hover-background)}
.hsw-section{display:flex;flex-direction:column;gap:2px;margin-bottom:6px}
.hsw-section-label{font-size:.62rem;letter-spacing:.06em;text-transform:uppercase;color:var(--ui-text-quaternary);padding:2px 7px}

.hsw-foot{display:flex;align-items:center;gap:6px;min-height:24px;padding:0 10px;border-top:1px solid var(--ui-stroke-tertiary);font-size:.64rem;color:var(--ui-text-quaternary);background:var(--ui-bg-card)}
.hsw-foot-right{margin-left:auto}

@container (max-width: 460px){
  .hsw-agents{flex-direction:column;gap:6px}
  .hsw-list{max-height:38%}
  .hsw-lane{border-left:0;padding-left:0}
  .hsw-head-counts{display:none}
  .hsw-tab{padding:0 6px}
  .hsw-tab-n{display:none}
}
/* ── steps & accordions ────────────────────────────────────────────────── */
.hsw-steps{display:flex;flex-direction:column;gap:2px;flex:1;min-height:0;overflow-y:auto;padding:6px}
.hsw-metrics{display:flex;align-items:center;gap:10px;padding:6px 8px;margin-bottom:4px;font-size:.72rem;color:var(--ui-text-tertiary);border-bottom:1px solid var(--ui-stroke-tertiary)}
.hsw-item{display:flex;flex-direction:column;border-bottom:1px solid var(--ui-stroke-tertiary)}
.hsw-item-head{display:flex;align-items:flex-start;gap:6px;width:100%;padding:4px 6px;border:0;background:transparent;color:var(--ui-text-secondary);font:inherit;font-size:.75rem;text-align:left;border-radius:6px;cursor:default}
.hsw-item.is-collapsible .hsw-item-head{cursor:pointer}
.hsw-item.is-collapsible .hsw-item-head:hover{background:var(--ui-row-hover-background)}
.hsw-item.is-collapsible .hsw-item-head:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-item.is-tool{color:var(--ui-text-tertiary)}
.hsw-item.is-user{color:var(--ui-text-primary)}
.hsw-item-glyph{flex:none;width:12px;text-align:center;opacity:.7}
.hsw-item-text{flex:1 1 auto;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-item.is-json .hsw-item-text{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.72rem}
.hsw-item-caret{flex:none;opacity:.5}
.hsw-item-body{margin:0 6px 6px;padding:6px 8px;max-height:280px;overflow:auto;white-space:pre-wrap;word-break:break-word;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.72rem;color:var(--ui-text-secondary);background:var(--ui-bg-tertiary);border-radius:6px}
.hsw-steps-alert{display:flex;align-items:center;gap:8px;padding:6px 8px;margin-bottom:4px;border:1px solid var(--ui-yellow,#d9a441);border-radius:8px;font-size:.72rem;color:var(--ui-text-secondary)}
.hsw-step-wrap{display:flex;flex-direction:column}
.hsw-step{display:flex;align-items:center;gap:8px;padding:5px 8px;border-radius:6px;font-size:.75rem}
.hsw-step:hover{background:var(--ui-row-hover-background)}
.hsw-step.is-waiting{background:color-mix(in srgb, var(--ui-yellow,#d9a441) 12%, transparent)}
.hsw-step-dot{width:7px;height:7px;border-radius:50%;flex:none;background:var(--ui-text-quaternary)}
.hsw-step-dot.is-active{background:var(--ui-accent)}
.hsw-step-dot.is-done{background:var(--ui-accent);opacity:.45}
.hsw-step-dot.is-waiting{background:var(--ui-yellow,#d9a441)}
.hsw-step-dot.is-failed{background:var(--ui-text-primary)}
.hsw-step-role{color:var(--ui-text-primary);font-weight:500}
.hsw-step-state{color:var(--ui-text-tertiary)}
.hsw-subprog{display:inline-flex;align-items:center;gap:6px;padding:1px 6px;border-radius:5px;background:var(--ui-bg-tertiary)}
.hsw-freeze-badge{padding:1px 6px;border-radius:4px;background:var(--ui-yellow,#d9a441);color:#0b0b0c;font-size:.6rem;font-weight:700;text-transform:uppercase}
.hsw-step-toggle{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;border:0;border-radius:4px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);cursor:pointer;font-size:.75rem}
.hsw-step-toggle:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-substeps{display:flex;flex-direction:column;gap:2px;margin:2px 0 6px 20px;padding-left:10px;border-left:2px solid var(--ui-stroke-tertiary)}
.hsw-substep{display:flex;align-items:center;gap:8px;padding:3px 6px;border-radius:5px;font-size:.7rem;color:var(--ui-text-secondary)}
.hsw-substep-empty{padding:3px 6px;font-size:.68rem}
@media (prefers-reduced-motion: reduce){ .hsw-band{transition:none} }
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
    counts: (active, total) => `${active}/${total} agents`,
    calls: n => `${n} calls`,
    close: 'Close the swarm panel',
    resize: 'Resize the swarm panel'
  },
  tab: { overview: 'Overview', agents: 'Agents', steps: 'Steps', inbox: 'Inbox', claims: 'Claims' },
  scope: {
    all: 'All Scopes',
    breadcrumbs: 'Scope hierarchy',
    open: 'Open scope ↗'
  },
  overview: {
    empty: 'No goal or active threads in this scope yet.',
    goal: 'Goal',
    vision: 'Vision anchor',
    scopeCost: 'Scope cost',
    threads: 'Threads',
    tasks: 'Tasks',
    needsYou: 'Needs your decision',
    needsYouBadge: 'Needs you',
    needsYouHint: 'Primary / Coordinator ended its last message with a question.'
  },
  await: n => `${n} waiting on you`,
  steps: {
    empty: 'No steps in this scope — hive_spawn lays them out.',
    none: 'no gate',
    you: 'waiting on you',
    doneWord: 'done',
    unverified: 'unverified',
    repeat: 'repeated',
    freeze: '2-Fail Freeze',
    toggleSub: 'Toggle sub-swarm steps',
    subEmpty: 'No internal sub-steps recorded yet.'
  },
  state: {
    active: 'working',
    pending: 'planned',
    waiting: 'waiting',
    failed: 'failed',
    skipped: 'skipped',
    idle: 'idle',
    sleeping: 'asleep',
    done: 'done',
    departed: 'departed',
    unknown: 'unknown'
  },
  agents: {
    search: 'Filter agents — / to focus, j/k to move',
    noMatch: 'No agent matches',
    noMatchHint: 'Clear the filter to see every lane in this swarm.',
    pick: 'Pick a lane',
    pickHint: 'A lane opens its own conversation — prompts, replies and tool calls. j/k to move, Enter to open.'
  },
  lane: {
    back: 'Back to the roster',
    empty: 'Nothing on this lane yet',
    emptyHint: 'The lane has not written a message.',
    error: 'This lane could not be read',
    errorHint: 'The transcript is read from the session store; try again in a moment.',
    ask: 'Ask this lane (puts @name in the composer)',
    open: 'Open this lane as its own session',
    expand: 'Show the full text',
    collapse: 'Collapse'
  },
  say: {
    placeholder: 'Message this lane — it lands in its next step',
    send: 'Send',
    sent: 'sent',
    failed: 'could not send'
  },
  feed: {
    search: 'Filter messages',
    sender: 'Sender',
    all: 'Everyone',
    empty: 'No messages',
    emptyHint: 'Agents report here as the wave runs.',
    live: n => `${n} messages in view`,
    reply: 'Reply to this sender'
  },
  claims: {
    empty: 'No active claims or artifacts',
    emptyHint: 'File leases and typed artifacts in this scope appear here.',
    leases: 'Active claims',
    artifacts: 'Artifacts'
  },
  foot: {
    head: seq => `seq ${seq}`,
    updated: ago => `updated ${ago}s ago`,
    cache: pct => `${pct}% cached`,
    status: status => String(status)
  },
  cmd: {
    toggle: 'Swarm: show or hide the panel',
    toggleKeywords: 'swarm overview agents steps inbox claims board panel'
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
    counts: (active, total) => `${active}/${total} وكلاء`,
    calls: n => `${n} استدعاء`,
    close: 'إغلاق لوحة السرب',
    resize: 'تغيير ارتفاع لوحة السرب'
  },
  tab: { overview: 'نظرة عامة', agents: 'الوكلاء', steps: 'الخطوات', inbox: 'الوارد', claims: 'الحجوزات' },
  scope: {
    all: 'كل النطاقات',
    breadcrumbs: 'تسلسل النطاقات',
    open: 'فتح النطاق ↗'
  },
  overview: {
    empty: 'لا أهداف أو خيوط نشطة في هذا النطاق بعد.',
    goal: 'الهدف',
    vision: 'مرساة الرؤية',
    scopeCost: 'تكلفة النطاق',
    threads: 'الخيوط',
    tasks: 'المهام',
    needsYou: 'بانتظار قرارك',
    needsYouBadge: 'بانتظارك',
    needsYouHint: 'اختتم المنسق رسالته الأخيرة بسؤال.'
  },
  await: n => `${n} بانتظارك`,
  steps: {
    empty: 'لا خطوات في هذا النطاق بعد.',
    none: 'بلا بوابة',
    you: 'بانتظارك',
    doneWord: 'منتهية',
    unverified: 'بلا دليل',
    repeat: 'مكرر',
    freeze: 'تجميد بعد فشلين',
    toggleSub: 'تبديل خطوات السرب الفرعي',
    subEmpty: 'لا خطوات فرعية مسجلة بعد.'
  },
  state: {
    active: 'يعمل',
    pending: 'مخطط',
    waiting: 'بانتظار',
    failed: 'فشل',
    skipped: 'تخطّى',
    idle: 'خامل',
    sleeping: 'نائم',
    done: 'انتهى',
    departed: 'غادر',
    unknown: 'غير معروف'
  },
  agents: {
    search: 'تصفية الوكلاء — / للتركيز، j/k للتنقل',
    noMatch: 'لا وكيل مطابق',
    noMatchHint: 'امسح التصفية لعرض كل المسارات.',
    pick: 'اختر مساراً',
    pickHint: 'المسار يفتح محادثته: الأوامر والردود واستدعاءات الأدوات.'
  },
  lane: {
    back: 'رجوع إلى القائمة',
    empty: 'لا شيء في هذا المسار بعد',
    emptyHint: 'لم يكتب هذا المسار أي رسالة.',
    error: 'تعذّرت قراءة هذا المسار',
    errorHint: 'يُقرأ النص من مخزن الجلسات؛ حاول بعد لحظة.',
    ask: 'سؤال هذا المسار (يضع @الاسم في المحرر)',
    open: 'فتح هذا المسار كجلسة مستقلة',
    expand: 'اعرض النص كاملاً',
    collapse: 'اطوِ'
  },
  say: {
    placeholder: 'أرسل رسالة إلى هذا المسار — تصل في خطوته التالية',
    send: 'إرسال',
    sent: 'أُرسلت',
    failed: 'تعذّر الإرسال'
  },
  feed: {
    search: 'تصفية الرسائل',
    sender: 'المرسل',
    all: 'الجميع',
    empty: 'لا رسائل',
    emptyHint: 'يبلّغ الوكلاء هنا أثناء عمل الموجة.',
    live: n => `${n} رسالة في العرض`,
    reply: 'الرد على هذا المرسل'
  },
  claims: {
    empty: 'لا حجوزات أو مخرجات نشطة',
    emptyHint: 'تظهر هنا حجوزات الملفات والمخرجات في هذا النطاق.',
    leases: 'الحجوزات النشطة',
    artifacts: 'المخرجات'
  },
  foot: {
    head: seq => `تسلسل ${seq}`,
    updated: ago => `حُدّث قبل ${ago} ثانية`,
    cache: pct => `${pct}% مخزّن`,
    status: status => String(status)
  },
  cmd: {
    toggle: 'السرب: إظهار أو إخفاء اللوحة',
    toggleKeywords: 'سرب نظرة وكلاء خطوات وارد حجوزات لوحة'
  }
}

// ── registration ──────────────────────────────────────────────────────────

export default {
  id: ID,
  name: 'Hermes Swarm',
  description:
    'In-session fractal swarm cockpit above this session’s composer: overview, agents with live telemetry, nested steps, inbox and claims.',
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

    let dispose = labels()
    ctx.i18n.onLocaleChange(() => {
      dispose()
      dispose = labels()
    })
    ctx.onDispose(() => dispose())
  }
}

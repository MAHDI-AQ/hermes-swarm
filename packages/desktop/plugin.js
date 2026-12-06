/**
 * hermes-swarm v3 — the swarm of a session, inside that session.
 *
 * One contribution: `composer.top`. The host mounts one instance per composer
 * (main pane and every split/tile) and `useComposerSession()` answers for the
 * session that composer IS, so each chat draws its own swarm and nothing else.
 *
 * v3 adds the cockpit half the board could not carry:
 *   - Agents with live per-lane telemetry (calls, tokens, model, quiet time),
 *     a lane transcript, "open session" and "ask this lane" (composer insert);
 *   - Inbox: the room's messages, sender + text filters, unread restatement;
 *   - Tasks: threads by state, open claims, planned slots;
 *   - Notes: the shared blackboard;
 *   - a drag-resizable panel height, remembered per session;
 *   - keyboard: j/k move, Enter open, Esc back-then-close, / focus the filter;
 *   - polling that slows when collapsed and stops when the window is hidden.
 *
 * Deliberately absent: route, sidebar row, docked pane, status chip. A pane is
 * one tile of the window's layout tree, so it can only ever show one chat.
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
const UI_KEY = 'ui.v2'
const UI_CAP = 40
const MIN_H = 180
const MAX_FRACTION = 0.72

const TABS = ['agents', 'steps', 'inbox', 'tasks', 'notes']

const $ui = atom({ expanded: {}, tab: {}, height: {} })

// Older persisted blobs may predate a key; read through defaults, never index raw.
const uiAt = (ui, key, field) => (ui && ui[field] && ui[field][key]) || undefined

const prune = state => {
  const keys = Object.keys((state && state.expanded) || {})
  if (keys.length <= UI_CAP) return state
  const keep = new Set(keys.slice(-UI_CAP))
  const grab = src => Object.fromEntries(Object.entries(src || {}).filter(([k]) => keep.has(k)))
  return { expanded: grab(state.expanded), tab: grab(state.tab), height: grab(state.height) }
}

const patchUi = (key, value) => {
  const cur = $ui.get()
  $ui.set(prune({ ...cur, ...value }))
}

const setExpanded = (key, on) => patchUi(key, { expanded: { ...($ui.get().expanded || {}), [key]: on } })
const setTab = (key, tab) => patchUi(key, { tab: { ...($ui.get().tab || {}), [key]: tab } })
const setHeight = (key, px) => patchUi(key, { height: { ...($ui.get().height || {}), [key]: px } })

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
  return v < 1 ? `$${v.toFixed(2)}` : `$${v.toFixed(1)}`
}

// ── state vocabulary, mapped onto the app's four status tones ───────────────

const TONE = { active: 'good', pending: 'warn', failed: 'bad' }
const toneOf = m => {
  const s = String(m.state || m.status || '').toLowerCase()
  return s === 'active' || s === 'pending' || s === 'failed' ? TONE[s] : 'muted'
}
const stateWord = (t, m) => {
  const state = String(m.state || '').toLowerCase()
  const status = String(m.status || '').toLowerCase()
  if (state === 'active') return t('state.active')
  if (status === 'done') return t('state.done')
  if (state === 'idle') return t('state.idle')
  if (state === 'sleeping') return t('state.sleeping')
  if (status === 'departed' || state === 'retired') return t('state.departed')
  return status || state || t('state.unknown')
}
const label = m => String(m.name || m.role || m.child || m.session || '').trim()

// ── data ───────────────────────────────────────────────────────────────────

// One stream per window drives the refresh; polling stays as the fallback for a
// host that refuses EventSource (the frame is sandboxed) or a gateway restart.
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
      stream.onopen = () => !closed && setLive(true)
      stream.onmessage = () => !closed && setN(v => v + 1)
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

function useSwarm(ctx, viewer, expanded, tick = 0, streaming = false) {
  return useQuery({
    queryKey: [ID, 'state', viewer, tick],
    queryFn: () => ctx.rest(`/state?viewer=${encodeURIComponent(viewer)}`),
    enabled: Boolean(viewer),
    // With a live stream the poll is only a safety net: the stream says when.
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

function useTelemetry(ctx, viewer, enabled) {
  return useQuery({
    queryKey: [ID, 'telemetry', viewer],
    queryFn: () => ctx.rest(`/telemetry?viewer=${encodeURIComponent(viewer)}`),
    enabled: Boolean(viewer && enabled),
    refetchInterval: 15000,
    staleTime: 8000,
    retry: 0
  })
}

function useLane(ctx, viewer, member, enabled) {
  return useQuery({
    queryKey: [ID, 'lane', viewer, member],
    queryFn: () =>
      ctx.rest(
        `/transcript?viewer=${encodeURIComponent(viewer)}&member=${encodeURIComponent(member)}&limit=${FEED_LIMIT}`
      ),
    enabled: Boolean(enabled && viewer && member),
    refetchInterval: LANE_MS,
    staleTime: 4000,
    retry: 0
  })
}

// ── the band ───────────────────────────────────────────────────────────────

function Band({ t, data, expanded, onToggle, offline }) {
  const counts = data.counts || {}
  const active = Number(counts.active) || 0
  const total = Number(counts.members) || 0
  const unread = Number((data.viewer || {}).unread) || 0
  const short = (data.swarm || {}).short || ''
  const closed = Boolean((data.status || {}).closed)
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
        tone: closed ? 'muted' : active > 0 ? 'good' : 'muted',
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
      unread > 0 ? jsx('span', { className: 'hsw-pill', title: t('band.unread', unread), children: unread }) : null,
      awaiting > 0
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

// ── panel chrome ──────────────────────────────────────────────────────────

function Head({ t, data, tab, onTab, onClose, onOpenBoard, telemetry }) {
  const counts = data.counts || {}
  const closed = Boolean((data.status || {}).closed)
  const tasks =
    Number(((data.status || {}).threads || {}).total || 0) + (Number(counts.claims) || 0) + (Number(counts.pending) || 0)
  const n = name =>
    Number(name === 'agents' ? counts.members : name === 'inbox' ? counts.messages : name === 'tasks' ? tasks : counts[name]) || 0
  const totals = (telemetry || {}).totals || {}

  return jsxs('header', {
    className: 'hsw-head',
    children: K(
      jsx(StatusDot, {
        tone: closed ? 'muted' : Number(counts.active) > 0 ? 'good' : 'muted',
        className: 'hsw-head-dot',
        'aria-hidden': 'true'
      }),
      jsx('span', { className: 'hsw-head-title', children: t('panel.title') }),
      jsx('span', { className: 'hsw-mono', children: (data.swarm || {}).short || '' }),
      jsxs('span', {
        className: 'hsw-head-counts',
        children: K(
          t('panel.counts', Number(counts.active) || 0, Number(counts.members) || 0),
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
              className: cn('hsw-tab', tab === name && 'is-on'),
              onClick: () => onTab(name),
              children: K(
                jsx('span', { children: t(`tab.${name}`) }),
                n(name) ? jsx('span', { className: 'hsw-tab-n', children: num(n(name)) }) : null
              )
            },
            name
          )
        )
      }),
      jsx('button', {
        type: 'button',
        className: 'hsw-icon-btn',
        onClick: onOpenBoard,
        title: t('panel.board'),
        'aria-label': t('panel.board'),
        children: '⤢'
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

// ── steps ─────────────────────────────────────────────────────────────────

function Steps({ t, data }) {
  const items = data.steps || []
  const open = (data.escalations || []).filter(e => e.state === 'open')
  if (!items.length) {
    return jsx(PanelEmpty, {
      icon: 'list',
      title: t('tab.steps'),
      description: t('steps.empty')
    })
  }
  const m = data.metrics || {}
  const pct = v => (v == null ? null : `${Math.round(v * 100)}%`)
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
      open.length
        ? jsxs('div', {
            className: 'hsw-steps-alert',
            children: K(
              jsx('span', { children: `${open.length} ${t('steps.you')}` }),
              open.slice(0, 3).map(e =>
                jsx(
                  'span',
                  { className: 'hsw-mono hsw-muted', children: `#${e.id} ${e.holder}` },
                  String(e.id)
                )
              )
            )
          })
        : null,
      items.map(s =>
        jsxs(
          'div',
          {
            className: cn('hsw-step', s.state === 'waiting' && 'is-waiting'),
            title: s.goal || ''
          },
          jsx('span', { className: cn('hsw-step-dot', `is-${s.state}`), 'aria-hidden': 'true' }),
          jsx('span', { className: 'hsw-step-role', children: s.role }),
          jsx('span', { className: 'hsw-step-state', children: t(`state.${s.state}`) }),
          s.attempt > 1 ? jsx('span', { className: 'hsw-mono hsw-muted', children: `×${s.attempt}` }) : null,
          jsx('span', { className: 'hsw-spacer' }),
          jsx('span', {
            className: cn('hsw-mono', s.gate ? 'hsw-muted' : 'hsw-dim'),
            children: s.gate || t('steps.none')
          })
        )
      )
    )
  })
}

// ── agents ────────────────────────────────────────────────────────────────

function LaneSay({ t, ctx, viewer, member }) {
  const [text, setText] = useState('')
  const [state, setState] = useState('') // '' | 'sending' | 'sent' | an error
  const send = useCallback(async () => {
    const body = text.trim()
    if (!body || !viewer) return
    setState('sending')
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: { viewer, to: member.session || label(member), kind: 'steer', body }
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
  }, [ctx, viewer, member, text, t])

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

function LaneDetail({ t, ctx, viewer, member, telemetry, onBack, onAsk, onOpenSession }) {
  const q = useLane(ctx, viewer, member.session, true)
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
      jsx(LaneSay, { t, ctx, viewer, member }),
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

function Agents({ t, ctx, viewer, data, telemetry, selected, onSelect, onAsk, onOpenSession }) {
  const [query, setQuery] = useState('')
  const searchRef = useRef(null)
  const members = data.members || []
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

  // j/k + Enter while this tab is up: the panel is a keyboard surface, not a page.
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

function Inbox({ t, data, onAsk }) {
  const [query, setQuery] = useState('')
  const [sender, setSender] = useState('all')
  const messages = data.messages || []

  const senders = useMemo(() => {
    const seen = new Map()
    for (const m of messages) {
      const sid = String(m.sender_session || '')
      if (!sid || seen.has(sid)) continue
      seen.set(sid, String(m.sender_role || m.sender || sid.slice(-6)))
    }
    return [...seen.entries()]
  }, [messages])

  const q = query.trim().toLowerCase()
  const rows = messages.filter(m => {
    if (sender !== 'all' && String(m.sender_session || '') !== sender) return false
    if (!q) return true
    return `${m.sender_role || ''} ${m.sender || ''} ${m.subject || ''} ${m.body || ''}`.toLowerCase().includes(q)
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
                    className: cn('hsw-feed-row', `is-${String(m.kind || 'message')}`),
                    children: K(
                      jsxs('div', {
                        className: 'hsw-feed-meta',
                        children: K(
                          jsx('span', { className: 'hsw-feed-from', children: String(m.sender_role || m.sender || '') }),
                          m.to ? jsx('span', { className: 'hsw-muted', children: `→ ${m.to}` }) : null,
                          m.kind ? jsx('span', { className: 'hsw-chip', children: String(m.kind) }) : null,
                          jsx('span', { className: 'hsw-muted hsw-feed-time', children: clockOf(m.ts) })
                        )
                      }),
                      m.subject ? jsx('div', { className: 'hsw-feed-subject', children: String(m.subject) }) : null,
                      jsx('div', { className: 'hsw-feed-text', children: String(m.body || '') }),
                      m.sender_role
                        ? jsx('button', {
                            type: 'button',
                            className: 'hsw-link',
                            onClick: () => onAsk({ name: m.sender_role, role: m.sender_role }),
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

// ── tasks: threads, claims, planned slots ─────────────────────────────────

function Tasks({ t, data }) {
  const status = data.status || {}
  const threads = (status.threads || {}).items || []
  const claims = data.claims || []
  const slots = data.pending || []

  const empty = !threads.length && !claims.length && !slots.length
  if (empty)
    return jsx(PanelEmpty, { icon: 'checklist', title: t('tasks.empty'), description: t('tasks.emptyHint') })

  const section = (title, count, rows) =>
    rows.length
      ? jsx('section', {
          className: 'hsw-section',
          children: K(
            jsx('div', { className: 'hsw-section-label', children: `${title} · ${count}` }),
            ...rows
          )
        })
      : null

  return jsx('div', {
    className: 'hsw-rows',
    children: K(
      section(
        t('tasks.threads'),
        threads.length,
        threads.map(th =>
          jsxs(
            'div',
            {
              className: 'hsw-row hsw-row-block',
              children: K(
                jsxs('div', {
                  className: 'hsw-row-head',
                  children: K(
                    jsx(StatusDot, {
                      tone: th.state === 'blocked' ? 'bad' : th.state === 'done' ? 'muted' : 'warn',
                      'aria-hidden': 'true'
                    }),
                    jsx('span', { className: 'hsw-row-name', children: String(th.title || th.id || '') }),
                    jsx('span', { className: 'hsw-chip', children: String(th.state || '') })
                  )
                }),
                th.owner ? jsx('div', { className: 'hsw-row-text', children: th.owner }) : null
              )
            },
            String(th.id || th.title)
          )
        )
      ),
      section(
        t('tasks.claims'),
        claims.length,
        claims.map(c =>
          jsxs(
            'div',
            {
              className: 'hsw-row',
              children: K(
                jsx('span', { className: 'hsw-row-name', children: String(c.item || '') }),
                jsx('span', { className: 'hsw-muted', children: String(c.holder || '') }),
                jsx('span', { className: 'hsw-row-meta', children: ago(c.expires_in) })
              )
            },
            String(c.item)
          )
        )
      ),
      section(
        t('tasks.slots'),
        slots.length,
        slots.map(s =>
          jsxs(
            'div',
            {
              className: 'hsw-row',
              children: K(
                jsx('span', { className: 'hsw-row-name', children: String(s.role || '') }),
                jsx('span', { className: 'hsw-muted hsw-ellipsis', children: String(s.goal || '') }),
                jsx('span', { className: 'hsw-row-meta', children: ago(s.age_s) })
              )
            },
            String(s.slot_id || s.role)
          )
        )
      )
    )
  })
}

function Notes({ t, data }) {
  const notes = data.notes || []
  if (!notes.length)
    return jsx(PanelEmpty, { icon: 'note', title: t('notes.empty'), description: t('notes.emptyHint') })
  return jsx('div', {
    className: 'hsw-rows',
    children: notes
      .slice()
      .reverse()
      .map(n =>
        jsxs(
          'div',
          {
            className: 'hsw-row hsw-row-block',
            children: K(
              jsxs('div', {
                className: 'hsw-row-head',
                children: K(
                  jsx('span', { className: 'hsw-mono', children: String(n.key || '') }),
                  jsx('span', { className: 'hsw-muted', children: clockOf(n.ts) })
                )
              }),
              jsx('div', { className: 'hsw-row-text', children: String(n.preview || '') })
            )
          },
          String(n.key)
        )
      )
  })
}

// ── the panel ─────────────────────────────────────────────────────────────

function Panel({ t, ctx, viewer, data, uiKey, tab, height, onTab, onClose, onOpenBoard, onAsk, onOpenSession, telemetry }) {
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

  // Drag the top edge to resize; the height is remembered per session.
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
    tab === 'agents'
      ? jsx(Agents, {
          t,
          ctx,
          viewer,
          data,
          telemetry,
          selected,
          onSelect: m => setSelected(m ? m.session : null),
          onAsk,
          onOpenSession
        })
      : tab === 'steps'
        ? jsx(Steps, { t, data })
        : tab === 'inbox'
            ? jsx(Inbox, { t, data, onAsk })
            : tab === 'tasks'
              ? jsx(Tasks, { t, data })
              : jsx(Notes, { t, data })

  return jsxs('section', {
    ref,
    id: `hsw-panel-${(data.swarm || {}).short || 'room'}`,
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
      jsx(Head, { t, data, tab, onTab, onClose, onOpenBoard, telemetry }),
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
  const tab = uiAt(ui, uiKey, 'tab') || 'agents'
  const height = uiKey ? uiAt(ui, uiKey, 'height') || 0 : 0
  const events = useSwarmEvents(ctx, viewer, Boolean(viewer))
  const query = useSwarm(ctx, viewer, expanded, events.tick, events.live)
  const data = query.data && query.data.ok === true ? query.data : null
  const telemetry = useTelemetry(ctx, viewer, expanded && Boolean(data))
  const tele = telemetry.data && telemetry.data.ok === true ? telemetry.data : null

  const onToggle = useCallback(() => {
    if (!uiKey) return
    setExpanded(uiKey, !expanded)
  }, [uiKey, expanded])

  const onClose = useCallback(() => {
    if (!uiKey) return
    setExpanded(uiKey, false)
  }, [uiKey])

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

  const onOpenBoard = useCallback(async () => {
    try {
      const info = await ctx.rest('/canvas')
      if (info && info.ok && info.url) ctx.os.openExternal(info.url)
    } catch {
      /* the panel is the surface; a missing dev page is not an error worth a toast */
    }
  }, [ctx])

  if (!viewer || !data) return null

  return jsxs('div', {
    className: 'hsw-root',
    'data-swarm-surface': (data.swarm || {}).short || '',
    children: K(
      expanded
        ? jsx(Panel, {
            t,
            ctx,
            viewer,
            data,
            uiKey,
            tab,
            height,
            onTab: name => setTab(uiKey, name),
            onClose,
            onOpenBoard,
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
.hsw-spacer{flex:1}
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
.hsw-pill{display:inline-flex;align-items:center;justify-content:center;min-width:1.1rem;height:1.1rem;padding:0 .3rem;border-radius:999px;background:var(--ui-accent);color:var(--ui-bg-base,#0b0b0c);font-size:.62rem;font-weight:700;line-height:1}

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

.hsw-body{display:flex;min-height:0;flex:1;overflow:hidden}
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
.hsw-msg{display:flex;flex-direction:column;gap:2px;padding:5px 7px;border-radius:7px;background:var(--ui-bg-secondary)}
.hsw-msg.is-user{background:var(--ui-bg-tertiary)}
.hsw-msg-meta{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:.62rem;color:var(--ui-text-quaternary)}
.hsw-msg-role{font-family:var(--dt-font-mono,monospace);color:var(--ui-text-tertiary)}
.hsw-msg-text{font-size:.7rem;line-height:1.45;color:var(--ui-text-secondary);white-space:pre-wrap;word-break:break-word;max-height:12em;overflow:hidden}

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
.hsw-feed-subject{font-size:.7rem;font-weight:600;color:var(--ui-text-primary)}
.hsw-feed-text{font-size:.7rem;line-height:1.4;color:var(--ui-text-secondary);white-space:pre-wrap;word-break:break-word;max-height:6.5em;overflow:hidden}
.hsw-link{margin-top:2px;align-self:flex-start;border:0;background:transparent;color:var(--ui-accent);font-size:.64rem;cursor:pointer;padding:0}
.hsw-link:hover{text-decoration:underline}

.hsw-rows{display:flex;min-height:0;flex:1;flex-direction:column;gap:2px;overflow-y:auto;overscroll-behavior:contain;padding:6px 8px 10px}
.hsw-row{display:flex;align-items:center;gap:8px;min-height:26px;padding:0 7px;border-radius:6px;font-size:.72rem;color:var(--ui-text-secondary)}
.hsw-row:hover{background:var(--ui-row-hover-background)}
.hsw-row-block{flex-direction:column;align-items:stretch;gap:2px;padding:6px 7px}
.hsw-row-head{display:flex;align-items:center;gap:6px;justify-content:space-between}
.hsw-row-text{font-size:.7rem;line-height:1.4;color:var(--ui-text-tertiary);max-height:4.5em;overflow:hidden;white-space:pre-wrap;word-break:break-word}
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
/* ── steps ─────────────────────────────────────────────────────────────── */
.hsw-pill-wait{background:var(--ui-yellow,#d9a441);color:#0b0b0c;font-weight:600}
.hsw-steps{display:flex;flex-direction:column;gap:2px;padding:6px}
.hsw-metrics{display:flex;align-items:center;gap:10px;padding:6px 8px;margin-bottom:4px;font-size:.72rem;color:var(--ui-text-tertiary);border-bottom:1px solid var(--ui-stroke-tertiary)}
/* the transcript: one row per item, expanded only when asked */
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
.hsw-spacer{flex:1 1 auto}
.hsw-dim{color:var(--ui-text-quaternary)}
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
    board: 'Open the full board in a browser',
    resize: 'Resize the swarm panel'
  },
  tab: { agents: 'Agents', steps: 'Steps', inbox: 'Inbox', tasks: 'Tasks', notes: 'Notes' },
  await: n => `${n} waiting on you`,
  steps: {
    empty: 'No steps in this wave — hive_plan(template=…) lays them out.',
    none: 'no gate',
    you: 'waiting on you',
    doneWord: 'done',
    unverified: 'unverified',
    repeat: 'repeated'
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
  tasks: {
    empty: 'No threads, claims or planned lanes',
    emptyHint: 'Threads appear as lanes post decisions; claims when one takes exclusive work.',
    threads: 'Threads',
    claims: 'Claims',
    slots: 'Planned lanes'
  },
  notes: {
    empty: 'No notes yet',
    emptyHint: 'Shared blackboard notes land here.'
  },
  foot: {
    head: seq => `seq ${seq}`,
    updated: ago => `updated ${ago}s ago`,
    cache: pct => `${pct}% cached`,
    status: status => String(status)
  },
  cmd: {
    toggle: 'Swarm: show or hide the panel',
    toggleKeywords: 'swarm agents lanes board panel inbox tasks'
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
    board: 'فتح اللوحة الكاملة في المتصفح',
    resize: 'تغيير ارتفاع لوحة السرب'
  },
  tab: { agents: 'الوكلاء', steps: 'الخطوات', inbox: 'الوارد', tasks: 'المهام', notes: 'الملاحظات' },
  await: n => `${n} بانتظارك`,
  steps: {
    empty: 'لا خطوات في هذه الموجة — القالب يرسمها.',
    none: 'بلا بوابة',
    you: 'بانتظارك',
    doneWord: 'منتهية',
    unverified: 'بلا دليل',
    repeat: 'مكرر'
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
  tasks: {
    empty: 'لا مهام أو حجوزات أو مسارات مخطط لها',
    emptyHint: 'تظهر الخيوط عندما ينشر الوكلاء قراراتهم.',
    threads: 'الخيوط',
    claims: 'الحجوزات',
    slots: 'مسارات مخطط لها'
  },
  notes: {
    empty: 'لا ملاحظات بعد',
    emptyHint: 'ملاحظات اللوحة المشتركة تظهر هنا.'
  },
  foot: {
    head: seq => `تسلسل ${seq}`,
    updated: ago => `حُدّث قبل ${ago} ثانية`,
    cache: pct => `${pct}% مخزّن`,
    status: status => String(status)
  },
  cmd: {
    toggle: 'السرب: إظهار أو إخفاء اللوحة',
    toggleKeywords: 'سرب وكلاء مسارات لوحة وارد مهام'
  }
}

// ── registration ──────────────────────────────────────────────────────────

export default {
  id: ID,
  name: 'Hermes Swarm',
  description:
    'The swarm of this session, above this session’s composer: agents with live telemetry, inbox, tasks and notes for the room this chat owns.',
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

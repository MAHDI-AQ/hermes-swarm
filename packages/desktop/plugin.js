/**
 * hermes-swarm — the swarm, inside the session it belongs to.
 *
 * One surface, one owner: a `composer.top` contribution. The host mounts one
 * instance per composer (the main pane and every split/tiled session), and
 * `useComposerSession()` answers for the session that composer *is*. So the
 * swarm of a session is drawn above that session's input, and nowhere else.
 *
 * Deliberately NOT registered: a /swarm route, a sidebar item, a status-bar
 * chip and a docked pane. A pane in the layout tree is window-level — one
 * instance for the whole window — so it can only ever show one session's swarm
 * and has to guess which one. The session surface has no such guess to make.
 *
 * Rules this file follows (apps/desktop/DESIGN.md + the desktop plugin SDK):
 *   - tokens, never literals; one primitive per concern (PanelList/Row,
 *     StatusDot, SearchField, PanelEmpty, Button);
 *   - no Tailwind class names — a disk plugin is not scanned by Tailwind, so
 *     the layout lives in the injected style element below;
 *   - React Query for the read (shared client, dedupe, one poll per session);
 *   - plugin-owned strings through ctx.i18n;
 *   - a hidden surface is better than a dishonest one: with no room in this
 *     session, this component renders nothing at all.
 *
 * Data: ctx.rest('/state?viewer=<session>') and '/transcript?viewer=&member=',
 * proxied by the plugin's Python half to the loopback board server.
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
const STATE_MS = 5000 // the SDK's floor for polling is "a few seconds"
const LANE_MS = 8000
const FEED_LIMIT = 60
const UI_KEY = 'ui.v1'
const UI_CAP = 40 // sessions whose expanded state we remember

const TABS = ['agents', 'feed', 'claims', 'notes']

// ── plugin-owned UI state, persisted through ctx.storage ────────────────────
// Keyed by the DURABLE session id: runtime ids rotate on resume, and a panel
// that forgets it was open after a reconnect is worse than one that never was.

const $ui = atom({ expanded: {}, tab: {} })

const prune = state => {
  const keys = Object.keys(state.expanded || {})
  if (keys.length <= UI_CAP) return state
  const keep = new Set(keys.slice(-UI_CAP))
  const grab = src => Object.fromEntries(Object.entries(src || {}).filter(([k]) => keep.has(k)))
  return { expanded: grab(state.expanded), tab: grab(state.tab) }
}

const setExpanded = (key, value) => {
  const cur = $ui.get()
  $ui.set(prune({ ...cur, expanded: { ...cur.expanded, [key]: value } }))
}

const setTab = (key, tab) => {
  const cur = $ui.get()
  $ui.set(prune({ ...cur, tab: { ...cur.tab, [key]: tab } }))
}

// ── small, locale-correct formatters (Intl, not string slicing) ─────────────

const ago = seconds => {
  const n = Number(seconds)
  if (!Number.isFinite(n) || n < 0) return ''
  if (n < 45) return `${Math.round(n)}s`
  if (n < 3600) return `${Math.round(n / 60)}m`
  if (n < 86400) return `${Math.round(n / 3600)}h`
  return `${Math.round(n / 86400)}d`
}

const count = n => {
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

// ── the state vocabulary, mapped onto the app's four status tones ───────────
// StatusDot is the one status primitive — a plugin-local dot inverts the app's
// colour vocabulary the moment core moves. The WORD stays beside it.

const TONE = { active: 'good', pending: 'warn', failed: 'bad' }

const toneOf = member => {
  const state = String(member.state || member.status || '').toLowerCase()
  return state === 'active' || state === 'pending' || state === 'failed' ? TONE[state] : 'muted'
}

const stateWord = (t, member) => {
  const state = String(member.state || '').toLowerCase()
  const status = String(member.status || '').toLowerCase()
  if (state === 'active') return t('state.active')
  if (status === 'done') return t('state.done')
  if (state === 'idle') return t('state.idle')
  if (state === 'sleeping') return t('state.sleeping')
  if (status === 'departed' || state === 'retired') return t('state.departed')
  return status || state || t('state.unknown')
}

const label = member => String(member.name || member.role || member.child || member.session || '').trim()

// ── data ────────────────────────────────────────────────────────────────────

function useSwarm(ctx, viewer) {
  return useQuery({
    queryKey: [ID, 'state', viewer],
    queryFn: () => ctx.rest(`/state?viewer=${encodeURIComponent(viewer)}`),
    enabled: Boolean(viewer),
    refetchInterval: STATE_MS,
    refetchOnWindowFocus: true,
    staleTime: 2000,
    retry: 0,
    // Switching sessions swaps the key; a previous board may never survive it.
    placeholderData: (prev, prevQuery) =>
      prevQuery && prevQuery.queryKey[2] === viewer ? prev : undefined
  })
}

function useLane(ctx, viewer, member) {
  return useQuery({
    queryKey: [ID, 'lane', viewer, member],
    queryFn: () =>
      ctx.rest(
        `/transcript?viewer=${encodeURIComponent(viewer)}&member=${encodeURIComponent(member)}&limit=${FEED_LIMIT}`
      ),
    enabled: Boolean(viewer && member),
    refetchInterval: LANE_MS,
    staleTime: 4000,
    retry: 0
  })
}

// ── the band: one line, always the same one line ────────────────────────────

function Band({ t, data, expanded, onToggle, offline }) {
  const counts = data.counts || {}
  const active = Number(counts.active) || 0
  const total = Number(counts.members) || 0
  const unread = Number((data.viewer || {}).unread) || 0
  const short = (data.swarm || {}).short || ''

  return jsxs('button', {
    type: 'button',
    className: 'hsw-band',
    'aria-expanded': expanded,
    'aria-controls': `hsw-panel-${short}`,
    'aria-label': t('band.label', short, active, total),
    onClick: onToggle,
    'data-state': expanded ? 'open' : 'closed',
    children: K(

      jsx(StatusDot, { tone: active > 0 ? 'good' : 'muted', className: 'hsw-band-dot', 'aria-hidden': 'true' }),
      jsx('span', { className: 'hsw-band-title', children: t('band.title') }),
      jsx('span', { className: 'hsw-mono hsw-band-room', children: short }),
      jsx('span', {
        className: 'hsw-band-count',
        children: active > 0 ? t('band.active', active, total) : t('band.idle', total)
      }),
      unread > 0 ? jsx('span', { className: 'hsw-pill', title: t('band.unread', unread), children: unread }) : null,
      offline ? jsx('span', { className: 'hsw-band-offline', children: t('band.offline') }) : null,
      jsx('span', { className: 'hsw-band-caret', 'aria-hidden': 'true', children: expanded ? '⌄' : '⌃' })
    
      )
  })
}

// ── panel chrome ────────────────────────────────────────────────────────────

function Head({ t, data, tab, onTab, onClose }) {
  const counts = data.counts || {}
  const n = name =>
    Number(counts[name === 'agents' ? 'members' : name === 'feed' ? 'messages' : name]) || 0

  return jsxs('header', {
    className: 'hsw-head',
    children: K(

      jsx(StatusDot, {
        tone: Number(counts.active) > 0 ? 'good' : 'muted',
        className: 'hsw-head-dot',
        'aria-hidden': 'true'
      }),
      jsx('span', { className: 'hsw-head-title', children: t('panel.title') }),
      jsx('span', { className: 'hsw-mono', children: (data.swarm || {}).short || '' }),
      jsxs('span', {
        className: 'hsw-head-counts',
        children: K(
          t('panel.counts', Number(counts.active) || 0, Number(counts.members) || 0),
          jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }),
          t('panel.messages', count(counts.messages))
        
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
                n(name) ? jsx('span', { className: 'hsw-tab-n', children: count(n(name)) }) : null
              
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

function Foot({ t, data, updatedAt }) {
  const status = data.status || {}
  return jsxs('footer', {
    className: 'hsw-foot',
    children: K(

      jsx('span', { children: t('foot.head', Number(data.head_seq) || 0) }),
      jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }),
      jsx('span', { children: t('foot.updated', updatedAt) }),
      jsx('span', { className: 'hsw-foot-right', children: t('foot.status', status.run_status || 'empty') })
    
      )
  })
}

// ── agents: the roster, and one lane's own conversation ────────────────────

function LaneDetail({ t, ctx, viewer, member, onBack }) {
  const q = useLane(ctx, viewer, member.session)
  const items = ((q.data || {}).items || []).slice().reverse()
  const name = (q.data || {}).name || label(member)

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
          (q.data || {}).model ? jsx('span', { className: 'hsw-mono hsw-muted', children: (q.data || {}).model }) : null
        
      )
      }),
      (q.data || {}).goal ? jsx('p', { className: 'hsw-lane-goal', children: (q.data || {}).goal }) : null,
      jsx('div', {
        className: 'hsw-lane-body',
        children: q.isError
          ? jsx(PanelEmpty, { icon: 'warning', title: t('lane.error'), description: t('lane.errorHint') })
          : items.length
            ? items.map(item =>
                jsxs(
                  'div',
                  {
                    className: cn('hsw-msg', item.role === 'user' && 'is-user'),
                    children: K(
                      jsxs('div', {
                        className: 'hsw-msg-meta',
                        children: K(
                          jsx('span', { className: 'hsw-msg-role', children: item.tool || item.role || '' }),
                          jsx('span', { className: 'hsw-muted', children: clockOf(item.ts) })
                        
      )
                      }),
                      jsx('div', { className: 'hsw-msg-text', children: String(item.text || '') })
                    
      )
                  },
                  String(item.id)
                )
              )
            : jsx(PanelEmpty, { icon: 'comment-discussion', title: t('lane.empty'), description: t('lane.emptyHint') })
      })
    
      )
  })
}

function Agents({ t, ctx, viewer, data, selected, onSelect }) {
  const [query, setQuery] = useState('')
  const members = data.members || []
  const q = query.trim().toLowerCase()

  const rows = useMemo(() => {
    if (!q) return members
    return members.filter(m =>
      [label(m), m.role, m.kind, m.goal].some(v => String(v || '').toLowerCase().includes(q))
    )
  }, [members, q])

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
          ? rows.map(m =>
              jsx(
                PanelListRow,
                {
                  active: m.session === selected,
                  lead: jsx(StatusDot, { tone: toneOf(m), 'aria-hidden': 'true' }),
                  title: jsxs('span', {
                    className: 'hsw-row-title',
                    children: K(
                      jsx('span', { className: 'hsw-row-name', children: label(m) }),
                      m.kind ? jsx('span', { className: 'hsw-row-kind', children: m.kind }) : null
                    
      )
                  }),
                  meta: jsxs('span', {
                    className: 'hsw-row-meta',
                    children: K(
                      Number(m.unread) > 0 ? jsx('span', { className: 'hsw-pill', children: Number(m.unread) }) : null,
                      jsx('span', { children: m.last_seen_s != null ? ago(m.last_seen_s) : '' })
                    
      )
                  }),
                  onSelect: () => onSelect(m),
                  rowKey: m.session
                },
                m.session
              )
            )
          : jsx(PanelEmpty, { icon: 'search', title: t('agents.noMatch'), description: t('agents.noMatchHint') })
      }),
      member
        ? jsx(LaneDetail, { t, ctx, viewer, member, onBack: () => onSelect(null) })
        : jsx('div', {
            className: 'hsw-detail',
            children: jsx(PanelEmpty, { icon: 'person', title: t('agents.pick'), description: t('agents.pickHint') })
          })
    
      )
  })
}

// ── feed / claims / notes ───────────────────────────────────────────────────

function Feed({ t, data }) {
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
                      jsx('div', { className: 'hsw-feed-text', children: String(m.body || '') })
                    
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

function Claims({ t, data }) {
  const claims = data.claims || []
  if (!claims.length)
    return jsx(PanelEmpty, { icon: 'lock', title: t('claims.empty'), description: t('claims.emptyHint') })
  return jsx('div', {
    className: 'hsw-rows',
    children: claims.map(c =>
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

// ── the panel ───────────────────────────────────────────────────────────────

function Panel({ t, ctx, viewer, data, tab, onTab, onClose }) {
  const [selected, setSelected] = useState(null)
  const ref = useRef(null)

  // Esc closes, and from a lane it returns to the roster first: one cancel
  // gesture does one thing.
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

  const body =
    tab === 'agents'
      ? jsx(Agents, { t, ctx, viewer, data, selected, onSelect: m => setSelected(m ? m.session : null) })
      : tab === 'feed'
        ? jsx(Feed, { t, data })
        : tab === 'claims'
          ? jsx(Claims, { t, data })
          : jsx(Notes, { t, data })

  return jsxs('section', {
    ref,
    id: `hsw-panel-${(data.swarm || {}).short || 'room'}`,
    className: 'hsw-panel',
    role: 'region',
    'aria-label': t('panel.label'),
    children: K(

      jsx(Head, { t, data, tab, onTab, onClose }),
      jsx('div', { className: 'hsw-body', children: body }),
      jsx(Foot, { t, data, updatedAt: 0 })
    
      )
  })
}

// ── the contribution itself ────────────────────────────────────────────────

function SwarmSurface({ ctx }) {
  const t = usePluginI18n(ID)
  const { sessionId, storedSessionId } = useComposerSession()
  const viewer = sessionId || ''
  const uiKey = storedSessionId || viewer
  const ui = useValue($ui)
  const expanded = Boolean(uiKey && ui.expanded[uiKey])
  const tab = (uiKey && ui.tab[uiKey]) || 'agents'
  const query = useSwarm(ctx, viewer)
  const data = query.data && query.data.ok === true ? query.data : null

  const onToggle = useCallback(() => {
    if (!uiKey) return
    setExpanded(uiKey, !expanded)
  }, [uiKey, expanded])

  const onClose = useCallback(() => {
    if (!uiKey) return
    setExpanded(uiKey, false)
  }, [uiKey])

  // No session (fresh draft), no room in this session, or no board answering:
  // the surface does not exist. A truthful empty chat beats a dead widget.
  if (!viewer || !data) return null

  return jsxs('div', {
    className: 'hsw-root',
    'data-swarm-surface': (data.swarm || {}).short || '',
    children: K(

      expanded
        ? jsx(Panel, { t, ctx, viewer, data, tab, onTab: name => setTab(uiKey, name), onClose })
        : null,
      jsx(Band, { t, data, expanded, onToggle, offline: Boolean(query.isError) })
    
      )
  })
}

// ── styles: disk plugins are not Tailwind-scanned, so the layout ships here ──

const CSS = `
.hsw-root{display:flex;flex-direction:column;gap:6px;width:100%}
.hsw-mono{font-family:var(--dt-font-mono,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:.72rem;color:var(--ui-text-tertiary)}
.hsw-muted{color:var(--ui-text-tertiary)}
.hsw-sep{color:var(--ui-text-quaternary)}
.hsw-sr{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}

.hsw-band{display:flex;align-items:center;gap:8px;width:100%;height:26px;padding:0 8px;border:1px solid transparent;border-radius:8px;background:transparent;color:var(--ui-text-tertiary);font-size:.72rem;line-height:1;text-align:left;cursor:pointer;transition:background-color .1s ease,color .1s ease,border-color .1s ease}
.hsw-band:hover{background:var(--ui-row-hover-background);color:var(--ui-text-secondary)}
.hsw-band:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-band[data-state="open"]{background:var(--ui-bg-elevated);border-color:var(--ui-stroke-tertiary);color:var(--ui-text-primary)}
.hsw-band-dot{flex:none}
.hsw-band-title{font-weight:600;letter-spacing:.01em;color:var(--ui-text-secondary)}
.hsw-band[data-state="open"] .hsw-band-title{color:var(--ui-text-primary)}
.hsw-band-room{flex:none}
.hsw-band-count{flex:none;color:var(--ui-text-tertiary)}
.hsw-band-offline{color:var(--ui-yellow,#d9a441)}
.hsw-band-caret{margin-left:auto;color:var(--ui-text-quaternary);font-size:.8rem}

.hsw-pill{display:inline-flex;align-items:center;justify-content:center;min-width:1.1rem;height:1.1rem;padding:0 .3rem;border-radius:999px;background:var(--ui-accent);color:var(--ui-bg-base,#0b0b0c);font-size:.62rem;font-weight:700;line-height:1}

.hsw-panel{display:flex;flex-direction:column;min-height:0;max-height:min(46vh,420px);border:1px solid var(--ui-stroke-secondary);border-radius:12px;background:var(--ui-bg-elevated);box-shadow:var(--shadow-nous,0 12px 32px rgba(0,0,0,.28));overflow:hidden;container-type:inline-size}
.hsw-head{display:flex;align-items:center;gap:8px;min-height:34px;padding:0 8px 0 10px;border-bottom:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-card)}
.hsw-head-dot{flex:none}
.hsw-head-title{font-size:.76rem;font-weight:650;color:var(--ui-text-primary)}
.hsw-head-counts{font-size:.7rem;color:var(--ui-text-tertiary);white-space:nowrap}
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

.hsw-rows{display:flex;min-height:0;flex:1;flex-direction:column;gap:2px;overflow-y:auto;overscroll-behavior:contain;padding:6px 8px 10px}
.hsw-row{display:flex;align-items:center;gap:8px;min-height:26px;padding:0 7px;border-radius:6px;font-size:.72rem;color:var(--ui-text-secondary)}
.hsw-row:hover{background:var(--ui-row-hover-background)}
.hsw-row-block{flex-direction:column;align-items:stretch;gap:2px;padding:6px 7px}
.hsw-row-head{display:flex;align-items:center;justify-content:space-between;gap:8px}
.hsw-row-text{font-size:.7rem;line-height:1.4;color:var(--ui-text-tertiary);max-height:4.5em;overflow:hidden;white-space:pre-wrap;word-break:break-word}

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
@media (prefers-reduced-motion: reduce){
  .hsw-band{transition:none}
}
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

// ── strings ────────────────────────────────────────────────────────────────

const EN = {
  band: {
    title: 'Swarm',
    label: (room, active, total) => `Swarm ${room}: ${active} of ${total} agents active. Open the swarm panel.`,
    active: (active, total) => `${active}/${total} active`,
    idle: total => `${total} idle`,
    unread: n => `${n} unread`,
    offline: 'offline'
  },
  panel: {
    title: 'Swarm',
    label: 'Swarm panel for this session',
    tabs: 'Swarm views',
    counts: (active, total) => `${active}/${total} agents`,
    messages: n => `${n} messages`,
    close: 'Close the swarm panel'
  },
  tab: { agents: 'Agents', feed: 'Feed', claims: 'Claims', notes: 'Notes' },
  state: {
    active: 'working',
    idle: 'idle',
    sleeping: 'asleep',
    done: 'done',
    departed: 'departed',
    unknown: 'unknown'
  },
  agents: {
    search: 'Filter agents',
    noMatch: 'No agent matches',
    noMatchHint: 'Clear the filter to see every lane in this swarm.',
    pick: 'Pick a lane',
    pickHint: 'A lane opens its own conversation — prompts, replies and tool calls.'
  },
  lane: {
    back: 'Back to the roster',
    empty: 'Nothing on this lane yet',
    emptyHint: 'The lane has not written a message.',
    error: 'This lane could not be read',
    errorHint: 'The transcript is read from the session store; try again in a moment.'
  },
  feed: {
    search: 'Filter messages',
    sender: 'Sender',
    all: 'Everyone',
    empty: 'No messages',
    emptyHint: 'Agents report here as the wave runs.',
    live: n => `${n} messages in view`
  },
  claims: {
    empty: 'No work claimed',
    emptyHint: 'Claims appear when a lane takes exclusive ownership of an item.'
  },
  notes: {
    empty: 'No notes yet',
    emptyHint: 'Shared blackboard notes land here.'
  },
  foot: {
    head: seq => `seq ${seq}`,
    updated: ago => `updated ${ago}s ago`,
    status: status => String(status)
  },
  cmd: {
    toggle: 'Swarm: show or hide the panel',
    toggleKeywords: 'swarm agents lanes board panel'
  }
}

const AR = {
  band: {
    title: 'السرب',
    label: (room, active, total) => `السرب ${room}: ${active} من ${total} وكلاء نشطون. افتح لوحة السرب.`,
    active: (active, total) => `${active}/${total} نشط`,
    idle: total => `${total} خامل`,
    unread: n => `${n} غير مقروء`,
    offline: 'غير متصل'
  },
  panel: {
    title: 'السرب',
    label: 'لوحة السرب لهذه الجلسة',
    tabs: 'عروض السرب',
    counts: (active, total) => `${active}/${total} وكلاء`,
    messages: n => `${n} رسالة`,
    close: 'إغلاق لوحة السرب'
  },
  tab: { agents: 'الوكلاء', feed: 'التدفق', claims: 'المهام', notes: 'الملاحظات' },
  state: {
    active: 'يعمل',
    idle: 'خامل',
    sleeping: 'نائم',
    done: 'انتهى',
    departed: 'غادر',
    unknown: 'غير معروف'
  },
  agents: {
    search: 'تصفية الوكلاء',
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
    errorHint: 'يُقرأ النص من مخزن الجلسات؛ حاول بعد لحظة.'
  },
  feed: {
    search: 'تصفية الرسائل',
    sender: 'المرسل',
    all: 'الجميع',
    empty: 'لا رسائل',
    emptyHint: 'يبلّغ الوكلاء هنا أثناء عمل الموجة.',
    live: n => `${n} رسالة في العرض`
  },
  claims: {
    empty: 'لا عمل محجوز',
    emptyHint: 'يظهر الحجز عندما يتملك مسار عنصراً بشكل حصري.'
  },
  notes: {
    empty: 'لا ملاحظات بعد',
    emptyHint: 'ملاحظات اللوحة المشتركة تظهر هنا.'
  },
  foot: {
    head: seq => `تسلسل ${seq}`,
    updated: ago => `حُدّث قبل ${ago} ثانية`,
    status: status => String(status)
  },
  cmd: {
    toggle: 'السرب: إظهار أو إخفاء اللوحة',
    toggleKeywords: 'سرب وكلاء مسارات لوحة'
  }
}

// ── registration ───────────────────────────────────────────────────────────

export default {
  id: ID,
  name: 'Hermes Swarm',
  description:
    'The swarm of this session, above this session’s composer: agents, feed, claims and notes for the room this chat owns.',
  defaultEnabled: true,

  register(ctx) {
    ensureStyle(fn => ctx.onDispose(fn))

    ctx.i18n.register({ en: EN, ar: AR })

    // Rehydrate the panel's own memory; write it back on every change.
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

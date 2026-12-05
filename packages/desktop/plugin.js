/**
 * Hermes Swarm — desktop half.
 *
 * One native board, mounted three ways: a page at /swarm, a right pane docked
 * at 560 px, and a status-bar chip. Nothing is embedded and no frame is
 * created: the board is built from the plugin SDK's own controls and the
 * app's Tailwind tokens, so it reads like a first-party surface in every
 * theme.
 *
 * Data: ctx.rest('/state?viewer=<focused session>'), proxied by the Python
 * dashboard API (packages/plugin/dashboard/plugin_api.py) from the plugin's
 * loopback server. The viewer is the focused chat's session id, so a board
 * read is scoped to THIS session's room instead of whatever room happens to
 * be newest in the profile. Shape: docs/BOARD-API.md. /canvas is still served
 * for browser work; this file no longer uses it.
 *
 * Plain ESM, loaded uncompiled: jsx() calls, never JSX syntax, and only
 * @hermes/plugin-sdk, react and react/jsx-runtime resolve.
 */

import {
  Button,
  EmptyState,
  PANES_AREA,
  ROUTES_AREA,
  SIDEBAR_NAV_AREA,
  STATUSBAR_AREAS,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  SearchField,
  Separator,
  Skeleton,
  haptic,
  host,
  profileColor,
  useQuery,
  useValue
} from '@hermes/plugin-sdk'
import { useEffect, useMemo, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'hermes-swarm'
const ROUTE = '/swarm'
const POLL_MS = 2500
const CHIP_MS = 3000
const PAGE_SIZE = 40
// board_server.FEED_LIMIT — /state returns only the newest 200 messages, so
// "show older" cannot walk past that window however far the button is pressed.
const FEED_LIMIT = 200

const NO_ROOM = /no swarm room|no room in this session/i

// 11px information sits at secondary; quaternary (2.3:1 on the light theme)
// is reserved for rules and non-text chrome.
const PREVIEW = 'text-[0.6875rem] leading-[1.35] text-(--ui-text-secondary)'
const INFO = 'text-[0.625rem] text-(--ui-text-secondary)'
const MICRO = 'text-[0.64rem] font-semibold uppercase tracking-[0.12em] text-(--ui-text-secondary)'
const HAIRLINE = 'border-(--ui-stroke-secondary)'
const ROW_HOVER = 'hover:bg-(--ui-control-hover-background)'
// One focus treatment for every control here, and it is deliberately NOT the
// hover fill: an app-token outline still reads as "keyboard is here" when the
// pointer is nowhere near the row.
const FOCUS = 'focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-(--ui-accent)'

// ---------------------------------------------------------------------------
// Small readers. Every field is read defensively: a board from an older bus
// may carry a short row, and a missing field must never blank the surface.
// ---------------------------------------------------------------------------

const str = value => (value === null || value === undefined ? '' : String(value))
const num = value => {
  const n = Number(value)
  return Number.isFinite(n) ? n : 0
}
const tail = (value, n = 8) => {
  const text = str(value)
  return text.length > n ? text.slice(-n) : text
}
const has = value => str(value).trim().length > 0

function clock(value) {
  const text = str(value)
  if (/T\d\d:\d\d:\d\d/.test(text)) return text.slice(11, 19)
  const seconds = num(value)
  if (!seconds) return '—'
  const date = new Date(seconds > 1e12 ? seconds : seconds * 1000)
  return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
}

function ttl(value) {
  const seconds = Math.max(0, Math.round(num(value)))
  if (seconds <= 0) return 'expired'
  if (seconds < 60) return `${seconds}s`
  return `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, '0')}s`
}

/** Stable identity tint for a sender — the app's own, not a local hash. */
function senderColor(message) {
  return profileColor(str(message && message.sender))
}

const isLive = data => Boolean(data && data.ok !== false && data.swarm)

function isNoRoom(data) {
  return Boolean(data && data.ok === false && NO_ROOM.test(str(data.error)))
}

// ---------------------------------------------------------------------------
// Member state. `state` is the roster's own vocabulary
// (active | idle | sleeping | retired); `status` is the board's collapsed set
// (active | pending | done | departed) and arrives when `state` is missing.
// ---------------------------------------------------------------------------

const stateOf = member => str(member && (member.state || member.status)).toLowerCase()
const GONE = new Set(['done', 'departed', 'retired'])
const isGone = member => GONE.has(stateOf(member))
/** counts.members counts retired rows; a denominator for "active" must not. */
const living = members => members.filter(member => !isGone(member)).length
const working = members => members.filter(member => stateOf(member) === 'active').length

// ---------------------------------------------------------------------------
// One read, one cache entry. The page, the pane and the status-bar chip all
// mount this hook, so they share `[ID, 'state', viewer]`: one poll, one
// payload, and a session switch is a new entry rather than a new observer on
// somebody else's room.
// ---------------------------------------------------------------------------

function useViewer() {
  // Runtime id of the focused chat — the id the bus records as a room's
  // parent_session / a member's child_session.
  return str(useValue(host.state.focusedSessionId)).trim()
}

const stateUrl = viewer => (viewer ? `/state?viewer=${encodeURIComponent(viewer)}` : '/state')

function useBoard(ctx, interval, quiet = false) {
  const viewer = useViewer()
  const query = useQuery({
    queryKey: [ID, 'state', viewer],
    queryFn: () => ctx.rest(stateUrl(viewer)),
    refetchInterval: interval,
    // `quiet` is the reading state: no poll, and no window-focus/reconnect
    // refetch either — every one of them would re-slice the feed mid-read.
    refetchOnWindowFocus: !quiet,
    refetchOnReconnect: !quiet,
    retry: 0,
    staleTime: 1000
  })

  const live = isLive(query.data) ? query.data : null
  // A failed poll must not swap a board that is still on screen for an error,
  // and a board cached under another viewer must never survive a session
  // switch — that is exactly the cross-room leak this read is scoped to stop.
  //
  // A no-room answer is neither: it is this session's definitive state, so it
  // CLEARS the cache. Leaving the cached board up under an "offline" badge is
  // how a fresh chat kept showing a retired room's agents and notes.
  const noRoom = isNoRoom(query.data)
  const cached = useRef(null)
  if (live) cached.current = { viewer, board: live }
  else if (noRoom) cached.current = null
  const board = live || (cached.current && cached.current.viewer === viewer ? cached.current.board : null)
  // Either shape of failure — a transport error or an ok:false payload — means
  // the board on screen is the last one we could read, not the current one.
  const degraded =
    !noRoom && (Boolean(query.isError) || Boolean(query.data && query.data.ok === false))

  return { viewer, query, board, offline: Boolean(board) && degraded }
}

// ---------------------------------------------------------------------------
// Telemetry — the token economy of this room, from Hermes' own billable
// counters (session_model_usage) through the plugin API. Its own cache entry
// and a slower poll: these move once per API call, not once per message.
// ---------------------------------------------------------------------------

const telemetryUrl = viewer => `/telemetry?viewer=${encodeURIComponent(viewer)}`

function useTelemetry(ctx, viewer, interval = 8000) {
  const query = useQuery({
    queryKey: [ID, 'telemetry', viewer],
    queryFn: () => ctx.rest(telemetryUrl(viewer)),
    refetchInterval: interval,
    refetchOnWindowFocus: false,
    retry: 0,
    staleTime: 4000
  })
  const data = query.data
  return data && data.ok === true ? data : null
}

// 1.2M / 340k / 980 — read at a glance, never wider than five characters.
const compact = value => {
  const n = Number(value) || 0
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)}B`
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`
  if (n >= 1e3) return `${Math.round(n / 1e3)}k`
  return String(n)
}

const pct = value => `${Math.round((Number(value) || 0) * 100)}%`

function Stat({ label, value, title, tone = '' }) {
  return jsxs('span', {
    className: 'inline-flex items-baseline gap-1 whitespace-nowrap',
    title,
    children: [
      jsx('span', { className: MICRO, children: label }),
      jsx('span', { className: `tabular-nums font-mono text-[0.6875rem] ${tone || 'text-foreground'}`, children: value })
    ]
  })
}

function TelemetryStrip({ telemetry, dense = false }) {
  if (!telemetry || !telemetry.totals) return null
  const t = telemetry.totals
  const calls = Number(t.calls) || 0
  if (!calls) return null
  // The reference's two alerts, on the data we actually have: a cache that is
  // not earning its keep, and a lane that has burned a lot of context.
  const lowCache = t.cacheHitRate < 0.5 && t.proc > 100000
  return jsxs('div', {
    className: `flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b ${HAIRLINE} ${dense ? 'px-2.5 py-1' : 'px-4 py-1.5'}`,
    'aria-label': 'swarm telemetry',
    children: [
      jsx(Stat, { label: 'proc', value: compact(t.proc), title: `processed tokens (pure input + cached input + cache write + output)` }),
      jsx(Stat, { label: 'pure', value: compact(t.pure), title: 'uncached prompt input tokens' }),
      jsx(Stat, {
        label: 'cached',
        value: `${compact(t.cached)} · ${pct(t.cacheHitRate)}`,
        title: `prompt cache hits (${pct(t.cacheHitRate)} of input)`,
        tone: lowCache ? 'text-(--ui-warning)' : ''
      }),
      jsx(Stat, { label: 'out', value: compact(t.out), title: 'generated output tokens' }),
      jsx(Stat, { label: 'calls', value: compact(calls), title: 'billable API calls' }),
      Number(t.cost) > 0
        ? jsx(Stat, { label: 'cost', value: `$${Number(t.cost).toFixed(2)}`, title: 'estimated cost' })
        : null,
      lowCache ? jsx('span', { className: 'text-[0.64rem] font-semibold uppercase tracking-[0.12em] text-(--ui-warning)', children: 'low cache' }) : null,
      jsx('span', { className: 'flex-1' }),
      jsx('span', { className: INFO, title: telemetry.note, children: 'ctx: not exposed by Hermes' })
    ]
  })
}

// ---------------------------------------------------------------------------
// Primitives. Rows use the sidebar's own measurements: 1.625rem minimum
// height, 0.5rem vertical padding, a 0.875rem lead cell.
// ---------------------------------------------------------------------------

function Dot({ tone = '', color = null, className = '' }) {
  return jsx('span', {
    'aria-hidden': 'true',
    className: `size-1.5 shrink-0 rounded-full ${tone || (color ? '' : 'bg-(--ui-text-quaternary)')} ${className}`,
    style: color ? { backgroundColor: color } : undefined
  })
}

function Count({ children }) {
  return jsx('span', { className: `tabular-nums ${INFO}`, children })
}

function SectionHead({ label, count, className = '' }) {
  return jsxs('div', {
    className: `flex shrink-0 items-center gap-1.5 px-2 pb-1 pt-2 ${className}`,
    children: [jsx('span', { className: MICRO, children: label }), count === undefined ? null : jsx(Count, { children: count })]
  })
}

function KindChip({ kind }) {
  const label = str(kind).trim() || 'note'
  return jsx('span', {
    className: `shrink-0 rounded-[2px] border ${HAIRLINE} px-1 py-px text-[0.5625rem] font-medium uppercase tracking-[0.06em] text-(--ui-text-secondary)`,
    children: label
  })
}

function Placeholder({ children, className = '' }) {
  return jsx('p', {
    className: `px-2 py-1 text-[0.6875rem] leading-[1.35] text-(--ui-text-secondary) ${className}`,
    children
  })
}

// Every state carries a word, not just a tint: the dot is aria-hidden, so the
// word is the only status a screen reader — or a colour-blind reader — gets.
// Tones are app tokens (--ui-success / --ui-accent / the text ramp), never a
// raw hue, so they follow the theme and stay legible on the light palette.
const LIFECYCLE = {
  active: { dot: 'bg-(--ui-success)', word: 'active' },
  idle: { dot: 'bg-(--ui-text-quaternary)', word: 'idle' },
  sleeping: { dot: 'bg-(--ui-accent)', word: 'sleeping' },
  retired: { dot: 'bg-(--ui-text-quaternary)', word: 'retired' },
  // The bus's collapsed status set, used when a row has no `state`.
  pending: { dot: 'bg-(--ui-text-quaternary)', word: 'pending' },
  done: { dot: 'bg-(--ui-text-tertiary)', word: 'done' },
  departed: { dot: 'bg-(--ui-text-tertiary)', word: 'departed' }
}

function MemberRow({ member, tel, onOpen }) {
  const state = stateOf(member)
  const look = LIFECYCLE[state]
  const unread = num(member.unread)
  const session = str(member.session) || str(member.child)
  return jsxs('button', {
    type: 'button',
    onClick: onOpen,
    title: 'Open this lane\'s transcript',
    className: `flex w-full min-h-[1.625rem] items-center gap-1.5 px-2 py-0.5 text-left ${ROW_HOVER} ${FOCUS}`,
    children: [
      jsx(Dot, { tone: look ? look.dot : '' }),
      jsxs('span', {
        className: 'min-w-0 flex-1 truncate text-[0.6875rem] leading-[1.35] text-(--ui-text-secondary)',
        title: `${str(member.name) || str(member.role) || 'agent'}${member.kind ? ` · ${member.kind}` : ''}`,
        children: [
          str(member.name) || str(member.role) || 'agent',
          // The rank is context, not the headline: 'leaf' next to every name is noise.
          member.kind && member.kind !== (str(member.name) || str(member.role))
            ? jsx('span', { className: `ml-1 ${INFO}`, children: str(member.kind) })
            : null
        ]
      }),
      member.stalled
        ? jsx('span', {
            className: 'shrink-0 text-[0.625rem] font-semibold uppercase tracking-[0.12em] text-(--ui-warning)',
            title: `no tool, no post for ${num(member.quiet_s)}s`,
            children: 'stalled'
          })
        : null,
      jsx('span', { className: `shrink-0 ${INFO}`, children: look ? look.word : state || 'unknown' }),
      tel && Number(tel.proc) > 0
        ? jsx('span', {
            className: `shrink-0 font-mono tabular-nums ${INFO}`,
            title: `processed ${tel.proc} · out ${tel.out} · cache ${pct(tel.cacheHitRate)} · ${tel.calls} calls`,
            children: compact(tel.proc)
          })
        : null,
      unread > 0 ? jsx('span', { className: `shrink-0 tabular-nums ${INFO}`, children: unread }) : null,
      jsx('span', { className: `shrink-0 font-mono ${INFO}`, title: session, children: tail(session) })
    ]
  })
}

const transcriptUrl = (viewer, member, limit) =>
  `/transcript?viewer=${encodeURIComponent(viewer)}&member=${encodeURIComponent(member)}&limit=${limit}`

/**
 * One lane's real conversation: prompts, replies and tool calls as Hermes wrote
 * them into `state.db`. This is the thing a board of messages cannot show —
 * opening the agent and reading what it actually did.
 */
function LanePane({ ctx, session, member, viewer, onBack }) {
  const query = useQuery({
    queryKey: [ID, 'transcript', viewer, session],
    queryFn: () => ctx.rest(transcriptUrl(viewer, session, 60)),
    refetchInterval: 3000,
    refetchOnWindowFocus: false,
    retry: 0
  })
  const data = query.data && query.data.ok ? query.data : null
  const items = data ? data.items || [] : []
  const name = str(data && data.name) || str(member && member.name) || tail(session)
  const kind = str(data && data.kind) || str(member && member.kind)
  const model = str(data && data.model)

  return jsxs('div', { className: 'flex min-h-0 flex-1 flex-col', children: [
    jsxs('div', { className: `flex items-center gap-1.5 border-b px-2 py-1.5 ${HAIRLINE}`, children: [
      jsx('button', {
        type: 'button',
        className: `rounded px-1 text-[0.6875rem] text-(--ui-text-secondary) ${FOCUS}`,
        onClick: onBack,
        children: '← board'
      }),
      jsx('span', { className: 'min-w-0 truncate text-[0.75rem] font-semibold text-foreground', children: name }),
      kind ? jsx('span', { className: INFO, children: kind }) : null,
      model
        ? jsx('span', {
            className: `min-w-0 truncate ${INFO}`,
            title: `inherited from your subagent settings — the swarm never picks a model`,
            children: `via ${model}`
          })
        : null,
      jsx('span', { className: 'flex-1' }),
      jsx('span', { className: INFO, children: data ? `${items.length} events` : 'loading…' })
    ]}),
    jsx('div', {
      className: 'min-h-0 flex-1 overflow-y-auto px-2 py-1.5',
      children: !data
        ? jsx(EmptyState, { title: 'No transcript', description: str(query.error && query.error.message) || 'This lane has not written anything yet.' })
        : items.map(item =>
            jsxs('div', { className: `border-b py-1 ${HAIRLINE}`, children: [
              jsxs('div', { className: 'flex min-w-0 items-center gap-1.5', children: [
                jsx('span', {
                  className: `shrink-0 ${INFO}`,
                  children: item.role === 'assistant' ? 'agent' : item.role === 'tool' ? 'tool' : item.role
                }),
                item.tool ? jsx('span', { className: `min-w-0 truncate ${INFO}`, children: item.tool }) : null,
                jsx('span', { className: 'flex-1' }),
                jsx('span', { className: `shrink-0 tabular-nums ${INFO}`, children: clock(item.ts) })
              ]}),
              jsx('div', {
                className: 'mt-0.5 whitespace-pre-wrap break-words font-mono text-[0.6875rem] leading-[1.45] text-(--ui-text-secondary)',
                children: str(item.text) || '(empty)'
              })
            ]}, String(item.id))
          )
    })
  ]})
}

function ClaimRow({ claim }) {
  return jsxs('div', {
    className: `flex min-h-[1.625rem] items-start gap-1.5 px-2 py-1 ${ROW_HOVER}`,
    children: [
      jsx('span', {
        className: 'min-w-0 flex-1 truncate text-[0.6875rem] leading-[1.35] text-(--ui-text-secondary)',
        title: str(claim.item),
        children: str(claim.item) || 'unnamed item'
      }),
      jsx('span', { className: `shrink-0 tabular-nums ${INFO}`, children: ttl(claim.expires_in) })
    ]
  })
}

function NoteRow({ note }) {
  return jsxs('div', {
    className: `px-2 py-1 ${ROW_HOVER}`,
    children: [
      jsx('div', { className: `truncate font-mono ${INFO}`, children: str(note.key) || 'note' }),
      jsx('div', {
        className: 'line-clamp-2 text-[0.6875rem] leading-[1.35] text-(--ui-text-secondary)',
        children: str(note.preview)
      })
    ]
  })
}

// ---------------------------------------------------------------------------
// The feed row. Clicking it expands the body in place; there is no clipboard
// path anywhere on this surface.
// ---------------------------------------------------------------------------

function MessageRow({ message, viewer, expanded, onToggle }) {
  const seq = num(message.seq)
  const unread = seq > num(viewer.last_read) && str(message.sender_session) !== str(viewer.session)
  const subject = str(message.subject)
  const body = str(message.body)
  const to = str(message.to)
  const channel = str(message.channel)
  const preview = !subject && body ? body.replace(/\s+/g, ' ').slice(0, 140) : ''

  return jsxs('div', {
    'data-seq': seq,
    className: `border-b ${HAIRLINE}`,
    children: [
      jsxs('button', {
        type: 'button',
        'aria-expanded': expanded,
        'aria-label': `Message ${seq} from ${str(message.sender) || 'unknown sender'}`,
        onClick: onToggle,
        className: `flex w-full min-w-0 items-start gap-2 px-2.5 py-1.5 text-left ${ROW_HOVER} ${FOCUS}`,
        children: [
          jsx('span', { className: `w-7 shrink-0 pt-px text-right font-mono tabular-nums ${INFO}`, children: `#${seq}` }),
          jsx(Dot, { color: senderColor(message), className: 'mt-1.5' }),
          jsxs('span', {
            className: 'min-w-0 flex-1',
            children: [
              jsxs('span', {
                className: 'flex min-w-0 items-center gap-1.5',
                children: [
                  jsx(KindChip, { kind: message.kind }),
                  channel && channel !== 'main'
                    ? jsx('span', {
                        className: `shrink-0 rounded-full border px-1 ${HAIRLINE} ${INFO}`,
                        title: `channel #${channel}`,
                        children: `#${channel}`
                      })
                    : null,
                  jsx('span', {
                    className: 'min-w-0 truncate text-[0.6875rem] leading-[1.35] text-(--ui-text-secondary)',
                    children: str(message.sender) || 'unknown'
                  }),
                  to ? jsx('span', { className: `shrink-0 ${INFO}`, title: to, children: `→ ${tail(to)}` }) : null,
                  jsxs('span', {
                    className: 'ml-auto flex shrink-0 items-center gap-1',
                    children: [
                      jsx('span', { className: `tabular-nums ${INFO}`, children: clock(message.ts || message.created_at) }),
                      unread ? jsx(Dot, { tone: 'bg-(--ui-accent)' }) : null
                    ]
                  })
                ]
              }),
              subject
                ? jsx('span', { className: 'mt-0.5 block truncate text-[0.8125rem] leading-[1.35] text-foreground', children: subject })
                : null,
              preview ? jsx('span', { className: `mt-0.5 block truncate ${PREVIEW}`, children: preview }) : null
            ]
          })
        ]
      }),
      expanded
        ? jsx('div', {
            className: 'pb-2 pl-[3.375rem] pr-3',
            children: jsx('div', {
              className: 'whitespace-pre-wrap break-words text-xs leading-[1.5] text-(--ui-text-secondary)',
              children: body || 'This message has no body.'
            })
          })
        : null
    ]
  })
}

// ---------------------------------------------------------------------------
// The rail: agents, claims and notes — the board's side column.
// ---------------------------------------------------------------------------

function Rail({ board, dense, telemetry, onOpenLane }) {
  const members = Array.isArray(board && board.members) ? board.members : []
  const claims = Array.isArray(board && board.claims) ? board.claims : []
  const notes = Array.isArray(board && board.notes) ? board.notes : []
  // Per-member token economy, keyed the way the roster names a session.
  const telFor = {}
  if (telemetry && Array.isArray(telemetry.members)) {
    for (const entry of telemetry.members) if (entry.session) telFor[entry.session] = entry.telemetry
  }

  return jsxs('aside', {
    className: `${dense ? 'w-[10.75rem]' : 'w-[14rem]'} flex shrink-0 flex-col overflow-y-auto border-r ${HAIRLINE}`,
    children: [
      jsx(SectionHead, { label: 'agents', count: members.length }),
      members.length === 0
        ? jsx(Placeholder, { children: 'No agents yet' })
        : members.map((member, index) =>
            jsx(MemberRow, {
              member,
              tel: telFor[str(member.session) || str(member.child)],
              onOpen: () => onOpenLane && onOpenLane(str(member.session) || str(member.child))
            }, `${str(member.session) || str(member.child) || 'member'}:${index}`)
          ),
      jsx(Separator, { className: 'my-1' }),
      jsx(SectionHead, { label: 'claims', count: claims.length }),
      claims.length === 0
        ? jsx(Placeholder, { children: 'No work claimed' })
        : claims.map((claim, index) => jsx(ClaimRow, { claim }, str(claim.item) || `claim-${index}`)),
      jsx(Separator, { className: 'my-1' }),
      jsx(SectionHead, { label: 'notes', count: notes.length }),
      notes.length === 0
        ? jsx(Placeholder, { children: 'No notes yet' })
        : notes.map((note, index) => jsx(NoteRow, { note }, str(note.key) || `note-${index}`))
    ]
  })
}

// ---------------------------------------------------------------------------
// Feed toolbar: the two native filters and the shown count.
// ---------------------------------------------------------------------------

function FilterSelect({ label, value, onChange, options, width }) {
  return jsxs(Select, {
    value,
    onValueChange: onChange,
    children: [
      jsx(SelectTrigger, { size: 'xs', 'aria-label': label, className: width, children: jsx(SelectValue, {}) }),
      jsx(SelectContent, {
        children: options.map(option => jsx(SelectItem, { value: option.value, children: option.label }, option.value))
      })
    ]
  })
}

// ---------------------------------------------------------------------------
// Footer: head seq and the moment the payload was generated.
// ---------------------------------------------------------------------------

function Footer({ board }) {
  return jsxs('footer', {
    className: `flex shrink-0 flex-wrap items-center gap-x-1.5 border-t ${HAIRLINE} px-2.5 py-1 ${INFO}`,
    children: [
      jsx('span', { className: 'tabular-nums', children: board ? `head #${num(board.head_seq)}` : 'head —' }),
      jsx('span', { className: 'text-(--ui-text-quaternary)', children: '·' }),
      jsx('span', { className: 'tabular-nums', children: board ? `updated ${clock(board.generated_at)}` : 'last update —' }),
      jsx('span', {
        className: 'ml-auto tabular-nums',
        children: board ? `${num(board.counts && board.counts.messages)} messages` : 'no room in this session'
      })
    ]
  })
}

// ---------------------------------------------------------------------------
// The board itself. It always draws its chrome: header, rail, feed and footer
// exist even when there is no room, no agent and no message.
// ---------------------------------------------------------------------------

function Board({ ctx, dense = false }) {
  const [kind, setKind] = useState('all')
  const [member, setMember] = useState('all')
  const [q, setQ] = useState('')
  const [older, setOlder] = useState(PAGE_SIZE)
  const [expanded, setExpanded] = useState(null)
  // A `#42` jump is two steps: widen the window in this render, then centre the
  // row in the next one (the row does not exist until the feed has drawn it).
  const [jump, setJump] = useState(null)
  const [note, setNote] = useState('')
  // null = live. A number is a seq cutoff: the board as it stood then, which is
  // all a replay needs because every message carries its seq and its time.
  const [replayAt, setReplayAt] = useState(null)
  const [lane, setLane] = useState(null)
  const feedRef = useRef(null)

  // Reading a body is a still activity: a poll that re-slices the feed under
  // the reader is worse than a board that is a few seconds old. Polling is
  // paused for as long as a body is open and resumes the moment it closes.
  const paused = Boolean(expanded)
  const { viewer: focusedSession, query, board, offline } = useBoard(ctx, paused ? false : POLL_MS, paused)
  const telemetry = useTelemetry(ctx, focusedSession)

  // A session switch is a different room: drop the reading position with it,
  // and never leave the poll paused on a row that belongs to the old board.
  useEffect(() => {
    setExpanded(null)
    setOlder(PAGE_SIZE)
    setQ('')
    setJump(null)
    setNote('')
    setReplayAt(null)
    setLane(null)
  }, [focusedSession])

  // Filters narrow the feed, so an open body can belong to a row they hide.
  const changeKind = value => {
    setKind(value)
    setExpanded(null)
  }
  const changeMember = value => {
    setMember(value)
    setExpanded(null)
  }

  const data = query.data
  // A transient poll failure must not erase a board that is still on screen
  // (useBoard keeps it); the error surface is only for a board we never had.
  const failed = !board && (Boolean(query.isError) || Boolean(data && data.ok === false && !isNoRoom(data)))
  const loading = query.isLoading && !data

  const members = Array.isArray(board && board.members) ? board.members : []
  const messages = Array.isArray(board && board.messages) ? board.messages : []
  const viewer = (board && board.viewer) || {}
  const swarmId = str(board && board.swarm && board.swarm.id)
  const messageKey = message => `${swarmId}:${num(message.seq)}`

  const kinds = useMemo(() => {
    const seen = new Set()
    for (const message of messages) if (has(message.kind)) seen.add(str(message.kind))
    return [{ value: 'all', label: 'all kinds' }, ...Array.from(seen).sort().map(value => ({ value, label: value }))]
  }, [messages])

  const senders = useMemo(() => {
    const seen = new Set()
    const rows = []
    for (const entry of members) {
      // An empty value would give SelectItem a value it cannot represent and
      // two members with no session would collide on one key.
      const session = str(entry.session).trim()
      if (!session || seen.has(session)) continue
      seen.add(session)
      rows.push({ value: session, label: `${str(entry.role) || 'agent'} ${tail(session)}` })
    }
    return [{ value: 'all', label: 'all senders' }, ...rows]
  }, [members])

  const memberValue = senders.some(option => option.value === member) ? member : 'all'

  const head = num(board && board.status && board.status.head_seq) || (messages.length ? num(messages[messages.length - 1].seq) : 0)
  const inView = replayAt === null ? messages : messages.filter(message => num(message.seq) <= replayAt)
  const needle = q.trim().toLowerCase()
  const filtered = inView.filter(message => {
    if (kind !== 'all' && str(message.kind) !== kind) return false
    if (memberValue !== 'all' && str(message.sender_session) !== memberValue) return false
    if (needle) {
      // The same haystack the canvas searches, so `finding` or a file path both
      // hit: seq, sender, kind, subject, body, addressee.
      const hay = [message.seq, message.sender, message.kind, message.subject, message.body, message.to]
        .map(str)
        .join(' ')
        .toLowerCase()
      if (!hay.includes(needle)) return false
    }
    return true
  })
  const shown = filtered.slice(-older).reverse()
  const olderCount = Math.max(0, filtered.length - older)
  // /state hands back the newest FEED_LIMIT rows and counts.messages counts
  // every row the room ever had. Past the limit "show older" has nothing left
  // to fetch, so it says so instead of silently doing nothing.
  const total = num(board && board.counts && board.counts.messages)
  const windowed = messages.length >= FEED_LIMIT && total > messages.length
  const closed = Boolean(board && board.status && board.status.closed)
  const threads = (board && board.status && board.status.threads) || { items: [] }
  const stalled = (board && board.status && board.status.stalled) || []

  // `#42` (or a bare 42) is a jump, not a filter: the row may sit outside the
  // kind/sender/text filters, so all three clear and the window grows to cover
  // it. A seq the feed no longer carries says so instead of doing nothing.
  function goTo(raw) {
    const match = /^#?(\d+)$/.exec(str(raw).trim())
    if (!match) return false
    const seq = num(match[1])
    if (!messages.some(message => num(message.seq) === seq)) {
      setNote(`#${seq} is not in the newest ${messages.length} messages the board carries`)
      return true
    }
    setQ('')
    setKind('all')
    setMember('all')
    setOlder(Math.max(older, messages.length))
    setExpanded(`${swarmId}:${seq}`)
    setJump(seq)
    setNote('')
    return true
  }

  // Centre a jumped-to row once the feed has drawn it; if the payload no longer
  // carries that seq, stop waiting and say so.
  useEffect(() => {
    if (jump === null || !board) return
    const host = feedRef.current
    const row = host && host.querySelector(`[data-seq="${jump}"]`)
    if (row) {
      row.scrollIntoView({ block: 'center' })
      setJump(null)
      return
    }
    if (!messages.some(message => num(message.seq) === jump)) {
      setNote(`#${jump} is no longer in the board's window`)
      setJump(null)
    }
  }, [jump, board, older, messages])

  const subtitle = board
    ? `${str(board.swarm.short)} · ${working(members)}/${living(members)} active${closed ? ' · closed' : ''}${stalled.length ? ` · ${stalled.length} stalled` : ''}${paused ? ' · paused' : ''}${offline ? ' · offline' : ''}`
    : failed
      ? 'board unavailable'
      : loading
        ? 'reading the board…'
        : 'no room in this session'

  const header = jsxs('header', {
    className: `flex shrink-0 items-center gap-2 border-b ${HAIRLINE} ${dense ? 'h-8 px-2.5' : 'h-11 px-4'}`,
    children: [
      jsx('span', { className: `${dense ? 'text-[0.8125rem]' : 'text-sm'} font-medium text-foreground`, children: 'swarm' }),
      jsx('span', { className: 'min-w-0 truncate text-[0.6875rem] leading-[1.35] text-(--ui-text-secondary)', children: subtitle }),
      jsx('span', { className: 'flex-1' }),
      board && head > 0 && !dense
        ? jsxs('span', {
            className: 'flex shrink-0 items-center gap-1',
            children: [
              jsx('button', {
                type: 'button',
                className: `rounded px-1 text-[0.625rem] font-semibold uppercase tracking-[0.12em] ${FOCUS} ${
                  replayAt === null ? 'text-(--ui-text-secondary)' : 'text-(--ui-accent)'
                }`,
                title: replayAt === null ? 'Replay the board from a point in time' : 'Back to live',
                onClick: () => setReplayAt(replayAt === null ? head : null),
                children: replayAt === null ? 'replay' : 'live'
              }),
              replayAt === null
                ? null
                : jsxs('span', {
                    className: 'flex items-center gap-1',
                    children: [
                      jsx('input', {
                        type: 'range',
                        min: 1,
                        max: Math.max(1, head),
                        value: replayAt,
                        'aria-label': 'Replay position',
                        className: 'h-1 w-24 accent-(--ui-accent)',
                        onChange: event => setReplayAt(Math.max(1, num(event.target.value)))
                      }),
                      jsx('span', {
                        className: `tabular-nums ${INFO}`,
                        children: `#${replayAt}/${head}`
                      })
                    ]
                  })
            ]
          })
        : null,
      board && num(viewer.unread) > 0
        ? jsxs('span', {
            className: 'flex shrink-0 items-center gap-1 text-[0.6875rem] text-(--ui-text-secondary)',
            children: [jsx(Dot, { tone: 'bg-(--ui-accent)' }), `${num(viewer.unread)} unread`]
          })
        : null
    ]
  })

  if (lane) {
    const member = members.find(m => (str(m.session) || str(m.child)) === lane) || null
    return jsx(LanePane, { ctx, session: lane, member, viewer, onBack: () => setLane(null) })
  }

  let body

  if (failed) {
    body = jsxs('div', {
      className: 'flex min-h-0 flex-1 flex-col',
      children: [
        jsxs('div', {
          className: 'flex flex-1 flex-col items-center justify-center gap-3 p-4',
          children: [
            jsx(EmptyState, {
              title: 'Swarm board unavailable',
              description:
                'The plugin could not read its board server. Enable the swarm plugin’s board_server option, open a new chat, then try again.'
            }),
            jsx(Button, { size: 'xs', variant: 'secondary', onClick: () => query.refetch(), children: 'Try again' })
          ]
        }),
        jsx(Footer, { board: null })
      ]
    })
  } else {
    body = jsxs('div', {
      className: 'flex min-h-0 flex-1',
      children: [
        jsx(Rail, { board, dense, telemetry, onOpenLane: setLane }),
        jsxs('div', {
          className: 'flex min-w-0 flex-1 flex-col',
          children: [
            jsxs('div', {
              className: `flex shrink-0 flex-wrap items-center gap-1.5 border-b ${HAIRLINE} px-2.5 py-1.5`,
              children: [
                jsx(SearchField, {
                  'aria-label': 'Search the board, or type #42 to jump to a message',
                  placeholder: dense ? 'search or #42' : 'search, or #42 to jump',
                  value: q,
                  className: dense ? 'h-6 w-[8rem]' : 'h-7 w-[14rem]',
                  onChange: value => {
                    setQ(value)
                    setOlder(PAGE_SIZE)
                    setExpanded(null)
                    setNote('')
                  },
                  onKeyDown: event => {
                    if (event.key === 'Enter' && goTo(q)) event.preventDefault()
                  }
                }),
                jsx(FilterSelect, {
                  label: 'Filter by message kind',
                  value: kind,
                  onChange: changeKind,
                  options: kinds,
                  width: dense ? 'w-[6.5rem]' : 'w-[8rem]'
                }),
                jsx(FilterSelect, {
                  label: 'Filter by sender',
                  value: memberValue,
                  onChange: changeMember,
                  options: senders,
                  width: dense ? 'w-[7.5rem]' : 'w-[9rem]'
                }),
                jsx('span', { className: 'flex-1' }),
                note
                  ? jsx('span', {
                      className: `min-w-0 truncate ${INFO} text-(--ui-warning)`,
                      title: note,
                      children: note
                    })
                  : null,
                jsx('span', {
                  className: `shrink-0 tabular-nums ${INFO}`,
                  children: board ? `${shown.length} of ${filtered.length}` : '0 messages'
                })
              ]
            }),
            threads.items && threads.items.length
              ? jsx('div', {
                  className: `flex flex-wrap items-center gap-1 border-b px-2 ${HAIRLINE} ${dense ? 'py-1' : 'py-1.5'}`,
                  'aria-label': 'Plan threads',
                  children: threads.items.slice(0, 8).map(thread =>
                    jsxs('span', {
                      key: thread.id,
                      title: `${thread.title || thread.id} · ${thread.owner || 'unowned'} · ${thread.state}`,
                      className: `inline-flex items-center gap-1 rounded-full border px-1.5 py-0.5 ${HAIRLINE}`,
                      children: [
                        jsx('span', {
                          className: `size-1.5 shrink-0 rounded-full ${
                            thread.state === 'done'
                              ? 'bg-(--ui-success)'
                              : thread.state === 'blocked'
                                ? 'bg-(--ui-warning)'
                                : thread.state === 'active'
                                  ? 'bg-(--ui-accent)'
                                  : 'bg-(--ui-text-tertiary)'
                          }`
                        }),
                        jsx('span', {
                          className: `max-w-[9rem] truncate ${INFO}`,
                          children: thread.title || thread.id
                        })
                      ]
                    }, thread.id)
                  )
                })
              : null,
            jsxs('div', {
              ref: feedRef,
              className: 'min-h-0 flex-1 overflow-y-auto',
              children: [
                olderCount > 0
                  ? jsx('button', {
                      type: 'button',
                      onClick: () => setOlder(value => value + PAGE_SIZE),
                      className: `w-full border-b ${HAIRLINE} px-2.5 py-1 text-left text-[0.6875rem] text-(--ui-text-secondary) ${ROW_HOVER} hover:text-foreground ${FOCUS}`,
                      children: `show older (${olderCount})`
                    })
                  : windowed
                    ? jsx('button', {
                        type: 'button',
                        disabled: true,
                        title: `the board feed carries its newest ${FEED_LIMIT} messages`,
                        className: `w-full cursor-not-allowed border-b ${HAIRLINE} px-2.5 py-1 text-left text-[0.6875rem] text-(--ui-text-secondary)`,
                        children: `newest ${messages.length} of ${total} · older messages are on the board page`
                      })
                    : null,
                loading
                  ? jsxs('div', {
                      className: 'flex flex-col gap-2 px-2.5 py-3',
                      children: [
                        jsx(Skeleton, { className: 'h-2.5 w-3/4' }),
                        jsx(Skeleton, { className: 'h-2.5 w-1/2' }),
                        jsx(Skeleton, { className: 'h-2.5 w-2/3' })
                      ]
                    })
                  : shown.length > 0
                    ? shown.map(message => {
                        const id = messageKey(message)
                        return jsx(
                          MessageRow,
                          {
                            message,
                            viewer,
                            expanded: expanded === id,
                            onToggle: () => setExpanded(value => (value === id ? null : id))
                          },
                          id
                        )
                      })
                    : jsxs('div', {
                        className: 'px-2.5 py-6',
                        children: [
                          jsx('p', {
                            className: 'text-[0.6875rem] leading-[1.5] text-(--ui-text-secondary)',
                            children:
                              messages.length > 0
                                ? 'No messages match this search and these filters'
                                : 'Messages appear here when the coordinator and specialists start mailing'
                          }),
                          messages.length === 0
                            ? jsxs('p', {
                                className: `mt-2 flex items-center gap-1.5 ${INFO}`,
                                children: [
                                  jsx('span', { className: 'size-1 rounded-full bg-(--ui-text-tertiary)' }),
                                  'ask the primary agent to run a wave'
                                ]
                              })
                            : null
                        ]
                      })
              ]
            }),
            jsx(Footer, { board })
          ]
        })
      ]
    })
  }

  return jsxs('section', {
    'aria-label': 'Swarm board',
    className: 'flex h-full min-h-0 flex-col text-foreground',
    children: [header, jsx(TelemetryStrip, { telemetry, dense }), body]
  })
}

// ---------------------------------------------------------------------------
// Status-bar chip — the same read, one component smaller. It mounts the same
// hook as the page, so it shares one cache entry (and one poll) with the board
// instead of opening a third observer on its own key.
// ---------------------------------------------------------------------------

function Chip({ ctx }) {
  const { query, board, offline } = useBoard(ctx, CHIP_MS)

  const data = query.data
  const members = Array.isArray(board && board.members) ? board.members : []
  const off = !board && (Boolean(query.isError) || Boolean(data && data.ok === false && !isNoRoom(data)))
  const active = working(members)
  const unread = num(board && board.viewer && board.viewer.unread)
  const label = off ? 'swarm off' : !board ? 'swarm idle' : active > 0 ? `${active} working` : 'swarm idle'
  const detail = off
    ? 'no swarm state, or the board server is not running'
    : board
      ? `swarm ${str(board.swarm.short)} · ${active}/${living(members)} active · ${unread} unread${offline ? ' · offline' : ''}`
      : 'no room in this session'

  return jsxs('button', {
    type: 'button',
    title: detail,
    'aria-label': `Swarm: ${detail}`,
    className: `inline-flex h-full items-center gap-1 px-1.5 text-[0.6875rem] text-(--ui-text-tertiary) hover:text-foreground ${FOCUS}`,
    onClick: () => {
      haptic('tap')
      if (typeof host.navigate === 'function') host.navigate(ROUTE)
    },
    children: [
      jsx(Dot, {
        tone: off
          ? 'bg-(--ui-text-quaternary)'
          : active > 0
            ? 'bg-(--ui-success)'
            : unread > 0
              ? 'bg-(--ui-accent)'
              : 'bg-(--ui-text-quaternary)'
      }),
      jsx('span', { children: unread > 0 && board ? `${label} · ${unread}` : label })
    ]
  })
}

export default {
  id: ID,
  name: 'Swarm',
  defaultEnabled: true,
  register(ctx) {
    ctx.registerMany([
      {
        id: 'page',
        area: ROUTES_AREA,
        data: { path: ROUTE },
        render: () => jsx(Board, { ctx })
      },
      {
        id: 'nav',
        area: SIDEBAR_NAV_AREA,
        data: { path: ROUTE, label: 'Swarm', codicon: 'organization' }
      },
      {
        id: 'pane',
        area: PANES_AREA,
        title: 'swarm',
        data: {
          placement: 'right',
          dock: { pane: 'workspace', pos: 'right' },
          width: '560px',
          minWidth: '360px'
        },
        render: () => jsx(Board, { ctx, dense: true })
      },
      {
        id: 'chip',
        area: STATUSBAR_AREAS.right,
        order: 142,
        render: () => jsx(Chip, { ctx })
      }
    ])
  }
}

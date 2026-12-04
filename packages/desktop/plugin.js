/**
 * Hermes Swarm — desktop half.
 *
 * One native board, mounted three ways: a page at /swarm, a right pane docked
 * at 560 px, and a status-bar chip. Nothing is embedded and no frame is
 * created: the board is built from the plugin SDK's own controls and the
 * app's Tailwind tokens, so it reads like a first-party surface in every
 * theme.
 *
 * Data: ctx.rest('/state'), proxied by the Python dashboard API
 * (packages/plugin/dashboard/plugin_api.py) from the plugin's loopback server.
 * Shape: docs/BOARD-API.md. /canvas is still served for browser work; this
 * file no longer uses it.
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
  Separator,
  Skeleton,
  haptic,
  host,
  useQuery
} from '@hermes/plugin-sdk'
import { useMemo, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'hermes-swarm'
const ROUTE = '/swarm'
const POLL_MS = 2500
const CHIP_MS = 3000
const PAGE_SIZE = 40

const COORDINATOR_HUE = 46
const PRIMARY_HUE = 210
const OTHER_HUES = [262, 172, 12, 205, 330, 152, 266, 24]

const NO_ROOM = /no swarm room|no room in this session/i

const MUTED = 'text-[0.6875rem] text-(--ui-text-tertiary)'
const QUATERNARY = 'text-[0.625rem] text-(--ui-text-quaternary)'
const MICRO = 'text-[0.64rem] font-semibold uppercase tracking-[0.12em] text-(--ui-text-quaternary)'
const HAIRLINE = 'border-(--ui-stroke-secondary)'
const ROW_HOVER = 'hover:bg-(--ui-control-hover-background)'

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

/** Coordinator gold, primary blue, everyone else a stable hash of the name. */
function hueOf(message) {
  const role = str(message && (message.sender_role || message.role)).toLowerCase()
  if (role === 'coordinator' || role === 'parent') return COORDINATOR_HUE
  if (role === 'primary' || role === 'main') return PRIMARY_HUE
  let hash = 0
  for (const char of str(message && message.sender)) hash = (hash * 31 + char.charCodeAt(0)) >>> 0
  return OTHER_HUES[hash % OTHER_HUES.length]
}

const isLive = data => Boolean(data && data.ok !== false && data.swarm)

function isNoRoom(data) {
  return Boolean(data && data.ok === false && NO_ROOM.test(str(data.error)))
}

// ---------------------------------------------------------------------------
// Primitives. Rows use the sidebar's own measurements: 1.625rem minimum
// height, 0.5rem vertical padding, a 0.875rem lead cell.
// ---------------------------------------------------------------------------

function Dot({ hue, className = '' }) {
  return jsx('span', {
    'aria-hidden': 'true',
    className: `size-1.5 shrink-0 rounded-full ${hue ? '' : 'bg-(--ui-text-quaternary)'} ${className}`,
    style: hue ? { backgroundColor: `hsl(${hue} 62% 52%)` } : undefined
  })
}

function Count({ children }) {
  return jsx('span', { className: `tabular-nums ${QUATERNARY}`, children })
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
    className: `shrink-0 rounded-[2px] border ${HAIRLINE} px-1 py-px text-[0.5625rem] font-medium uppercase tracking-[0.06em] text-(--ui-text-tertiary)`,
    children: label
  })
}

function Placeholder({ children, className = '' }) {
  return jsx('p', {
    className: `px-2 py-1 text-[0.6875rem] leading-[1.35] text-(--ui-text-quaternary) ${className}`,
    children
  })
}

const LIFECYCLE = { active: [152, ''], idle: [46, 'idle'], sleeping: [220, 'sleeping'], retired: [0, 'retired'] }

function MemberRow({ member }) {
  const state = str(member.state || member.status || '').toLowerCase()
  const [hue = null, tag = ''] = LIFECYCLE[state] || []
  const active = state === 'active'
  const unread = num(member.unread)
  return jsxs('div', {
    className: `flex min-h-[1.625rem] items-center gap-1.5 px-2 py-0.5 ${ROW_HOVER}`,
    children: [
      jsx(Dot, { hue }),
      jsx('span', {
        className: `min-w-0 flex-1 truncate text-[0.6875rem] leading-[1.35] ${active ? 'text-(--ui-text-secondary)' : 'text-(--ui-text-tertiary)'}`,
        children: str(member.role) || 'agent'
      }),
      tag ? jsx('span', { className: `shrink-0 text-[0.625rem] ${QUATERNARY}`, children: tag }) : null,
      unread > 0 ? jsx('span', { className: 'shrink-0 tabular-nums text-[0.625rem] text-(--ui-text-secondary)', children: unread }) : null,
      jsx('span', { className: `shrink-0 font-mono ${QUATERNARY}`, children: tail(member.child || member.session, 6) })
    ]
  })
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
      jsx('span', { className: `shrink-0 tabular-nums ${QUATERNARY}`, children: ttl(claim.expires_in) })
    ]
  })
}

function NoteRow({ note }) {
  return jsxs('div', {
    className: `px-2 py-1 ${ROW_HOVER}`,
    children: [
      jsx('div', { className: 'truncate font-mono text-[0.625rem] text-(--ui-text-tertiary)', children: str(note.key) || 'note' }),
      jsx('div', { className: 'line-clamp-2 text-[0.6875rem] leading-[1.35] text-(--ui-text-quaternary)', children: str(note.preview) })
    ]
  })
}

// ---------------------------------------------------------------------------
// The feed row. Clicking it expands the body in place; there is no clipboard
// path anywhere on this surface.
// ---------------------------------------------------------------------------

function MessageRow({ message, viewer, expanded, onToggle }) {
  const hue = hueOf(message)
  const seq = num(message.seq)
  const unread = seq > num(viewer.last_read) && str(message.sender_session) !== str(viewer.session)
  const subject = str(message.subject)
  const body = str(message.body)
  const to = str(message.to)
  const preview = !subject && body ? body.replace(/\s+/g, ' ').slice(0, 140) : ''

  return jsxs('div', {
    className: `border-b ${HAIRLINE}`,
    children: [
      jsxs('button', {
        type: 'button',
        'aria-expanded': expanded,
        'aria-label': `Message ${seq} from ${str(message.sender) || 'unknown sender'}`,
        onClick: onToggle,
        className: `flex w-full min-w-0 items-start gap-2 px-2.5 py-1.5 text-left ${ROW_HOVER} focus-visible:bg-(--ui-control-hover-background) focus-visible:outline-hidden`,
        children: [
          jsx('span', { className: `w-7 shrink-0 pt-px text-right font-mono tabular-nums ${QUATERNARY}`, children: `#${seq}` }),
          jsx(Dot, { hue, className: 'mt-1.5' }),
          jsxs('span', {
            className: 'min-w-0 flex-1',
            children: [
              jsxs('span', {
                className: 'flex min-w-0 items-center gap-1.5',
                children: [
                  jsx(KindChip, { kind: message.kind }),
                  jsx('span', {
                    className: 'min-w-0 truncate text-[0.6875rem] leading-[1.35] text-(--ui-text-secondary)',
                    children: str(message.sender) || 'unknown'
                  }),
                  to ? jsx('span', { className: `shrink-0 ${QUATERNARY}`, children: `→ ${tail(to, 6)}` }) : null,
                  jsxs('span', {
                    className: 'ml-auto flex shrink-0 items-center gap-1',
                    children: [
                      jsx('span', { className: `tabular-nums ${QUATERNARY}`, children: clock(message.ts || message.created_at) }),
                      unread ? jsx(Dot, { hue: COORDINATOR_HUE }) : null
                    ]
                  })
                ]
              }),
              subject
                ? jsx('span', { className: 'mt-0.5 block truncate text-[0.8125rem] leading-[1.35] text-foreground', children: subject })
                : null,
              preview ? jsx('span', { className: `mt-0.5 block truncate ${MUTED}`, children: preview }) : null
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

function Rail({ board, dense }) {
  const members = Array.isArray(board && board.members) ? board.members : []
  const claims = Array.isArray(board && board.claims) ? board.claims : []
  const notes = Array.isArray(board && board.notes) ? board.notes : []

  return jsxs('aside', {
    className: `${dense ? 'w-[10.75rem]' : 'w-[14rem]'} flex shrink-0 flex-col overflow-y-auto border-r ${HAIRLINE}`,
    children: [
      jsx(SectionHead, { label: 'agents', count: members.length }),
      members.length === 0
        ? jsx(Placeholder, { children: 'No agents yet' })
        : members.map(member => jsx(MemberRow, { member }, str(member.session) || str(member.child))),
      jsx(Separator, { className: 'my-1' }),
      jsx(SectionHead, { label: 'claims', count: claims.length }),
      claims.length === 0
        ? jsx(Placeholder, { children: 'No work claimed' })
        : claims.map((claim, index) => jsx(ClaimRow, { claim }, `${str(claim.item)}:${index}`)),
      jsx(Separator, { className: 'my-1' }),
      jsx(SectionHead, { label: 'notes', count: notes.length }),
      notes.length === 0
        ? jsx(Placeholder, { children: 'No notes yet' })
        : notes.map((note, index) => jsx(NoteRow, { note }, `${str(note.key)}:${index}`))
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
    className: `flex shrink-0 flex-wrap items-center gap-x-1.5 border-t ${HAIRLINE} px-2.5 py-1 text-[0.625rem] text-(--ui-text-quaternary)`,
    children: [
      jsx('span', { className: 'tabular-nums', children: board ? `head #${num(board.head_seq)}` : 'head —' }),
      jsx('span', { children: '·' }),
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
  const query = useQuery({
    queryKey: [ID, 'state'],
    queryFn: () => ctx.rest('/state'),
    refetchInterval: POLL_MS,
    retry: 0,
    staleTime: 1000
  })

  const [kind, setKind] = useState('all')
  const [member, setMember] = useState('all')
  const [older, setOlder] = useState(PAGE_SIZE)
  const [expanded, setExpanded] = useState(null)

  const data = query.data
  const board = isLive(data) ? data : null
  // A transient poll failure must not erase a board that is still on screen;
  // the error surface is only for a board we never had.
  const failed = !board && (Boolean(query.isError) || Boolean(data && data.ok === false && !isNoRoom(data)))
  const loading = query.isLoading && !data

  const members = Array.isArray(board && board.members) ? board.members : []
  const messages = Array.isArray(board && board.messages) ? board.messages : []
  const viewer = (board && board.viewer) || {}

  const kinds = useMemo(() => {
    const seen = new Set()
    for (const message of messages) if (has(message.kind)) seen.add(str(message.kind))
    return [{ value: 'all', label: 'all kinds' }, ...Array.from(seen).sort().map(value => ({ value, label: value }))]
  }, [messages])

  const senders = useMemo(
    () => [
      { value: 'all', label: 'all senders' },
      ...members.map(entry => ({
        value: str(entry.session),
        label: `${str(entry.role) || 'agent'} ${tail(entry.child || entry.session, 4)}`
      }))
    ],
    [members]
  )

  const memberValue = senders.some(option => option.value === member) ? member : 'all'

  const filtered = messages.filter(message => {
    if (kind !== 'all' && str(message.kind) !== kind) return false
    if (memberValue !== 'all' && str(message.sender_session) !== memberValue) return false
    return true
  })
  const shown = filtered.slice(-older).reverse()
  const olderCount = Math.max(0, filtered.length - older)

  const subtitle = board
    ? `${str(board.swarm.short)} · ${num(board.counts && board.counts.active)}/${num(board.counts && board.counts.members)} active`
    : failed
      ? 'board unavailable'
      : loading
        ? 'reading the board…'
        : 'no room in this session'

  const header = jsxs('header', {
    className: `flex shrink-0 items-center gap-2 border-b ${HAIRLINE} ${dense ? 'h-8 px-2.5' : 'h-11 px-4'}`,
    children: [
      jsx('span', { className: `${dense ? 'text-[0.8125rem]' : 'text-sm'} font-medium text-foreground`, children: 'swarm' }),
      jsx('span', { className: 'min-w-0 truncate text-[0.6875rem] leading-[1.35] text-(--ui-text-tertiary)', children: subtitle }),
      jsx('span', { className: 'flex-1' }),
      board && num(viewer.unread) > 0
        ? jsxs('span', {
            className: 'flex shrink-0 items-center gap-1 text-[0.6875rem] text-(--ui-text-secondary)',
            children: [jsx(Dot, { hue: COORDINATOR_HUE }), `${num(viewer.unread)} unread`]
          })
        : null
    ]
  })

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
        jsx(Rail, { board, dense }),
        jsxs('div', {
          className: 'flex min-w-0 flex-1 flex-col',
          children: [
            jsxs('div', {
              className: `flex shrink-0 flex-wrap items-center gap-1.5 border-b ${HAIRLINE} px-2.5 py-1.5`,
              children: [
                jsx(FilterSelect, {
                  label: 'Filter by message kind',
                  value: kind,
                  onChange: setKind,
                  options: kinds,
                  width: dense ? 'w-[6.5rem]' : 'w-[8rem]'
                }),
                jsx(FilterSelect, {
                  label: 'Filter by sender',
                  value: memberValue,
                  onChange: setMember,
                  options: senders,
                  width: dense ? 'w-[7.5rem]' : 'w-[9rem]'
                }),
                jsx('span', { className: 'flex-1' }),
                jsx('span', {
                  className: `tabular-nums ${QUATERNARY}`,
                  children: board ? `${shown.length} of ${filtered.length}` : '0 messages'
                })
              ]
            }),
            jsxs('div', {
              className: 'min-h-0 flex-1 overflow-y-auto',
              children: [
                olderCount > 0
                  ? jsx('button', {
                      type: 'button',
                      onClick: () => setOlder(value => value + PAGE_SIZE),
                      className: `w-full border-b ${HAIRLINE} px-2.5 py-1 text-left text-[0.6875rem] text-(--ui-text-tertiary) ${ROW_HOVER} hover:text-foreground`,
                      children: `show older (${olderCount})`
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
                    ? shown.map(message =>
                        jsx(
                          MessageRow,
                          {
                            message,
                            viewer,
                            expanded: expanded === message.seq,
                            onToggle: () => setExpanded(value => (value === message.seq ? null : message.seq))
                          },
                          `${str(message.seq)}:${str(message.sender_session)}`
                        )
                      )
                    : jsxs('div', {
                        className: 'px-2.5 py-6',
                        children: [
                          jsx('p', {
                            className: 'text-[0.6875rem] leading-[1.5] text-(--ui-text-tertiary)',
                            children:
                              messages.length > 0
                                ? 'No messages match these filters'
                                : 'Messages appear here when the coordinator and specialists start mailing'
                          }),
                          messages.length === 0
                            ? jsxs('p', {
                                className:
                                  'mt-2 flex items-center gap-1.5 text-[0.625rem] leading-[1.35] text-(--ui-text-quaternary)',
                                children: [
                                  jsx('span', { className: 'size-1 rounded-full bg-(--ui-text-quaternary)' }),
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
    children: [header, body]
  })
}

// ---------------------------------------------------------------------------
// Status-bar chip — a third, smaller reading of the same state.
// ---------------------------------------------------------------------------

function Chip({ ctx }) {
  const query = useQuery({
    queryKey: [ID, 'state', 'chip'],
    queryFn: () => ctx.rest('/state'),
    refetchInterval: CHIP_MS,
    retry: 0
  })

  const data = query.data
  const board = isLive(data) ? data : null
  const off = !board && (Boolean(query.isError) || Boolean(data && data.ok === false && !isNoRoom(data)))
  const active = num(board && board.counts && board.counts.active)
  const unread = num(board && board.viewer && board.viewer.unread)
  const label = off ? 'swarm off' : !board ? 'swarm idle' : active > 0 ? `${active} working` : 'swarm idle'
  const detail = off
    ? 'no swarm state, or the board server is not running'
    : board
      ? `swarm ${str(board.swarm.short)} · ${active}/${num(board.counts && board.counts.members)} active · ${unread} unread`
      : 'no room in this session'

  return jsxs('button', {
    type: 'button',
    title: detail,
    'aria-label': `Swarm: ${detail}`,
    className: 'inline-flex h-full items-center gap-1 px-1.5 text-[0.6875rem] text-(--ui-text-tertiary) hover:text-foreground',
    onClick: () => {
      haptic('tap')
      if (typeof host.navigate === 'function') host.navigate(ROUTE)
    },
    children: [
      jsx(Dot, { hue: off ? null : active > 0 ? 152 : unread > 0 ? COORDINATOR_HUE : null }),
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

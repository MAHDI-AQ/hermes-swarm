/**
 * Hermes Swarm — desktop half.
 *
 * Three embeddings of one local page: a page at /swarm, a pane docked on the
 * right at 560 px, and a status-bar chip. The page itself is served by the
 * Python plugin's loopback board server (127.0.0.1, random port) and is
 * embedded through SandboxedFrame — opaque origin, scripts only, no app
 * privileges and no clipboard.
 *
 * This file is plain ESM loaded uncompiled: jsx() calls, never JSX syntax.
 * It imports @hermes/plugin-sdk, react and react/jsx-runtime only.
 *
 * ctx.rest('/canvas') → { ok, url, port } from the Python dashboard API; that
 * API reads the board server's published port file, so no port is guessed here.
 */

import {
  Button,
  EmptyState,
  PANES_AREA,
  ROUTES_AREA,
  SIDEBAR_NAV_AREA,
  STATUSBAR_AREAS,
  SandboxedFrame,
  haptic,
  host,
  useQuery
} from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'hermes-swarm'
const ROUTE = '/swarm'

const ENABLE_HINT =
  'The Swarm plugin must be enabled in Settings → Plugins, with its board_server option on, and a new chat opened afterwards — the board server starts with the plugin.'

function useCanvas(ctx) {
  return useQuery({
    queryKey: [ID, 'canvas'],
    queryFn: () => ctx.rest('/canvas'),
    staleTime: 15_000,
    refetchInterval: 10_000,
    retry: 0
  })
}

function Canvas({ ctx }) {
  const { data, isLoading, error, refetch } = useCanvas(ctx)

  if (isLoading) {
    return jsx('div', {
      className: 'p-3 text-xs text-(--ui-text-quaternary)',
      children: 'Reading the swarm board…'
    })
  }

  const url = data && data.ok !== false ? data.url : null
  if (!url) {
    return jsxs('div', {
      className: 'flex h-full flex-col items-center justify-center gap-2 p-4',
      children: [
        jsx(EmptyState, {
          title: 'Swarm board unavailable',
          description:
            (data && data.error) ||
            (error && String(error.message || error)) ||
            ENABLE_HINT
        }),
        jsx(Button, {
          size: 'xs',
          variant: 'secondary',
          onClick: () => refetch(),
          children: 'Try again'
        })
      ]
    })
  }

  return jsx('div', {
    className: 'flex h-full min-h-0 flex-col',
    children: jsx(SandboxedFrame, {
      src: url,
      title: 'Swarm board',
      sandbox: 'allow-scripts allow-forms',
      className: 'size-full'
    })
  })
}

function Chip({ ctx }) {
  const { data } = useQuery({
    queryKey: [ID, 'state'],
    queryFn: () => ctx.rest('/state'),
    refetchInterval: 3000,
    retry: 0
  })

  const live = data && data.ok !== false && data.swarm
  const active = Number((live && (data.status?.members_active ?? data.counts?.active)) || 0)
  const label = !live ? 'swarm off' : active > 0 ? `🐝 ${active} working` : 'swarm idle'
  const detail = live
    ? `swarm ${data.swarm.short || data.swarm.id} · ${active}/${data.counts?.members ?? 0} active · ${data.viewer?.unread ?? 0} unread`
    : 'no swarm room, or the board server is not running'

  return jsx('button', {
    type: 'button',
    className:
      'inline-flex h-full items-center gap-1 px-1.5 text-[0.6875rem] text-(--ui-text-tertiary) hover:text-foreground',
    title: detail,
    onClick: () => {
      haptic('tap')
      host.navigate(ROUTE)
    },
    children: label
  })
}

function Page({ ctx }) {
  return jsx('div', { className: 'flex h-full min-h-0 flex-col', children: jsx(Canvas, { ctx }) })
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
        render: () => jsx(Page, { ctx })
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
        render: () => jsx(Canvas, { ctx })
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

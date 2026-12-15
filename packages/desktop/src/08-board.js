// ── board (replaces Inbox; zero native <select>, markdown, full names) ──────

const KIND_FILTERS = [
  { id: 'all', key: 'feed.filterAll' },
  { id: 'need_decision', key: 'feed.filterDecisions' },
  { id: 'steer', key: 'feed.filterSteers' },
  { id: 'verdict', key: 'feed.filterVerdicts' }
]

// ── Wave 28.6B: Pyramid (default) vs Room (opt-in) interaction mode ──────────
// Pyramid keeps the human with Primary and tucks every direct say bar away; Room exposes the
// live multi-agent composer on the Board. The mode is read from the board payload defensively:
// any missing field means pyramid, so an older gateway or a plain chat never grows a room bar.

export function resolveInteractionMode(data) {
  const d = data && typeof data === 'object' ? data : {}
  const candidates = [
    d.interaction_mode,
    d.swarm && d.swarm.interaction_mode,
    d.root_swarm && d.root_swarm.interaction_mode,
    d.active_scope && d.active_scope.loop_spec && d.active_scope.loop_spec.interaction_mode,
    d.active_scope && d.active_scope.interaction_mode,
    d.loop_spec && d.loop_spec.interaction_mode,
    d.config && d.config.interaction_mode,
    d.settings && d.settings.interaction_mode,
    d.meta && d.meta.interaction_mode,
    d.ui_prefs && d.ui_prefs.interaction_mode
  ]
  for (const raw of candidates) {
    const value = String(raw || '').trim().toLowerCase()
    if (value === 'room' || value === 'pyramid') return value
  }
  return 'pyramid'
}

const BOARD_ROOM_TEXT = {
  en: {
    mode: 'Room mode',
    roomOn: 'Room mode is ON',
    roomOff: 'Room mode is OFF',
    hint: 'Direct chat is on — talk to a specialist or the whole room.',
    targetAll: '@all',
    placeholder: 'Say something to @all or pick a specialist…',
    placeholderTo: name => `Say something to @${name}…`,
    send: 'Send to room',
    sending: 'Sending…',
    sent: 'Sent to the room',
    failed: 'Could not post to the room',
    needViewer: 'Open this chat as its owner to speak in the room',
    pyramidNote: 'Direct chat is off in Pyramid mode — you talk to Primary.'
  },
  ar: {
    mode: 'وضع الغرفة',
    roomOn: 'وضع الغرفة مُفعّل',
    roomOff: 'وضع الغرفة متوقف',
    hint: 'الدردشة المباشرة مفعّلة — تحدّث مع مختص أو الغرفة كاملة.',
    targetAll: '@all',
    placeholder: 'اكتب رسالة إلى @all أو اختر مختصًا…',
    placeholderTo: name => `اكتب رسالة إلى @${name}…`,
    send: 'أرسل إلى الغرفة',
    sending: 'جارٍ الإرسال…',
    sent: 'تم الإرسال إلى الغرفة',
    failed: 'تعذّر الإرسال إلى الغرفة',
    needViewer: 'افتح هذه الدردشة بصفتك مالكها للتحدث في الغرفة',
    pyramidNote: 'الدردشة المباشرة متوقفة في وضع الهرم — تحدّث مع Primary.'
  }
}

function boardRoomText(dir) {
  return dir === 'rtl' ? BOARD_ROOM_TEXT.ar : BOARD_ROOM_TEXT.en
}

const RoomComposer = memo(function RoomComposer({ t, ctx, viewer = '', scopeId, members = [], dir = 'ltr', onMutate = null }) {
  const copy = boardRoomText(dir)
  const [text, setText] = useState('')
  const [target, setTarget] = useState('all')
  const [sending, setSending] = useState(false)
  const [status, setStatus] = useState('')

  const targets = useMemo(() => {
    const out = [{ id: 'all', label: copy.targetAll }]
    for (const mem of members) {
      const name = cleanHandle(label(mem))
      if (!name || out.some(item => item.id === name)) continue
      out.push({ id: name, label: `@${name}` })
    }
    return out.slice(0, 9)
  }, [members, copy])

  const canSend = Boolean(viewer && String(text || '').trim() && !sending && ctx && typeof ctx.rest === 'function')

  const send = useCallback(async () => {
    const body = String(text || '').trim()
    if (!body || sending || !viewer || !ctx || typeof ctx.rest !== 'function') return
    setSending(true)
    setStatus('')
    try {
      const payload = withStoredSessionBody(viewer, {
        viewer,
        scope_id: scopeId && scopeId !== 'all' ? scopeId : '',
        body,
        kind: 'info',
        direct: true
      })
      if (target && target !== 'all') payload.to = target
      const res = await ctx.rest('/say', { method: 'POST', body: payload })
      if (res && res.ok) {
        setText('')
        setStatus(copy.sent)
        if (typeof onMutate === 'function') onMutate()
      } else {
        const why = res && (res.error || res.message) ? String(res.error || res.message) : copy.failed
        setStatus(why)
      }
    } catch {
      setStatus(copy.failed)
    }
    setSending(false)
  }, [text, sending, viewer, ctx, scopeId, target, copy, onMutate])

  return jsxs('div', {
    className: 'hsw-room-composer',
    'data-hsw-room-composer': '1',
    'data-hsw-room-mode': 'room',
    dir: dir === 'rtl' ? 'rtl' : 'ltr',
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: '6px',
      padding: '8px 14px',
      borderTop: '1px solid var(--ui-stroke-tertiary)',
      background: 'var(--ui-bg-secondary)'
    },
    children: [
      jsxs('div', {
        className: 'hsw-room-composer-head',
        style: { display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' },
        children: [
          jsx('span', { className: 'hsw-chip is-kind-woke', children: copy.mode }, 'mode'),
          jsx('span', { className: 'hsw-dim', children: copy.hint }, 'hint')
        ]
      }, 'head'),
      jsx('div', {
        className: 'hsw-room-targets',
        role: 'group',
        'aria-label': copy.mode,
        style: { display: 'flex', gap: '4px', flexWrap: 'wrap' },
        children: targets.map(item =>
          jsx('button', {
            type: 'button',
            className: cn('hsw-filter-pill', target === item.id && 'is-on'),
            'aria-pressed': target === item.id,
            onClick: () => setTarget(item.id),
            children: item.label
          }, item.id)
        )
      }, 'targets'),
      jsxs('div', {
        className: 'hsw-room-composer-row',
        style: { display: 'flex', alignItems: 'center', gap: '6px' },
        children: [
          jsx('input', {
            type: 'text',
            className: 'hsw-room-input',
            value: text,
            placeholder: target === 'all' ? copy.placeholder : copy.placeholderTo(target),
            'aria-label': copy.mode,
            disabled: !viewer,
            style: { flex: '1 1 auto', minWidth: 0 },
            onChange: ev => setText(ev.target.value),
            onKeyDown: ev => {
              if (ev.key === 'Enter') {
                ev.preventDefault()
                send()
              }
            }
          }, 'input'),
          jsx('button', {
            type: 'button',
            className: 'hsw-link-btn hsw-room-send',
            disabled: !canSend,
            onClick: send,
            children: sending ? copy.sending : copy.send
          }, 'send')
        ]
      }, 'row'),
      status || !viewer
        ? jsx('div', { className: 'hsw-dim hsw-mono', role: 'status', children: status || copy.needViewer }, 'status')
        : null
    ]
  })
})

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
  ctx,
  viewer = '',
  scopeId,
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
  const bodyText = stripSwarmMarkers(m.body)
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
      jsx(RoleAvatar, { role: avatarRole, memberName: senderLabel, seed: m.from_session || senderLabel, size: 32, retired, animated: false }, 'av'),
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
                    ? jsx('span', { className: cn('hsw-chip', `is-kind-${kind}`), children: kindLabel(t, kind) }, 'kind')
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
                      children: `${t('feed.postTag', boardSeq)}${clockOf(m.ts) ? ` · ${clockOf(m.ts)}` : ''}`
                    },
                    'time'
                  )
                ]
              },
              'meta'
            ),
            jsx('div', { className: 'hsw-feed-body-text', children: jsx(MdText, { text: shownBody }) }, 'body'),
            Array.isArray(m.attachments) && m.attachments.length
              ? jsx(
                  AttachmentStrip,
                  {
                    t,
                    ctx,
                    viewer,
                    scopeId: m.scope_id || (scopeId === 'all' ? '' : scopeId || ''),
                    attachments: m.attachments
                  },
                  'att'
                )
              : null,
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

const Board = memo(function Board({
  t,
  ctx,
  viewer = '',
  scopeId,
  data,
  onAsk,
  onSelectScope,
  highlightSeq,
  onClearHighlight,
  onLoadOlderBoard = null,
  workstreamFilter = 'all',
  onWorkstreamFilter = null,
  dir = 'ltr',
  interactionMode = '',
  onMutate = null
}) {
  const [query, setQuery] = useState('')
  const [filterOpen, setFilterOpen] = useState(false)
  const [kindFilter, setKindFilter] = useState('all')
  const [senderFilter, setSenderFilter] = useState('all')
  const [expandedSeqs, setExpandedSeqs] = useState({})
  const [pinnedBottom, setPinnedBottom] = useState(true)
  const [unseenCount, setUnseenCount] = useState(0)
  const searchWrapRef = useRef(null)
  const feedBodyRef = useRef(null)
  const feedContentRef = useRef(null)
  const feedSentinelRef = useRef(null)
  const nearBottomRef = useRef(true)
  const prevScrollTopRef = useRef(0)
  const scrollRestoreRef = useRef(null)
  const prevMetaRef = useRef({ count: 0, tailSeq: 0, scope: scopeId || '' })
  const didMountSnapRef = useRef(false)
  const lastSnapHRef = useRef(0)

  const messages = data.messages || []
  const members = data.members || []
  const isAllView = (data.scopes_tree || []).length > 1
  const boardHasOlder = Boolean(data.board_has_older)
  const boardLoadingOlder = Boolean(data.board_loading_older)
  // Wave 28.6B: Room only. Pyramid (the default) renders no composer at all — direct bars stay tucked.
  const resolvedMode = String(interactionMode || '').trim().toLowerCase() || resolveInteractionMode(data)
  const roomMode = resolvedMode === 'room'

  const memberBySession = useMemo(() => {
    const map = new Map()
    for (const mem of members) {
      if (mem.session) map.set(String(mem.session), mem)
    }
    return map
  }, [members])

  const wsIndex = useMemo(() => buildWorkstreamFilterIndex(data), [data])
  const effWsFilter = workstreamFilter && wsIndex.byId.has(workstreamFilter) ? workstreamFilter : 'all'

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
    if (onWorkstreamFilter) onWorkstreamFilter('all')
    if (typeof document !== 'undefined') {
      const el = document.querySelector(`[data-board-seq="${Number(highlightSeq)}"]`)
      if (el && typeof el.scrollIntoView === 'function') {
        nearBottomRef.current = false
        setPinnedBottom(false)
        el.scrollIntoView({ block: 'center', behavior: 'smooth' })
      }
    }
  }, [highlightSeq])

  const toggleExpandSeq = useCallback(seq => {
    setExpandedSeqs(prev => ({ ...prev, [seq]: !prev[seq] }))
  }, [])

  const bbOpenCount = useMemo(() => normalizeBlackboardData(data).open.length, [data])
  const kindCounts = useMemo(() => {
    const counts = { all: messages.length, need_decision: 0, steer: 0, verdict: 0 }
    for (const m of messages) {
      if (!m) continue
      const k = String(m.kind || 'info')
      if (k === 'need_decision') counts.need_decision++
      else if (k === 'steer') counts.steer++
      else if (k === 'verdict' || k === 'verdict_pass' || k === 'verdict_fail') counts.verdict++
    }
    return counts
  }, [messages])
  const q = query.trim().toLowerCase()
  const rows = useMemo(() => {
    return messages.filter(m => {
      if (effWsFilter !== 'all' && !matchesWorkstreamFilter(m, effWsFilter, memberBySession, wsIndex, { isBoard: true })) {
        return false
      }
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
  }, [messages, effWsFilter, wsIndex, kindFilter, senderFilter, q, memberBySession])

  const orderedRows = useMemo(
    () =>
      rows
        .slice()
        .sort((a, b) => (Number(a.board_seq ?? a.seq ?? a.db_id) || 0) - (Number(b.board_seq ?? b.seq ?? b.db_id) || 0)),
    [rows]
  )

  const hasActiveFilter = kindFilter !== 'all' || senderFilter !== 'all' || effWsFilter !== 'all'
  const canLazyOlder = boardHasOlder && !hasActiveFilter && !q && typeof onLoadOlderBoard === 'function'

  const triggerLoadOlder = useCallback(() => {
    const el = feedBodyRef.current
    if (!el || !canLazyOlder || boardLoadingOlder || scrollRestoreRef.current) return
    scrollRestoreRef.current = { prevH: el.scrollHeight, prevT: el.scrollTop, prevCount: orderedRows.length, started: false }
    onLoadOlderBoard()
  }, [canLazyOlder, boardLoadingOlder, orderedRows.length, onLoadOlderBoard])

  const boardHydrated = orderedRows.length > 0

  const handleBoardScroll = useCallback(() => {
    const el = feedBodyRef.current
    if (!el) return
    const curTop = el.scrollTop
    const prevTop = prevScrollTopRef.current
    prevScrollTopRef.current = curTop
    const scrolledUp = prevTop - curTop > 4
    const distFromBottom = el.scrollHeight - curTop - el.clientHeight
    const near = distFromBottom <= 36 && !scrolledUp
    if (near !== nearBottomRef.current) {
      nearBottomRef.current = near
      setPinnedBottom(near)
      if (near) setUnseenCount(0)
    }
    if (
      didMountSnapRef.current &&
      (scrolledUp || prevTop > 4) &&
      curTop <= 32 &&
      canLazyOlder &&
      !boardLoadingOlder &&
      !scrollRestoreRef.current
    ) {
      scrollRestoreRef.current = { prevH: el.scrollHeight, prevT: curTop, prevCount: orderedRows.length, started: false }
      onLoadOlderBoard()
    }
  }, [canLazyOlder, boardLoadingOlder, orderedRows.length, onLoadOlderBoard])

  const scrollToLatest = useCallback(() => {
    const el = feedBodyRef.current
    if (!el) return
    snapContainerBottom(el, prevScrollTopRef, lastSnapHRef)
    nearBottomRef.current = true
    setPinnedBottom(true)
    setUnseenCount(0)
  }, [])

  useIsomorphicLayoutEffect(() => {
    const el = feedBodyRef.current
    if (!el) return undefined
    const pending = scrollRestoreRef.current
    if (pending) {
      if (boardLoadingOlder) pending.started = true
      if (orderedRows.length > pending.prevCount) {
        const dh = el.scrollHeight - pending.prevH
        if (dh > 0) {
          el.scrollTop = pending.prevT + dh
          prevScrollTopRef.current = el.scrollTop
          lastSnapHRef.current = el.scrollHeight
        }
        scrollRestoreRef.current = null
      } else if (pending.started && !boardLoadingOlder) {
        scrollRestoreRef.current = null
      }
      return undefined
    }
    if (!highlightSeq && boardHydrated && (!didMountSnapRef.current || nearBottomRef.current)) {
      snapContainerBottom(el, prevScrollTopRef, lastSnapHRef)
      didMountSnapRef.current = true
      nearBottomRef.current = true
    }
    return undefined
  }, [orderedRows.length, boardLoadingOlder, boardHydrated, highlightSeq, expandedSeqs])

  const tailSeq = orderedRows.length
    ? Number(orderedRows[orderedRows.length - 1].board_seq ?? orderedRows[orderedRows.length - 1].seq ?? orderedRows[orderedRows.length - 1].db_id) || 0
    : 0

  useEffect(() => {
    const el = feedBodyRef.current
    const scopeChanged = prevMetaRef.current.scope !== (scopeId || '')
    const prevTail = prevMetaRef.current.tailSeq
    const prevCount = prevMetaRef.current.count
    prevMetaRef.current = { count: orderedRows.length, tailSeq, scope: scopeId || '' }

    if (scopeChanged) {
      didMountSnapRef.current = false
      scrollRestoreRef.current = null
      lastSnapHRef.current = 0
      nearBottomRef.current = true
      setPinnedBottom(true)
      setUnseenCount(0)
    }

    if (!el || scrollRestoreRef.current || highlightSeq) return undefined
    const isInitialSnap = !didMountSnapRef.current
    if (isInitialSnap || nearBottomRef.current) {
      const snap = () => {
        const node = feedBodyRef.current
        if (!node || scrollRestoreRef.current || highlightSeq) return
        snapContainerBottom(node, prevScrollTopRef, lastSnapHRef)
        if (orderedRows.length > 0) didMountSnapRef.current = true
      }
      if (typeof requestAnimationFrame === 'function') {
        const id = requestAnimationFrame(snap)
        return () => typeof cancelAnimationFrame === 'function' && cancelAnimationFrame(id)
      }
      snap()
    } else if (tailSeq > prevTail && orderedRows.length > prevCount) {
      setUnseenCount(c => c + Math.max(1, orderedRows.length - prevCount))
    }
    return undefined
  }, [orderedRows.length, tailSeq, scopeId, highlightSeq])

  useEffect(() => {
    if (typeof ResizeObserver === 'undefined') return undefined
    const root = feedBodyRef.current
    const content = feedContentRef.current
    if (!root || !content) return undefined
    const ro = new ResizeObserver(() => {
      if (scrollRestoreRef.current || highlightSeq) return
      if (nearBottomRef.current || (!didMountSnapRef.current && orderedRows.length > 0)) {
        snapContainerBottom(root, prevScrollTopRef, lastSnapHRef)
        if (orderedRows.length > 0) didMountSnapRef.current = true
      }
    })
    ro.observe(content)
    return () => ro.disconnect()
  }, [highlightSeq, orderedRows.length > 0])

  useEffect(() => {
    if (typeof IntersectionObserver === 'undefined') return undefined
    const root = feedBodyRef.current
    const sentinel = feedSentinelRef.current
    if (!root || !sentinel) return undefined
    const io = new IntersectionObserver(
      entries => {
        const hit = entries[0]
        if (!hit || scrollRestoreRef.current || !didMountSnapRef.current) return
        handleStickySentinel(hit, root, nearBottomRef, prevScrollTopRef, lastSnapHRef, setPinnedBottom, setUnseenCount)
      },
      { root, threshold: 0.05 }
    )
    io.observe(sentinel)
    return () => io.disconnect()
  }, [orderedRows.length > 0])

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
            bbOpenCount > 0
              ? jsxs(
                  'button',
                  {
                    type: 'button',
                    className: cn('hsw-filter-pill hsw-bb-board-pill', kindFilter === 'need_decision' && 'is-on'),
                    onClick: () => setKindFilter(k => (k === 'need_decision' ? 'all' : 'need_decision')),
                    children: [
                      jsx('span', { children: t('blackboard.filterChip') }, 'lbl'),
                      jsx('span', { className: 'hsw-mono hsw-dim', children: ` ${bbOpenCount}` }, 'cnt')
                    ]
                  },
                  'bb-dec'
                )
              : null,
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
      jsx(WorkstreamFilterBar, { t, wsIndex, value: effWsFilter, onChange: onWorkstreamFilter }, 'ws-filter'),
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
                      ...KIND_FILTERS.map(kf => {
                        const isEmpty = kf.id !== 'all' && (kindCounts[kf.id] || 0) === 0 && kindFilter !== kf.id
                        return jsx(
                          'button',
                          {
                            type: 'button',
                            disabled: isEmpty,
                            'aria-disabled': isEmpty ? 'true' : undefined,
                            className: cn('hsw-filter-pill', kindFilter === kf.id && 'is-on', isEmpty && 'is-disabled'),
                            onClick: isEmpty ? undefined : () => setKindFilter(kf.id),
                            children: t(kf.key)
                          },
                          kf.id
                        )
                      })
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
      roomMode
        ? jsx(RoomComposer, { t, ctx, viewer, scopeId, members, dir, onMutate }, 'room-composer')
        : null,
      jsxs(
        'div',
        {
          className: 'hsw-feed-scroll-wrap',
          children: [
            jsx(
              'div',
              {
                ref: feedBodyRef,
                className: 'hsw-feed-body',
                onScroll: handleBoardScroll,
                children: jsx(
                  'div',
                  {
                    ref: feedContentRef,
                    className: 'hsw-feed-content',
                    children: orderedRows.length
                      ? [
                          canLazyOlder
                            ? jsx(
                                'div',
                                {
                                  className: 'hsw-load-older-wrap',
                                  children: jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: 'hsw-load-older',
                                      disabled: boardLoadingOlder,
                                      onClick: triggerLoadOlder,
                                      children: boardLoadingOlder ? t('lane.loadingOlder') : t('lane.loadOlder')
                                    },
                                    'btn'
                                  )
                                },
                                'older'
                              )
                            : null,
                          ...orderedRows.map(m => {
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
                                ctx,
                                viewer,
                                scopeId,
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
                          }),
                          jsx('div', { ref: feedSentinelRef, className: 'hsw-lane-sentinel', 'aria-hidden': 'true' }, 'sentinel')
                        ]
                      : jsx(PanelEmpty, { icon: 'comment', title: t('feed.empty'), description: t('feed.emptyHint') }, 'empty')
                  },
                  'content'
                )
              },
              'feed-body'
            ),
            !pinnedBottom && orderedRows.length
              ? jsx(
                  'div',
                  {
                    className: 'hsw-lane-footer',
                    children: jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-jump-latest',
                        onClick: scrollToLatest,
                        children: unseenCount > 0 ? t('lane.jumpLatestN', unseenCount) : t('lane.jumpLatest')
                      },
                      'jump'
                    )
                  },
                  'footer'
                )
              : null
          ]
        },
        'feed-wrap'
      ),
      jsx('div', { className: 'hsw-sr', 'aria-live': 'polite', children: t('feed.live', orderedRows.length) }, 'sr')
    ]
  })
})


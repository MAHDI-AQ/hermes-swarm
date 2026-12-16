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

// ── Wave 28.7B: Mission Control Board 2.0 ──────────────────────────────────
// Preserves the native BoardCard layout while adding mentions/cc badges, expandable
// thread/huddle summary pills, zero-token reactions, delivery badges, scoped channel tabs,
// discovery_alert highlighting, handoff/contract cards, a concise/technical log toggle and
// a /swarm wrap control. Labels stay local (EN/AR) so the shared i18n catalog stays untouched.

const BOARD_V2_TEXT = {
  en: {
    logView: 'Board log view',
    concise: 'Concise',
    technical: 'Technical',
    channels: 'Channels',
    allChannels: 'All channels',
    channelGeneral: 'General',
    reactions: 'Reactions',
    reactAck: 'Ack',
    reactEyes: 'Eyes',
    reactApproved: 'Approved',
    reactVeto: 'Veto',
    reactHold: 'Hold',
    delivery: 'Delivery',
    deliveryPosted: 'Posted',
    deliveryDelivered: 'Delivered',
    deliveryActed: 'Acted',
    mentions: 'Mentions',
    cc: 'CC',
    thread: 'Thread',
    huddle: 'Huddle',
    threadToggle: 'Show or hide this conversation',
    threadSummary: (n, seq) => `${n} messages · first #${seq}`,
    huddleSummary: (n) => `${n} turns`,
    huddleSummaryMax: (n, max) => `${n}/${max} turns`,
    huddleFull: 'Huddle full',
    huddleParties: (names) => names.join(' ↔ '),
    discoveryAlert: 'Discovery alert',
    discoveryHold: 'Hold On!',
    discoveryHint: 'A shared premise changed — re-check before continuing.',
    handoff: 'Handoff',
    handoffTo: to => `Baton → @${to}`,
    handoffFiles: 'Files',
    handoffArtifacts: 'Artifacts',
    contract: 'Contract',
    contractApproved: 'Approved',
    contractPending: 'Awaiting approval',
    contractVetoed: 'Vetoed',
    contractCount: (a, r) => `${a}/${r} approvals`,
    wrap: 'Wrap up',
    wrapTitle: 'Run /swarm wrap — graceful 30s wrap-up synthesis',
    wrapReady: '/swarm wrap inserted in the composer',
    wrapHint: 'Type /swarm wrap in chat',
    kindPing: 'Ping',
    kindHandoff: 'Handoff',
    kindContract: 'Contract',
    kindDiscoveryAlert: 'Discovery alert',
    kindProposal: 'Proposal',
    kindBlocker: 'Blocker',
    kindStatus: 'Status',
    techLabel: 'Technical record'
  },
  ar: {
    logView: 'عرض سجل اللوحة',
    concise: 'مختصر',
    technical: 'تقني',
    channels: 'القنوات',
    allChannels: 'كل القنوات',
    channelGeneral: 'عام',
    reactions: 'التفاعلات',
    reactAck: 'إقرار',
    reactEyes: 'متابعة',
    reactApproved: 'موافقة',
    reactVeto: 'نقض',
    reactHold: 'تعليق',
    delivery: 'التسليم',
    deliveryPosted: 'نُشر',
    deliveryDelivered: 'وُصل',
    deliveryActed: 'نُفّذ',
    mentions: 'الإشارات',
    cc: 'نسخة',
    thread: 'سلسلة',
    huddle: 'مشاورة',
    threadToggle: 'إظهار أو إخفاء هذه المحادثة',
    threadSummary: (n, seq) => `${n} رسائل · الأولى #${seq}`,
    huddleSummary: (n) => `${n} أدوار`,
    huddleSummaryMax: (n, max) => `${n}/${max} أدوار`,
    huddleFull: 'اكتملت المشاورة',
    huddleParties: (names) => names.join(' ↔ '),
    discoveryAlert: 'تنبيه اكتشاف',
    discoveryHold: 'توقّف لحظة!',
    discoveryHint: 'تغيّرت فرضية مشتركة — أعد التحقق قبل المتابعة.',
    handoff: 'تسليم',
    handoffTo: to => `العصا → @${to}`,
    handoffFiles: 'الملفات',
    handoffArtifacts: 'المخرجات',
    contract: 'عقد',
    contractApproved: 'معتمد',
    contractPending: 'بانتظار الموافقة',
    contractVetoed: 'منقوض',
    contractCount: (a, r) => `${a}/${r} موافقات`,
    wrap: 'الختام',
    wrapTitle: 'شغّل /swarm wrap — ختام سلس خلال ٣٠ ثانية',
    wrapReady: 'أُدرج /swarm wrap في المحرّر',
    wrapHint: 'اكتب /swarm wrap في الدردشة',
    kindPing: 'نبضة',
    kindHandoff: 'تسليم',
    kindContract: 'عقد',
    kindDiscoveryAlert: 'تنبيه اكتشاف',
    kindProposal: 'مقترح',
    kindBlocker: 'عائق',
    kindStatus: 'حالة',
    techLabel: 'السجل التقني'
  }
}

function boardV2Text(dir) {
  return dir === 'rtl' ? BOARD_V2_TEXT.ar : BOARD_V2_TEXT.en
}

const BOARD_REACTION_ORDER = ['ack', 'eyes', 'approved', 'veto', 'hold']
const BOARD_REACTION_ICONS = { ack: '✓', eyes: '👁', approved: '✔', veto: '✖', hold: '✋' }
const BOARD_CHANNEL_ORDER = { main: 0, general: 0, announcements: 1, contracts: 2, chore: 3 }

const BOARD2_CSS = `
.hsw-board-v2{min-width:0}
.hsw-board2-tools{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-inline-start:auto}
.hsw-log-toggle{display:inline-flex;align-items:center;gap:2px;padding:2px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-secondary)}
.hsw-log-toggle button{appearance:none;border:0;background:transparent;color:var(--ui-text-tertiary);font-size:.64rem;padding:2px 8px;border-radius:999px;cursor:pointer}
.hsw-log-toggle button.is-on{background:var(--ui-bg-quaternary);color:var(--ui-text-primary);font-weight:650}
.hsw-log-toggle button:focus-visible,.hsw-channel-tab:focus-visible,.hsw-thread-pill:focus-visible,.hsw-wrap-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-board2-bar{display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:0 14px 6px;min-width:0}
.hsw-channel-tabs{display:flex;align-items:center;flex-wrap:wrap;gap:4px;min-width:0}
.hsw-channel-tab{appearance:none;border:1px solid var(--ui-stroke-tertiary);background:transparent;color:var(--ui-text-tertiary);font-size:.64rem;padding:2px 8px;border-radius:999px;cursor:pointer;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-channel-tab.is-on{border-color:var(--ui-accent);color:var(--ui-text-primary);background:color-mix(in srgb,var(--ui-accent) 12%,transparent)}
.hsw-channel-count{font-family:var(--ui-font-mono,ui-monospace,monospace);opacity:.72;margin-inline-start:4px}
.hsw-wrap-btn{appearance:none;border:1px solid var(--ui-stroke-tertiary);background:transparent;color:var(--ui-text-secondary);font-size:.64rem;padding:2px 8px;border-radius:999px;cursor:pointer}
.hsw-wrap-btn:hover{border-color:var(--ui-accent);color:var(--ui-text-primary)}
.hsw-board-wrap-note{padding:0 14px 4px;font-size:.64rem;color:var(--ui-text-tertiary)}
.hsw-mention-badge,.hsw-cc-badge{max-width:100%;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:1px 6px;border-radius:4px;font-size:.6rem;border:1px solid var(--ui-stroke-tertiary)}
.hsw-mention-badge{color:var(--ui-accent);background:color-mix(in srgb,var(--ui-accent) 9%,transparent)}
.hsw-cc-badge{color:var(--ui-text-tertiary);background:var(--ui-bg-quaternary);font-style:italic}
.hsw-board-signals{display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin-top:5px;min-width:0}
.hsw-reaction-row{display:inline-flex;align-items:center;flex-wrap:wrap;gap:4px}
.hsw-reaction-chip{display:inline-flex;align-items:center;gap:3px;font-size:.6rem;padding:1px 6px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);color:var(--ui-text-tertiary);background:var(--ui-bg-secondary)}
.hsw-reaction-chip.is-approved{color:var(--ui-green,rgb(31,138,101));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 35%,transparent)}
.hsw-reaction-chip.is-veto{color:var(--ui-red,rgb(207,45,86));border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 35%,transparent)}
.hsw-reaction-chip.is-hold{color:var(--ui-yellow,#d9a441);border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent)}
.hsw-delivery-badge{font-size:.6rem;padding:1px 6px;border-radius:4px;border:1px solid var(--ui-stroke-tertiary);color:var(--ui-text-tertiary)}
.hsw-delivery-badge.is-delivered{border-color:color-mix(in srgb,var(--ui-accent) 35%,transparent);color:var(--ui-accent)}
.hsw-delivery-badge.is-acted{color:var(--ui-green,rgb(31,138,101));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 35%,transparent)}
.hsw-delivery-track{display:inline-flex;align-items:center;gap:3px;font-size:.6rem}
.hsw-delivery-step{opacity:.42;padding:0 3px;border-radius:3px;border:1px solid transparent}
.hsw-delivery-step.is-on{opacity:1;color:var(--ui-text-secondary);border-color:var(--ui-stroke-tertiary)}
.hsw-alert-banner{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:4px 0 2px;padding:4px 8px;border-radius:6px;border:1px solid color-mix(in srgb,var(--ui-yellow,#d9a441) 45%,transparent);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 10%,transparent);color:var(--ui-yellow,#d9a441);font-size:.68rem;font-weight:650}
.hsw-alert-hint{font-weight:400;color:var(--ui-text-tertiary)}
.hsw-board-card.is-discovery_alert{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 55%,transparent);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 7%,transparent)}
.hsw-handoff-card,.hsw-contract-card{display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin-top:5px;padding:5px 8px;border-radius:8px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-secondary);font-size:.66rem;min-width:0}
.hsw-kind-card-label{font-weight:650;color:var(--ui-text-primary)}
.hsw-kind-card-chip{padding:1px 6px;border-radius:4px;border:1px solid var(--ui-stroke-tertiary);color:var(--ui-text-tertiary);font-size:.6rem;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-contract-card.is-approved{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 38%,transparent)}
.hsw-contract-card.is-vetoed{border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 38%,transparent)}
.hsw-contract-status.is-approved{color:var(--ui-green,rgb(31,138,101))}
.hsw-contract-status.is-vetoed{color:var(--ui-red,rgb(207,45,86))}
.hsw-contract-status.is-pending{color:var(--ui-yellow,#d9a441)}
.hsw-thread-block{display:flex;flex-direction:column;gap:4px;min-width:0}
.hsw-thread-pill{appearance:none;display:inline-flex;align-items:center;gap:6px;align-self:flex-start;max-width:100%;border:1px dashed var(--ui-stroke-tertiary);background:var(--ui-bg-secondary);color:var(--ui-text-secondary);font-size:.68rem;padding:3px 9px;border-radius:999px;cursor:pointer}
.hsw-thread-pill.is-huddle{border-color:color-mix(in srgb,var(--ui-accent) 40%,transparent);color:var(--ui-accent)}
.hsw-thread-pill.is-full{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 45%,transparent)}
.hsw-thread-caret{font-size:.6rem;opacity:.75}
.hsw-thread-count{font-family:var(--ui-font-mono,ui-monospace,monospace);font-size:.6rem;color:var(--ui-text-tertiary)}
.hsw-thread-body{display:flex;flex-direction:column;gap:6px;padding-inline-start:10px;border-inline-start:2px solid var(--ui-stroke-tertiary);min-width:0}
.hsw-board-tech{display:flex;flex-wrap:wrap;gap:4px 10px;margin-top:5px;padding:5px 8px;border-radius:6px;border:1px dashed var(--ui-stroke-tertiary);font-family:var(--ui-font-mono,ui-monospace,monospace);font-size:.6rem;color:var(--ui-text-tertiary);min-width:0;word-break:break-word}
.hsw-tech-cell{max-width:100%;overflow-wrap:anywhere}
`

function boardKindLabel(t, kind, dir) {
  const k = String(kind || 'info')
  const copy = boardV2Text(dir)
  const map = {
    ping: copy.kindPing,
    handoff: copy.kindHandoff,
    contract: copy.kindContract,
    discovery_alert: copy.kindDiscoveryAlert,
    proposal: copy.kindProposal,
    blocker: copy.kindBlocker,
    status: copy.kindStatus
  }
  if (map[k]) return map[k]
  if (k === 'info') return t('feed.kindInfo')
  return kindLabel(t, k)
}

function boardChannelOf(m) {
  const raw = String((m && (m.channel || m.channel_id)) || 'main').trim().toLowerCase().replace(/^#/, '')
  return raw || 'main'
}

function boardChannelLabel(copy, ch) {
  if (ch === 'main' || ch === 'general') return copy.channelGeneral
  return `#${ch}`
}

function parseBoardList(raw) {
  if (Array.isArray(raw)) return raw
  if (raw == null || raw === '') return []
  if (typeof raw === 'string') {
    const txt = raw.trim()
    if (!txt) return []
    if (txt.startsWith('[')) {
      try {
        const parsed = JSON.parse(txt)
        return Array.isArray(parsed) ? parsed : []
      } catch {
        return []
      }
    }
    return txt.split(/[,\s]+/).filter(Boolean)
  }
  if (typeof raw === 'object') return Object.keys(raw)
  return []
}

function boardHandleLabel(raw, memberBySession) {
  let session = ''
  let fallback = ''
  if (raw && typeof raw === 'object') {
    session = String(raw.session || raw.child_session || raw.id || '').trim()
    fallback = String(raw.label || raw.name || raw.role_name || raw.role || raw.handle || session || '').trim()
  } else {
    session = String(raw || '').trim().replace(/^@/, '')
    fallback = session
  }
  const mem = session && memberBySession && memberBySession.get(session)
  if (mem) {
    const nm = String((typeof label === 'function' ? label(mem) : '') || mem.name || mem.role || session).trim()
    if (nm) return nm
  }
  return fallback.replace(/^@/, '')
}

function boardMentionLabels(raw, memberBySession) {
  const out = []
  for (const item of parseBoardList(raw)) {
    const lbl = boardHandleLabel(item, memberBySession)
    if (lbl && !out.includes(lbl)) out.push(lbl)
  }
  return out
}

function boardReactionSummary(m) {
  const counts = {}
  const actors = {}
  for (const k of BOARD_REACTION_ORDER) {
    counts[k] = 0
    actors[k] = []
  }
  const rc = (m && (m.reaction_counts || m.reactionCounts || m.reactions_counts)) || {}
  if (rc && typeof rc === 'object' && !Array.isArray(rc)) {
    for (const k of Object.keys(rc)) {
      const key = String(k || '').toLowerCase()
      if (key in counts) counts[key] += Number(rc[k] || 0) || 0
    }
  }
  const rawReacts = m && (m.reactions || m.reaction_list)
  if (Array.isArray(rawReacts)) {
    for (const r of rawReacts) {
      if (!r) continue
      const key = String(r.reaction || r.kind || r.type || '').toLowerCase()
      if (!(key in counts)) continue
      counts[key] += 1
      const who = String(r.actor_name || r.actor_label || r.actor_session || '').trim()
      if (who && !actors[key].includes(who)) actors[key].push(who)
    }
  }
  const out = []
  for (const k of BOARD_REACTION_ORDER) {
    if (counts[k] > 0) out.push({ kind: k, count: counts[k], actors: actors[k] })
  }
  return out
}

function boardDeliveryState(m, reactions) {
  const raw = String((m && ((m.delivery && m.delivery.state) || m.delivery_state || '')) || '').trim().toLowerCase()
  if (raw === 'posted' || raw === 'delivered' || raw === 'acted') return raw
  const actedObj = m && m.acted_by
  const readObj = m && m.read_by
  const hasKeys = v => (Array.isArray(v) ? v.length > 0 : Boolean(v && typeof v === 'object' && Object.keys(v).length > 0))
  if (hasKeys(actedObj) || (m && m.acted) || (m && m.resolved_ts)) return 'acted'
  if (hasKeys(readObj) || (m && m.steer_delivered_ts) || (Array.isArray(reactions) && reactions.length > 0)) return 'delivered'
  return 'posted'
}

function boardDeliveryLabel(copy, state) {
  if (state === 'acted') return copy.deliveryActed
  if (state === 'delivered') return copy.deliveryDelivered
  return copy.deliveryPosted
}

function boardContractInfo(m, reactions) {
  const c = (m && m.contract && typeof m.contract === 'object' ? m.contract : null) ||
    (m && m.contract_status && typeof m.contract_status === 'object' ? m.contract_status : {}) || {}
  let approved = Array.isArray(c.approved) ? c.approved.length : Number(c.approved_count ?? c.approved ?? 0) || 0
  let vetoed = Array.isArray(c.vetoed) ? c.vetoed.length : Number(c.vetoed ?? c.vetoed_count ?? 0) || 0
  const required = Math.max(1, Number(c.required ?? (m && m.required_approvals) ?? 1) || 1)
  if (Array.isArray(reactions)) {
    if (!approved) approved = reactions.filter(r => r.kind === 'approved').reduce((n, r) => n + r.count, 0)
    if (!vetoed) vetoed = reactions.filter(r => r.kind === 'veto').reduce((n, r) => n + r.count, 0)
  }
  const satisfied = c.satisfied !== undefined ? Boolean(c.satisfied) : approved >= required && vetoed === 0
  const status = vetoed > 0 ? 'vetoed' : satisfied ? 'approved' : 'pending'
  const approvers = (Array.isArray(c.approved) ? c.approved : []).map(a => String(a || '')).filter(Boolean)
  return { approved, vetoed, required, satisfied, status, approvers }
}

function boardHandoffInfo(m) {
  const h = m && m.handoff && typeof m.handoff === 'object' ? m.handoff : {}
  const to = String(h.to || h.handoff_to || (m && (m.handoff_to || m.to_label || m.to)) || '').replace(/^@/, '')
  const files = parseBoardList(h.files || (m && (m.handoff_files || m.files))).map(f =>
    typeof f === 'string' ? f : String((f && (f.path || f.name || f.file)) || '')
  ).filter(Boolean)
  const artifacts = parseBoardList(h.artifact_ids || (m && (m.handoff_artifact_ids || m.artifact_ids))).map(a =>
    typeof a === 'string' || typeof a === 'number' ? String(a) : String((a && (a.id || a.artifact_id)) || '')
  ).filter(Boolean)
  return { to, files, artifacts }
}

function boardThreadInfo(m) {
  const tk = String((m && (m.thread_kind || m.threadKind || (m.huddle ? 'huddle' : ''))) || '').trim().toLowerCase()
  const tid = String((m && (m.thread_id || m.threadId)) || '').trim()
  if (!tk && !tid) return null
  const kind = tk === 'huddle' || (!tk && tid.startsWith('huddle-')) ? 'huddle' : tk || 'thread'
  const key = tid ? `t:${tid}` : `g:${kind}:${String((m && (m.board_seq ?? m.seq ?? m.db_id)) || '')}`
  return { id: tid || key, kind, key }
}

function boardChannelTabsFor(messages, data, copy) {
  const counts = {}
  const add = ch => {
    const id = String(ch || '').trim().toLowerCase().replace(/^#/, '')
    if (!id) return
    if (!(id in counts)) counts[id] = 0
  }
  for (const m of messages || []) {
    const ch = boardChannelOf(m)
    counts[ch] = (counts[ch] || 0) + 1
  }
  const extra = [
    data && data.active_scope && data.active_scope.channels,
    data && data.board_channels,
    data && data.channel_counts ? Object.keys(data.channel_counts) : null,
    data && data.active_scope && data.active_scope.channel_counts ? Object.keys(data.active_scope.channel_counts) : null,
    data && data.tree_counts && Array.isArray(data.tree_counts.channels) ? data.tree_counts.channels : null
  ]
  for (const src of extra) {
    if (Array.isArray(src)) {
      for (const it of src) add(it && typeof it === 'object' ? it.id || it.channel : it)
    } else if (src && typeof src === 'object') {
      for (const k of Object.keys(src)) add(k)
    }
  }
  const ids = Object.keys(counts).sort((a, b) => {
    const pa = a in BOARD_CHANNEL_ORDER ? BOARD_CHANNEL_ORDER[a] : 4
    const pb = b in BOARD_CHANNEL_ORDER ? BOARD_CHANNEL_ORDER[b] : 4
    return pa === pb ? a.localeCompare(b) : pa - pb
  })
  if (!ids.length) return []
  return [
    { id: 'all', label: copy.allChannels, count: (messages || []).length },
    ...ids.map(id => ({ id, label: boardChannelLabel(copy, id), count: counts[id] || 0 }))
  ]
}

function BoardV2Style() {
  return jsx('style', { id: 'hsw-board2-style', 'data-hsw-board2': '1', children: BOARD2_CSS }, 'b2-css')
}

const BoardCard = memo(function BoardCard({
  t,
  ctx,
  viewer = '',
  scopeId,
  dir = 'ltr',
  copy = null,
  memberBySession = null,
  logView = 'concise',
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
  const boardCopy = copy || boardV2Text(dir)
  const boardSeq = m.board_seq ?? m.seq
  const kind = String(m.kind || 'info')
  const isTechnical = logView === 'technical'
  const isAlert = kind === 'discovery_alert'
  const channel = boardChannelOf(m)
  const mentions = boardMentionLabels(m.mentions ?? m.mentions_json ?? m.mention_sessions, memberBySession)
  const ccMentions = boardMentionLabels(m.cc_mentions ?? m.ccMentions ?? m.cc_mentions_json ?? m.cc, memberBySession)
  const reactions = boardReactionSummary(m)
  const deliveryState = boardDeliveryState(m, reactions)
  const deliveryLabel = boardDeliveryLabel(boardCopy, deliveryState)
  const contractInfo = kind === 'contract' ? boardContractInfo(m, reactions) : null
  const handoffInfo = kind === 'handoff' ? boardHandoffInfo(m) : null
  const bodyText = stripSwarmMarkers(m.body)
  const isLong = bodyText.length > 560 || bodyText.split('\n').length > 10
  const shownBody =
    isLong && !isExpanded && !isTechnical
      ? `${bodyText.split('\n').slice(0, 9).join('\n').slice(0, 520).trimEnd()}…`
      : bodyText
  const deliverySteps = ['posted', 'delivered', 'acted']
  const deliveryRank = { posted: 0, delivered: 1, acted: 2 }
  const deliveryIndex = deliveryRank[deliveryState] ?? 0
  const mentionsRaw = parseBoardList(m.mentions ?? m.mentions_json ?? m.mention_sessions)
  const ccRaw = parseBoardList(m.cc_mentions ?? m.ccMentions ?? m.cc_mentions_json ?? m.cc)
  const reactionRawCounts = boardCopy && reactions.length
    ? reactions.map(r => `${r.kind}=${r.count}`).join(',')
    : ''

  return jsxs('article', {
    'data-board-seq': String(boardSeq),
    'data-channel': channel,
    'data-delivery-state': deliveryState,
    'data-log-view': logView,
    'data-discovery-alert': isAlert ? '1' : undefined,
    className: cn(
      'hsw-board-card',
      `is-${kind}`,
      isHighlighted && 'is-highlighted',
      isAlert && 'is-discovery-alert',
      isTechnical && 'is-technical'
    ),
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
                    ? jsx('span', { className: cn('hsw-chip', `is-kind-${kind}`), children: boardKindLabel(t, kind, dir) }, 'kind')
                    : null,
                  m.woke_recipient ? jsx('span', { className: 'hsw-chip is-kind-woke', children: t('feed.woke') }, 'woke') : null,
                  m.channel && m.channel !== 'main' ? jsx('span', { className: 'hsw-chip', children: `#${m.channel}` }, 'ch') : null,
                  ...mentions.map(lbl =>
                    jsx(
                      'span',
                      {
                        className: 'hsw-mention-badge',
                        'data-mention': lbl,
                        title: `${boardCopy.mentions}: @${lbl}`,
                        children: `@${lbl}`
                      },
                      `mention:${lbl}`
                    )
                  ),
                  ...ccMentions.map(lbl =>
                    jsx(
                      'span',
                      {
                        className: 'hsw-cc-badge',
                        'data-cc': lbl,
                        title: `${boardCopy.cc}: @${lbl}`,
                        children: `cc @${lbl}`
                      },
                      `cc:${lbl}`
                    )
                  ),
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
            isAlert
              ? jsxs(
                  'div',
                  {
                    className: 'hsw-alert-banner',
                    role: 'note',
                    'aria-label': boardCopy.discoveryAlert,
                    children: [
                      jsx('span', { children: `⚠️ ${boardCopy.discoveryHold}` }, 'alert-main'),
                      jsx('span', { className: 'hsw-alert-hint', children: boardCopy.discoveryHint }, 'alert-hint')
                    ]
                  },
                  'alert'
                )
              : null,
            jsx('div', { className: 'hsw-feed-body-text', children: jsx(MdText, { text: shownBody }) }, 'body'),
            handoffInfo
              ? jsxs(
                  'div',
                  {
                    className: 'hsw-handoff-card',
                    'data-kind-card': 'handoff',
                    role: 'group',
                    'aria-label': boardCopy.handoff,
                    children: [
                      jsx('span', { className: 'hsw-kind-card-label', children: boardCopy.handoff }, 'lbl'),
                      handoffInfo.to
                        ? jsx('span', { className: 'hsw-kind-card-chip', children: boardCopy.handoffTo(handoffInfo.to) }, 'to')
                        : null,
                      ...handoffInfo.files.map((f, idx) =>
                        jsx('span', { className: 'hsw-kind-card-chip', 'data-handoff-file': f, title: `${boardCopy.handoffFiles}: ${f}`, children: f }, `file:${idx}:${f}`)
                      ),
                      ...handoffInfo.artifacts.map((a, idx) =>
                        jsx('span', { className: 'hsw-kind-card-chip', 'data-handoff-artifact': a, title: `${boardCopy.handoffArtifacts}: #${a}`, children: `#${a}` }, `art:${idx}:${a}`)
                      )
                    ]
                  },
                  'handoff-card'
                )
              : null,
            contractInfo
              ? jsxs(
                  'div',
                  {
                    className: cn('hsw-contract-card', `is-${contractInfo.status}`),
                    'data-kind-card': 'contract',
                    'data-contract-status': contractInfo.status,
                    role: 'group',
                    'aria-label': boardCopy.contract,
                    children: [
                      jsx('span', { className: 'hsw-kind-card-label', children: boardCopy.contract }, 'lbl'),
                      jsx(
                        'span',
                        {
                          className: cn('hsw-kind-card-chip', 'hsw-contract-status', `is-${contractInfo.status}`),
                          children:
                            contractInfo.status === 'vetoed'
                              ? boardCopy.contractVetoed
                              : contractInfo.status === 'approved'
                                ? boardCopy.contractApproved
                                : boardCopy.contractPending
                        },
                        'status'
                      ),
                      jsx('span', { className: 'hsw-kind-card-chip', children: boardCopy.contractCount(contractInfo.approved, contractInfo.required) }, 'count')
                    ]
                  },
                  'contract-card'
                )
              : null,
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
                className: 'hsw-board-signals',
                children: [
                  jsx(
                    'span',
                    {
                      className: cn('hsw-delivery-badge', `is-${deliveryState}`),
                      'data-delivery-badge': deliveryState,
                      'aria-label': `${boardCopy.delivery}: ${deliveryLabel}`,
                      title: `${boardCopy.delivery}: ${deliveryLabel}`,
                      children: deliveryLabel
                    },
                    'delivery'
                  ),
                  isTechnical
                    ? jsx(
                        'span',
                        {
                          className: 'hsw-delivery-track',
                          role: 'group',
                          'aria-label': boardCopy.delivery,
                          children: deliverySteps.map(step =>
                            jsx(
                              'span',
                              {
                                className: cn('hsw-delivery-step', `is-${step}`, deliveryRank[step] <= deliveryIndex && 'is-on'),
                                'data-delivery-step': step,
                                'aria-current': step === deliveryState ? 'true' : undefined,
                                children: boardDeliveryLabel(boardCopy, step)
                              },
                              step
                            )
                          )
                        },
                        'delivery-track'
                      )
                    : null,
                  reactions.length
                    ? jsx(
                        'span',
                        {
                          className: 'hsw-reaction-row',
                          role: 'group',
                          'aria-label': boardCopy.reactions,
                          children: reactions.map(r => {
                            const rLabel = boardCopy[`react${r.kind.charAt(0).toUpperCase()}${r.kind.slice(1)}`] || r.kind
                            const actorText = r.actors.length ? ` (${r.actors.join(', ')})` : ''
                            return jsx(
                              'span',
                              {
                                className: cn('hsw-reaction-chip', `is-${r.kind}`),
                                'data-reaction': r.kind,
                                'aria-label': `${rLabel} ${r.count}${actorText}`,
                                title: `${rLabel} ${r.count}${actorText}`,
                                children: [
                                  jsx('span', { 'aria-hidden': 'true', children: BOARD_REACTION_ICONS[r.kind] || '•' }, 'ico'),
                                  jsx('span', { children: rLabel }, 'lbl'),
                                  jsx('span', { className: 'hsw-mono', children: r.count }, 'cnt')
                                ]
                              },
                              r.kind
                            )
                          })
                        },
                        'reactions'
                      )
                    : null
                ]
              },
              'signals'
            ),
            isTechnical
              ? jsxs(
                  'div',
                  {
                    className: 'hsw-board-tech',
                    'data-board-tech': '1',
                    'aria-label': boardCopy.techLabel,
                    children: [
                      jsx('span', { className: 'hsw-tech-cell', children: `id=${m.db_id ?? m.id ?? '-'}` }, 't-id'),
                      jsx('span', { className: 'hsw-tech-cell', children: `seq=${boardSeq ?? '-'}` }, 't-seq'),
                      jsx('span', { className: 'hsw-tech-cell', children: `kind=${kind}` }, 't-kind'),
                      jsx('span', { className: 'hsw-tech-cell', children: `channel=#${channel}` }, 't-ch'),
                      jsx('span', { className: 'hsw-tech-cell', children: `thread=${m.thread_id || '-'}` }, 't-thread'),
                      jsx('span', { className: 'hsw-tech-cell', children: `thread_kind=${m.thread_kind || '-'}` }, 't-tkind'),
                      jsx('span', { className: 'hsw-tech-cell', children: `mentions=[${mentionsRaw.join(',')}]` }, 't-mentions'),
                      jsx('span', { className: 'hsw-tech-cell', children: `cc=[${ccRaw.join(',')}]` }, 't-cc'),
                      jsx('span', { className: 'hsw-tech-cell', children: `reactions={${reactionRawCounts}}` }, 't-reacts'),
                      jsx('span', { className: 'hsw-tech-cell', children: `delivery=${deliveryState}` }, 't-delivery'),
                      jsx('span', { className: 'hsw-tech-cell', children: `ts=${m.ts ?? '-'}` }, 't-ts')
                    ]
                  },
                  'tech'
                )
              : null,
            jsxs(
              'div',
              {
                className: 'hsw-board-actions',
                children: [
                  isLong && !isTechnical
                    ? jsx(
                        'button',
                        {
                          type: 'button',
                          className: 'hsw-link',
                          'aria-expanded': isExpanded ? 'true' : 'false',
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
  const [channelFilter, setChannelFilter] = useState('all')
  const [logView, setLogView] = useState('concise')
  const [expandedThreads, setExpandedThreads] = useState({})
  const [wrapNote, setWrapNote] = useState('')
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
  const copy = boardV2Text(dir)
  const safeDir = dir === 'rtl' ? 'rtl' : 'ltr'

  const memberBySession = useMemo(() => {
    const map = new Map()
    for (const mem of members) {
      if (mem.session) map.set(String(mem.session), mem)
    }
    return map
  }, [members])

  const wsIndex = useMemo(() => buildWorkstreamFilterIndex(data), [data])
  const effWsFilter = workstreamFilter && wsIndex.byId.has(workstreamFilter) ? workstreamFilter : 'all'
  const channelTabs = useMemo(() => boardChannelTabsFor(messages, data, copy), [messages, data, copy])
  const effChannelFilter =
    channelFilter !== 'all' && channelTabs.some(t => t.id === channelFilter) ? channelFilter : 'all'
  const toggleThread = useCallback(key => {
    setExpandedThreads(prev => ({ ...prev, [key]: !prev[key] }))
  }, [])
  const handleBoardWrap = useCallback(() => {
    if (!viewer) {
      setWrapNote(copy.wrapHint)
      return
    }
    try {
      if (host && host.composer && typeof host.composer.insertText === 'function') {
        const res = host.composer.insertText(viewer, '/swarm wrap ', { mode: 'prefix' })
        if (res && typeof res.catch === 'function') res.catch(() => {})
        if (typeof host.composer.focus === 'function') host.composer.focus(viewer)
        setWrapNote(copy.wrapReady)
        return
      }
    } catch {
      /* host composer is unavailable in SSR/stub mode */
    }
    setWrapNote(copy.wrapHint)
  }, [viewer, copy])
  const handleChannelKeyDown = useCallback(event => {
    const keys = ['ArrowLeft', 'ArrowRight', 'Home', 'End']
    if (!keys.includes(event.key)) return
    const wrap = event.currentTarget
    if (!wrap || typeof wrap.querySelectorAll !== 'function') return
    const tabs = Array.from(wrap.querySelectorAll('[role="tab"]'))
    if (!tabs.length) return
    const active = typeof document !== 'undefined' ? document.activeElement : null
    let idx = tabs.indexOf(active)
    if (idx < 0) idx = 0
    if (event.key === 'Home') idx = 0
    else if (event.key === 'End') idx = tabs.length - 1
    else if (event.key === 'ArrowRight') idx = (idx + 1) % tabs.length
    else if (event.key === 'ArrowLeft') idx = (idx - 1 + tabs.length) % tabs.length
    event.preventDefault()
    const target = tabs[idx]
    if (target && typeof target.focus === 'function') target.focus()
    const ch = target && target.getAttribute ? target.getAttribute('data-channel') : ''
    if (ch) setChannelFilter(ch)
  }, [])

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
    setChannelFilter('all')
    setQuery('')
    if (onWorkstreamFilter) onWorkstreamFilter('all')
    const hit = messages.find(x => Number(x.board_seq ?? x.seq) === Number(highlightSeq))
    const hitThread = hit ? boardThreadInfo(hit) : null
    if (hitThread) setExpandedThreads(prev => ({ ...prev, [hitThread.key]: true }))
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
      if (effChannelFilter !== 'all' && boardChannelOf(m) !== effChannelFilter) return false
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
  }, [messages, effWsFilter, effChannelFilter, wsIndex, kindFilter, senderFilter, q, memberBySession])

  const orderedRows = useMemo(
    () =>
      rows
        .slice()
        .sort((a, b) => (Number(a.board_seq ?? a.seq ?? a.db_id) || 0) - (Number(b.board_seq ?? b.seq ?? b.db_id) || 0)),
    [rows]
  )

  const feedBlocks = useMemo(() => {
    const blocks = []
    const byKey = new Map()
    for (const m of orderedRows) {
      const ti = boardThreadInfo(m)
      if (ti) {
        let entry = byKey.get(ti.key)
        if (!entry) {
          entry = { type: 'thread', key: ti.key, info: ti, members: [] }
          byKey.set(ti.key, entry)
          blocks.push(entry)
        }
        entry.members.push(m)
      } else {
        blocks.push({ type: 'msg', m })
      }
    }
    return blocks
  }, [orderedRows])

  const renderBoardCard = m => {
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
        dir: safeDir,
        copy,
        memberBySession,
        logView,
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
  }

  const hasActiveFilter = kindFilter !== 'all' || senderFilter !== 'all' || effWsFilter !== 'all' || effChannelFilter !== 'all'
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
      setChannelFilter('all')
      setExpandedThreads({})
      setWrapNote('')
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
    className: 'hsw-feed hsw-board-v2',
    dir: safeDir,
    'data-board-log-view': logView,
    'data-board-channel': effChannelFilter,
    children: [
      jsx(BoardV2Style, {}, 'b2-style'),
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
            ),
            jsxs(
              'div',
              {
                className: 'hsw-board2-tools',
                children: [
                  jsx(
                    'div',
                    {
                      className: 'hsw-log-toggle',
                      role: 'group',
                      'aria-label': copy.logView,
                      children: [
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: cn(logView === 'concise' && 'is-on'),
                            'data-log-view': 'concise',
                            'aria-pressed': logView === 'concise' ? 'true' : 'false',
                            title: copy.concise,
                            onClick: () => setLogView('concise'),
                            children: copy.concise
                          },
                          'concise'
                        ),
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: cn(logView === 'technical' && 'is-on'),
                            'data-log-view': 'technical',
                            'aria-pressed': logView === 'technical' ? 'true' : 'false',
                            title: copy.technical,
                            onClick: () => setLogView('technical'),
                            children: copy.technical
                          },
                          'technical'
                        )
                      ]
                    },
                    'log-toggle'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-wrap-btn',
                      'data-board-wrap': '1',
                      'data-board-command': '/swarm wrap',
                      'aria-label': copy.wrapTitle,
                      title: copy.wrapTitle,
                      onClick: handleBoardWrap,
                      children: copy.wrap
                    },
                    'wrap-btn'
                  )
                ]
              },
              'board2-tools'
            )
          ]
        },
        'toolbar'
      ),
      channelTabs.length > 1
        ? jsx(
            'div',
            {
              className: 'hsw-board2-bar',
              children: jsx(
                'div',
                {
                  className: 'hsw-channel-tabs',
                  role: 'tablist',
                  'aria-label': copy.channels,
                  onKeyDown: handleChannelKeyDown,
                  children: channelTabs.map(tab =>
                    jsxs(
                      'button',
                      {
                        type: 'button',
                        role: 'tab',
                        className: cn('hsw-channel-tab', effChannelFilter === tab.id && 'is-on'),
                        'data-channel': tab.id,
                        'aria-selected': effChannelFilter === tab.id ? 'true' : 'false',
                        'aria-controls': 'hsw-board-feed',
                        onClick: () => setChannelFilter(tab.id),
                        children: [
                          jsx('span', { children: tab.label }, 'lbl'),
                          jsx('span', { className: 'hsw-channel-count', children: tab.count }, 'cnt')
                        ]
                      },
                      `ch:${tab.id}`
                    )
                  )
                },
                'tabs'
              )
            },
            'channel-tabs'
          )
        : null,
      wrapNote
        ? jsx('div', { className: 'hsw-board-wrap-note', role: 'status', 'aria-live': 'polite', children: wrapNote }, 'wrap-note')
        : null,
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
                id: 'hsw-board-feed',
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
                          ...feedBlocks.map((block, blockIdx) => {
                            if (block.type === 'msg') return renderBoardCard(block.m)
                            const tMembers = block.members || []
                            const info = block.info
                            const highlightedInside = Boolean(
                              highlightSeq &&
                                tMembers.some(x => Number(x.board_seq ?? x.seq) === Number(highlightSeq))
                            )
                            const expanded = Boolean(expandedThreads[block.key]) || highlightedInside
                            const firstSeq = tMembers.length ? tMembers[0].board_seq ?? tMembers[0].seq : ''
                            const speakerNames = []
                            for (const tm of tMembers) {
                              const nm = resolveSenderLabel(tm, memberBySession)
                              if (nm && !speakerNames.includes(nm)) speakerNames.push(nm)
                            }
                            const h0 = tMembers[0] || {}
                            const hmeta =
                              (h0.huddle && typeof h0.huddle === 'object' ? h0.huddle : null) ||
                              (h0.huddle_status && typeof h0.huddle_status === 'object' ? h0.huddle_status : {}) ||
                              {}
                            const maxTurns = Number(h0.huddle_max_turns ?? hmeta.max_turns ?? h0.max_turns ?? 0) || 0
                            const turns = Number(hmeta.turns ?? tMembers.length) || tMembers.length
                            const isHuddle = info.kind === 'huddle'
                            const isFull =
                              isHuddle &&
                              (hmeta.full !== undefined ? Boolean(hmeta.full) : maxTurns > 0 && turns >= maxTurns)
                            const summaryText = isHuddle
                              ? maxTurns > 0
                                ? copy.huddleSummaryMax(turns, maxTurns)
                                : copy.huddleSummary(turns)
                              : copy.threadSummary(tMembers.length, firstSeq)
                            const partiesText = speakerNames.length
                              ? copy.huddleParties(speakerNames.map(n => `@${n}`))
                              : ''
                            const safeThreadId = String(info.id || block.key).replace(/[^a-zA-Z0-9_-]+/g, '-')
                            const bodyId = `hsw-thread-${blockIdx}-${safeThreadId}`
                            return jsxs(
                              'div',
                              {
                                className: 'hsw-thread-block',
                                'data-thread-kind': info.kind,
                                children: [
                                  jsxs(
                                    'button',
                                    {
                                      type: 'button',
                                      className: cn(
                                        'hsw-thread-pill',
                                        `is-${info.kind}`,
                                        expanded && 'is-open',
                                        isFull && 'is-full'
                                      ),
                                      'data-thread-id': info.id,
                                      'data-thread-kind': info.kind,
                                      'aria-expanded': expanded ? 'true' : 'false',
                                      'aria-controls': bodyId,
                                      title: copy.threadToggle,
                                      onClick: () => toggleThread(block.key),
                                      children: [
                                        jsx(
                                          'span',
                                          { className: 'hsw-thread-caret', 'aria-hidden': 'true', children: expanded ? '▾' : '▸' },
                                          'caret'
                                        ),
                                        jsx('span', { children: isHuddle ? copy.huddle : copy.thread }, 'kind'),
                                        jsx('span', { className: 'hsw-thread-count', children: summaryText }, 'turns'),
                                        partiesText
                                          ? jsx('span', { className: 'hsw-mono', children: partiesText }, 'parties')
                                          : null,
                                        isFull ? jsx('span', { className: 'hsw-chip', children: copy.huddleFull }, 'full') : null
                                      ]
                                    },
                                    'pill'
                                  ),
                                  expanded
                                    ? jsx(
                                        'div',
                                        {
                                          className: 'hsw-thread-body',
                                          id: bodyId,
                                          role: 'group',
                                          'aria-label': `${isHuddle ? copy.huddle : copy.thread} ${summaryText}`,
                                          children: tMembers.map(tm => renderBoardCard(tm))
                                        },
                                        'body'
                                      )
                                    : null
                                ]
                              },
                              `thread:${block.key}`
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


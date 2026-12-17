// ── Wave 28.20: Visual Outbox Staging Tray (`.swarm/outbox/`) ───────────────────────────────
//
// Batch external MCP/API mutations and IaC `apply` plans as editable dry-run cards. Every card
// can be edited before landing, approved in one `[Approve & Execute All]` batch, and rolled back
// with `/swarm undo --external` compensating descriptors. Degrades to nothing when the room has
// no staged cards; a failed action keeps the user's edits and selection for an instant retry.

const OUTBOX_KIND_LABEL = {
  iac: 'IaC plan',
  mcp: 'MCP mutation',
  api: 'API mutation',
  external: 'External mutation'
}

const outboxCardsFromData = data => {
  if (!data || typeof data !== 'object') return []
  const active = data.active_scope && typeof data.active_scope === 'object' ? data.active_scope : {}
  const raw =
    data.outbox_cards ||
    data.outbox ||
    active.outbox_cards ||
    active.outbox ||
    (data.overview && (data.overview.outbox_cards || data.overview.outbox)) ||
    []
  if (Array.isArray(raw)) return raw.filter(Boolean)
  if (raw && typeof raw === 'object' && Array.isArray(raw.cards)) return raw.cards.filter(Boolean)
  return []
}

const outboxCardKey = card => String((card && (card.card_id || card.cardId || card.id || card.approval_id)) || '')

const outboxIsPending = card => String((card && card.status) || 'pending').toLowerCase() === 'pending'

const outboxCardKind = card => {
  const kind = String((card && (card.kind || card.type)) || 'external').toLowerCase()
  if (kind.includes('iac') || kind.includes('terraform')) return 'iac'
  if (kind.includes('mcp')) return 'mcp'
  if (kind.includes('api') || kind.includes('http')) return 'api'
  return kind || 'external'
}

let OutboxTray = memo(function OutboxTray({
  t,
  ctx,
  viewer = '',
  scopeId = '',
  data,
  onMutate = null
}) {
  const initial = outboxCardsFromData(data)
  const [cards, setCards] = useState(initial)
  const [selected, setSelected] = useState(() => initial.filter(outboxIsPending).map(outboxCardKey))
  const [edits, setEdits] = useState({})
  const [openDiff, setOpenDiff] = useState({})
  const [busy, setBusy] = useState('')
  const [note, setNote] = useState('')
  const [loaded, setLoaded] = useState(false)
  const canAct = Boolean(ctx && typeof ctx.rest === 'function' && viewer)
  const targetScope = String(scopeId && scopeId !== 'all' ? scopeId : (data && data.active_scope && data.active_scope.scope_id) || '')

  const applyLoaded = list => {
    const clean = Array.isArray(list) ? list.filter(Boolean) : []
    setCards(clean)
    setSelected(clean.filter(outboxIsPending).map(outboxCardKey))
    setEdits({})
  }

  const loadCards = async () => {
    if (!canAct) return
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: targetScope || '',
          action: 'outbox_list'
        })
      })
      if (out && out.ok) {
        applyLoaded(out.cards || [])
        setLoaded(true)
        if (out.error) setNote(String(out.error))
      } else {
        setLoaded(true)
        setNote((out && out.error) || 'Outbox unavailable')
      }
    } catch {
      setLoaded(true)
      setNote('Outbox unavailable')
    }
  }

  useEffect(() => {
    if (!canAct) return
    loadCards()
  }, [viewer, targetScope, canAct])

  useEffect(() => {
    const incoming = outboxCardsFromData(data)
    if (incoming.length) {
      setCards(incoming)
      setSelected(prev => {
        const pending = incoming.filter(outboxIsPending).map(outboxCardKey)
        const keep = prev.filter(k => pending.includes(k))
        return keep.length ? keep : pending
      })
    }
  }, [data])

  if (!cards.length) return null

  const pendingKeys = cards.filter(outboxIsPending).map(outboxCardKey)
  const selectedSet = new Set(selected)
  const toggleCard = key =>
    setSelected(prev => (prev.includes(key) ? prev.filter(k => k !== key) : [...prev, key]))
  const toggleAll = () => setSelected(selected.length >= pendingKeys.length ? [] : [...pendingKeys])

  const editField = (key, field, value) =>
    setEdits(prev => ({ ...prev, [key]: { ...(prev[key] || {}), [field]: value } }))

  const currentCommand = card => {
    const key = outboxCardKey(card)
    const ed = edits[key] || {}
    return ed.command !== undefined ? ed.command : String(card.command || '')
  }

  const overridesPayload = () => {
    const out = {}
    for (const key of Object.keys(edits)) {
      const ed = edits[key] || {}
      if (ed.command !== undefined || ed.args !== undefined) {
        const card = cards.find(c => outboxCardKey(c) === key)
        out[key] = {
          ...(ed.command !== undefined ? { command: ed.command } : {}),
          ...(ed.args !== undefined ? { args: ed.args } : {}),
          ...(card ? { tool_name: card.tool_name || '' } : {})
        }
      }
    }
    return out
  }

  const approveAll = async () => {
    if (!canAct || busy || !selected.length) return
    setBusy('approve')
    setNote('')
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: targetScope || '',
          action: 'outbox_batch_approve',
          card_ids: selected,
          overrides: overridesPayload(),
          execute: true,
          approve_and_execute: true,
          reason: 'Approved & executed from Visual Outbox tray'
        })
      })
      if (out && out.ok) {
        const count = Number(out.count || (out.approved && out.approved.length) || selected.length)
        const compCount = Number((out.compensation_descriptors && out.compensation_descriptors.length) || 0)
        setNote(`Approved & executed ${count} card(s) · ${compCount} compensation descriptor(s)`)
        setEdits({})
        if (typeof onMutate === 'function') onMutate()
        await loadCards()
      } else {
        setNote((out && out.error) || 'Batch approval failed — selection kept for retry')
      }
    } catch {
      setNote('Batch approval failed — selection kept for retry')
    } finally {
      setBusy('')
    }
  }

  const rejectSelected = async () => {
    if (!canAct || busy || !selected.length) return
    setBusy('reject')
    setNote('')
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: targetScope || '',
          action: 'outbox_batch_reject',
          card_ids: selected,
          reason: 'Rejected from Visual Outbox tray'
        })
      })
      if (out && out.ok) {
        setNote(`Rejected ${Number(out.count || selected.length)} card(s)`)
        if (typeof onMutate === 'function') onMutate()
        await loadCards()
      } else {
        setNote((out && out.error) || 'Reject failed')
      }
    } catch {
      setNote('Reject failed')
    } finally {
      setBusy('')
    }
  }

  const undoExternal = async () => {
    if (!canAct || busy) return
    setBusy('undo')
    setNote('')
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: targetScope || '',
          action: 'undo_scope',
          external: true
        })
      })
      const scopes = Array.isArray(out && out.scopes) ? out.scopes : []
      const first = scopes[0] || out || {}
      const count = Number(first.compensated_count ?? (out && out.compensated_count) ?? first.reverted_count ?? 0)
      if (out && out.ok) {
        setNote(count > 0 ? `Compensated ${count} external mutation(s)` : 'No external mutations to compensate')
        if (typeof onMutate === 'function') onMutate()
        await loadCards()
      } else {
        setNote((out && out.error) || 'External undo failed')
      }
    } catch {
      setNote('External undo failed')
    } finally {
      setBusy('')
    }
  }

  return jsxs('section', {
    className: 'hsw-outbox',
    'data-hsw-outbox': '1',
    'aria-label': 'Visual Outbox staging tray',
    children: [
      jsxs('div', {
        className: 'hsw-outbox-head',
        children: [
          jsx('strong', { children: 'Visual Outbox' }, 'title'),
          jsx('span', { className: 'hsw-pill hsw-pill-wait', 'data-outbox-count': String(pendingKeys.length), children: `${pendingKeys.length} pending` }, 'cnt'),
          jsx('span', { className: 'hsw-dim hsw-mono', children: '.swarm/outbox/' }, 'dir'),
          jsx('span', { className: 'hsw-spacer' }, 'sp'),
          pendingKeys.length
            ? jsx(
                'button',
                {
                  type: 'button',
                  className: 'hsw-link',
                  'data-outbox-select-all': '1',
                  onClick: toggleAll,
                  children: selected.length >= pendingKeys.length ? 'Clear selection' : 'Select all'
                },
                'all'
              )
            : null
        ]
      }, 'head'),
      jsx('div', {
        className: 'hsw-outbox-cards',
        children: cards.map(card => {
          const key = outboxCardKey(card)
          const kind = outboxCardKind(card)
          const pending = outboxIsPending(card)
          const isChecked = selectedSet.has(key)
          const comp = card.compensation && typeof card.compensation === 'object' ? card.compensation : null
          const diffOpen = Boolean(openDiff[key])
          return jsxs('article', {
            className: cn('hsw-outbox-card', `is-${kind}`, !pending && 'is-resolved'),
            'data-outbox-card': key,
            'data-outbox-kind': kind,
            'data-outbox-status': String(card.status || 'pending'),
            children: [
              jsxs('div', {
                className: 'hsw-outbox-card-head',
                children: [
                  jsx('input', {
                    type: 'checkbox',
                    checked: isChecked,
                    disabled: !pending,
                    'aria-label': `Select ${card.title || key}`,
                    'data-outbox-select': key,
                    onChange: () => toggleCard(key)
                  }, 'chk'),
                  jsx('span', { className: 'hsw-pill', children: OUTBOX_KIND_LABEL[kind] || kind }, 'kind'),
                  jsx('strong', { className: 'hsw-outbox-title hsw-ellipsis', children: String(card.title || card.command || key) }, 'ttl'),
                  jsx('span', { className: 'hsw-dim hsw-mono', children: String(card.status || 'pending') }, 'st')
                ]
              }, 'hd'),
              pending
                ? jsx('input', {
                    type: 'text',
                    className: 'hsw-outbox-edit hsw-mono',
                    value: currentCommand(card),
                    'aria-label': `Editable dry-run command for ${card.title || key}`,
                    'data-outbox-command-input': key,
                    onChange: e => editField(key, 'command', e.target.value)
                  }, 'cmd')
                : jsx('div', { className: 'hsw-outbox-cmd hsw-mono', children: String(card.command || '') }, 'cmd'),
              card.plan_diff
                ? jsxs('div', {
                    className: 'hsw-outbox-diff',
                    children: [
                      jsx(
                        'button',
                        {
                          type: 'button',
                          className: 'hsw-link',
                          'data-outbox-diff-toggle': key,
                          onClick: () => setOpenDiff(prev => ({ ...prev, [key]: !prev[key] })),
                          children: diffOpen ? 'Hide plan diff' : 'Show plan diff'
                        },
                        'tog'
                      ),
                      diffOpen ? jsx(InlineDiffBlock, { text: String(card.plan_diff), t }, 'diff') : null
                    ]
                  }, 'diff')
                : null,
              comp
                ? jsx('div', {
                    className: 'hsw-outbox-comp hsw-dim hsw-mono',
                    'data-outbox-compensation': key,
                    children: `Undo: ${String(comp.action || 'rollback')} · ${String(comp.target || comp.command || comp.tool || '')}`
                  }, 'comp')
                : null,
              card.reason ? jsx('div', { className: 'hsw-dim hsw-outbox-reason', children: String(card.reason) }, 'why') : null
            ]
          }, key)
        })
      }, 'cards'),
      jsxs('div', {
        className: 'hsw-outbox-actions',
        children: [
          jsx(
            'button',
            {
              type: 'button',
              className: 'hsw-esc-btn is-approve',
              disabled: Boolean(busy) || !canAct || !selected.length,
              'data-outbox-action': 'approve-execute-all',
              onClick: approveAll,
              children: busy === 'approve' ? 'Approving…' : `Approve & Execute All${selected.length ? ` (${selected.length})` : ''}`
            },
            'approve'
          ),
          jsx(
            'button',
            {
              type: 'button',
              className: 'hsw-esc-btn is-cancel',
              disabled: Boolean(busy) || !canAct || !selected.length,
              'data-outbox-action': 'reject-selected',
              onClick: rejectSelected,
              children: busy === 'reject' ? 'Rejecting…' : 'Reject selected'
            },
            'reject'
          ),
          jsx(
            'button',
            {
              type: 'button',
              className: 'hsw-head-btn hsw-head-tool-btn',
              disabled: Boolean(busy) || !canAct,
              title: '/swarm undo --external',
              'data-outbox-action': 'undo-external',
              onClick: undoExternal,
              children: busy === 'undo' ? 'Compensating…' : 'Undo external (/swarm undo --external)'
            },
            'undo'
          )
        ]
      }, 'actions'),
      note ? jsx('div', { className: 'hsw-dim hsw-mono hsw-outbox-note', 'data-outbox-note': note, role: 'status', children: note }, 'note') : null
    ]
  })
})

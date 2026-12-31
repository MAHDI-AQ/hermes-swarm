// ── Wave 28.20: Visual Outbox Staging Tray (`.swarm/outbox/`) ───────────────────────────────
//
// Batch external MCP/API mutations and IaC `apply` plans as editable dry-run cards. Every card
// can be edited before landing, approved in one `[Approve & Execute All]` batch, and rolled back
// with `/swarm undo --external` compensating descriptors. Degrades to nothing when the room has
// no staged cards; a failed action keeps the user's edits and selection for an instant retry.

const outboxKindLabel = (t, kind) => {
  if (kind === 'iac') return t('outbox.kindIac')
  if (kind === 'mcp') return t('outbox.kindMcp')
  if (kind === 'api') return t('outbox.kindApi')
  if (kind === 'external') return t('outbox.kindExternal')
  return kind || t('outbox.kindExternal')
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

const OutboxTray = memo(function OutboxTray({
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
  const [confirmUndoExt, setConfirmUndoExt] = useState(false)
  const [note, setNote] = useState('')
  const [loaded, setLoaded] = useState(false)
  const [outboxLimit, setOutboxLimit] = useState(5)
  const selectionInitializedRef = useRef(false)
  const userModifiedSelectionRef = useRef(false)
  const canAct = Boolean(ctx && typeof ctx.rest === 'function' && viewer)
  const targetScope = String(scopeId && scopeId !== 'all' ? scopeId : (data && data.active_scope && data.active_scope.scope_id) || '')

  useEffect(() => {
    if (!confirmUndoExt) return undefined
    const timer = setTimeout(() => setConfirmUndoExt(false), 6000)
    return () => clearTimeout(timer)
  }, [confirmUndoExt])

  const applyLoaded = (list, { preserveEdits = false } = {}) => {
    const clean = Array.isArray(list) ? list.filter(Boolean) : []
    setCards(clean)
    setSelected(prev => {
      const pending = clean.filter(outboxIsPending).map(outboxCardKey)
      if (!preserveEdits && !userModifiedSelectionRef.current) {
        selectionInitializedRef.current = true
        return pending
      }
      if (!selectionInitializedRef.current && !userModifiedSelectionRef.current) {
        selectionInitializedRef.current = true
        return pending
      }
      const keep = prev.filter(k => pending.includes(k))
      return keep
    })
    if (!preserveEdits) setEdits({})
  }

  const loadCards = async ({ preserveEdits = false } = {}) => {
    if (!canAct) return
    const scopeParam = targetScope ? `&scope_id=${encodeURIComponent(targetScope)}` : ''
    const storedParam = storedSessionQueryParam(viewer, resolveStoredSessionForViewer(viewer))
    try {
      let out = null
      try {
        out = await ctx.rest(`/outbox?viewer=${encodeURIComponent(viewer)}${scopeParam}${storedParam}`)
      } catch {
        out = null
      }
      // Graceful fallback for older gateways that have not yet mounted read-only GET /outbox.
      if (!out || (out.ok === false && (out.error_code === 'not_found' || out.http_status === 404 || out.http_status === 405))) {
        out = await ctx.rest('/say', {
          method: 'POST',
          body: withStoredSessionBody(viewer, {
            viewer,
            scope_id: targetScope || '',
            action: 'outbox_list'
          })
        })
      }
      if (out && out.ok) {
        applyLoaded(out.cards || [], { preserveEdits })
        setLoaded(true)
        if (out.error) setNote(String(out.error))
      } else {
        setLoaded(true)
        setNote((out && out.error) || t('outbox.unavailable'))
      }
    } catch {
      setLoaded(true)
      setNote(t('outbox.unavailable'))
    }
  }

  const incomingPendingCount = Number(
    (data && (data.outbox_pending_count ?? (data.active_scope && data.active_scope.outbox_pending_count) ?? (data.counts && data.counts.outbox_pending))) ?? -1
  )
  const prevPendingCountRef = useRef(incomingPendingCount)

  useEffect(() => {
    selectionInitializedRef.current = false
    userModifiedSelectionRef.current = false
    if (!canAct) return
    loadCards()
  }, [viewer, targetScope, canAct])

  useEffect(() => {
    if (!canAct || incomingPendingCount < 0) return
    if (prevPendingCountRef.current !== incomingPendingCount) {
      prevPendingCountRef.current = incomingPendingCount
      loadCards({ preserveEdits: true })
    }
  }, [incomingPendingCount, canAct])

  useEffect(() => {
    const incoming = outboxCardsFromData(data)
    if (incoming.length) {
      setCards(incoming)
      setSelected(prev => {
        const pending = incoming.filter(outboxIsPending).map(outboxCardKey)
        if (!selectionInitializedRef.current && !userModifiedSelectionRef.current) {
          selectionInitializedRef.current = true
          return pending
        }
        return prev.filter(k => pending.includes(k))
      })
    }
  }, [data])

  if (!cards.length) return null

  const pendingKeys = cards.filter(outboxIsPending).map(outboxCardKey)
  const selectedSet = new Set(selected)
  const toggleCard = key => {
    userModifiedSelectionRef.current = true
    setSelected(prev => (prev.includes(key) ? prev.filter(k => k !== key) : [...prev, key]))
  }
  const toggleAll = () => {
    userModifiedSelectionRef.current = true
    setSelected(selected.length >= pendingKeys.length ? [] : [...pendingKeys])
  }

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
          reason: t('outbox.approveReason')
        })
      })
      if (out && out.ok) {
        const count = Number(out.count || (out.approved && out.approved.length) || selected.length)
        const compCount = Number((out.compensation_descriptors && out.compensation_descriptors.length) || 0)
        const isDryRun = Boolean(out.dry_run || out.execution_mode === 'dry_run')
        setNote(isDryRun ? t('outbox.approvedDryRunNote', count, compCount) : t('outbox.approvedNote', count, compCount))
        setEdits({})
        if (typeof onMutate === 'function') onMutate()
        await loadCards()
      } else {
        setNote((out && out.error) || t('outbox.approveFailed'))
      }
    } catch {
      setNote(t('outbox.approveFailed'))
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
          reason: t('outbox.rejectReason')
        })
      })
      if (out && out.ok) {
        setNote(t('outbox.rejectedNote', Number(out.count || selected.length)))
        if (typeof onMutate === 'function') onMutate()
        await loadCards()
      } else {
        setNote((out && out.error) || t('outbox.rejectFailed'))
      }
    } catch {
      setNote(t('outbox.rejectFailed'))
    } finally {
      setBusy('')
    }
  }

  const undoExternal = async () => {
    if (!canAct || busy) return
    if (!confirmUndoExt) {
      setConfirmUndoExt(true)
      return
    }
    setConfirmUndoExt(false)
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
        setNote(count > 0 ? t('outbox.compensatedNote', count) : t('outbox.noCompensation'))
        if (typeof onMutate === 'function') onMutate()
        await loadCards()
      } else {
        setNote((out && out.error) || t('outbox.undoFailed'))
      }
    } catch {
      setNote(t('outbox.undoFailed'))
    } finally {
      setBusy('')
    }
  }

  return jsxs('section', {
    className: 'hsw-outbox',
    'data-hsw-outbox': '1',
    'aria-label': t('outbox.ariaLabel'),
    children: [
      jsxs('div', {
        className: 'hsw-outbox-head',
        children: [
          jsx('strong', { children: t('outbox.title') }, 'title'),
          jsx('span', { className: 'hsw-pill hsw-pill-wait', 'data-outbox-count': String(pendingKeys.length), children: t('outbox.pendingCount', pendingKeys.length) }, 'cnt'),
          jsx('span', {
            className: 'hsw-dim',
            title: '.swarm/outbox/',
            children: (() => {
              const v = t('outbox.locationHint')
              return v && v !== 'outbox.locationHint' ? v : 'Staged actions'
            })()
          }, 'dir'),
          jsx('span', { className: 'hsw-spacer' }, 'sp'),
          pendingKeys.length
            ? jsx(
                'button',
                {
                  type: 'button',
                  className: 'hsw-link',
                  'data-outbox-select-all': '1',
                  onClick: toggleAll,
                  children: selected.length >= pendingKeys.length ? t('outbox.clearSelection') : t('outbox.selectAll')
                },
                'all'
              )
            : null
        ]
      }, 'head'),
      jsx('div', {
        className: 'hsw-outbox-cards',
        children: cards.slice(0, outboxLimit).map(card => {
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
                    'aria-label': t('outbox.selectCard', card.title || key),
                    'data-outbox-select': key,
                    onChange: () => toggleCard(key)
                  }, 'chk'),
                  jsx('span', { className: 'hsw-pill', children: outboxKindLabel(t, kind) }, 'kind'),
                  jsx('strong', { className: 'hsw-outbox-title hsw-ellipsis', children: String(card.title || card.command || key) }, 'ttl'),
                  jsx('span', { className: 'hsw-dim hsw-mono', children: String(card.status || 'pending') }, 'st')
                ]
              }, 'hd'),
              pending
                ? jsx('input', {
                    type: 'text',
                    className: 'hsw-outbox-edit hsw-mono',
                    value: currentCommand(card),
                    'aria-label': t('outbox.editCommandAria', card.title || key),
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
                          children: diffOpen ? t('outbox.hideDiff') : t('outbox.showDiff')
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
                    children: t('outbox.undoLabel', String(comp.action || 'rollback'), String(comp.target || comp.command || comp.tool || ''))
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
              children: busy === 'approve' ? t('outbox.approving') : t('outbox.approveAll', selected.length)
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
              children: busy === 'reject' ? t('outbox.rejecting') : t('outbox.rejectSelected')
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
              'data-outbox-action': confirmUndoExt ? 'confirm-undo-external' : 'undo-external',
              onClick: undoExternal,
              onKeyDown: e => {
                if (isImeComposing(e)) return
                if (e.key === 'Escape' && confirmUndoExt) {
                  e.stopPropagation()
                  setConfirmUndoExt(false)
                }
              },
              children: busy === 'undo' ? t('outbox.compensating') : confirmUndoExt ? t('budget.confirmUndo') : t('outbox.undoExternal')
            },
            'undo'
          )
        ]
      }, 'actions'),
      note ? jsx('div', { className: 'hsw-dim hsw-mono hsw-outbox-note', 'data-outbox-note': note, role: 'status', children: note }, 'note') : null,
      cards.length > outboxLimit || outboxLimit > 5
        ? jsxs('div', {
            className: 'hsw-more-bar',
            children: [
              cards.length > outboxLimit
                ? jsx('button', {
                    type: 'button',
                    className: 'hsw-more-btn',
                    onClick: () => setOutboxLimit(v => v + 5),
                    children: t('overview.showMore', cards.length - outboxLimit)
                  }, 'more')
                : null,
              outboxLimit > 5
                ? jsx('button', {
                    type: 'button',
                    className: 'hsw-more-btn',
                    onClick: () => setOutboxLimit(5),
                    children: t('overview.rev.showLess')
                  }, 'less')
                : null
            ]
          }, 'ob-more')
        : null
    ]
  })
})

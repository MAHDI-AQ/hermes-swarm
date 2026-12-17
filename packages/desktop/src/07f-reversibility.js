// ── Reversibility: paused-scope card, proof capsule and Undo merge (v26.0 Wave 3.3) ──────────
//
// Three small cockpit surfaces backed by the gateway's existing `/say` write route:
//
//   * `PausedScopeCard` — appears whenever the active scope's `loop_spec.suspended` is true (the
//     exact state `/swarm pause` writes, already present in the v3 state payload). Resume calls the
//     `resume_scope` action, which clears the flag in-process and wakes the coordinator; Cancel
//     calls the existing `cancel_scope` action, which cancels and closes cleanly.
//   * `ProofCapsuleButton` — asks the gateway to build + serve the self-contained HTML capsule,
//     then downloads the served artifact bytes as a file. No external request is made by the file.
//   * `UndoMergeButton` — reverts only the swarm's landed range (`undo_scope`); the gateway keeps
//     the old tip on a backup ref and leaves unrelated dirty paths alone.
//
// Everything degrades to a typed note and never throws into React: a failing gateway action sets a
// local error string, and every button is disabled while in flight.

const revScopeId = (data, scopeId) => {
  const active = (data && data.active_scope) || {}
  let raw = String(scopeId && scopeId !== 'all' ? scopeId : active.scope_id || '').trim()
  if (!raw || raw === 'all') {
    const root = (data && (data.root_swarm || data.swarm)) || {}
    raw = String(root.id || root.root_swarm_id || '').trim()
  }
  return raw === 'all' ? '' : raw
}

const revSuspended = data => {
  const active = (data && data.active_scope) || {}
  const spec = (active.loop_spec && typeof active.loop_spec === 'object' && active.loop_spec) || {}
  return Boolean(
    spec.suspended ??
      (data && (data.suspended ?? ((data.overview || {}).suspended)))
  )
}

const revClosed = data =>
  Boolean((data && data.status && data.status.closed) || (data && data.active_scope && data.active_scope.closed_ts))

const revHasLanding = data => {
  const active = (data && data.active_scope) || {}
  const integration = (data && data.integration) || {}
  const landed =
    (data && (data.git_landed_sha || data.landed_sha)) ||
    active.git_landed_sha ||
    ((data && data.receipt) || {}).git_landed_sha ||
    integration.landed_sha ||
    ''
  return Boolean(String(landed || '').trim() || integration.applied)
}

const revDownloadTextFile = (text, filename, mime) => {
  try {
    if (typeof document === 'undefined' || typeof URL === 'undefined' || typeof Blob === 'undefined') return false
    const blob = new Blob([String(text || '')], { type: mime || 'text/html' })
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = filename || 'capsule.html'
    anchor.rel = 'noopener'
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    setTimeout(() => URL.revokeObjectURL(url), 4000)
    return true
  } catch {
    return false
  }
}

const revPost = async (ctx, viewer, scopeId, body) => {
  const payload = withStoredSessionBody(viewer, {
    viewer,
    scope_id: scopeId || '',
    ...body
  })
  return ctx.rest('/say', { method: 'POST', body: payload })
}

const PausedScopeCard = memo(function PausedScopeCard({ t, ctx, viewer, scopeId = '', data, onMutate = null }) {
  const [busy, setBusy] = useState('')
  const [note, setNote] = useState('')
  const suspended = revSuspended(data)
  const closed = revClosed(data)
  const target = revScopeId(data, scopeId)
  const canAct = Boolean(ctx && typeof ctx.rest === 'function' && viewer && target)
  if (!suspended || closed) return null

  const act = async action => {
    if (!canAct || busy) return
    if (action === 'cancel_scope' && typeof window !== 'undefined' && typeof window.confirm === 'function') {
      if (!window.confirm(t('overview.rev.cancelConfirm'))) return
    }
    setBusy(action)
    setNote('')
    try {
      const out = await revPost(ctx, viewer, target, {
        action,
        body: action === 'resume_scope' ? 'resumed from cockpit' : 'cancelled from cockpit'
      })
      if (out && out.ok) {
        setNote(action === 'resume_scope' ? t('overview.rev.resumed') : t('overview.rev.cancelled'))
        if (typeof onMutate === 'function') onMutate()
      } else {
        setNote(action === 'resume_scope' ? t('overview.rev.resumeFailed') : t('overview.rev.cancelFailed'))
      }
    } catch {
      setNote(action === 'resume_scope' ? t('overview.rev.resumeFailed') : t('overview.rev.cancelFailed'))
    } finally {
      setBusy('')
    }
  }

  return jsxs('section', {
    className: 'hsw-card hsw-paused-scope',
    'data-paused-scope': target || '1',
    'data-paused-suspended': '1',
    role: 'status',
    'aria-label': t('overview.rev.pausedTitle'),
    children: [
      jsxs('div', {
        className: 'hsw-paused-head',
        children: [
          jsx('span', { className: 'hsw-pill hsw-pill-wait', children: '❚❚' }, 'glyph'),
          jsx('strong', { children: t('overview.rev.pausedTitle') }, 'title'),
          jsx('span', { className: 'hsw-spacer' }, 'sp'),
          note ? jsx('span', { className: 'hsw-dim hsw-mono', 'data-paused-note': note, children: note }, 'note') : null
        ]
      }, 'head'),
      jsx('p', { className: 'hsw-dim', children: t('overview.rev.pausedHint') }, 'hint'),
      jsxs('div', {
        className: 'hsw-paused-actions',
        children: [
          jsx(
            'button',
            {
              type: 'button',
              className: 'hsw-esc-btn is-approve',
              'data-paused-action': 'resume',
              disabled: !canAct || Boolean(busy),
              onClick: () => act('resume_scope'),
              children: busy === 'resume_scope' ? t('overview.rev.resume') + '…' : t('overview.rev.resume')
            },
            'resume'
          ),
          jsx(
            'button',
            {
              type: 'button',
              className: 'hsw-esc-btn is-cancel',
              'data-paused-action': 'cancel',
              disabled: !canAct || Boolean(busy),
              onClick: () => act('cancel_scope'),
              children: busy === 'cancel_scope' ? t('overview.rev.cancel') + '…' : t('overview.rev.cancel')
            },
            'cancel'
          )
        ]
      }, 'actions')
    ]
  })
})

const ProofCapsuleButton = memo(function ProofCapsuleButton({ t, ctx, viewer, scopeId = '', data, onMutate = null }) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const target = revScopeId(data, scopeId)
  const canAct = Boolean(ctx && typeof ctx.rest === 'function' && viewer && target)

  const exportCapsule = async () => {
    if (!canAct || busy) return
    setBusy(true)
    setNote('')
    try {
      const out = await revPost(ctx, viewer, target, { action: 'export_capsule' })
      if (!out || !out.ok) {
        setNote(t('overview.rev.capsuleFailed'))
        return
      }
      let saved = false
      if (out.artifact_id) {
        const art = await ctx.rest(
          `/artifact?artifact_id=${encodeURIComponent(out.artifact_id)}&viewer=${encodeURIComponent(viewer)}`
        )
        const text = art && art.ok !== false ? art.text || '' : ''
        saved = revDownloadTextFile(text, out.filename, 'text/html')
      }
      setNote(saved ? t('overview.rev.capsuleReady') : out.path || t('overview.rev.capsuleReady'))
      if (typeof onMutate === 'function') onMutate()
    } catch {
      setNote(t('overview.rev.capsuleFailed'))
    } finally {
      setBusy(false)
    }
  }

  if (!canAct) return null
  return jsxs('span', {
    className: 'hsw-rev-action',
    'data-rev-action': 'capsule',
    children: [
      jsx(
        'button',
        {
          type: 'button',
          className: 'hsw-head-btn hsw-head-tool-btn',
          disabled: busy,
          onClick: exportCapsule,
          title: t('overview.rev.capsule'),
          children: busy ? t('overview.rev.capsuleBusy') : t('overview.rev.capsule')
        },
        'btn'
      ),
      note ? jsx('span', { className: 'hsw-dim hsw-mono hsw-rev-note', 'data-rev-note': note, children: note }, 'note') : null
    ]
  })
})

const UndoMergeButton = memo(function UndoMergeButton({ t, ctx, viewer, scopeId = '', data, onMutate = null, force = false }) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const target = revScopeId(data, scopeId)
  const canAct = Boolean(ctx && typeof ctx.rest === 'function' && viewer && target)
  const hasLanding = revHasLanding(data) || force
  if (!canAct || !hasLanding) return null

  const undo = async () => {
    if (busy) return
    if (typeof window !== 'undefined' && typeof window.confirm === 'function') {
      if (!window.confirm(t('overview.rev.undoConfirm'))) return
    }
    setBusy(true)
    setNote('')
    try {
      const out = await revPost(ctx, viewer, target, { action: 'undo_scope' })
      if (out && out.ok) {
        const scopes = Array.isArray(out.scopes) ? out.scopes : []
        const first = scopes[0] || out
        const count = Number(first.reverted_count || out.reverted_count || 0)
        setNote(count > 0 ? t('overview.rev.undoDone', count) : t('overview.rev.undoNoop'))
        if (typeof onMutate === 'function') onMutate()
      } else {
        setNote((out && out.error) || t('overview.rev.undoFailed'))
      }
    } catch {
      setNote(t('overview.rev.undoFailed'))
    } finally {
      setBusy(false)
    }
  }

  return jsxs('span', {
    className: 'hsw-rev-action',
    'data-rev-action': 'undo',
    children: [
      jsx(
        'button',
        {
          type: 'button',
          className: 'hsw-head-btn hsw-head-tool-btn is-danger',
          disabled: busy,
          onClick: undo,
          title: t('overview.rev.undo'),
          children: busy ? t('overview.rev.undoBusy') : t('overview.rev.undo')
        },
        'btn'
      ),
      note ? jsx('span', { className: 'hsw-dim hsw-mono hsw-rev-note', 'data-rev-note': note, children: note }, 'note') : null
    ]
  })
})


// ── Wave 28.20: 🔴/🟡/🟢 Attention-Zone Receipt & compensating external undo ────────────────

const revAttentionSource = data => {
  if (!data || typeof data !== 'object') return null
  const active = data.active_scope && typeof data.active_scope === 'object' ? data.active_scope : {}
  const receipt = data.review_receipt || data.completion_receipt || data.receipt || active.review_receipt || active.completion_receipt || {}
  const zones =
    data.attention_zones ||
    receipt.attention_zones ||
    active.attention_zones ||
    (receipt.zones && typeof receipt.zones === 'object' ? receipt : null)
  if (zones && (zones.red || zones.yellow || zones.green || zones.zones)) {
    const parked =
      (Array.isArray(zones.parked_followups) && zones.parked_followups) ||
      (Array.isArray(receipt.parked_followups) && receipt.parked_followups) ||
      (Array.isArray(data.parked_followups) && data.parked_followups) ||
      []
    return { zones, parked }
  }
  const parked =
    (Array.isArray(data.parked_followups) && data.parked_followups) ||
    (Array.isArray(receipt.parked_followups) && receipt.parked_followups) ||
    []
  if (parked.length) {
    return {
      zones: {
        red: parked.map((p, i) => ({
          id: `parked-${i}`,
          kind: 'parked_followup',
          title: (p && (p.title || p.path)) || `Parked follow-up ${i + 1}`,
          detail: (p && (p.reason || p.detail)) || 'Flagged by the anti-gold-plating gate',
          zone: 'red',
          emoji: '🔴'
        })),
        yellow: [],
        green: [],
        counts: { red: parked.length, yellow: 0, green: 0, total: parked.length },
        parked_followups: parked,
        momentum_chips: []
      },
      parked
    }
  }
  return null
}

const revZoneList = (zones, key) => {
  const node = zones && zones.zones && zones.zones[key]
  if (node && Array.isArray(node.items)) return node.items
  const direct = zones && zones[key]
  return Array.isArray(direct) ? direct : []
}

const revZoneCount = (zones, key) => {
  const list = revZoneList(zones, key)
  const node = zones && zones.zones && zones.zones[key]
  if (!list.length && node && Number(node.count)) return Number(node.count)
  return list.length
}

const revParkedFollowups = (zones, parked) => {
  const list = Array.isArray(parked) ? parked : []
  if (list.length) return list
  if (zones && Array.isArray(zones.parked_followups)) return zones.parked_followups
  return revZoneList(zones, 'red').filter(it => it && (it.kind === 'parked_followup' || it.parked === true))
}

const revMomentumChips = zones => {
  const chips = zones && Array.isArray(zones.momentum_chips) ? zones.momentum_chips : []
  if (chips.length) return chips
  return [
    { id: 'approve_all', label: 'Approve & land', action: 'approve_all', tone: 'primary' },
    { id: 'request_changes', label: 'Request changes', action: 'request_changes', tone: 'neutral' }
  ]
}

const AttentionZoneReceipt = memo(function AttentionZoneReceipt({
  t,
  ctx,
  viewer = '',
  scopeId = '',
  data,
  onMutate = null,
  onMomentum = null
}) {
  const src = revAttentionSource(data)
  if (!src) return null
  const { zones, parked } = src
  const parkedList = revParkedFollowups(zones, parked)
  const chips = revMomentumChips(zones)
  const canPost = Boolean(ctx && typeof ctx.rest === 'function' && viewer)
  const sendChip = async chip => {
    if (typeof onMomentum === 'function') {
      try {
        onMomentum(chip)
      } catch {
        /* optional */
      }
    }
    if (!canPost || !chip) return
    if (chip.action === 'request_changes' || chip.action === 'focus_red' || chip.action === 'approve_all' || chip.action === 'undo') return
    try {
      await revPost(ctx, viewer, revScopeId(data, scopeId), { action: chip.action || 'say', body: chip.label || '' })
      if (typeof onMutate === 'function') onMutate()
    } catch {
      /* chip actions degrade silently */
    }
  }
  const zoneBlock = (key, emoji, label, node, collapsed) => {
    const items = revZoneList(zones, key)
    const count = Math.max(items.length, revZoneCount(zones, key))
    if (!count && !items.length) return null
    const summary = `${emoji} ${label}`
    const row = jsxs(
      'div',
      {
        className: `hsw-attn-zone is-${key}`,
        'data-attention-zone': key,
        'data-attention-count': String(count),
        children: [
          jsx('div', { className: 'hsw-attn-zone-head', children: summary }, 'hd'),
          items.length
            ? jsx(
                'ul',
                {
                  className: 'hsw-attn-zone-list',
                  children: items.map((it, idx) =>
                    jsx(
                      'li',
                      {
                        className: 'hsw-attn-item',
                        'data-attn-kind': String((it && it.kind) || 'item'),
                        children: jsxs('span', {
                          children: [
                            jsx('strong', { children: String((it && (it.title || it.path)) || `Item ${idx + 1}`) }, 't'),
                            key === 'yellow' && it && it.why
                              ? jsx('span', { className: 'hsw-dim', children: ` — ${String(it.why)}` }, 'w')
                              : it && it.detail
                                ? jsx('span', { className: 'hsw-dim', children: ` — ${String(it.detail)}` }, 'd')
                                : null
                          ]
                        })
                      },
                      String((it && it.id) || `${key}-${idx}`)
                    )
                  )
                },
                'list'
              )
            : null
        ]
      },
      key
    )
    if (!collapsed) return row
    return jsxs('details', { className: 'hsw-attn-zone-details', 'data-attention-zone-details': key, children: [jsx('summary', { children: summary }, 'sum'), row] }, key)
  }
  return jsxs('section', {
    className: 'hsw-attn-zones',
    'data-attention-zones': '1',
    'data-attention-show-first': String((zones && zones.show_first) || 'red'),
    'aria-label': 'Attention Zone receipt',
    children: [
      jsx('div', { className: 'hsw-attn-title', children: 'Attention Zones' }, 'title'),
      zoneBlock('red', '🔴', 'Red Zone', zones, false),
      zoneBlock('yellow', '🟡', 'Yellow Zone', zones, false),
      zoneBlock('green', '🟢', 'Green Zone', zones, true),
      parkedList.length
        ? jsxs('div', {
            className: 'hsw-attn-parked',
            'data-parked-followups': String(parkedList.length),
            children: [
              jsx('strong', { children: `Parked follow-ups (${parkedList.length})` }, 'h'),
              jsx('ul', {
                className: 'hsw-attn-parked-list',
                children: parkedList.map((p, idx) =>
                  jsx('li', { children: `${(p && (p.path || p.title)) || p} — ${(p && (p.reason || p.detail)) || 'out of scope'}` }, `pf-${idx}`)
                )
              }, 'list')
            ]
          }, 'parked')
        : null,
      jsx('div', {
        className: 'hsw-attn-chips',
        'data-momentum-chips': String(chips.length),
        children: chips.map(chip =>
          jsx(
            'button',
            {
              type: 'button',
              className: 'hsw-pill hsw-attn-chip',
              'data-hsw-momentum-chip': String(chip.action || chip.id || 'chip'),
              onClick: () => sendChip(chip),
              children: String(chip.label || chip.action || 'Next')
            },
            String(chip.id || chip.action || chip.label)
          )
        )
      }, 'chips')
    ]
  })
})

const UndoExternalButton = memo(function UndoExternalButton({ t, ctx, viewer, scopeId = '', data, onMutate = null }) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const target = revScopeId(data, scopeId)
  const canAct = Boolean(ctx && typeof ctx.rest === 'function' && viewer && target)
  if (!canAct) return null
  const undoExternal = async () => {
    if (busy) return
    setBusy(true)
    setNote('')
    try {
      const out = await revPost(ctx, viewer, target, { action: 'undo_scope', external: true })
      const scopes = Array.isArray(out && out.scopes) ? out.scopes : []
      const first = scopes[0] || out || {}
      const count = Number(first.compensated_count ?? out?.compensated_count ?? first.reverted_count ?? 0)
      if (out && out.ok) {
        setNote(count > 0 ? `Compensated ${count} external mutation(s)` : 'No external mutations to compensate')
        if (typeof onMutate === 'function') onMutate()
      } else {
        setNote((out && out.error) || 'External undo failed')
      }
    } catch {
      setNote('External undo failed')
    } finally {
      setBusy(false)
    }
  }
  return jsxs('span', {
    className: 'hsw-rev-action',
    'data-rev-action': 'undo-external',
    children: [
      jsx(
        'button',
        {
          type: 'button',
          className: 'hsw-head-btn hsw-head-tool-btn',
          disabled: busy,
          title: '/swarm undo --external',
          'data-hsw-undo-external': '1',
          onClick: undoExternal,
          children: busy ? 'Compensating…' : 'Undo external'
        },
        'btn'
      ),
      note ? jsx('span', { className: 'hsw-dim hsw-mono hsw-rev-note', 'data-rev-note': note, children: note }, 'note') : null
    ]
  })
})

const ReversibilityStrip = memo(function ReversibilityStrip({ t, ctx, viewer, scopeId = '', data, onMutate = null }) {
  const target = revScopeId(data, scopeId)
  if (!target) return null
  return jsxs('div', {
    className: 'hsw-rev-strip',
    'data-rev-strip': '1',
    children: [
      jsx(ProofCapsuleButton, { t, ctx, viewer, scopeId: target, data }, 'capsule'),
      jsx(UndoMergeButton, { t, ctx, viewer, scopeId: target, data, onMutate }, 'undo'),
      jsx(UndoExternalButton, { t, ctx, viewer, scopeId: target, data, onMutate }, 'undo-external'),
      jsx(AttentionZoneReceipt, { t, ctx, viewer, scopeId: target, data, onMutate }, 'attention-zones')
    ]
  })
})

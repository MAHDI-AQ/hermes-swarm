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

const ReversibilityStrip = memo(function ReversibilityStrip({ t, ctx, viewer, scopeId = '', data, onMutate = null }) {
  const target = revScopeId(data, scopeId)
  if (!target) return null
  return jsxs('div', {
    className: 'hsw-rev-strip',
    'data-rev-strip': '1',
    children: [
      jsx(ProofCapsuleButton, { t, ctx, viewer, scopeId: target, data }, 'capsule'),
      jsx(UndoMergeButton, { t, ctx, viewer, scopeId: target, data, onMutate }, 'undo')
    ]
  })
})

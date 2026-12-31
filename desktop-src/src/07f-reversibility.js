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
  const st = (data && data.status) || {}
  const spec =
    (active.loop_spec && typeof active.loop_spec === 'object' && active.loop_spec) ||
    (data && data.loop_spec && typeof data.loop_spec === 'object' && data.loop_spec) ||
    {}
  const ps =
    (st.pause_summary && typeof st.pause_summary === 'object' && st.pause_summary) ||
    (active.pause_summary && typeof active.pause_summary === 'object' && active.pause_summary) ||
    (data && data.pause_summary && typeof data.pause_summary === 'object' && data.pause_summary) ||
    null
  if (ps && (ps.paused === true || (ps.kind && ps.kind !== 'none' && ps.kind !== 'running'))) return true
  if (st.suspended || st.budget_frozen || String(st.run_status || '').toLowerCase() === 'paused') return true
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

const revBudgetSummary = data => {
  if (!data || typeof data !== 'object') return null
  const active = data.active_scope && typeof data.active_scope === 'object' ? data.active_scope : {}
  const status = data.status && typeof data.status === 'object' ? data.status : {}
  const camp = data.campaign && typeof data.campaign === 'object' ? data.campaign : {}
  if (active.budget_summary && typeof active.budget_summary === 'object') return active.budget_summary
  if (status.budget_summary && typeof status.budget_summary === 'object') return status.budget_summary
  if (camp.budget_status && typeof camp.budget_status === 'object') return camp.budget_status
  return null
}

const revFormatCap = (dim, val) => {
  const n = Number(val) || 0
  if (n <= 0) return '0'
  if (String(dim || '').includes('cost')) return `$${n.toFixed(2)}`
  if (n >= 1e6) return `${(n / 1e6).toFixed(2)}M`
  if (n >= 1000) return `${Math.round(n / 1000)}k`
  return String(Math.round(n))
}

const PausedScopeCard = memo(function PausedScopeCard({ t, ctx, viewer, scopeId = '', data, onMutate = null }) {
  const [busy, setBusy] = useState('')
  const [note, setNote] = useState('')
  const [noteErr, setNoteErr] = useState(false)
  const [confirmCancel, setConfirmCancel] = useState(false)
  const [customOpen, setCustomOpen] = useState(false)
  const [customTokens, setCustomTokens] = useState('')
  const [customUncached, setCustomUncached] = useState('')
  const [customCost, setCustomCost] = useState('')
  useEffect(() => {
    if (!confirmCancel) return undefined
    const timer = setTimeout(() => setConfirmCancel(false), 6000)
    return () => clearTimeout(timer)
  }, [confirmCancel])

  const suspended = revSuspended(data)
  const closed = revClosed(data)
  const cancelled = isSwarmCancelled(data)
  const bs = revBudgetSummary(data)
  const budgetFrozen = Boolean(bs && (bs.frozen || String(bs.status || '').toLowerCase() === 'freeze_100'))
  const activeScopePre = (data && data.active_scope) || {}
  const stObjPre = (data && data.status && typeof data.status === 'object' && data.status) || {}
  const pauseSummaryPre =
    (stObjPre.pause_summary && typeof stObjPre.pause_summary === 'object' && stObjPre.pause_summary) ||
    (activeScopePre.pause_summary && typeof activeScopePre.pause_summary === 'object' && activeScopePre.pause_summary) ||
    (data && data.pause_summary && typeof data.pause_summary === 'object' && data.pause_summary) ||
    null
  const pauseAnchorSec = Number(pauseSummaryPre && (pauseSummaryPre.last_progress_ts || pauseSummaryPre.since_ts)) || 0
  const pauseFallbackSec = Number(pauseSummaryPre && (pauseSummaryPre.idle_seconds ?? pauseSummaryPre.age_s)) || 0
  const livePauseIdleSec = useLiveAgeSeconds(pauseAnchorSec > 0 ? pauseAnchorSec * 1000 : 0, pauseFallbackSec)
  const target = revScopeId(data, scopeId)
  const canAct = Boolean(ctx && typeof ctx.rest === 'function' && viewer && target)
  if ((!suspended && !budgetFrozen) || closed || cancelled) return null

  const activeScope = (data && data.active_scope) || {}
  const stObj = (data && data.status && typeof data.status === 'object' && data.status) || {}
  const pauseSummary =
    (stObj.pause_summary && typeof stObj.pause_summary === 'object' && stObj.pause_summary) ||
    (activeScope.pause_summary && typeof activeScope.pause_summary === 'object' && activeScope.pause_summary) ||
    (data && data.pause_summary && typeof data.pause_summary === 'object' && data.pause_summary) ||
    null
  const spec =
    (activeScope.loop_spec && typeof activeScope.loop_spec === 'object' && activeScope.loop_spec) ||
    (data && data.loop_spec && typeof data.loop_spec === 'object' && data.loop_spec) ||
    {}
  const counts = (data && (data.tree_counts || data.counts)) || {}
  const activeCount = Number(counts.active) || 0
  const suspendReason = String(
    (pauseSummary && (pauseSummary.reason || pauseSummary.reason_code)) ||
      spec.suspend_reason ||
      (data && data.suspend_reason) ||
      (bs && bs.freeze_reason) ||
      ''
  ).trim()
  const pauseReasonCode = String((pauseSummary && pauseSummary.reason_code) || '').trim()
  const pauseIdleSec = livePauseIdleSec
  const stoppedSteps = pauseSummary && Array.isArray(pauseSummary.stopped_steps) ? pauseSummary.stopped_steps.slice(0, 3) : []
  const suspendedBy = String((pauseSummary && pauseSummary.actor) || spec.suspended_by || (data && data.suspended_by) || '').trim().toLowerCase()
  const isBudgetPause = budgetFrozen || /budget|freeze_100|cap/i.test(suspendReason)
  const pauseCodeKey = String(pauseReasonCode || suspendReason || '').trim().toLowerCase().replace(/[^a-z0-9_]/g, '_')
  const pauseMapped = pauseCodeKey ? t(`overview.pauseReasons.${pauseCodeKey}`) : ''
  const humanReason =
    pauseMapped && pauseMapped !== `overview.pauseReasons.${pauseCodeKey}`
      ? pauseMapped
      : pauseReasonCode
        ? t('overview.pauseReasons.unknown')
        : suspendReason
  const isWatchdogActive = !isBudgetPause && activeCount > 0 && suspendedBy === 'watchdog'
  const cardTitle = isBudgetPause
    ? t('budget.freezeTitle')
    : isWatchdogActive
      ? `${t('overview.rev.pausedByWatchdogTitle')}${humanReason ? ` · ${humanReason}` : ''}`
      : suspendedBy === 'user'
        ? t('overview.rev.pausedByUserTitle')
        : activeCount > 0
          ? `${t('overview.rev.pausedTitle')}${humanReason ? ` · ${humanReason}` : ''}`
          : t('overview.rev.pausedTitle')

  const usage = (bs && bs.usage && typeof bs.usage === 'object' && bs.usage) || {}
  const limits = (bs && bs.limits && typeof bs.limits === 'object' && bs.limits) || {}
  const bindingDim = String((bs && (bs.binding_dim || bs.binding_limit)) || '').trim()
  const bindingUsed =
    bindingDim === 'max_uncached_tokens'
      ? Number(usage.uncached_tokens ?? usage.spent_uncached_tokens) || 0
      : bindingDim === 'max_cost_usd'
        ? Number(usage.cost_usd ?? usage.spent_cost_usd) || 0
        : Number(usage.tokens ?? usage.spent_tokens) || 0
  const bindingDimLabel = (() => {
    const dim = bindingDim || 'max_tokens'
    const key = dim === 'max_uncached_tokens' ? 'overview.budgetDimFresh' : dim === 'max_cost_usd' ? 'overview.budgetDimCost' : 'overview.budgetDimTotal'
    const v = t(key)
    if (v && v !== key) return v
    return dim === 'max_uncached_tokens' ? 'Fresh token limit' : dim === 'max_cost_usd' ? 'Cost limit' : 'Total token limit'
  })()
  const bindingCap =
    bindingDim && limits[bindingDim] !== undefined
      ? Number(limits[bindingDim]) || 0
      : Number(limits.max_uncached_tokens || limits.max_tokens || limits.max_cost_usd || 0) || 0
  const srcLabel = String((bs && bs.source) || 'config')
  const cardHint = isBudgetPause
    ? t('budget.freezeHint')
    : activeCount > 0
      ? t('overview.rev.pausedActiveRunning', activeCount)
      : suspendedBy === 'user'
        ? t('overview.rev.pausedHint')
        : humanReason
          ? `${humanReason}${suspendedBy ? ` (${suspendedBy})` : ''} — ${t('overview.rev.pausedHint')}`
          : t('overview.rev.pausedHint')

  const showError = (errText, fallbackKey) => {
    setNoteErr(true)
    const clean = String(errText || '').trim()
    setNote(clean ? t('budget.actionFailed', clean) : t(fallbackKey))
  }

  const runAction = async (busyTag, payload, okText, failKey) => {
    if (!canAct || busy) return
    setBusy(busyTag)
    setNote('')
    setNoteErr(false)
    try {
      const out = await revPost(ctx, viewer, target, payload)
      if (out && out.ok !== false) {
        setNoteErr(false)
        setNote(okText)
        setConfirmCancel(false)
        setCustomOpen(false)
        if (typeof onMutate === 'function') onMutate()
      } else {
        showError(out && out.error, failKey)
      }
    } catch (err) {
      showError(err && err.message, failKey)
    } finally {
      setBusy('')
    }
  }

  const act = action => {
    if (action === 'cancel_scope') {
      if (!confirmCancel) {
        setConfirmCancel(true)
        return
      }
      return runAction(
        'cancel_scope',
        { action: 'cancel_scope', body: 'cancelled from cockpit' },
        t('overview.rev.cancelled'),
        'overview.rev.cancelFailed'
      )
    }
    return runAction(
      'resume_scope',
      { action: 'resume_scope', body: 'resumed from cockpit' },
      t('overview.rev.resumed'),
      'overview.rev.resumeFailed'
    )
  }

  const submitCustomLimits = e => {
    if (e && typeof e.preventDefault === 'function') e.preventDefault()
    const payload = { action: 'set_limits', resume: true }
    if (customTokens.trim() !== '') {
      const n = Number(customTokens)
      if (Number.isFinite(n)) payload.max_tokens = Math.max(0, n)
    }
    if (customUncached.trim() !== '') {
      const n = Number(customUncached)
      if (Number.isFinite(n)) payload.max_uncached_tokens = Math.max(0, n)
    }
    if (customCost.trim() !== '') {
      const n = Number(customCost)
      if (Number.isFinite(n)) payload.max_cost_usd = Math.max(0, n)
    }
    runAction('custom_limits', payload, t('overview.rev.resumed'), 'overview.rev.resumeFailed')
  }

  const onCustomKeyDown = e => {
    if (isImeComposing(e)) return
    if (e.key === 'Escape') {
      e.stopPropagation()
      setCustomOpen(false)
    }
  }

  const spentTot = Number(usage.tokens ?? usage.spent_tokens) || 0
  const spentFresh = Number(usage.uncached_tokens ?? usage.spent_uncached_tokens) || 0
  const spentCached = Number(usage.cache_read_tokens ?? usage.spent_cached_tokens) || 0

  return jsxs('section', {
    className: cn('hsw-card hsw-paused-scope', (isWatchdogActive || isBudgetPause) && 'is-watchdog-active'),
    'data-paused-scope': target || '1',
    'data-paused-suspended': '1',
    'data-budget-frozen': isBudgetPause ? '1' : '0',
    'data-suspended-by': suspendedBy || '',
    'data-suspend-reason': suspendReason || '',
    role: 'status',
    'aria-label': cardTitle,
    children: [
      jsxs('div', {
        className: 'hsw-paused-head',
        children: [
          jsx('span', { className: 'hsw-pill hsw-pill-wait', children: isBudgetPause || isWatchdogActive ? '⚠' : '❚❚' }, 'glyph'),
          jsx('strong', { children: cardTitle }, 'title'),
          suspendedBy ? jsx('span', { className: 'hsw-chip hsw-mono', children: jsx('bdi', { dir: 'ltr', children: t('overview.rev.pausedBy', suspendedBy) }, 'byb') }, 'by') : null,
          jsx('span', { className: 'hsw-spacer' }, 'sp'),
          note ? jsx('span', { className: cn('hsw-mono', noteErr ? 'hsw-inline-err' : 'hsw-dim'), 'data-paused-note': note, role: noteErr ? 'alert' : undefined, children: note }, 'note') : null
        ]
      }, 'head'),
      isBudgetPause && (bindingDim || bindingCap > 0)
        ? jsx('p', {
            className: 'hsw-budget-reason hsw-mono',
            'data-budget-reason': '1',
            children: jsx('bdi', {
              dir: 'ltr',
              children: t('budget.freezeReasonLine', bindingDimLabel, revFormatCap(bindingDim, bindingUsed), revFormatCap(bindingDim, bindingCap), srcLabel)
            }, 'br')
          }, 'breason')
        : null,
      isBudgetPause && (spentTot > 0 || spentFresh > 0 || spentCached > 0)
        ? jsx('p', {
            className: 'hsw-dim hsw-mono',
            children: jsx('bdi', {
              dir: 'ltr',
              children: `${revFormatCap('tokens', spentTot)} tok (${revFormatCap('tokens', spentFresh)} fresh · ${revFormatCap('tokens', spentCached)} cached)`
            }, 'bs')
          }, 'bsplit')
        : null,
      jsx('p', { className: 'hsw-dim', children: cardHint }, 'hint'),
      pauseSummary && (pauseSummary.reason || pauseReasonCode || pauseIdleSec >= 60 || stoppedSteps.length > 0)
        ? jsxs('div', {
            className: 'hsw-paused-summary',
            'data-pause-summary': '1',
            children: [
              pauseSummary.reason
                ? jsx('p', { className: 'hsw-budget-reason', 'data-pause-reason': '1', children: String(pauseSummary.reason) }, 'pr')
                : null,
              jsxs('div', {
                className: 'hsw-paused-summary-meta hsw-mono',
                children: [
                  pauseReasonCode
                    ? jsx('span', { className: 'hsw-chip', title: pauseReasonCode, children: humanReason || t('overview.pauseReasons.unknown') }, 'rcode')
                    : null,
                  pauseIdleSec >= 1
                    ? jsx('span', {
                        className: 'hsw-dim',
                        children: (() => {
                          const dur = fmtDurationShort(pauseIdleSec)
                          const lbl = t('overview.pausedIdleFor', dur)
                          return lbl && lbl !== 'overview.pausedIdleFor' ? lbl : `idle ${dur}`
                        })()
                      }, 'idle')
                    : null,
                  stoppedSteps.length > 0
                    ? jsx('span', {
                        className: 'hsw-stopped-pill',
                        children: (() => {
                          const lbl = t('overview.stoppedStepsCount', pauseSummary.stopped_steps.length)
                          return lbl && lbl !== 'overview.stoppedStepsCount' ? lbl : `${pauseSummary.stopped_steps.length} stopped`
                        })()
                      }, 'stpc')
                    : null
                ]
              }, 'meta'),
              stoppedSteps.length > 0
                ? jsx('div', {
                    className: 'hsw-paused-steps',
                    children: stoppedSteps.map((st, idx) =>
                      jsxs('span', {
                        className: 'hsw-paused-step-chip hsw-mono',
                        children: [
                          jsx('bdi', { dir: 'ltr', children: `@${st.name || st.role || `#${st.step_id || idx + 1}`}` }, 'sn'),
                          st.reason ? jsx('span', { className: 'hsw-dim', children: `: ${String(st.reason).slice(0, 64)}` }, 'sr') : null
                        ]
                      }, String(st.step_id || idx))
                    )
                  }, 'steps')
                : null
            ]
          }, 'psummary')
        : null,
      jsxs('div', {
        className: 'hsw-paused-actions',
        children: [
          isBudgetPause
            ? jsx(
                'button',
                {
                  type: 'button',
                  className: 'hsw-btn hsw-btn-primary',
                  'data-paused-action': 'raise_2x',
                  disabled: !canAct || Boolean(busy),
                  onClick: () =>
                    runAction(
                      'raise_2x',
                      { action: 'unfreeze', raise_multiplier: 2, resume: true },
                      t('overview.rev.resumed'),
                      'overview.rev.resumeFailed'
                    ),
                  children: busy === 'raise_2x' ? t('budget.raise2x') + '…' : t('budget.raise2x')
                },
                'raise2x'
              )
            : jsx(
                'button',
                {
                  type: 'button',
                  className: 'hsw-btn hsw-btn-primary',
                  'data-paused-action': 'resume',
                  disabled: !canAct || Boolean(busy),
                  onClick: () => act('resume_scope'),
                  children: busy === 'resume_scope' ? t('overview.rev.resume') + '…' : t('overview.rev.resume')
                },
                'resume'
              ),
          isBudgetPause
            ? jsx(
                'button',
                {
                  type: 'button',
                  className: 'hsw-btn',
                  'data-paused-action': 'remove_limit',
                  disabled: !canAct || Boolean(busy),
                  onClick: () =>
                    runAction(
                      'remove_limit',
                      { action: 'unfreeze', clear_limits: true, resume: true },
                      t('overview.rev.resumed'),
                      'overview.rev.resumeFailed'
                    ),
                  children: busy === 'remove_limit' ? t('budget.removeLimit') + '…' : t('budget.removeLimit')
                },
                'removelimit'
              )
            : null,
          isBudgetPause
            ? jsx(
                'button',
                {
                  type: 'button',
                  className: 'hsw-btn',
                  'data-paused-action': 'custom_limit',
                  'aria-expanded': customOpen,
                  disabled: !canAct || Boolean(busy),
                  onClick: () => setCustomOpen(v => !v),
                  children: t('budget.customLimitToggle')
                },
                'custombtn'
              )
            : null,
          jsx(
            'button',
            {
              type: 'button',
              className: 'hsw-btn hsw-btn-danger',
              'data-paused-action': confirmCancel ? 'confirm_cancel' : 'cancel',
              disabled: !canAct || Boolean(busy),
              onClick: () => act('cancel_scope'),
              onKeyDown: e => {
                if (isImeComposing(e)) return
                if (e.key === 'Escape' && confirmCancel) {
                  e.stopPropagation()
                  setConfirmCancel(false)
                }
              },
              children: busy === 'cancel_scope' ? t('budget.cancelSwarm') + '…' : confirmCancel ? t('budget.confirmCancel') : t('budget.cancelSwarm')
            },
            'cancel'
          )
        ]
      }, 'actions'),
      customOpen && isBudgetPause
        ? jsxs('form', {
            className: 'hsw-budget-custom',
            onSubmit: submitCustomLimits,
            onKeyDown: onCustomKeyDown,
            'data-custom-limits-form': '1',
            children: [
              jsxs('label', {
                className: 'hsw-budget-field',
                children: [
                  jsx('span', { children: t('budget.limitMaxTokens') }, 'l'),
                  jsx('input', {
                    type: 'number',
                    min: '0',
                    step: '1000',
                    value: customTokens,
                    placeholder: t('budget.customLimitPlaceholder'),
                    onChange: e => setCustomTokens(e.target.value)
                  }, 'i')
                ]
              }, 'tok'),
              jsxs('label', {
                className: 'hsw-budget-field',
                children: [
                  jsx('span', { children: t('budget.limitMaxUncached') }, 'l'),
                  jsx('input', {
                    type: 'number',
                    min: '0',
                    step: '1000',
                    value: customUncached,
                    placeholder: t('budget.customLimitPlaceholder'),
                    onChange: e => setCustomUncached(e.target.value)
                  }, 'i')
                ]
              }, 'unc'),
              jsxs('label', {
                className: 'hsw-budget-field',
                children: [
                  jsx('span', { children: t('budget.limitMaxCost') }, 'l'),
                  jsx('input', {
                    type: 'number',
                    min: '0',
                    step: '0.5',
                    value: customCost,
                    placeholder: t('budget.customLimitPlaceholder'),
                    onChange: e => setCustomCost(e.target.value)
                  }, 'i')
                ]
              }, 'cst'),
              jsx('button', {
                type: 'submit',
                className: 'hsw-btn hsw-btn-primary',
                disabled: !canAct || Boolean(busy),
                children: busy === 'custom_limits' ? t('budget.customLimitApply') + '…' : t('budget.customLimitApply')
              }, 'apply')
            ]
          }, 'customform')
        : null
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
        const storedParam = storedSessionQueryParam(viewer, resolveStoredSessionForViewer(viewer))
        const art = await ctx.rest(
          `/artifact?artifact_id=${encodeURIComponent(out.artifact_id)}&viewer=${encodeURIComponent(viewer)}${storedParam}`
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
  const [confirmUndo, setConfirmUndo] = useState(false)
  useEffect(() => {
    if (!confirmUndo) return undefined
    const timer = setTimeout(() => setConfirmUndo(false), 6000)
    return () => clearTimeout(timer)
  }, [confirmUndo])
  const target = revScopeId(data, scopeId)
  const canAct = Boolean(ctx && typeof ctx.rest === 'function' && viewer && target)
  const hasLanding = revHasLanding(data) || force
  if (!canAct || !hasLanding) return null

  const undo = async () => {
    if (busy) return
    if (!confirmUndo) {
      setConfirmUndo(true)
      return
    }
    setConfirmUndo(false)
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
    } catch (err) {
      setNote((err && err.message) || t('overview.rev.undoFailed'))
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
          onKeyDown: e => {
            if (isImeComposing(e)) return
            if (e.key === 'Escape' && confirmUndo) {
              e.stopPropagation()
              setConfirmUndo(false)
            }
          },
          title: t('overview.rev.undo'),
          children: busy ? t('overview.rev.undoBusy') : confirmUndo ? t('budget.confirmUndo') : t('overview.rev.undo')
        },
        'btn'
      ),
      note ? jsx('span', { className: 'hsw-dim hsw-mono hsw-rev-note', 'data-rev-note': note, children: note }, 'note') : null
    ]
  })
})


// ── Wave 28.20: 🔴/🟡/🟢 Attention-Zone Receipt & compensating external undo ────────────────

const revAttentionSource = (data, t) => {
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
          title: (p && (p.title || p.path)) || t('overview.rev.parkedItemTitle', i + 1),
          detail: (p && (p.reason || p.detail)) || t('overview.rev.parkedDefaultDetail'),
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

const revMomentumChips = (zones, t) => {
  const chips = zones && Array.isArray(zones.momentum_chips) ? zones.momentum_chips : []
  if (chips.length) return chips
  return [
    { id: 'approve_all', label: t('overview.rev.approveAll'), action: 'approve_all', tone: 'primary' },
    { id: 'request_changes', label: t('overview.rev.requestChanges'), action: 'request_changes', tone: 'neutral' }
  ]
}

const ATTN_BOILERPLATE_RE = /^\s*(?:verified context before landing|auto-generated check)\s*$/i
const ATTN_RAW_CMD_RE = /^\s*(?:\$\s*)?(?:cd\s+["']?[^"'&|;]+["']?\s*(?:&&|;)\s*)?/i
const ATTN_ZONE_CAP = 3

const isAttnApprovalChip = chip => {
  const act = String((chip && (chip.action || chip.id)) || '').toLowerCase()
  const lbl = String((chip && chip.label) || '').toLowerCase()
  return /approve|land|request_changes|review_red/.test(act) || /approve|land|request changes/.test(lbl)
}

const sanitizeAttnText = raw => {
  const s = String(raw || '').trim()
  if (!s || ATTN_BOILERPLATE_RE.test(s)) return ''
  if (/^\s*\$?\s*cd\s+/i.test(s) && typeof cleanCmdPreview === 'function') {
    return cleanCmdPreview(s.replace(ATTN_RAW_CMD_RE, ''), 72)
  }
  return s.length > 120 ? `${s.slice(0, 118).trim()}…` : s
}

const dedupeAttnItems = items => {
  const out = []
  const byWhy = new Map()
  for (const it of items) {
    if (!it || typeof it !== 'object') continue
    const rawWhy = String(it.why || '').trim()
    const rawTitle = String(it.title || it.path || '').trim()
    if (!rawTitle && ATTN_BOILERPLATE_RE.test(rawWhy)) continue
    if (rawWhy && ATTN_BOILERPLATE_RE.test(rawWhy)) {
      const k = 'boilerplate'
      if (byWhy.has(k)) {
        byWhy.get(k)._count += 1
        continue
      }
      const grp = { ...it, title: rawTitle || 'Context checked', why: 'verified context before landing', _count: 1 }
      byWhy.set(k, grp)
      out.push(grp)
      continue
    }
    out.push(it)
  }
  return out.map(it => (it._count > 1 ? { ...it, title: `${it._count} items`, detail: it.why || '' } : it))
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
  const [busyChip, setBusyChip] = useState('')
  const [chipNote, setChipNote] = useState('')
  const [zoneLimits, setZoneLimits] = useState({})
  const src = revAttentionSource(data, t)
  if (!src) return null
  const { zones, parked } = src
  const isCancelled = isSwarmCancelled(data)
  const isClosed = revClosed(data)
  const isAwaitingApproval = Boolean(
    !isCancelled &&
      !isClosed &&
      ((data && data.awaiting_approval) ||
        (zones && zones.awaiting_approval) ||
        (data && data.status && data.status.awaiting_approval))
  )
  const parkedList = revParkedFollowups(zones, parked)
  const redCount = Math.max(revZoneList(zones, 'red').length, revZoneCount(zones, 'red'))
  const yellowCount = Math.max(revZoneList(zones, 'yellow').length, revZoneCount(zones, 'yellow'))
  const greenCount = Math.max(revZoneList(zones, 'green').length, revZoneCount(zones, 'green'))

  if (isCancelled) {
    const touched = redCount + yellowCount + greenCount
    if (!touched && !parkedList.length) return null
    return jsxs('div', {
      className: 'hsw-attn-stopped-bar',
      'data-attention-zones': '1',
      'data-attention-cancelled': '1',
      children: [
        jsx('span', {
          className: 'hsw-dim',
          children: (() => {
            const v = t('overview.rev.stoppedSummary', touched)
            return v && v !== 'overview.rev.stoppedSummary' ? v : `Stopped summary · ${touched} item${touched === 1 ? '' : 's'}`
          })()
        }, 'txt'),
        parkedList.length
          ? jsx('span', {
              className: 'hsw-chip hsw-mono',
              children: (() => {
                const v = t('overview.rev.followupsCount', parkedList.length)
                return v && v !== 'overview.rev.followupsCount' ? v : `${parkedList.length} follow-up${parkedList.length === 1 ? '' : 's'}`
              })()
            }, 'pf')
          : null
      ]
    })
  }

  const rawChips = revMomentumChips(zones, t)
  const chips = isClosed || !isAwaitingApproval ? rawChips.filter(c => !isAttnApprovalChip(c)) : rawChips
  const canPost = Boolean(ctx && typeof ctx.rest === 'function' && viewer)
  const sendChip = async chip => {
    if (!chip || busyChip) return
    let handledByParent = false
    if (typeof onMomentum === 'function') {
      try {
        handledByParent = onMomentum(chip) === true
      } catch {
        handledByParent = false
      }
    }
    if (handledByParent) return
    const action = String(chip.action || chip.id || 'say').trim()
    if (action === 'focus_red') {
      try {
        const el = typeof document !== 'undefined' ? document.querySelector('[data-attention-zone="red"]') : null
        if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
      } catch {
        /* DOM focus is best-effort */
      }
      setChipNote(t('overview.rev.chipFocusedRed'))
      return
    }
    if (!canPost) return
    const target = revScopeId(data, scopeId)
    const chipKey = String(chip.id || action)
    setBusyChip(chipKey)
    setChipNote('')
    try {
      let bodyPayload
      if (action === 'undo') {
        bodyPayload = { action: 'undo_scope', external: Boolean(chip.external) }
      } else if (action === 'approve_all') {
        const wsSlug = String(chip.workstream || chip.slug || '').trim()
        bodyPayload = wsSlug
          ? { action: 'land_workstream', workstream: wsSlug }
          : { action: 'approve_all', body: String(chip.body || chip.label || t('overview.rev.approveAll')) }
      } else if (action === 'request_changes') {
        const redItems = revZoneList(zones, 'red')
        const comments = Array.isArray(chip.comments) && chip.comments.length
          ? chip.comments
          : redItems
              .filter(it => it && (it.path || it.title))
              .slice(0, 5)
              .map(it => ({
                path: String(it.path || it.title || 'review'),
                line: Number(it.line) || 1,
                text: String(it.detail || it.why || chip.label || t('overview.rev.requestChanges'))
              }))
        bodyPayload = comments.length
          ? { action: 'request_changes', comments }
          : { action: 'say', kind: 'steer', body: String(chip.body || chip.label || t('overview.rev.requestChanges')) }
      } else {
        bodyPayload = { action, body: String(chip.body || chip.label || '') }
      }
      const out = await revPost(ctx, viewer, target, bodyPayload)
      if (out && out.ok) {
        const label = String(chip.label || action)
        const noteText =
          action === 'approve_all'
            ? out.landed
              ? t('overview.rev.chipLanded')
              : out.woke
                ? t('overview.rev.chipWoke')
                : t('overview.rev.chipQueued')
            : t('overview.rev.chipDone', label)
        setChipNote(noteText)
        if (typeof onMutate === 'function') onMutate()
      } else {
        setChipNote(String((out && out.error) || t('overview.rev.chipFailed')))
      }
    } catch {
      setChipNote(t('overview.rev.chipFailed'))
    } finally {
      setBusyChip('')
    }
  }
  const zoneBlock = (key, emoji, label, collapsed) => {
    const rawItems = dedupeAttnItems(revZoneList(zones, key))
    const count = Math.max(rawItems.length, revZoneCount(zones, key))
    if (!count && !rawItems.length) return null
    const limit = zoneLimits[key] || ATTN_ZONE_CAP
    const shown = rawItems.slice(0, limit)
    const remaining = Math.max(0, rawItems.length - shown.length)
    const summary = `${emoji} ${label} (${count})`
    const row = jsxs(
      'div',
      {
        className: `hsw-attn-zone is-${key}`,
        'data-attention-zone': key,
        'data-attention-count': String(count),
        children: [
          jsx('div', { className: 'hsw-attn-zone-head', children: summary }, 'hd'),
          shown.length
            ? jsx(
                'ul',
                {
                  className: 'hsw-attn-zone-list',
                  children: shown.map((it, idx) => {
                    const cleanTitle = sanitizeAttnText((it && (it.title || it.path)) || t('overview.rev.itemFallback', idx + 1)) || t('overview.rev.itemFallback', idx + 1)
                    const cleanNote = sanitizeAttnText(key === 'yellow' ? (it && (it.why || it.detail)) : (it && it.detail))
                    return jsx(
                      'li',
                      {
                        className: 'hsw-attn-item',
                        'data-attn-kind': String((it && it.kind) || 'item'),
                        title: String((it && (it.detail || it.why || it.title)) || ''),
                        children: jsxs('span', {
                          children: [
                            jsx('strong', { children: cleanTitle }, 't'),
                            cleanNote ? jsx('span', { className: 'hsw-dim', children: ` — ${cleanNote}` }, 'w') : null
                          ]
                        })
                      },
                      String((it && it.id) || `${key}-${idx}`)
                    )
                  })
                },
                'list'
              )
            : null,
          remaining > 0
            ? jsx('button', {
                type: 'button',
                className: 'hsw-more-btn',
                onClick: () => setZoneLimits(prev => ({ ...prev, [key]: (prev[key] || ATTN_ZONE_CAP) + 5 })),
                children: t('overview.showMore', remaining)
              }, 'more')
            : null
        ]
      },
      key
    )
    if (!collapsed) return row
    return jsxs('details', { className: 'hsw-attn-zone-details', 'data-attention-zone-details': key, children: [jsx('summary', { children: summary }, 'sum'), row] }, key)
  }

  const bodyNodes = [
    zoneBlock('red', '🔴', t('overview.rev.redZone'), !isAwaitingApproval),
    zoneBlock('yellow', '🟡', t('overview.rev.yellowZone'), true),
    zoneBlock('green', '🟢', t('overview.rev.greenZone'), true),
    parkedList.length
      ? jsxs('details', {
          className: 'hsw-attn-zone-details hsw-attn-parked',
          'data-parked-followups': String(parkedList.length),
          children: [
            jsx('summary', { children: t('overview.rev.parkedTitle', parkedList.length) }, 'h'),
            jsx('ul', {
              className: 'hsw-attn-parked-list',
              children: parkedList.slice(0, zoneLimits.parked || ATTN_ZONE_CAP).map((p, idx) =>
                jsx('li', { children: `${sanitizeAttnText((p && (p.path || p.title)) || p)} — ${sanitizeAttnText((p && (p.reason || p.detail)) || t('overview.rev.outOfScope'))}` }, `pf-${idx}`)
              )
            }, 'list'),
            parkedList.length > (zoneLimits.parked || ATTN_ZONE_CAP)
              ? jsx('button', {
                  type: 'button',
                  className: 'hsw-more-btn',
                  onClick: () => setZoneLimits(prev => ({ ...prev, parked: (prev.parked || ATTN_ZONE_CAP) + 5 })),
                  children: t('overview.showMore', parkedList.length - (zoneLimits.parked || ATTN_ZONE_CAP))
                }, 'pmore')
              : null
          ]
        }, 'parked')
      : null,
    chips.length
      ? jsx('div', {
          className: 'hsw-attn-chips',
          'data-momentum-chips': String(chips.length),
          children: chips.map(chip => {
            const chipKey = String(chip.id || chip.action || chip.label)
            const isBusy = busyChip === chipKey
            const isPrimary = chip.tone === 'primary' || String(chip.action || '') === 'approve_all'
            return jsx(
              'button',
              {
                type: 'button',
                className: cn('hsw-btn hsw-attn-chip', isPrimary && 'hsw-btn-primary'),
                disabled: Boolean(busyChip),
                'data-hsw-momentum-chip': String(chip.action || chip.id || 'chip'),
                onClick: () => sendChip(chip),
                children: isBusy ? t('overview.rev.chipSending') : String(chip.label || chip.action || t('overview.rev.chipNext'))
              },
              chipKey
            )
          })
        }, 'chips')
      : null,
    chipNote ? jsx('div', { className: 'hsw-dim hsw-mono hsw-rev-note', role: 'status', 'data-hsw-chip-note': chipNote, children: chipNote }, 'cnote') : null
  ]

  const summaryBar = jsxs('div', {
    className: 'hsw-attn-summary-bar',
    children: [
      jsx('span', { className: 'hsw-attn-title', children: t('overview.rev.attnTitle') }, 'title'),
      redCount > 0 ? jsx('span', { className: 'hsw-attn-count-pill is-red', children: t('overview.rev.zoneRedCount', redCount) }, 'rc') : null,
      yellowCount > 0 ? jsx('span', { className: 'hsw-attn-count-pill is-yellow', children: t('overview.rev.zoneYellowCount', yellowCount) }, 'yc') : null,
      greenCount > 0 ? jsx('span', { className: 'hsw-attn-count-pill is-green', children: t('overview.rev.zoneGreenCount', greenCount) }, 'gc') : null
    ]
  }, 'sbar')

  if (!isAwaitingApproval) {
    return jsxs('details', {
      className: 'hsw-attn-zones is-collapsible',
      'data-attention-zones': '1',
      'data-attention-show-first': String((zones && zones.show_first) || 'red'),
      'aria-label': t('overview.rev.attnAria'),
      children: [
        jsx('summary', { className: 'hsw-attn-summary', children: summaryBar }, 'sum'),
        jsxs('div', { className: 'hsw-attn-body', children: bodyNodes }, 'body')
      ]
    })
  }

  return jsxs('section', {
    className: 'hsw-attn-zones',
    'data-attention-zones': '1',
    'data-attention-show-first': String((zones && zones.show_first) || 'red'),
    'aria-label': t('overview.rev.attnAria'),
    children: [summaryBar, ...bodyNodes]
  })
})

const UndoExternalButton = memo(function UndoExternalButton({ t, ctx, viewer, scopeId = '', data, onMutate = null }) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const [confirmUndo, setConfirmUndo] = useState(false)
  useEffect(() => {
    if (!confirmUndo) return undefined
    const timer = setTimeout(() => setConfirmUndo(false), 6000)
    return () => clearTimeout(timer)
  }, [confirmUndo])
  const target = revScopeId(data, scopeId)
  const canAct = Boolean(ctx && typeof ctx.rest === 'function' && viewer && target)
  if (!canAct) return null
  const undoExternal = async () => {
    if (busy) return
    if (!confirmUndo) {
      setConfirmUndo(true)
      return
    }
    setConfirmUndo(false)
    setBusy(true)
    setNote('')
    try {
      const out = await revPost(ctx, viewer, target, { action: 'undo_scope', external: true })
      const scopes = Array.isArray(out && out.scopes) ? out.scopes : []
      const first = scopes[0] || out || {}
      const count = Number(first.compensated_count ?? out?.compensated_count ?? first.reverted_count ?? 0)
      if (out && out.ok) {
        setNote(count > 0 ? t('overview.rev.undoExternalDone', count) : t('overview.rev.undoExternalNoop'))
        if (typeof onMutate === 'function') onMutate()
      } else {
        setNote((out && out.error) || t('overview.rev.undoExternalFailed'))
      }
    } catch {
      setNote(t('overview.rev.undoExternalFailed'))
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
          'data-hsw-undo-external': confirmUndo ? 'confirm' : '1',
          onClick: undoExternal,
          onKeyDown: e => {
            if (isImeComposing(e)) return
            if (e.key === 'Escape' && confirmUndo) {
              e.stopPropagation()
              setConfirmUndo(false)
            }
          },
          children: busy ? t('overview.rev.undoExternalBusy') : confirmUndo ? t('budget.confirmUndo') : t('overview.rev.undoExternal')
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
      jsx(ProofCapsuleButton, { t, ctx, viewer, scopeId: target, data, onMutate }, 'capsule'),
      jsx(UndoMergeButton, { t, ctx, viewer, scopeId: target, data, onMutate }, 'undo'),
      jsx(UndoExternalButton, { t, ctx, viewer, scopeId: target, data, onMutate }, 'undo-external'),
      jsx(AttentionZoneReceipt, { t, ctx, viewer, scopeId: target, data, onMutate }, 'attention-zones')
    ]
  })
})

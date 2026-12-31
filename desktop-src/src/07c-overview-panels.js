const CampaignTrajectoryStrip = memo(function CampaignTrajectoryStrip({
  t,
  ctx,
  viewer,
  scopeId,
  campaign,
  onOpenFiles = null,
  onMutate = null
}) {
  const [busyAction, setBusyAction] = useState('')
  const [ctrlErr, setCtrlErr] = useState('')
  const [briefOpen, setBriefOpen] = useState(null)
  const [fetchedBrief, setFetchedBrief] = useState(null)

  if (!campaign || typeof campaign !== 'object') return null

  const campId = String(campaign.campaign_id || campaign.id || '')
  const mode = String(campaign.mode || 'bounded').toLowerCase()
  const state = String(campaign.state || 'running').toLowerCase()
  const curEpoch = Math.max(0, Number(campaign.current_epoch) || 0)
  const maxEpochs = Math.max(curEpoch, Number(campaign.max_epochs) || 0)
  const epochs = Array.isArray(campaign.epochs) ? campaign.epochs : []
  const backlog = (campaign.backlog_counts && typeof campaign.backlog_counts === 'object') ? campaign.backlog_counts : {}
  const budget = (campaign.budget_status && typeof campaign.budget_status === 'object') ? campaign.budget_status : null
  const budgetState = String((budget && budget.status) || 'ok').toLowerCase()
  const isPaused = state === 'paused' || budgetState === 'freeze_100'
  const isConverged = state === 'converged' || state === 'completed' || state === 'done'
  const defaultBriefOpen = isConverged || isPaused
  const showBrief = briefOpen !== null ? briefOpen : defaultBriefOpen

  const epochSlots = useMemo(() => {
    const byNum = new Map()
    for (const ep of epochs) {
      if (ep && ep.epoch_num != null) byNum.set(Number(ep.epoch_num), ep)
    }
    const count = Math.min(12, Math.max(epochs.length, curEpoch, Math.min(maxEpochs, 6)))
    const list = []
    for (let i = 1; i <= count; i++) {
      const ep = byNum.get(i)
      const st = ep ? String(ep.status || ep.state || '').toLowerCase() : i < curEpoch ? 'done' : i === curEpoch ? (isPaused ? 'paused' : 'active') : 'pending'
      list.push({ num: i, st, ep })
    }
    return list
  }, [epochs, curEpoch, maxEpochs, isPaused])

  useEffect(() => {
    if (!showBrief || !ctx || typeof ctx.rest !== 'function' || !viewer) return undefined
    let alive = true
    const qs = new URLSearchParams()
    qs.set('viewer', viewer)
    if (scopeId) qs.set('scope_id', scopeId)
    if (campId) qs.set('campaign_id', campId)
    ctx
      .rest(`/brief?${qs.toString()}`)
      .then(res => {
        if (alive && res && res.ok !== false) setFetchedBrief(res)
      })
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [showBrief, ctx, viewer, scopeId, campId, curEpoch, state])

  const sendControl = async action => {
    if (!ctx || typeof ctx.rest !== 'function' || busyAction) return
    setBusyAction(action)
    setCtrlErr('')
    try {
      const out = await ctx.rest('/campaign/control', {
        method: 'POST',
        body: { viewer, scope_id: scopeId || '', campaign_id: campId, action }
      })
      if (out && out.ok !== false) {
        if (typeof onMutate === 'function') onMutate()
      } else {
        setCtrlErr(t('budget.actionFailed', (out && out.error) || ''))
      }
    } catch (err) {
      setCtrlErr(t('budget.actionFailed', (err && err.message) || ''))
    } finally {
      setBusyAction('')
    }
  }

  const digestText = cleanUiText(
    (fetchedBrief && (fetchedBrief.morning_digest || fetchedBrief.digest || fetchedBrief.summary)) ||
      campaign.morning_digest_preview ||
      ''
  )
  const verifiedEpochs = epochs.filter(ep => ['done', 'verified', 'passed', 'completed'].includes(String((ep && (ep.status || ep.state)) || '').toLowerCase())).length
  const rawPct = budget && budget.pct !== '' && budget.pct !== null && budget.pct !== undefined ? Number(budget.pct) : NaN
  const pctBudget = Number.isFinite(rawPct) && rawPct >= 0 ? Math.min(100, Math.round(rawPct)) : budgetState === 'freeze_100' ? 100 : budgetState === 'warn_80' ? 80 : 0

  return jsxs('section', {
    className: cn('hsw-card hsw-campaign-card', isPaused && 'is-paused', isConverged && 'is-converged'),
    'data-campaign-id': campId || 'campaign',
    'data-campaign-state': state,
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-campaign-head',
          children: [
            jsx('span', { className: 'hsw-section-label-inline', children: t('campaign.title') }, 'lbl'),
            jsx('span', { className: 'hsw-chip hsw-mono', children: mode }, 'md'),
            jsx(
              'span',
              {
                className: cn('hsw-chip hsw-mono', isConverged ? 'is-good' : isPaused ? 'is-warn' : 'is-live'),
                children: isConverged ? t('campaign.converged') : isPaused ? t('campaign.paused') : t('campaign.running')
              },
              'st'
            ),
            maxEpochs > 0
              ? jsx('span', { className: 'hsw-mono hsw-dim', children: `R${curEpoch}/${maxEpochs}` }, 'epc')
              : null,
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            !isConverged && ctx && viewer
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: cn('hsw-esc-btn', isPaused ? 'is-approve' : ''),
                    'data-campaign-ctrl': isPaused ? 'resume' : 'pause',
                    disabled: Boolean(busyAction),
                    onClick: () => sendControl(isPaused ? 'resume' : 'pause'),
                    children: isPaused ? t('campaign.resume') : t('campaign.pauseAfterEpoch')
                  },
                  'ctrl'
                )
              : null
          ]
        },
        'hd'
      ),
      epochSlots.length
        ? jsx(
            'div',
            {
              className: 'hsw-epoch-strip',
              'data-epoch-strip': '1',
              children: epochSlots.map((slot, idx) => {
                const isDone = ['done', 'verified', 'passed', 'completed'].includes(slot.st)
                const isAct = ['active', 'running'].includes(slot.st)
                const isFail = ['failed', 'error'].includes(slot.st)
                const glyph = isDone ? '✓' : isAct ? '●' : isFail ? '✕' : '○'
                const tip = slot.ep && slot.ep.summary ? `R${slot.num}: ${cleanUiText(slot.ep.summary)}` : `Round ${slot.num} (${slot.st})`
                return jsxs(
                  'span',
                  {
                    className: 'hsw-epoch-node-wrap',
                    children: [
                      idx > 0 ? jsx('span', { className: 'hsw-epoch-arrow hsw-dim', 'aria-hidden': 'true', children: '→' }, 'ar') : null,
                      jsx(
                        'span',
                        {
                          className: cn('hsw-epoch-pill hsw-mono', isDone && 'is-done', isAct && 'is-active', isFail && 'is-fail'),
                          title: tip,
                          children: `R${slot.num} ${glyph}`
                        },
                        'pl'
                      )
                    ]
                  },
                  String(slot.num)
                )
              })
            },
            'strip'
          )
        : null,
      ctrlErr
        ? jsx('div', { className: 'hsw-inline-err hsw-mono', role: 'alert', children: ctrlErr }, 'ctrl-err')
        : null,
      budget
        ? (() => {
            const bLimits = budget.limits && typeof budget.limits === 'object' ? budget.limits : budget
            const finPos = v => {
              if (v === '' || v === null || v === undefined) return false
              const n = Number(v)
              return Number.isFinite(n) && n > 0
            }
            const hasFiniteCap =
              finPos(bLimits.max_tokens) ||
              finPos(bLimits.max_uncached_tokens) ||
              finPos(bLimits.max_cost_usd) ||
              finPos(budget.cap_usd)
            if (budget.unlimited === true || !hasFiniteCap) {
              return jsx('div', {
                className: 'hsw-budget-summary is-unlimited',
                'data-budget-status': 'unlimited',
                children: jsx('span', { className: 'hsw-chip hsw-mono', children: t('budget.unlimited') }, 'unl')
              }, 'bdg')
            }
            return jsxs(
              'div',
              {
                className: cn('hsw-budget-gauge', budgetState === 'freeze_100' && 'is-freeze', budgetState === 'warn_80' && 'is-warn'),
                'data-budget-status': budgetState,
                children: [
                  jsx('span', { className: 'hsw-dim', children: t('campaign.budget') }, 'bl'),
                  jsx(
                    'span',
                    {
                      className: 'hsw-budget-track',
                      children: jsx('span', { className: 'hsw-budget-fill', style: { width: `${pctBudget}%` } }, 'bf')
                    },
                    'bt'
                  ),
                  jsx(
                    'span',
                    {
                      className: 'hsw-mono hsw-dim',
                      children: budgetState === 'freeze_100' ? t('campaign.budgetFreeze') : budgetState === 'warn_80' ? t('campaign.budgetWarn') : `${pctBudget}%`
                    },
                    'bs'
                  )
                ]
              },
              'bdg'
            )
          })()
        : null,
      jsxs(
        'div',
        {
          className: 'hsw-brief-card',
          'data-morning-brief': '1',
          children: [
            jsxs(
              'button',
              {
                type: 'button',
                className: 'hsw-group-toggle hsw-brief-tgl',
                'aria-expanded': showBrief,
                onClick: () => setBriefOpen(!showBrief),
                children: [
                  jsx('span', { className: 'hsw-section-label-inline', children: t('campaign.morningBrief') }, 'lbl'),
                  jsx('span', { className: 'hsw-mono hsw-dim', children: `${verifiedEpochs}/${Math.max(epochs.length, curEpoch)} ${t('campaign.epochsShort')}` }, 'vc'),
                  Number(backlog.total || backlog.pending || backlog.done) > 0
                    ? jsx('span', { className: 'hsw-mono hsw-dim', children: `· ${Number(backlog.done) || 0}/${Number(backlog.total) || (Number(backlog.done) || 0) + (Number(backlog.pending) || 0)} ${t('campaign.backlogShort')}` }, 'bk')
                    : null,
                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                  jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: showBrief ? '⌄' : '›' }, 'chv')
                ]
              },
              'btgl'
            ),
            showBrief
              ? jsxs(
                  'div',
                  {
                    className: 'hsw-brief-body',
                    children: [
                      digestText
                        ? jsx('div', { className: 'hsw-brief-md', children: jsx(MdText, { text: digestText }) }, 'md')
                        : jsx('div', { className: 'hsw-muted', children: t('campaign.briefPending') }, 'empty'),
                      epochs.length > 0
                        ? jsx(
                            'div',
                            {
                              className: 'hsw-brief-ledger',
                              children: epochs.slice(-5).map(ep =>
                                jsxs(
                                  'div',
                                  {
                                    className: 'hsw-brief-row',
                                    children: [
                                      jsx('span', { className: 'hsw-mono', children: `R${ep.epoch_num ?? '?'}` }, 'n'),
                                      jsx('span', { className: 'hsw-chip hsw-mono', children: String(ep.status || ep.state || 'done') }, 's'),
                                      jsx('span', { className: 'hsw-ellipsis hsw-muted', children: cleanUiText(ep.summary || ep.delta || '') || t('campaign.epochVerified') }, 'd')
                                    ]
                                  },
                                  `ep-${ep.epoch_num}`
                                )
                              )
                            },
                            'ldg'
                          )
                        : null,
                      onOpenFiles
                        ? jsx(
                            'div',
                            {
                              className: 'hsw-brief-actions',
                              children: jsx(
                                'button',
                                {
                                  type: 'button',
                                  className: 'hsw-link-btn',
                                  onClick: () => onOpenFiles(),
                                  children: t('overview.openFiles')
                                },
                                'of'
                              )
                            },
                            'act'
                          )
                        : null
                    ]
                  },
                  'bb'
                )
              : null
          ]
        },
        'brief'
      )
    ]
  })
})

const GovernanceAndDomainStrip = memo(function GovernanceAndDomainStrip({
  t,
  ctx,
  viewer,
  scopeId,
  data,
  onMutate = null,
  onlyApprovals = false,
  hideApprovals = false
}) {
  const [auditLive, setAuditLive] = useState(null)
  const [auditBusy, setAuditBusy] = useState(false)
  const [auditErr, setAuditErr] = useState('')
  const [resolvedMap, setResolvedMap] = useState({})
  const [approvalErrMap, setApprovalErrMap] = useState({})
  const [resolvingId, setResolvingId] = useState(null)

  const pack = data && data.domain_pack && typeof data.domain_pack === 'object' && data.domain_pack.label ? data.domain_pack : null
  const auditBase = data && data.audit_chain_status && typeof data.audit_chain_status === 'object' ? data.audit_chain_status : null
  const audit = auditLive || auditBase
  const mergeQ = Array.isArray(data && data.merge_queue) ? data.merge_queue : []
  const raceGroups = Array.isArray(data && data.race_groups) ? data.race_groups : []
  const approvals = Array.isArray(data && data.pending_approvals) ? data.pending_approvals : []
  const showPassive = !onlyApprovals && Boolean(pack || audit || mergeQ.length || raceGroups.length)
  const showApprovals = !hideApprovals && approvals.length > 0

  if (!showPassive && !showApprovals) return null

  const verifyAuditNow = async () => {
    if (!ctx || typeof ctx.rest !== 'function' || auditBusy) return
    setAuditBusy(true)
    setAuditErr('')
    const errLabel = detail => {
      const lbl = t('overview.auditVerifyFailed')
      const base = lbl && lbl !== 'overview.auditVerifyFailed' ? lbl : 'Audit verification failed'
      return detail ? `${base}: ${detail}` : base
    }
    try {
      const qs = new URLSearchParams()
      if (viewer) qs.set('viewer', viewer)
      if (scopeId) qs.set('scope_id', scopeId)
      const res = await ctx.rest(`/audit/verify?${qs.toString()}`)
      if (res && typeof res === 'object' && res.ok !== false) {
        setAuditLive({
          verified: Boolean(res.verified ?? res.valid ?? true),
          entries: Number(res.entries ?? res.count ?? 0) || 0,
          anomalies: Number(Array.isArray(res.anomalies) ? res.anomalies.length : res.anomalies || 0) || 0
        })
      } else {
        setAuditErr(errLabel(String((res && res.error) || '')))
      }
    } catch (err) {
      setAuditErr(errLabel(String((err && err.message) || '')))
    } finally {
      setAuditBusy(false)
    }
  }

  const resolveApproval = async (id, action) => {
    if (!ctx || typeof ctx.rest !== 'function' || resolvingId === id) return
    setResolvingId(id)
    setApprovalErrMap(prev => {
      if (!prev[id]) return prev
      const next = { ...prev }
      delete next[id]
      return next
    })
    try {
      const out = await ctx.rest('/approvals/resolve', {
        method: 'POST',
        body: { viewer, scope_id: scopeId || '', id, action }
      })
      if (out && out.ok !== false) {
        setResolvedMap(prev => ({ ...prev, [id]: action }))
        if (typeof onMutate === 'function') onMutate()
      } else {
        setApprovalErrMap(prev => ({ ...prev, [id]: t('budget.actionFailed', (out && out.error) || '') }))
      }
    } catch (err) {
      setApprovalErrMap(prev => ({ ...prev, [id]: t('budget.actionFailed', (err && err.message) || '') }))
    } finally {
      setResolvingId(null)
    }
  }

  const auditVerified = audit ? Boolean(audit.verified !== false && !(Number(audit.anomalies) > 0)) : true
  const auditEntries = audit ? Number(audit.entries || 0) : 0
  const mergeConflicts = mergeQ.filter(item => String((item && item.state) || '').toLowerCase() === 'conflict').length

  return jsxs('div', {
    className: 'hsw-v19-wrap',
    children: [
      showPassive
        ? jsxs(
            'div',
            {
              className: 'hsw-v19-strip',
              children: [
                pack
                  ? jsx(
                      'span',
                      {
                        className: 'hsw-chip hsw-v19-pack',
                        'data-domain-pack': String(pack.id || 'default'),
                        children: String(pack.label)
                      },
                      'pack'
                    )
                  : null,
                audit
                  ? jsx(
                      'button',
                      {
                        type: 'button',
                        className: cn('hsw-chip hsw-mono hsw-audit-pill', auditVerified ? 'is-verified' : 'is-anomaly'),
                        'data-audit-badge': '1',
                        'data-audit-verified': auditVerified ? '1' : '0',
                        disabled: auditBusy,
                        title: t('v19.auditVerifyHint'),
                        onClick: verifyAuditNow,
                        children: auditVerified
                          ? t('v19.chainVerified', auditEntries)
                          : t('v19.chainAnomaly', Number(audit.anomalies) || 1)
                      },
                      'audit'
                    )
                  : null,
                auditErr
                  ? jsx('span', { className: 'hsw-inline-err hsw-mono', role: 'alert', 'data-audit-err': '1', children: auditErr }, 'audit-err')
                  : null,
                mergeQ.length > 0
                  ? jsx(
                      'span',
                      {
                        className: cn('hsw-chip hsw-mono', mergeConflicts > 0 ? 'is-warn' : 'is-live'),
                        'data-merge-queue': '1',
                        children:
                          mergeConflicts > 0
                            ? t('v19.mergeQueueConflicts', mergeQ.length, mergeConflicts)
                            : t('v19.mergeQueue', mergeQ.length)
                      },
                      'mq'
                    )
                  : null,
                raceGroups.length > 0
                  ? jsx(
                      'span',
                      {
                        className: 'hsw-chip hsw-mono is-live',
                        'data-race-groups': '1',
                        children: t('v19.tournament', raceGroups.length)
                      },
                      'rg'
                    )
                  : null
              ]
            },
            'strip'
          )
        : null,
      showApprovals
        ? jsxs(
            'section',
            {
              className: 'hsw-card hsw-approval-card',
              'data-approval-queue': '1',
              children: [
                jsxs(
                  'div',
                  {
                    className: 'hsw-approval-head',
                    children: [
                      jsx('span', { className: 'hsw-section-label-inline', children: t('v19.approvalQueue') }, 'lbl'),
                      jsx('span', { className: 'hsw-chip hsw-mono is-warn', children: String(approvals.length) }, 'cnt')
                    ]
                  },
                  'hd'
                ),
                jsx(
                  'div',
                  {
                    className: 'hsw-approval-list',
                    children: approvals.map(item => {
                      const id = item.id
                      const handled = resolvedMap[id]
                      const busy = resolvingId === id
                      const shaShort = String(item.args_sha256 || '').slice(0, 10)
                      const preview = item.args_preview && typeof item.args_preview === 'object' ? item.args_preview : null
                      const cmdText = preview ? String(preview.command || '') : ''
                      const summaryText = cleanUiText(
                        (preview && (preview.summary || preview.command)) || item.reason || ''
                      )
                      const branch = preview ? cleanUiText(preview.branch || '') : ''
                      const files = preview && Array.isArray(preview.files) ? preview.files.slice(0, 6) : []
                      return jsxs(
                        'div',
                        {
                          className: 'hsw-approval-row',
                          'data-approval-id': String(id),
                          children: [
                            jsxs(
                              'div',
                              {
                                className: 'hsw-approval-info',
                                children: [
                                  jsx('span', { className: 'hsw-mono hsw-approval-tool', children: String(item.tool_name || 'action') }, 'tl'),
                                  Number(item.epoch_num) > 0
                                    ? jsx('span', { className: 'hsw-chip hsw-mono', children: `R${item.epoch_num}` }, 'ep')
                                    : null,
                                  shaShort ? jsx('span', { className: 'hsw-mono hsw-dim', children: shaShort }, 'sh') : null,
                                  summaryText
                                    ? jsx(
                                        'span',
                                        {
                                          className: 'hsw-muted hsw-ellipsis',
                                          'data-approval-summary': '1',
                                          title: summaryText,
                                          children: summaryText
                                        },
                                        'rs'
                                      )
                                    : null
                                ]
                              },
                              'inf'
                            ),
                            cmdText || branch || files.length
                              ? jsxs(
                                  'div',
                                  {
                                    className: 'hsw-approval-detail',
                                    'data-approval-detail': '1',
                                    style: { flexBasis: '100%', display: 'grid', gap: '4px' },
                                    children: [
                                      cmdText
                                        ? jsx(
                                            'pre',
                                            {
                                              className: 'hsw-tool-pre',
                                              'data-approval-command': '1',
                                              children: cmdText
                                            },
                                            'cmd'
                                          )
                                        : null,
                                      branch || files.length
                                        ? jsxs(
                                            'div',
                                            {
                                              className: 'hsw-approval-info',
                                              style: { gap: '4px' },
                                              children: [
                                                branch
                                                  ? jsx(
                                                      'span',
                                                      {
                                                        className: 'hsw-chip hsw-mono',
                                                        'data-approval-branch': '1',
                                                        children: branch
                                                      },
                                                      'br'
                                                    )
                                                  : null,
                                                ...files.map((f, fi) =>
                                                  jsx(
                                                    'span',
                                                    {
                                                      className: 'hsw-chip hsw-mono',
                                                      'data-approval-file': '1',
                                                      title: String(f),
                                                      children: String(f)
                                                    },
                                                    `f${fi}`
                                                  )
                                                )
                                              ]
                                            },
                                            'meta'
                                          )
                                        : null
                                    ]
                                  },
                                  'det'
                                )
                              : null,
                            jsxs(
                              'div',
                              {
                                className: 'hsw-esc-actions',
                                children: [
                                  jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: cn('hsw-esc-btn is-approve', handled === 'approve' && 'is-done'),
                                      'data-approval-action': 'approve',
                                      disabled: Boolean(handled || busy),
                                      onClick: () => resolveApproval(id, 'approve'),
                                      children: handled === 'approve' ? t('overview.approved') : t('overview.approve')
                                    },
                                    'ap'
                                  ),
                                  jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: cn('hsw-esc-btn is-cancel', handled === 'reject' && 'is-done'),
                                      'data-approval-action': 'reject',
                                      disabled: Boolean(handled || busy),
                                      onClick: () => resolveApproval(id, 'reject'),
                                      children: handled === 'reject' ? t('v19.rejected') : t('v19.reject')
                                    },
                                    'rj'
                                  ),
                                  approvalErrMap[id]
                                    ? jsx('span', { className: 'hsw-inline-err hsw-mono', role: 'alert', children: approvalErrMap[id] }, 'err')
                                    : null
                                ]
                              },
                              'act'
                            )
                          ]
                        },
                        String(id)
                      )
                    })
                  },
                  'list'
                )
              ]
            },
            'approvals'
          )
        : null
    ]
  })
})

const BrainLeaseRow = memo(function BrainLeaseRow({ t, data }) {
  const b = data && data.brain && typeof data.brain === 'object' ? data.brain : null
  if (!b) return null
  const tr = typeof t === 'function' ? t : k => k
  const projectDir = String(b.project_dir || b.project_brain_dir || '')
  const missionDir = String(b.mission_root || b.mission_dir || '')
  const leases = Array.isArray(b.leases) ? b.leases : []
  const activeLeases = leases.filter(ls => ls && !ls.released && !ls.closed && ls.active !== false).length
  const onDisk = Number(b.leases_on_disk ?? activeLeases) || 0
  const closedScope = Boolean(data && data.status && data.status.closed)
  const displayLeases = closedScope ? 0 : (b.leases_on_disk != null ? onDisk : activeLeases)
  if (!projectDir && !missionDir && !displayLeases) return null
  const ledger = b.ledger && typeof b.ledger === 'object' ? b.ledger : {}
  const ledgerTotal = Number(ledger.total || 0)
  const ledgerPassed = Number(ledger.passed || 0)
  return jsxs('div', {
    className: 'hsw-brain-row hsw-mono',
    'data-hsw-brain': 'row',
    'data-hsw-brain-leases': String(displayLeases),
    'aria-label': tr('brain.ariaLabel'),
    style: { display: 'flex', gap: '8px', padding: '4px 10px', alignItems: 'center', flexWrap: 'wrap' },
    children: [
      jsx('span', { className: 'hsw-chip', children: tr('brain.chip') }, 'lbl'),
      projectDir
        ? jsx('span', { className: 'hsw-dim hsw-ellipsis', title: projectDir, children: [tr('brain.pathLabel'), jsx('bdi', { dir: 'ltr', children: shortPath(projectDir) }, 'p')] }, 'pd')
        : null,
      displayLeases > 0
        ? jsx(
            'span',
            {
              className: 'hsw-chip is-on',
              title: tr('brain.leasesTip', displayLeases),
              children: tr('brain.leases', displayLeases)
            },
            'ls'
          )
        : null,
      ledgerTotal > 0 ? jsx('span', { className: 'hsw-dim', children: tr('brain.ledger', ledgerPassed, ledgerTotal) }, 'ld') : null,
      missionDir
        ? jsx('span', { className: 'hsw-dim hsw-ellipsis', title: missionDir, children: [tr('brain.missionLabel'), jsx('bdi', { dir: 'ltr', children: shortPath(missionDir) }, 'm')] }, 'ms')
        : null
    ]
  })
})

const Overview = memo(function Overview({
  t,
  ctx,
  viewer,
  scopeId,
  data,
  telemetry,
  activeWorkstreamId,
  onSelectWorkstream,
  onSelectScope,
  onSelectMember,
  onOpenBoardSeq,
  onFilterBoard = null,
  onFilterMembers = null,
  onOpenFiles = null,
  onMutate
}) {
  const [tasksOpen, setTasksOpen] = useState(false)
  const [locksExpanded, setLocksExpanded] = useState(false)
  const [goalExpanded, setGoalExpanded] = useState(false)
  const [escHandled, setEscHandled] = useState({})
  const [escErrMap, setEscErrMap] = useState({})
  const [escReplySeq, setEscReplySeq] = useState(null)
  const [escReplyDraft, setEscReplyDraft] = useState('')
  const [escSending, setEscSending] = useState(null)
  const [wdCancelConfirmSeq, setWdCancelConfirmSeq] = useState(null)
  const escReplyInputRef = useRef(null)
  const [skipConfirmId, setSkipConfirmId] = useState('')
  const [skipBusyId, setSkipBusyId] = useState('')
  const [taskErr, setTaskErr] = useState('')
  const [ovCompletedOpen, setOvCompletedOpen] = useState(null)
  const [wsLimit, setWsLimit] = useState(0)
  const [wsQuery, setWsQuery] = useState('')
  const [teamLimit, setTeamLimit] = useState(0)
  const [settledLimit, setSettledLimit] = useState(10)

  useEffect(() => {
    if (wdCancelConfirmSeq === null) return undefined
    const timer = setTimeout(() => setWdCancelConfirmSeq(null), 6000)
    return () => clearTimeout(timer)
  }, [wdCancelConfirmSeq])

  useEffect(() => {
    if (escReplySeq === null) return undefined
    const id =
      typeof requestAnimationFrame === 'function'
        ? requestAnimationFrame(() => {
            if (escReplyInputRef.current && typeof escReplyInputRef.current.focus === 'function') {
              try { escReplyInputRef.current.focus() } catch { /* ignore */ }
            }
          })
        : null
    return () => {
      if (id && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(id)
    }
  }, [escReplySeq])

  const overview = data.overview || {}
  const isClosed = Boolean((data.status || {}).closed)
  const isReopened = !isClosed && Boolean((data.status || {}).reopened || overview.reopened)
  const prevClosedOvRef = useRef(isClosed)
  useEffect(() => {
    if (prevClosedOvRef.current && !isClosed) setEscHandled({})
    prevClosedOvRef.current = isClosed
  }, [isClosed])
  const awaiting = data.awaiting || {}
  const needsYou = !isClosed && Boolean(awaiting.needs_you ?? overview.needs_you)
  const allHumanEscalations = useMemo(() => {
    if (isClosed) return []
    const explicit = Array.isArray(awaiting.human_escalations) ? awaiting.human_escalations : []
    if (explicit.length) return explicit.slice().reverse()
    return (awaiting.escalations_resolved || [])
      .filter(e => e.audience === 'human' && !e.resolved)
      .slice()
      .reverse()
  }, [isClosed, awaiting.human_escalations, awaiting.escalations_resolved])
  const humanEscalations = useMemo(() => allHumanEscalations.slice(0, 2), [allHumanEscalations])
  const hiddenHumanEscalations = Math.max(0, allHumanEscalations.length - humanEscalations.length)
  const isApprovalEscalation = esc => {
    if (!esc || typeof esc !== 'object') return false
    if (esc.is_approval === true || esc.requires_approval === true) return true
    const k = String(esc.kind || esc.decision_type || esc.escalation_type || '').toLowerCase()
    if (k === 'approval' || k === 'permission' || k === 'confirm') return true
    if (k === 'question' || k === 'open_question' || k === 'clarification') return false
    const txt = String(esc.summary || esc.body || '').trim()
    if (/\?\s*$/.test(txt) && !/\b(approve|approval|confirm|allow|authorize)\b/i.test(txt)) return false
    return true
  }
  const internalEscalations = useMemo(() => {
    if (isClosed) return []
    return Array.isArray(awaiting.internal_escalations) ? awaiting.internal_escalations.slice(-3).reverse() : []
  }, [isClosed, awaiting.internal_escalations])
  const workstreams = useMemo(() => deriveWorkstreamsFallback(data, t), [data, t])
  const steps = data.steps || []
  const claims = (overview.claims_summary && overview.claims_summary.active) || data.claims || []
  const telFor = useMemo(() => {
    const map = {}
    for (const entry of (telemetry || {}).members || []) {
      if (!entry) continue
      const tObj = entry.telemetry || {}
      if (entry.session) map[entry.session] = tObj
      if (entry.tip_session_id) map[entry.tip_session_id] = tObj
    }
    return map
  }, [telemetry])

  const teamPreview = useMemo(() => {
    const previewList = Array.isArray(overview.team_preview) ? overview.team_preview : []
    const fullMembers = Array.isArray(data.members) ? data.members : []
    if (!previewList.length) return fullMembers
    if (!fullMembers.length) return previewList
    // Preserve backend priority order from team_preview, enrich with full member fields,
    // and append any remaining members from data.members so zero workers are silently dropped (EL-07).
    const fullByKey = new Map()
    for (const m of fullMembers) {
      const k = String((m && (m.session || m.name)) || '')
      if (k) fullByKey.set(k, m)
    }
    const seen = new Set()
    const merged = []
    for (const p of previewList) {
      const k = String((p && (p.session || p.name)) || '')
      if (k) seen.add(k)
      const base = k ? fullByKey.get(k) : null
      merged.push(base ? { ...base, ...p } : p)
    }
    for (const m of fullMembers) {
      const k = String((m && (m.session || m.name)) || '')
      if (k && seen.has(k)) continue
      if (k) seen.add(k)
      merged.push(m)
    }
    return merged
  }, [overview.team_preview, data.members])

  const { uiPrefs } = useContext(PaneContext)
  const placement = useUiPlacement()
  const isSidecar = placement === 'sidecar'
  const wsDefaultCap = isSidecar ? 3 : 4
  const teamDefaultCap = isSidecar ? 5 : 6
  const collapseThreshold = Math.max(1, Number((uiPrefs && uiPrefs.collapse_completed_threshold) || 12) || 12)
  const totalSwarmMembers = Math.max(teamPreview.length, Array.isArray(data.members) ? data.members.length : 0)
  const teamGrouped = useMemo(() => {
    const active = []
    const settled = []
    for (const tm of teamPreview) {
      if (isSettledMember(tm)) settled.push(tm)
      else active.push(tm)
    }
    if (active.length > collapseThreshold) {
      active.sort((a, b) => {
        const da = TRIAGE_ORDER[resolveMemberTriageTier(a)] ?? 9
        const db = TRIAGE_ORDER[resolveMemberTriageTier(b)] ?? 9
        if (da !== db) return da - db
        return String(label(a)).localeCompare(String(label(b)))
      })
    }
    return { active, settled }
  }, [teamPreview, collapseThreshold])
  const showOvCompleted =
    ovCompletedOpen !== null
      ? ovCompletedOpen
      : teamGrouped.active.length === 0 || totalSwarmMembers <= collapseThreshold
  const ovTeamDensity = resolveAdaptiveDensity('auto', teamGrouped.active.length || teamPreview.length)

  const summaryProg = overview.summary_progress || {}
  const scopeCancelled = isSwarmCancelled(data)
  const rawTotalTasks = Number(summaryProg.total ?? steps.length) || 0
  const cancelledTasks =
    Number(
      summaryProg.cancelled ??
        summaryProg.skipped ??
        steps.filter(s => isCancelledState(s.status || s.state)).length
    ) || 0
  const doneTasks =
    Number(
      summaryProg.done_only ??
        summaryProg.done ??
        steps.filter(s => String(s.status || s.state || '').toLowerCase() === 'done').length
    ) || 0
  const totalTasks =
    cancelledTasks > 0
      ? Math.max(rawTotalTasks, doneTasks + cancelledTasks)
      : Number(summaryProg.active_total ?? rawTotalTasks) || rawTotalTasks
  const allTasksDone = totalTasks > 0 && doneTasks >= totalTasks && cancelledTasks === 0 && !scopeCancelled && !isReopened
  const isTasksCancelled = cancelledTasks > 0 || (scopeCancelled && !allTasksDone)
  const locksOrigin = useZeroOrigin(claims.length)

  const selectedWs = activeWorkstreamId ? workstreams.find(w => w.id === activeWorkstreamId) || null : null
  if (selectedWs) {
    return jsx(WorkstreamDetail, {
      t,
      ctx,
      viewer,
      scopeId,
      data,
      workstream: selectedWs,
      onBack: () => onSelectWorkstream(null),
      onSelectScope,
      onFilterBoard,
      onFilterMembers,
      onSelectMember,
      onOpenFiles
    })
  }

  const submitWatchdogAction = async (esc, action, statusTag) => {
    if (!ctx || typeof ctx.rest !== 'function' || !viewer || escSending === esc.seq) return
    setEscSending(esc.seq)
    setEscErrMap(prev => {
      if (!prev[esc.seq]) return prev
      const next = { ...prev }
      delete next[esc.seq]
      return next
    })
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: esc.scope_id || (data.active_scope && (data.active_scope.scope_id || data.active_scope.id)) || (scopeId === 'all' ? '' : scopeId) || '',
          action,
          reply_to_seq: esc.seq
        })
      })
      if (out && out.ok !== false) {
        setEscHandled(prev => ({ ...prev, [esc.seq]: statusTag }))
        if (onMutate) onMutate()
      } else {
        setEscErrMap(prev => ({ ...prev, [esc.seq]: t('budget.actionFailed', (out && out.error) || '') }))
      }
    } catch (err) {
      setEscErrMap(prev => ({ ...prev, [esc.seq]: t('budget.actionFailed', (err && err.message) || '') }))
    } finally {
      setEscSending(null)
    }
  }

  const submitEscalationDecision = async (esc, bodyText, statusTag) => {
    const body = String(bodyText || '').trim()
    if (!body || !ctx || typeof ctx.rest !== 'function' || !viewer || escSending === esc.seq) return
    setEscSending(esc.seq)
    setEscErrMap(prev => {
      if (!prev[esc.seq]) return prev
      const next = { ...prev }
      delete next[esc.seq]
      return next
    })
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: esc.scope_id || (data.active_scope && (data.active_scope.scope_id || data.active_scope.id)) || (scopeId === 'all' ? '' : scopeId) || '',
          to: esc.sender_session || esc.sender_label || 'coordinator',
          action: 'say',
          wake: true,
          kind: 'steer',
          reply_to_seq: esc.seq,
          body
        })
      })
      if (out && out.ok !== false) {
        setEscHandled(prev => ({ ...prev, [esc.seq]: statusTag }))
        if (escReplySeq === esc.seq) {
          setEscReplySeq(null)
          setEscReplyDraft('')
        }
        if (onMutate) onMutate()
      } else {
        setEscErrMap(prev => ({ ...prev, [esc.seq]: t('budget.actionFailed', (out && out.error) || '') }))
      }
    } catch (err) {
      setEscErrMap(prev => ({ ...prev, [esc.seq]: t('budget.actionFailed', (err && err.message) || '') }))
    } finally {
      setEscSending(null)
    }
  }

  const skipPendingStep = async step => {
    const sid = String((step && (step.id ?? step.step_id)) || '').trim()
    const targetScope = String((step && step.scope_id) || (data.active_scope && data.active_scope.scope_id) || (scopeId === 'all' ? '' : scopeId) || '').trim()
    if (!sid || !targetScope || !ctx || typeof ctx.rest !== 'function' || !viewer || skipBusyId) return
    if (skipConfirmId !== sid) {
      setSkipConfirmId(sid)
      return
    }
    setSkipConfirmId('')
    setSkipBusyId(sid)
    setTaskErr('')
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: targetScope,
          action: 'step_control',
          step_id: Number(sid) || sid,
          op: 'skip'
        })
      })
      if (out && out.ok !== false) {
        if (onMutate) onMutate()
      } else {
        setTaskErr(t('budget.actionFailed', (out && out.error) || ''))
      }
    } catch (err) {
      setTaskErr(t('budget.actionFailed', (err && err.message) || ''))
    } finally {
      setSkipBusyId('')
    }
  }

  const anchor = overview.vision_anchor || (data.active_scope || {}).vision_anchor || {}
  const anchorTitle = typeof anchor === 'object' ? String(anchor.title || anchor.anchor || '').trim() : ''
  const fallbackGoal = splitGoalFallback(overview.goal)
  const goalTitle = String(overview.goal_title || fallbackGoal.title || '').trim()
  const goalSubtitle = String(overview.goal_subtitle !== undefined ? overview.goal_subtitle : fallbackGoal.subtitle || '').trim()

  if (!goalTitle && !workstreams.length && !steps.length && !teamPreview.length && !needsYou) {
    return jsx(PanelEmpty, {
      icon: 'compass',
      title: t('tab.overview'),
      description: t('overview.empty')
    })
  }

  const longSubtitle = goalSubtitle.length > 180
  const shownSubtitle = longSubtitle && !goalExpanded ? `${goalSubtitle.slice(0, 178).trim()}…` : goalSubtitle

  const capacity = capacityModel(data)
  const auditBase = data && data.audit_chain_status && typeof data.audit_chain_status === 'object' ? data.audit_chain_status : null
  const auditAnomaly = Boolean(auditBase && (auditBase.verified === false || Number(auditBase.anomalies) > 0))
  const fxTotals = (telemetry && telemetry.forensics && telemetry.forensics.totals) || null
  const domainCalls = Number(fxTotals && fxTotals.domain_tool_calls) || 0
  const overheadPct =
    fxTotals && domainCalls > 0
      ? Math.round(Math.max(0, Number(fxTotals.orchestration_overhead_ratio) || 0) * 1000) / 10
      : null
  const drawerBits = []
  const trOv = (k, fb, ...args) => {
    const v = t(k, ...args)
    return v && v !== k ? v : fb
  }
  if (capacity && capacity.profile) drawerBits.push(String(capacity.profile))
  if (auditBase) drawerBits.push(auditAnomaly ? trOv('overview.auditWarning', 'Checks need attention') : trOv('overview.auditOk', 'Checks verified'))
  if (overheadPct !== null && Number.isFinite(overheadPct)) drawerBits.push(trOv('overview.overheadPct', `${overheadPct}% coordination`, overheadPct))

  return jsxs('div', {
    className: 'hsw-rows hsw-overview',
    children: [
      jsx(PausedScopeCard, { t, ctx, viewer, scopeId, data, onMutate }, 'paused-scope'),
      isClosed && !scopeCancelled && ShippedSummaryCard
        ? jsx(ShippedSummaryCard, { t, ctx, viewer, scopeId, data, telemetry, onOpenFiles }, 'shipped-summary')
        : null,
      (() => {
        const bs =
          (data.active_scope && data.active_scope.budget_summary && typeof data.active_scope.budget_summary === 'object' && data.active_scope.budget_summary) ||
          (data.status && data.status.budget_summary && typeof data.status.budget_summary === 'object' && data.status.budget_summary) ||
          null
        if (!bs || bs.status === 'freeze_100' || bs.frozen) return null
        const usage = bs.usage && typeof bs.usage === 'object' ? bs.usage : {}
        const limits = bs.limits && typeof bs.limits === 'object' ? bs.limits : {}
        const totTok = Number(usage.tokens ?? usage.spent_tokens) || 0
        const freshTok = Number(usage.uncached_tokens ?? usage.spent_uncached_tokens) || 0
        const fmtK = n => (n >= 1e6 ? `${(n / 1e6).toFixed(2)}M` : n >= 1000 ? `${Math.round(n / 1000)}k` : String(Math.round(n)))
        if (bs.unlimited === true) {
          return jsx('div', {
            className: 'hsw-budget-summary is-unlimited',
            'data-budget-summary': 'unlimited',
            children: jsx('span', {
              className: 'hsw-chip hsw-mono',
              children: jsx('bdi', { dir: 'ltr', children: t('budget.unlimitedReadout', fmtK(totTok), fmtK(freshTok)) }, 'b')
            }, 'u')
          }, 'budget-summary')
        }
        const bDim = String(bs.binding_dim || bs.binding_limit || 'max_tokens')
        const rawUsed =
          bDim === 'max_uncached_tokens'
            ? freshTok
            : bDim === 'max_cost_usd'
              ? Number(usage.cost_usd ?? usage.spent_cost_usd ?? 0)
              : totTok
        const bUsed = Number.isFinite(rawUsed) ? rawUsed : 0
        const bCap = Number(limits[bDim] || 0) || 0
        const rawPct =
          bs.pct_used !== null && bs.pct_used !== undefined
            ? Number(bs.pct_used)
            : bCap > 0
              ? (bUsed / bCap) * 100
              : 0
        const pctRaw = Number.isFinite(rawPct) ? Math.max(0, Math.min(100, Math.round(rawPct))) : 0
        const usedStr = bDim === 'max_cost_usd' ? `$${bUsed.toFixed(2)}` : fmtK(bUsed)
        const capStr = bDim === 'max_cost_usd' ? `$${bCap.toFixed(2)}` : fmtK(bCap)
        const bDimLabel =
          bDim === 'max_uncached_tokens'
            ? trOv('overview.budgetDimFresh', 'Fresh token limit')
            : bDim === 'max_cost_usd'
              ? trOv('overview.budgetDimCost', 'Cost limit')
              : trOv('overview.budgetDimTotal', 'Total token limit')
        const warn = String(bs.status || '').toLowerCase() === 'warn_80'
        return jsxs('div', {
          className: cn('hsw-budget-summary', warn && 'is-warn'),
          'data-budget-summary': String(bs.status || 'ok'),
          children: [
            jsx('span', {
              className: 'hsw-budget-track',
              children: jsx('span', { className: 'hsw-budget-fill', style: { width: `${pctRaw}%` } }, 'f')
            }, 't'),
            jsx('span', {
              className: 'hsw-mono hsw-dim',
              children: jsx('bdi', { dir: 'ltr', children: t('budget.capReadout', pctRaw, bDimLabel, usedStr, capStr) }, 'cb')
            }, 'lbl'),
            usage.cost_status === 'unknown'
              ? jsx('span', { className: 'hsw-chip hsw-mono', children: t('budget.costUnknown') }, 'cu')
              : null
          ]
        }, 'budget-summary')
      })(),
      jsx(GovernanceAndDomainStrip, { t, ctx, viewer, scopeId, data, onMutate, onlyApprovals: true }, 'gov-approvals'),
      jsx(MissionPhaseHud, { t, data }, 'mission-hud'),
      needsYou
        ? jsxs(
            'div',
            {
              className: 'hsw-needs-you',
              role: 'status',
              children: [
                jsx('span', { className: 'hsw-pill hsw-pill-wait', children: '?' }, 'q'),
                jsxs(
                  'div',
                  {
                    className: 'hsw-needs-you-body',
                    children: [
                      jsx('strong', { children: t('overview.needsYou') }, 'ttl'),
                      humanEscalations.length
                        ? jsx(
                            'div',
                            {
                              className: 'hsw-needs-you-list',
                              children: humanEscalations.map(esc => {
                                const handled = escHandled[esc.seq]
                                const sending = escSending === esc.seq
                                const replyOpen = escReplySeq === esc.seq
                                return jsxs(
                                  'div',
                                  {
                                    className: 'hsw-esc-card',
                                    children: [
                                      jsxs(
                                        'div',
                                        {
                                          className: 'hsw-esc-row',
                                          children: [
                                            jsxs(
                                              'button',
                                              {
                                                type: 'button',
                                                className: 'hsw-esc-chip',
                                                onClick: () => onOpenBoardSeq(esc.seq),
                                                children: [
                                                  jsx('bdi', { dir: 'ltr', className: 'hsw-mono hsw-seq-ltr', children: `#${esc.seq}` }, 'seq'),
                                                  jsx('bdi', { dir: 'ltr', children: `@${esc.sender_label || t('common.assistant')}` }, 'snd'),
                                                  cleanUiText(esc.summary)
                                                    ? jsx('span', { className: 'hsw-muted', children: `· ${cleanUiText(esc.summary)}` }, 'sum')
                                                    : null
                                                ]
                                              },
                                              'chip'
                                            ),
                                              ctx && viewer
                                                ? jsxs(
                                                    'div',
                                                    {
                                                      className: 'hsw-esc-actions',
                                                      children: [
                                                        isApprovalEscalation(esc)
                                                          ? jsx(
                                                              'button',
                                                              {
                                                                type: 'button',
                                                                className: cn('hsw-esc-btn is-approve', handled === 'approved' && 'is-done'),
                                                                disabled: Boolean(handled || sending),
                                                                onClick: () =>
                                                                  submitEscalationDecision(esc, t('overview.approveBody', esc.seq), 'approved'),
                                                                children: handled === 'approved' ? t('overview.approved') : t('overview.approve')
                                                              },
                                                              'app'
                                                            )
                                                          : null,
                                                        jsx(
                                                          'button',
                                                          {
                                                            type: 'button',
                                                            className: cn(
                                                              'hsw-esc-btn',
                                                              !isApprovalEscalation(esc) && 'is-approve',
                                                              replyOpen && 'is-open',
                                                              handled === 'replied' && 'is-done'
                                                            ),
                                                            disabled: Boolean(handled || sending),
                                                            onClick: () => {
                                                              setEscReplySeq(cur => (cur === esc.seq ? null : esc.seq))
                                                              setEscReplyDraft('')
                                                            },
                                                            children:
                                                              handled === 'replied'
                                                                ? t('overview.replied')
                                                                : isApprovalEscalation(esc)
                                                                  ? t('feed.reply')
                                                                  : trOv('overview.answerQuestion', 'Answer')
                                                          },
                                                          'rep'
                                                        ),
                                                        isWatchdogEscalation(esc)
                                                          ? jsx(
                                                              'button',
                                                              {
                                                                type: 'button',
                                                                className: cn('hsw-esc-btn is-dismiss', handled === 'dismissed' && 'is-done'),
                                                                disabled: Boolean(handled || sending),
                                                                onClick: () => submitWatchdogAction(esc, 'dismiss_watchdog', 'dismissed'),
                                                                children: handled === 'dismissed' ? t('overview.dismissed') : t('overview.dismissWatchdog')
                                                              },
                                                              'wd-dismiss'
                                                            )
                                                          : null,
                                                        isWatchdogEscalation(esc)
                                                          ? jsx(
                                                              'button',
                                                              {
                                                                type: 'button',
                                                                className: cn('hsw-esc-btn is-cancel', wdCancelConfirmSeq === esc.seq && 'is-confirm', handled === 'cancelled' && 'is-done'),
                                                                'data-wd-cancel-confirm': wdCancelConfirmSeq === esc.seq ? '1' : '0',
                                                                disabled: Boolean(handled || sending),
                                                                onClick: () => {
                                                                  if (wdCancelConfirmSeq !== esc.seq) {
                                                                    setWdCancelConfirmSeq(esc.seq)
                                                                    return
                                                                  }
                                                                  setWdCancelConfirmSeq(null)
                                                                  submitWatchdogAction(esc, 'cancel_scope', 'cancelled')
                                                                },
                                                                onKeyDown: ev => {
                                                                  if (ev.key === 'Escape' && wdCancelConfirmSeq === esc.seq) {
                                                                    ev.stopPropagation()
                                                                    setWdCancelConfirmSeq(null)
                                                                  }
                                                                },
                                                                children:
                                                                  handled === 'cancelled'
                                                                    ? t('overview.cancelled')
                                                                    : wdCancelConfirmSeq === esc.seq
                                                                      ? trOv('overview.confirmCancel', t('budget.confirmCancel'))
                                                                      : t('overview.cancelSwarm')
                                                              },
                                                              'wd-cancel'
                                                            )
                                                          : null
                                                      ]
                                                    },
                                                    'acts'
                                                  )
                                                : null
                                          ]
                                        },
                                        'row'
                                      ),
                                      replyOpen && !handled
                                        ? jsxs(
                                            'div',
                                            {
                                              className: 'hsw-esc-reply-row',
                                              children: [
                                                  jsx(
                                                    'input',
                                                    {
                                                      ref: escReplyInputRef,
                                                      type: 'text',
                                                      className: 'hsw-say-input',
                                                      value: escReplyDraft,
                                                      placeholder: t('overview.replyPlaceholder', esc.seq),
                                                      'aria-label': t('overview.replyPlaceholder', esc.seq),
                                                      onChange: ev => setEscReplyDraft(ev.target.value),
                                                      onKeyDown: ev => {
                                                        if (isImeComposing(ev)) return
                                                        if (ev.key === 'Enter' && escReplyDraft.trim()) {
                                                          ev.preventDefault()
                                                          submitEscalationDecision(esc, escReplyDraft, 'replied')
                                                        }
                                                      }
                                                    },
                                                    'inp'
                                                  ),
                                                jsx(
                                                  'button',
                                                  {
                                                    type: 'button',
                                                    className: 'hsw-say-send',
                                                    disabled: Boolean(sending || !escReplyDraft.trim()),
                                                    onClick: () => submitEscalationDecision(esc, escReplyDraft, 'replied'),
                                                    children: t('say.send')
                                                  },
                                                  'snd'
                                                )
                                              ]
                                            },
                                            'rrow'
                                          )
                                        : null,
                                      escErrMap[esc.seq]
                                        ? jsx('div', { className: 'hsw-inline-err hsw-mono', role: 'alert', children: escErrMap[esc.seq] }, 'eerr')
                                        : null
                                    ]
                                  },
                                  String(esc.seq)
                                )
                              })
                            },
                            'list'
                          )
                        : jsx('span', { className: 'hsw-muted', children: t('overview.needsYouHint') }, 'hint'),
                      hiddenHumanEscalations > 0
                        ? jsx(
                            'button',
                            {
                              type: 'button',
                              className: 'hsw-link-btn',
                              'data-hsw-more-waiting': String(hiddenHumanEscalations),
                              onClick: () => onOpenBoardSeq(allHumanEscalations[2] ? allHumanEscalations[2].seq : null),
                              children: trOv('overview.moreWaiting', `+${hiddenHumanEscalations} more waiting`, hiddenHumanEscalations)
                            },
                            'more-waiting'
                          )
                        : null
                    ]
                  },
                  'body'
                ),
                jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link-btn',
                    onClick: () => onOpenBoardSeq(humanEscalations[0] ? humanEscalations[0].seq : null),
                    children: t('overview.viewBoard')
                  },
                  'btn'
                )
              ]
            },
            'needs-you'
          )
        : null,

      goalTitle || shownSubtitle
        ? jsxs(
            'div',
            {
              className: 'hsw-card hsw-goal-card',
              children: [
                jsxs(
                  'div',
                  {
                    className: 'hsw-goal-head',
                    children: [
                      jsx('span', { className: 'hsw-section-label-inline', children: t('overview.goal') }, 'lbl'),
                      anchorTitle && anchorTitle.toLowerCase() !== goalTitle.toLowerCase()
                        ? jsx('span', { className: 'hsw-vision-chip', title: anchorTitle, children: anchorTitle }, 'vis')
                        : null
                    ]
                  },
                  'head'
                ),
                goalTitle ? jsx('div', { className: 'hsw-goal-title', children: goalTitle }, 'title') : null,
                shownSubtitle
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-goal-sub',
                        children: [
                          jsx('span', { children: shownSubtitle }, 'txt'),
                          longSubtitle
                            ? jsx(
                                'button',
                                {
                                  type: 'button',
                                  className: 'hsw-inline-toggle',
                                  onClick: () => setGoalExpanded(v => !v),
                                  children: goalExpanded ? t('feed.collapse') : t('feed.showMore')
                                },
                                'tgl'
                              )
                            : null
                        ]
                      },
                      'sub'
                    )
                  : null
              ]
            },
            'goal'
          )
        : null,

      data.campaign
        ? jsx(
            CampaignTrajectoryStrip,
            {
              t,
              ctx,
              viewer,
              scopeId,
              campaign: data.campaign,
              onOpenFiles,
              onMutate
            },
            'campaign'
          )
        : null,

      internalEscalations.length > 0
        ? jsxs(
            'div',
            {
              className: 'hsw-handoff-strip',
              children: [
                jsx('span', { className: 'hsw-section-label-inline', children: t('overview.internalHandoffs') }, 'lbl'),
                ...internalEscalations.map(esc => {
                  const target = cleanHandle(esc.waiting_on_label || esc.to_label || 'coordinator')
                  const sender = cleanHandle(esc.sender_label || '')
                  const clipped = clipText(esc.summary || '', 52)
                  const routeText = sender ? `@${sender} → @${target}` : t('overview.waitingOn', target)
                  const labelText = clipped ? `${routeText}: ${clipped}` : routeText
                  return jsxs(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-handoff-chip',
                      title: cleanUiText(esc.summary) || labelText,
                      onClick: () => onOpenBoardSeq(esc.seq),
                      children: [
                        jsx('span', { className: 'hsw-handoff-txt', children: labelText }, 'wo'),
                        jsxs('span', { className: 'hsw-mono hsw-muted', children: ['· ', jsx('bdi', { dir: 'ltr', className: 'hsw-seq-ltr', children: t('feed.postTag', esc.seq) }, 'pt')] }, 'seq')
                      ]
                    },
                    String(esc.seq)
                  )
                })
              ]
            },
            'handoffs'
          )
        : null,

      rawTotalTasks > 0
        ? jsxs(
            'div',
            {
              className: 'hsw-card hsw-tasks-bar',
              children: [
                jsxs(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-accordion-btn',
                    'aria-expanded': tasksOpen,
                    onClick: () => setTasksOpen(v => !v),
                    children: [
                      jsx(
                        'span',
                        {
                          className: cn('hsw-check-ring', allTasksDone ? 'is-done' : isTasksCancelled && 'is-cancelled'),
                          'aria-hidden': 'true',
                          children: allTasksDone ? '✓' : isTasksCancelled ? '■' : '·'
                        },
                        'ring'
                      ),
                      jsx(
                        DualAbsorbMetric,
                        {
                          primary: doneTasks,
                          secondary: totalTasks,
                          format: (d, tot) => {
                            const dInt = Math.round(d)
                            const tInt = Math.round(tot)
                            if (cancelledTasks > 0) {
                              const base = t('overview.tasksDoneStopped', dInt, tInt, cancelledTasks)
                              const rem = Math.max(0, tInt - dInt - cancelledTasks)
                              if (rem > 0) {
                                const rLbl = t('overview.tasksRemaining', rem)
                                return `${base} · ${rLbl && rLbl !== 'overview.tasksRemaining' ? rLbl : `${rem} remaining`}`
                              }
                              return base
                            }
                            return t('overview.tasksDone', dInt, tInt)
                          },
                          tone: 'neutral',
                          primaryGainTone: 'activated',
                          secondaryGainTone: 'info',
                          placement: 'compact',
                          metricKey: scopeMetricKey(data, 'ov-tasks'),
                          className: 'hsw-tasks-summary'
                        },
                        'sum'
                      ),
                      cancelledTasks === 0 && scopeCancelled && !allTasksDone
                        ? jsx('span', { className: 'hsw-ws-state is-cancelled', children: t('state.cancelled') }, 'canc')
                        : null,
                      claims.length > 0
                        ? jsx(
                            AbsorbMetric,
                            {
                              rawValue: claims.length,
                              format: v => t('overview.locksBadge', Math.round(v)),
                              deltaFormat: d => Math.round(d),
                              tone: 'neutral',
                              gainTone: 'attention',
                              dropTone: 'activated',
                              bidirectional: true,
                              placement: 'compact',
                              animateFrom: locksOrigin,
                              metricKey: scopeMetricKey(data, 'ov-locks'),
                              className: 'hsw-chip'
                            },
                            'locks'
                          )
                        : null,
                      jsx('span', { className: 'hsw-spacer' }, 'sp'),
                      jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: tasksOpen ? '⌄' : '›' }, 'chv')
                    ]
                  },
                  'btn'
                ),
                tasksOpen
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-accordion-body',
                        children: [
                          taskErr
                            ? jsx('div', { className: 'hsw-inline-err hsw-mono', role: 'alert', children: taskErr }, 'terr')
                            : null,
                          ...steps.map(s => {
                            const sub = s.sub_progress || null
                            const sid = String(s.id ?? s.step_id ?? '')
                            const isPendingStep = String(s.status || '').toLowerCase() === 'pending' && !isClosed && !scopeCancelled
                            const isConfirmingSkip = skipConfirmId === sid
                            return jsxs(
                              'div',
                              {
                                className: 'hsw-task-row',
                                title: s.goal || '',
                                children: [
                                  jsx(StateDot, { m: s }, 'dot'),
                                  jsx('span', { className: 'hsw-task-name', children: s.name || s.role || `#${s.id}` }, 'nm'),
                                  s.role_profile ? jsx('span', { className: 'hsw-chip', children: friendlyRoleLabel(s.role_profile) }, 'rp') : null,
                                  s.attempt > 1 ? jsx('span', { className: 'hsw-mono hsw-muted', children: `×${s.attempt}` }, 'att') : null,
                                  sub && sub.frozen ? jsx('span', { className: 'hsw-freeze-badge', children: t('steps.freeze') }, 'frz') : null,
                                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                                  isPendingStep && ctx && viewer && sid
                                    ? jsx('button', {
                                        type: 'button',
                                        className: cn('hsw-task-skip-btn', isConfirmingSkip && 'is-confirm'),
                                        'data-step-skip': sid,
                                        disabled: skipBusyId === sid,
                                        onClick: () => skipPendingStep(s),
                                        onKeyDown: ev => {
                                          if (ev.key === 'Escape' && isConfirmingSkip) {
                                            ev.stopPropagation()
                                            setSkipConfirmId('')
                                          }
                                        },
                                        children: isConfirmingSkip ? t('tasks.skipConfirm') : t('tasks.skipAction')
                                      }, 'skp')
                                    : null,
                                  jsx('span', { className: 'hsw-task-state', children: stateWord(t, s) }, 'st')
                                ]
                              },
                              String(s.id || s.step_id)
                            )
                          }),
                          claims.length > 0
                            ? (() => {
                                const OVERVIEW_LOCKS_MAX = 4
                                const visibleLocks =
                                  locksExpanded || claims.length <= OVERVIEW_LOCKS_MAX
                                    ? claims
                                    : claims.slice(0, OVERVIEW_LOCKS_MAX)
                                const hiddenLocks = Math.max(0, claims.length - visibleLocks.length)
                                return jsxs(
                                  'div',
                                  {
                                    className: 'hsw-locks-strip',
                                    'data-hsw-locks-total': String(claims.length),
                                    children: [
                                      jsx('span', { className: 'hsw-section-label-inline', children: t('overview.locksBadge', claims.length) }, 'lbl'),
                                      ...visibleLocks.map((c, idx) => {
                                        const rawItem = String(c.item || c.path || '')
                                        const dispItem = c.display_path || shortPath(rawItem)
                                        return jsxs(
                                          'span',
                                          {
                                            className: 'hsw-lock-pill',
                                            title: clipText(rawItem || dispItem, 120),
                                            children: [
                                              jsx('span', { 'aria-hidden': 'true', children: '🔒' }, 'ico'),
                                              jsx('span', { className: 'hsw-mono', children: dispItem }, 'it'),
                                              c.holder_label ? jsx('span', { className: 'hsw-muted', children: `@${c.holder_label}` }, 'hl') : null
                                            ]
                                          },
                                          String(c.item || dispItem || idx)
                                        )
                                      }),
                                      claims.length > OVERVIEW_LOCKS_MAX
                                        ? jsx(
                                            'button',
                                            {
                                              type: 'button',
                                              className: 'hsw-lock-more-btn',
                                              'aria-expanded': locksExpanded,
                                              'data-hsw-ov-locks-toggle': locksExpanded ? 'expanded' : 'collapsed',
                                              onClick: () => setLocksExpanded(v => !v),
                                              children: locksExpanded ? t('overview.rev.showLess') : t('overview.plusMore', hiddenLocks)
                                            },
                                            'more'
                                          )
                                        : null
                                    ]
                                  },
                                  'locks'
                                )
                              })()
                            : null
                        ]
                      },
                      'body'
                    )
                  : null
              ]
            },
            'tasks'
          )
        : null,

      jsx(FirstClassWorkstreamsPanel, { t, ctx, viewer, scopeId, data, onMutate }, 'ws-firstclass'),

      (() => {
        if (!workstreams.length) return null
        const fcActiveKeys = new Set()
        if (typeof wsFirstClassRecords === 'function') {
          for (const rec of wsFirstClassRecords(data)) {
            if (!rec || String(rec.state || '').toLowerCase() === 'landed') continue
            for (const k of [rec.slug, rec.workstream, rec.id, rec.title]) {
              const s = String(k || '').trim().toLowerCase()
              if (s) fcActiveKeys.add(s)
            }
          }
        }
        const dedupedWs = fcActiveKeys.size
          ? workstreams.filter(w => {
              const candidates = [w && w.slug, w && w.workstream, w && w.id, w && w.title].map(x => String(x || '').trim().toLowerCase()).filter(Boolean)
              return !candidates.some(c => fcActiveKeys.has(c))
            })
          : workstreams
        if (!dedupedWs.length) return null
        const wsRank = ws => {
          const disp = resolveWorkstreamDisplay(ws, Number(ws.done_only ?? ws.done) || 0, Number(ws.total) || 0, Number(ws.cancelled ?? ws.skipped) || 0)
          const st = String((disp && disp.state) || (ws && (ws.display_state || ws.state || ws.status)) || '').toLowerCase()
          if (ws && ws.needs_you) return 0
          if (/blocked|failed|error/.test(st)) return 0
          if (/active|working|running/.test(st)) return 1
          if (/review/.test(st)) return 2
          if (/queued|pending|planned/.test(st)) return 3
          if (/paused|waiting|suspended/.test(st)) return 4
          if (/cancel|stop/.test(st)) return 5
          return 6
        }
        const sortedWs = dedupedWs.slice().sort((a, b) => {
          const d = wsRank(a) - wsRank(b)
          return d !== 0 ? d : String(a.title || a.id || '').localeCompare(String(b.title || b.id || ''))
        })
        const wsCounts = { blocked: 0, active: 0, queued: 0, cancelled: 0, done: 0 }
        for (const w of sortedWs) {
          const r = wsRank(w)
          if (r === 0) wsCounts.blocked++
          else if (r <= 2) wsCounts.active++
          else if (r <= 4) wsCounts.queued++
          else if (r === 5) wsCounts.cancelled++
          else wsCounts.done++
        }
        const q = wsQuery.trim().toLowerCase()
        const filteredWs = q
          ? sortedWs.filter(w => `${w.title || ''} ${w.id || ''} ${w.objective || ''}`.toLowerCase().includes(q))
          : sortedWs
        const effWsCap = wsLimit > 0 ? wsLimit : wsDefaultCap
        const shownWs = filteredWs.slice(0, effWsCap)
        const hiddenWs = Math.max(0, filteredWs.length - shownWs.length)
        const wsBits = []
        if (wsCounts.blocked) wsBits.push(trOv('overview.wsBlockedCount', `${wsCounts.blocked} blocked`, wsCounts.blocked))
        if (wsCounts.active) wsBits.push(trOv('overview.wsActiveCount', `${wsCounts.active} active`, wsCounts.active))
        if (wsCounts.queued) wsBits.push(trOv('overview.wsQueuedCount', `${wsCounts.queued} queued`, wsCounts.queued))
        if (wsCounts.cancelled) {
          wsBits.push(trOv('overview.wsCancelledCount', `${wsCounts.cancelled} cancelled`, wsCounts.cancelled))
        }
        if (wsCounts.done) wsBits.push(trOv('overview.wsDoneCount', `${wsCounts.done} done`, wsCounts.done))
        return jsxs(
          'section',
          {
            className: 'hsw-section',
            'data-ov-ws-total': String(sortedWs.length),
            children: [
              jsxs('div', {
                className: 'hsw-section-head-row',
                children: [
                  jsx('div', { className: 'hsw-section-label', children: `${t('overview.threads')}${sortedWs.length > wsDefaultCap ? ` (${sortedWs.length})` : ''}` }, 'lbl'),
                  sortedWs.length > wsDefaultCap && wsBits.length
                    ? jsx('span', { className: 'hsw-scale-summary hsw-mono hsw-dim', children: wsBits.join(' · ') }, 'sum')
                    : null
                ]
              }, 'hd'),
              sortedWs.length > 8
                ? jsx('input', {
                    type: 'search',
                    className: 'hsw-scale-search',
                    value: wsQuery,
                    placeholder: t('overview.filterWorkstreams'),
                    'aria-label': t('overview.filterWorkstreamsLabel'),
                    onChange: e => setWsQuery(e.target.value)
                  }, 'search')
                : null,
              jsx(
                'div',
                {
                  className: 'hsw-ws-grid',
                  children: shownWs.map(ws =>
                    jsx(
                      WorkstreamCard,
                      {
                        t,
                        ws,
                        telFor,
                        onSelectWorkstream,
                        onSelectMember,
                        onFilterBoard,
                        onFilterMembers,
                        ctx,
                        viewer,
                        scopeId,
                        podPaused:
                          Array.isArray(data.paused_pods) &&
                          (() => {
                            const wsId = String(ws.id || '').trim()
                            const wsTitle = String(ws.title || '').trim()
                            return data.paused_pods.some(p => {
                              const s = String(p || '').trim()
                              return Boolean(s && ((wsId && s === wsId) || (wsTitle && s === wsTitle)))
                            })
                          })(),
                        onMutate
                      },
                      String(ws.id)
                    )
                  )
                },
                'grid'
              ),
              hiddenWs > 0 || (wsLimit > wsDefaultCap && filteredWs.length > wsDefaultCap)
                ? jsxs('div', {
                    className: 'hsw-more-bar',
                    'data-ov-ws-more': String(hiddenWs),
                    children: [
                      hiddenWs > 0
                        ? jsx('button', {
                            type: 'button',
                            className: 'hsw-more-btn',
                            onClick: () => setWsLimit(hiddenWs <= 10 ? filteredWs.length : effWsCap + 6),
                            children:
                              hiddenWs <= 10
                                ? (() => {
                                    const lbl = t('overview.showMoreWs', hiddenWs)
                                    return lbl && lbl !== 'overview.showMoreWs'
                                      ? lbl
                                      : hiddenWs === 1
                                        ? 'Show 1 more workstream'
                                        : `Show ${hiddenWs} more workstreams`
                                  })()
                                : t('overview.showMorePlus', 6)
                          }, 'more')
                        : null,
                      hiddenWs > 10
                        ? jsx('button', {
                            type: 'button',
                            className: 'hsw-more-btn',
                            onClick: () => setWsLimit(filteredWs.length),
                            children: t('overview.teamShowAll', filteredWs.length)
                          }, 'all')
                        : null,
                      wsLimit > wsDefaultCap
                        ? jsx('button', {
                            type: 'button',
                            className: 'hsw-more-btn',
                            onClick: () => setWsLimit(0),
                            children: t('overview.rev.showLess')
                          }, 'less')
                        : null
                    ]
                  }, 'ws-more')
                : null
            ]
          },
          'threads'
        )
      })(),

      jsx(
        BlackboardPanel,
        {
          t,
          ctx,
          data,
          escHandled,
          escSending,
          escReplySeq,
          escReplyDraft,
          onSetReplySeq: setEscReplySeq,
          onSetReplyDraft: setEscReplyDraft,
          onSubmitDecision: submitEscalationDecision,
          onSubmitWatchdog: submitWatchdogAction,
          onOpenBoardSeq,
          onSelectMember,
          onOpenBoardDecisions: () => onOpenBoardSeq(humanEscalations[0] ? humanEscalations[0].seq : null)
        },
        'blackboard'
      ),

      (() => {
        if (!teamPreview.length) return null
        const memberRank = tm => {
          const st = String((tm && (tm.display_state || tm.state)) || '').toLowerCase()
          if (tm && (tm.needs_you || isOrphanedMember(tm))) return 0
          if (/blocked|failed|error/.test(st)) return 1
          if (isWorkingState(st)) return 2
          if (isMonitoringMember(tm) || st === 'waiting_tool') return 3
          if (isParkedState(st) || /queued|pending/.test(st)) return 4
          if (isCancelledState(st) || isCancelledState(memberFinalStepState(tm))) return 5
          return 6
        }
        const allTeamCount = Math.max(teamPreview.length, Array.isArray(data.members) ? data.members.length : 0)
        const teamStats = { running: 0, queued: 0, done: 0, cancelled: 0 }
        const statSrc = Array.isArray(data.members) && data.members.length ? data.members : teamPreview
        for (const m of statSrc) {
          const r = memberRank(m)
          if (r <= 2) teamStats.running++
          else if (r <= 4) teamStats.queued++
          else if (r === 5) teamStats.cancelled++
          else teamStats.done++
        }
        const teamBits = []
        if (teamStats.running) teamBits.push(t('overview.teamRunning', teamStats.running))
        if (teamStats.queued) teamBits.push(t('overview.teamQueued', teamStats.queued))
        if (teamStats.done) teamBits.push(t('overview.teamDone', teamStats.done))
        if (teamStats.cancelled) teamBits.push(t('overview.teamCancelled', teamStats.cancelled))
        const effTeamCap = teamLimit > 0 ? teamLimit : teamDefaultCap
        const useSplit = totalSwarmMembers > collapseThreshold && teamGrouped.settled.length > 0
        const primaryList = (useSplit ? teamGrouped.active : teamPreview)
          .slice()
          .sort((a, b) => memberRank(a) - memberRank(b) || String(label(a)).localeCompare(String(label(b))))
        const shownPrimary = primaryList.slice(0, effTeamCap)
        const hiddenPrimary = Math.max(0, primaryList.length - shownPrimary.length)
        const shownSettled = teamGrouped.settled.slice(0, settledLimit)
        const hiddenSettled = Math.max(0, teamGrouped.settled.length - shownSettled.length)
        const renderTeamCard = (tm, forceCompact) =>
          ovTeamDensity === 'matrix'
            ? jsx(
                MemberMatrixCell,
                { t, m: tm, tel: telFor[tm.session], active: false, onSelect: mem => mem.session && onSelectMember(mem.session) },
                String(tm.session || tm.name || tm.role || 'Coordinator')
              )
            : jsx(
                TeamCard,
                {
                  t,
                  tm,
                  tel: telFor[tm.session],
                  compact: forceCompact,
                  isPaused: Boolean(
                    (data.status && (data.status.suspended || data.status.budget_frozen || String(data.status.run_status || '').toLowerCase() === 'paused')) ||
                      (data.active_scope && data.active_scope.loop_spec && data.active_scope.loop_spec.suspended)
                  ),
                  onSelectMember
                },
                String(tm.session || tm.name || tm.role || 'Coordinator')
              )
        return jsxs(
          'section',
          {
            className: 'hsw-section',
            'data-ov-team-total': String(allTeamCount),
            children: [
              jsxs('div', {
                className: 'hsw-section-head-row',
                children: [
                  jsx('div', { className: 'hsw-section-label', children: `${t('overview.team')}${allTeamCount > teamDefaultCap ? ` (${allTeamCount})` : ''}` }, 'lbl'),
                  allTeamCount > teamDefaultCap && teamBits.length
                    ? jsx('span', { className: 'hsw-scale-summary hsw-mono hsw-dim', children: teamBits.join(' · ') }, 'sum')
                    : null
                ]
              }, 'hd'),
              shownPrimary.length
                ? jsx(
                    'div',
                    {
                      className: cn('hsw-team-grid', `is-${ovTeamDensity}`),
                      'data-mc-mode': ovTeamDensity,
                      children: shownPrimary.map(tm => renderTeamCard(tm, ovTeamDensity === 'tiles'))
                    },
                    useSplit ? 'grid-act' : 'grid'
                  )
                : null,
              hiddenPrimary > 0 || (teamLimit > teamDefaultCap && primaryList.length > teamDefaultCap)
                ? jsxs('div', {
                    className: 'hsw-more-bar',
                    'data-ov-team-more': String(hiddenPrimary),
                    children: [
                      hiddenPrimary > 0
                        ? jsx('button', {
                            type: 'button',
                            className: 'hsw-more-btn',
                            onClick: () => setTeamLimit(v => (v > 0 ? v : teamDefaultCap) + 10),
                            children: t('overview.showMorePlus', Math.min(10, hiddenPrimary))
                          }, 'more')
                        : null,
                      allTeamCount <= 30 && hiddenPrimary > 0
                        ? jsx('button', {
                            type: 'button',
                            className: 'hsw-more-btn',
                            onClick: () => setTeamLimit(primaryList.length),
                            children: t('overview.showAllAgents', primaryList.length)
                          }, 'all')
                        : null,
                      teamLimit > teamDefaultCap
                        ? jsx('button', {
                            type: 'button',
                            className: 'hsw-more-btn',
                            onClick: () => setTeamLimit(0),
                            children: t('overview.rev.showLess')
                          }, 'less')
                        : null,
                      typeof onFilterMembers === 'function' && allTeamCount > effTeamCap
                        ? jsx('button', {
                            type: 'button',
                            className: 'hsw-more-btn hsw-more-link',
                            onClick: () => onFilterMembers('all'),
                            children: t('overview.viewAllMembers', allTeamCount)
                          }, 'jump')
                        : null
                    ]
                  }, 'team-more')
                : null,
              useSplit
                ? [
                    jsxs(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-group-toggle',
                        'data-ov-completed-toggle': '1',
                        'data-completed-count': String(teamGrouped.settled.length),
                        'aria-expanded': showOvCompleted,
                        onClick: () => setOvCompletedOpen(!showOvCompleted),
                        children: [
                          jsx('span', { className: 'hsw-section-label-inline', children: t('overview.completedTeam') }, 'lbl'),
                          jsx('span', { className: 'hsw-mono hsw-dim', children: `(${teamGrouped.settled.length})` }, 'cnt'),
                          jsx('span', { className: 'hsw-spacer' }, 'sp'),
                          jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: showOvCompleted ? '⌄' : '›' }, 'chv')
                        ]
                      },
                      'ov-comp-tgl'
                    ),
                    showOvCompleted
                      ? jsx(
                          'div',
                          {
                            className: cn('hsw-team-grid', teamGrouped.settled.length >= 9 ? 'is-tiles' : 'is-cards'),
                            children: shownSettled.map(tm => renderTeamCard(tm, teamGrouped.settled.length >= 9))
                          },
                          'grid-done'
                        )
                      : null,
                    showOvCompleted && hiddenSettled > 0
                      ? jsx('div', {
                          className: 'hsw-more-bar',
                          children: jsx('button', {
                            type: 'button',
                            className: 'hsw-more-btn',
                            onClick: () => setSettledLimit(v => v + 10),
                            children: t('overview.showMorePlus', Math.min(10, hiddenSettled))
                          }, 'smore')
                        }, 'settled-more')
                      : null
                  ]
                : null
            ]
          },
          'team'
        )
      })(),

      jsx(OutboxTray, { t, ctx, viewer, scopeId, data, onMutate }, 'outbox-tray'),
      jsx(ReversibilityStrip, { t, ctx, viewer, scopeId, data, onMutate }, 'rev-strip'),
      jsxs(
        'details',
        {
          className: 'hsw-details-drawer',
          'data-hsw-details-drawer': '1',
          children: [
            jsxs(
              'summary',
              {
                className: cn('hsw-details-summary', auditAnomaly && 'is-warn'),
                children: [
                  auditAnomaly ? jsx('span', { className: 'hsw-details-dot', 'aria-hidden': 'true' }, 'dot') : null,
                  jsx('span', { className: 'hsw-details-title', children: (() => { const lbl = t('overview.detailsTitle'); return lbl && lbl !== 'overview.detailsTitle' ? lbl : 'Details' })() }, 'ttl'),
                  drawerBits.length
                    ? jsx('span', { className: 'hsw-mono hsw-dim hsw-details-meta', children: `· ${drawerBits.join(' · ')}` }, 'meta')
                    : null
                ]
              },
              'sum'
            ),
            jsxs(
              'div',
              {
                className: 'hsw-details-body',
                children: [
                  jsx(BrainLeaseRow, { t, data }, 'brain'),
                  jsx(CapacityStrip, { t, capacity }, 'cap-strip'),
                  jsx(GovernanceAndDomainStrip, { t, ctx, viewer, scopeId, data, onMutate, hideApprovals: true }, 'gov-v19'),
                  jsx(SeatOverheadHud, { t, telemetry }, 'finops')
                ]
              },
              'body'
            )
          ]
        },
        'details-drawer'
      )
    ]
  })
})


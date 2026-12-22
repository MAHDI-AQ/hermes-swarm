function WorkstreamDetail({
  t,
  ctx,
  viewer = '',
  scopeId,
  data,
  workstream,
  onBack,
  onSelectScope,
  onFilterBoard = null,
  onFilterMembers = null,
  onSelectMember = null,
  onOpenFiles = null
}) {
  const [showRawEvidence, setShowRawEvidence] = useState(false)
  const [showAllDeliv, setShowAllDeliv] = useState(false)
  const [showAllEv, setShowAllEv] = useState(false)
  const [openArtKey, setOpenArtKey] = useState('')
  const allSteps = data.steps || []
  const members = data.members || []
  const stepIdSet = new Set((workstream.step_ids || []).map(Number))
  const resolveProducerSession = art => {
    if (!art) return ''
    if (art.producer_session) return String(art.producer_session)
    const target = cleanHandle(art.producer_label || '').toLowerCase()
    if (!target) return ''
    const hit = members.find(m => cleanHandle(m.name || m.role || '').toLowerCase() === target)
    return hit && hit.session ? String(hit.session) : ''
  }
  const renderArtifactRow = (a, idx, prefix) => {
    const key = `${prefix}-${a.id || a.artifact_id || a.sha256 || a.name || idx}`
    const att = { ...a, artifact_id: a.artifact_id || a.id, kind: a.kind || a.type }
    const artScope = a.scope_id || workstream.scope_id || (scopeId === 'all' ? '' : scopeId || '')
    const canPreview = Boolean(att.sha256 || att.data_b64 || att.text || att.body || att.mime || att.mime_type || att.artifact_id)
    const isOpen = openArtKey === key
    const prodSession = resolveProducerSession(a)
    return jsxs(
      'div',
      {
        className: 'hsw-deliv-row',
        children: [
          jsxs(
            'div',
            {
              className: 'hsw-task-row',
              children: [
                jsx('span', { className: 'hsw-chip', children: a.friendly_kind || friendlyArtifactType(t, a.type || a.kind, att) }, 'tp'),
                isRasterImageAttachment(att)
                  ? jsx(AttachmentThumb, { t, ctx, viewer, scopeId: artScope, att }, 'th')
                  : jsx(
                      FileChip,
                      {
                        t,
                        ctx,
                        scopeId: artScope,
                        att,
                        expanded: isOpen,
                        onToggle: canPreview ? () => setOpenArtKey(cur => (cur === key ? '' : key)) : undefined
                      },
                      'fc'
                    ),
                jsx('span', { className: 'hsw-spacer' }, 'sp'),
                a.producer_label
                  ? prodSession && onSelectMember
                    ? jsx(
                        'button',
                        {
                          type: 'button',
                          className: 'hsw-link hsw-mono',
                          onClick: () => onSelectMember(prodSession),
                          children: `@${cleanHandle(a.producer_label)}`
                        },
                        'pr'
                      )
                    : jsx('span', { className: 'hsw-muted', children: `@${cleanHandle(a.producer_label)}` }, 'pr')
                  : null
              ]
            },
            'top'
          ),
          isOpen && canPreview
            ? jsx(
                FilePreviewDrawer,
                {
                  t,
                  ctx,
                  viewer,
                  scopeId: artScope,
                  att,
                  onClose: () => setOpenArtKey('')
                },
                'prev'
              )
            : null
        ]
      },
      key
    )
  }
  const scopedSteps = stepIdSet.size
    ? allSteps.filter(s => stepIdSet.has(Number(s.id || s.step_id)))
    : workstream.scope_id
      ? allSteps.filter(s => s.scope_id === workstream.scope_id)
      : allSteps

  const claimsSummary = (data.overview || {}).claims_summary || {}
  const allDeliverables = claimsSummary.deliverables || (data.artifacts || []).filter(a => a.type !== 'evidence')
  const deliverables = allDeliverables.filter(
    a => !workstream.scope_id || !a.scope_id || a.scope_id === workstream.scope_id || stepIdSet.has(Number(a.step_id))
  )
  const rawEvidence = (data.artifacts || []).filter(
    a => a.type === 'evidence' && (!workstream.scope_id || !a.scope_id || a.scope_id === workstream.scope_id)
  )
  const rawCount = workstream.raw_evidence_count ?? rawEvidence.length
  const wsCancelled =
    Number(workstream.cancelled ?? workstream.skipped) ||
    scopedSteps.filter(s => isCancelledState(s.status || s.state)).length
  const done = Number(workstream.done_only ?? workstream.done) || 0
  const rawTotal = Number(workstream.total) || scopedSteps.length || 0
  const total = wsCancelled > 0 ? Math.max(rawTotal, done + wsCancelled) : Number(workstream.active_total ?? rawTotal) || scopedSteps.length || 0
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0
  const wsDisp = resolveWorkstreamDisplay(workstream, done, total, wsCancelled)
  const pTone = wsDisp.pTone
  const stepsOrigin = useZeroOrigin(scopedSteps.length)
  const delivOrigin = useZeroOrigin(deliverables.length)
  const rawOrigin = useZeroOrigin(rawCount)

  return jsxs('div', {
    className: 'hsw-rows hsw-overview',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-drill-head',
          children: [
            jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-back-btn',
                onClick: onBack,
                children: `‹ ${t('overview.back')}`
              },
              'back'
            ),
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            onFilterBoard
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link-btn hsw-ws-jump-btn',
                    onClick: () => onFilterBoard(workstream.id),
                    children: t('overview.filterBoard')
                  },
                  'f-board'
                )
              : null,
            onFilterMembers
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link-btn hsw-ws-jump-btn',
                    onClick: () => onFilterMembers(workstream.id),
                    children: t('overview.filterMembers')
                  },
                  'f-mem'
                )
              : null,
            workstream.is_child_scope && workstream.scope_id
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link-btn',
                    onClick: () => onSelectScope(workstream.scope_id),
                    children: t('scope.open')
                  },
                  'open-scope'
                )
              : null
          ]
        },
        'head'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-card hsw-drill-summary',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-ws-top',
                children: [
                  jsx(StateDot, { state: wsDisp.state }, 'dot'),
                  jsx('span', { className: 'hsw-ws-title', children: workstream.title }, 'title'),
                  jsx('span', { className: cn('hsw-ws-state', `is-${pTone}`), children: stateWord(t, { state: wsDisp.state }) }, 'st'),
                  wsCancelled > 0
                    ? jsx('span', { className: 'hsw-stopped-pill hsw-mono', children: t('overview.stoppedTag', wsCancelled) }, 'stp')
                    : null,
                  wsDisp.isWorking && wsDisp.hasIssues
                    ? jsx('span', { className: 'hsw-issue-pill', children: t('overview.issueCount', wsDisp.issueCount) }, 'iss')
                    : null,
                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                  jsxs(
                    'div',
                    {
                      className: 'hsw-prog-wrap',
                      children: [
                        jsx(
                          'div',
                          {
                            className: 'hsw-prog-track',
                            children: jsx('div', {
                              className: cn('hsw-prog-fill', `is-${pTone}`),
                              style: { transform: `scaleX(${(pct / 100).toFixed(3)})` }
                            })
                          },
                          'track'
                        ),
                        jsx(
                          DualAbsorbMetric,
                          {
                            primary: done,
                            secondary: total,
                            format: (d, tot) => `${Math.round(d)}/${Math.round(tot)}`,
                            tone: 'muted',
                            primaryGainTone: 'activated',
                            secondaryGainTone: 'info',
                            placement: 'below',
                            metricKey: `wsd:${workstream.scope_id || 'root'}:${workstream.id}:done`,
                            className: 'hsw-mono'
                          },
                          'cnt'
                        )
                      ]
                    },
                    'prog'
                  )
                ]
              },
              'top'
            ),
            workstream.description ? jsx('div', { className: 'hsw-ws-desc', children: workstream.description }, 'desc') : null
          ]
        },
        'summary'
      ),
      scopedSteps.length
        ? jsxs(
            'section',
            {
              className: 'hsw-section',
              children: [
                jsxs(
                  'div',
                  {
                    className: 'hsw-section-label',
                    children: [
                      jsx('span', { children: `${t('overview.tasks')} · ` }, 'txt'),
                      jsx(
                        AbsorbMetric,
                        {
                          rawValue: scopedSteps.length,
                          format: v => String(Math.round(v)),
                          deltaFormat: d => Math.round(d),
                          tone: 'muted',
                          gainTone: 'info',
                          placement: 'compact',
                          animateFrom: stepsOrigin,
                          metricKey: `wsd:${workstream.scope_id || 'root'}:${workstream.id}:steps`
                        },
                        'cnt'
                      )
                    ]
                  },
                  'lbl'
                ),
                ...scopedSteps.map(s => {
                  const sub = s.sub_progress || null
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
                        jsx('span', { className: 'hsw-task-state', children: stateWord(t, s) }, 'st')
                      ]
                    },
                    `step-${s.id || s.step_id}`
                  )
                })
              ]
            },
            'steps-sec'
          )
        : null,
      deliverables.length
        ? jsxs(
            'section',
            {
              className: 'hsw-section',
              children: [
                jsxs(
                  'div',
                  {
                    className: 'hsw-section-label',
                    children: [
                      jsx('span', { children: `${t('overview.deliverables')} · ` }, 'txt'),
                      jsx(
                        AbsorbMetric,
                        {
                          rawValue: deliverables.length,
                          format: v => String(Math.round(v)),
                          deltaFormat: d => Math.round(d),
                          tone: 'muted',
                          gainTone: 'good',
                          placement: 'compact',
                          animateFrom: delivOrigin,
                          metricKey: `wsd:${workstream.scope_id || 'root'}:${workstream.id}:deliv`
                        },
                        'cnt'
                      ),
                      onOpenFiles
                        ? jsx(
                            'button',
                            {
                              type: 'button',
                              className: 'hsw-link hsw-ws-files-link',
                              onClick: onOpenFiles,
                              children: t('overview.openFiles')
                            },
                            'files-jmp'
                          )
                        : null
                    ]
                  },
                  'lbl'
                ),
                jsx(
                  'div',
                  {
                    className: 'hsw-deliv-list',
                    children: (showAllDeliv ? deliverables : deliverables.slice(0, 12)).map((a, idx) =>
                      renderArtifactRow(a, idx, 'art')
                    )
                  },
                  'list'
                ),
                deliverables.length > 12
                  ? jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-link',
                        onClick: () => setShowAllDeliv(v => !v),
                        children: showAllDeliv ? t('lane.collapse') : t('attachments.showAll', deliverables.length)
                      },
                      'more-deliv'
                    )
                  : null
              ]
            },
            'deliv-sec'
          )
        : null,
      rawCount > 0
        ? jsxs(
            'div',
            {
              className: 'hsw-evidence-collapse',
              children: [
                jsxs(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-accordion-btn',
                    'aria-expanded': showRawEvidence,
                    onClick: () => setShowRawEvidence(v => !v),
                    children: [
                      jsx(
                        AbsorbMetric,
                        {
                          rawValue: rawCount,
                          format: v => t('overview.rawEvidence', Math.round(v)),
                          deltaFormat: d => Math.round(d),
                          tone: 'muted',
                          gainTone: 'info',
                          placement: 'compact',
                          animateFrom: rawOrigin,
                          metricKey: `wsd:${workstream.scope_id || 'root'}:${workstream.id}:raw`,
                          className: 'hsw-muted'
                        },
                        'lbl'
                      ),
                      jsx('span', { className: 'hsw-spacer' }, 'sp'),
                      jsx('span', { className: 'hsw-dim', children: showRawEvidence ? '⌄' : '›' }, 'chv')
                    ]
                  },
                  'tgl'
                ),
                showRawEvidence && rawEvidence.length
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-accordion-body',
                        children: [
                          jsx(
                            'div',
                            {
                              className: 'hsw-deliv-list',
                              children: (showAllEv ? rawEvidence : rawEvidence.slice(0, 20)).map((a, idx) =>
                                renderArtifactRow(a, idx, 'ev')
                              )
                            },
                            'list'
                          ),
                          rawEvidence.length > 20
                            ? jsx(
                                'button',
                                {
                                  type: 'button',
                                  className: 'hsw-link',
                                  onClick: () => setShowAllEv(v => !v),
                                  children: showAllEv ? t('lane.collapse') : t('attachments.showAll', rawEvidence.length)
                                },
                                'more-ev'
                              )
                            : null
                        ]
                      },
                      'body'
                    )
                  : null
              ]
            },
            'ev-sec'
          )
        : null
    ]
  })
}

function wsChipTone(mm) {
  if (isRetiredMember(mm)) return isCancelledState(memberFinalStepState(mm)) ? 'warn' : 'retired'
  const s = String((mm && (mm.display_state || mm.state)) || '').toLowerCase()
  if (s === 'working' || s === 'active') return 'working'
  if (s === 'review') return 'review'
  if (s === 'waiting_escalation' || (mm && mm.waiting_on_label)) return 'warn'
  if (s === 'blocked' || s === 'failed' || s === 'error') return 'bad'
  if (isParkedState(s)) return 'parked'
  return 'muted'
}

const WorkstreamCard = memo(function WorkstreamCard({
  t,
  ws,
  telFor,
  onSelectWorkstream,
  onSelectMember,
  onFilterBoard = null,
  onFilterMembers = null,
  ctx = null,
  viewer = '',
  scopeId = '',
  podPaused = false,
  onMutate = null
}) {
  const [localPaused, setLocalPaused] = useState(null)
  const [podBusy, setPodBusy] = useState(false)
  const [whisperOpen, setWhisperOpen] = useState(false)
  const whisperKey = `${viewer || 'local'}|${scopeId || 'all'}|whisper|${ws.id || ws.title || ''}`
  const [whisperDraft, setWhisperDraftState] = useState(() => getComposerDraft(whisperKey))
  const setWhisperDraft = useCallback(val => {
    setWhisperDraftState(prev => {
      const next = typeof val === 'function' ? val(prev) : val
      setComposerDraft(whisperKey, next)
      return next
    })
  }, [whisperKey])
  const [whisperNote, setWhisperNote] = useState('')
  const wsCancelled = Number(ws.cancelled ?? ws.skipped) || 0
  const done = Number(ws.done_only ?? ws.done) || 0
  const rawTotal = Number(ws.total) || 0
  const total = wsCancelled > 0 ? Math.max(rawTotal, done + wsCancelled) : Number(ws.active_total ?? rawTotal) || 0
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0
  const wsDisp = resolveWorkstreamDisplay(ws, done, total, wsCancelled)
  const pTone = wsDisp.pTone
  const wsStateLower = String(wsDisp.state || '').toLowerCase()
  const isPodTerminal =
    Boolean(ws.is_terminal) ||
    ['done', 'cancelled', 'canceled', 'closed', 'retired', 'skipped'].includes(wsStateLower)
  const isPodPaused = localPaused !== null ? localPaused : Boolean(podPaused)
  const podLabel = String(ws.title || ws.id || '').trim()
  const canSteerPod = Boolean(ctx && typeof ctx.rest === 'function' && podLabel && !isPodTerminal)

  const togglePodPause = async e => {
    e.stopPropagation()
    if (!canSteerPod || podBusy) return
    const nextPaused = !isPodPaused
    setPodBusy(true)
    setWhisperNote('')
    setLocalPaused(nextPaused)
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: {
          viewer,
          scope_id: scopeId,
          action: nextPaused ? 'pause_pod' : 'resume_pod',
          pod_label: podLabel
        }
      })
      if (out && out.ok !== false) {
        if (typeof onMutate === 'function') onMutate()
      } else {
        setLocalPaused(!nextPaused)
        setWhisperNote(t('budget.actionFailed', (out && out.error) || ''))
      }
    } catch (err) {
      setLocalPaused(!nextPaused)
      setWhisperNote(t('budget.actionFailed', (err && err.message) || ''))
    } finally {
      setPodBusy(false)
    }
  }

  const sendPodWhisper = async e => {
    e.preventDefault()
    e.stopPropagation()
    const msg = whisperDraft.trim()
    if (!canSteerPod || !msg || podBusy) return
    setPodBusy(true)
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: {
          viewer,
          scope_id: scopeId,
          action: 'steer_pod',
          pod_label: podLabel,
          message: msg
        }
      })
      if (out && out.ok !== false) {
        setWhisperDraft('')
        setWhisperOpen(false)
        setWhisperNote(t('v20.podWhisperSent'))
        if (typeof onMutate === 'function') onMutate()
      } else {
        setWhisperNote(t('budget.actionFailed', (out && out.error) || ''))
      }
    } catch (err) {
      setWhisperNote(t('budget.actionFailed', (err && err.message) || ''))
    } finally {
      setPodBusy(false)
    }
  }
  const wsMembers = Array.isArray(ws.members) ? ws.members : []
  const isLive = wsDisp.isWorking
  let memCalls = 0
  let memTok = 0
  if (telFor) {
    for (const mm of wsMembers) {
      const mt = (mm.session && telFor[mm.session]) || null
      if (!mt) continue
      memCalls += memberStepsCount(mt)
      memTok += Number(mt.tokens || mt.proc) || 0
    }
  }
  const tele = ws.telemetry || {}
  const calls = Math.max(memberStepsCount(tele), memCalls)
  const tok = Math.max(Number(tele.tokens || tele.proc) || 0, memTok)
  const callsOrigin = useZeroOrigin(calls)
  const tokOrigin = useZeroOrigin(tok)
  const activeAct = ws.active_activity && ws.active_activity.label ? ws.active_activity : null
  const shownMembers = wsMembers.slice(0, 6)
  const overflowMembers = Math.max(0, wsMembers.length - 6)

  return jsxs('div', {
    role: 'button',
    tabIndex: 0,
    className: cn('hsw-card hsw-ws-card', isLive && 'is-live'),
    onClick: () => onSelectWorkstream(ws.id),
    onKeyDown: e => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault()
        onSelectWorkstream(ws.id)
      }
    },
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-ws-top',
          children: [
            jsxs('div', {
              className: 'hsw-ws-row-main',
              children: [
                jsx(StateDot, { state: wsDisp.state }, 'dot'),
                jsx('span', { className: 'hsw-ws-title', title: ws.title, children: ws.title }, 'title'),
                jsx('span', { className: cn('hsw-ws-state', `is-${pTone}`), children: stateWord(t, { state: wsDisp.state }) }, 'st'),
                wsCancelled > 0
                  ? jsx('span', { className: 'hsw-stopped-pill hsw-mono', children: t('overview.stoppedTag', wsCancelled) }, 'stp')
                  : null,
                wsDisp.isWorking && wsDisp.hasIssues
                  ? jsx('span', { className: 'hsw-issue-pill', children: t('overview.issueCount', wsDisp.issueCount) }, 'iss')
                  : null,
                jsxs(
                  'div',
                  {
                    className: 'hsw-prog-wrap',
                    children: [
                      jsx(
                        'div',
                        {
                          className: 'hsw-prog-track',
                          children: jsx('div', {
                            className: cn('hsw-prog-fill', `is-${pTone}`),
                            style: { transform: `scaleX(${(pct / 100).toFixed(3)})` }
                          })
                        },
                        'track'
                      ),
                      jsx(
                        DualAbsorbMetric,
                        {
                          primary: done,
                          secondary: total,
                          format: (d, tot) => `${Math.round(d)}/${Math.round(tot)}`,
                          tone: 'muted',
                          primaryGainTone: 'activated',
                          secondaryGainTone: 'info',
                          placement: 'compact',
                          metricKey: `ws:${ws.scope_id || 'root'}:${ws.id}:done`,
                          className: 'hsw-mono hsw-muted'
                        },
                        'cnt'
                      ),
                      jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: '›' }, 'chev')
                    ]
                  },
                  'prog'
                )
              ]
            }, 'main'),
            calls || tok || canSteerPod
              ? jsxs(
                  'div',
                  {
                    className: 'hsw-ws-row-sub',
                    children: [
                      calls || tok
                        ? jsxs(
                            'span',
                            {
                              className: 'hsw-mono hsw-ws-tele',
                              children: [
                                calls
                                  ? jsx(
                                      AbsorbMetric,
                                      {
                                        rawValue: calls,
                                        format: v => t('panel.callsCompact', num(Math.round(v))),
                                        deltaFormat: d => num(Math.round(d)),
                                        tone: 'muted',
                                        gainTone: 'tools',
                                        placement: 'compact',
                                        animateFrom: callsOrigin,
                                        metricKey: `ws:${ws.scope_id || 'root'}:${ws.id}:calls`,
                                        title: t('panel.callsTitle')
                                      },
                                      'calls'
                                    )
                                  : null,
                                calls && tok ? jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: ' · ' }, 'sep') : null,
                                tok
                                  ? jsx(
                                      AbsorbMetric,
                                      {
                                        rawValue: tok,
                                        format: v => t('panel.tokensCompact', num(Math.round(v))),
                                        deltaFormat: d => num(Math.round(d)),
                                        tone: 'muted',
                                        gainTone: 'tokens',
                                        placement: 'compact',
                                        animateFrom: tokOrigin,
                                        metricKey: `ws:${ws.scope_id || 'root'}:${ws.id}:tok`,
                                        title: t('foot.tokensTitle')
                                      },
                                      'tok'
                                    )
                                  : null
                              ]
                            },
                            'tele'
                          )
                        : null,
                      jsx('span', { className: 'hsw-spacer' }, 'sp'),
                      canSteerPod
                        ? jsx(
                            'button',
                            {
                              type: 'button',
                              className: cn('hsw-ws-steer-btn', isPodPaused && 'is-paused'),
                              'data-pod-action': isPodPaused ? 'resume' : 'pause',
                              disabled: podBusy,
                              onClick: togglePodPause,
                              children: isPodPaused ? t('v20.resumePod') : t('v20.pausePod')
                            },
                            'pod-pause'
                          )
                        : null,
                      canSteerPod
                        ? jsx(
                            'button',
                            {
                              type: 'button',
                              className: cn('hsw-ws-steer-btn', whisperOpen && 'is-on'),
                              'data-pod-action': 'whisper',
                              disabled: podBusy,
                              onClick: e => {
                                e.stopPropagation()
                                setWhisperOpen(v => !v)
                                setWhisperNote('')
                              },
                              children: t('v20.whisperPod')
                            },
                            'pod-whisp'
                          )
                        : null
                    ]
                  },
                  'sub'
                )
              : null
          ]
        },
        'top'
      ),
      shownMembers.length
        ? jsxs(
            'div',
            {
              className: 'hsw-ws-members',
              children: [
                ...shownMembers.map(mm => {
                  const chipName = String(mm.name || mm.role || mm.session || 'agent').trim()
                  const rawChipTone = wsChipTone(mm)
                  const chipTone = isPodTerminal && rawChipTone === 'working' ? (wsStateLower === 'done' ? 'done' : 'cancelled') : rawChipTone
                  const waitClean = cleanHandle(mm.waiting_on_label)
                  return jsxs(
                    'span',
                    {
                      role: mm.session ? 'button' : undefined,
                      tabIndex: mm.session ? 0 : undefined,
                      className: cn('hsw-ws-chip', `is-${chipTone}`),
                      title: waitClean
                        ? `${chipName} · ${t('overview.waitingOn', waitClean)}`
                        : `${chipName} · ${stateWord(t, mm)}`,
                      onClick: e => {
                        e.stopPropagation()
                        if (mm.session && onSelectMember) onSelectMember(mm.session)
                      },
                      onKeyDown: e => {
                        if ((e.key === 'Enter' || e.key === ' ') && mm.session && onSelectMember) {
                          e.stopPropagation()
                          e.preventDefault()
                          onSelectMember(mm.session)
                        }
                      },
                      children: [
                        jsx('span', { className: cn('hsw-ws-chip-dot', `is-${chipTone}`), 'aria-hidden': 'true' }, 'd'),
                        jsx('bdi', { dir: 'ltr', children: `@${chipName}` }, 'n')
                      ]
                    },
                    String(mm.session || chipName)
                  )
                }),
                overflowMembers > 0
                  ? jsx('span', { className: 'hsw-ws-chip-more', children: `+${overflowMembers}` }, 'more')
                  : null,
                onFilterBoard
                  ? jsx(
                      'span',
                      {
                        role: 'button',
                        tabIndex: 0,
                        className: 'hsw-ws-jump',
                        onClick: e => {
                          e.stopPropagation()
                          onFilterBoard(ws.id)
                        },
                        onKeyDown: e => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.stopPropagation()
                            e.preventDefault()
                            onFilterBoard(ws.id)
                          }
                        },
                        children: t('overview.filterBoard')
                      },
                      'jb'
                    )
                  : null,
                onFilterMembers
                  ? jsx(
                      'span',
                      {
                        role: 'button',
                        tabIndex: 0,
                        className: 'hsw-ws-jump',
                        onClick: e => {
                          e.stopPropagation()
                          onFilterMembers(ws.id)
                        },
                        onKeyDown: e => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.stopPropagation()
                            e.preventDefault()
                            onFilterMembers(ws.id)
                          }
                        },
                        children: t('overview.filterMembers')
                      },
                      'jm'
                    )
                  : null
              ]
            },
            'members'
          )
        : null,
      whisperOpen
        ? jsxs(
            'div',
            {
              className: 'hsw-pod-whisper-row',
              onClick: e => e.stopPropagation(),
              children: [
                jsx(
                  'input',
                  {
                    type: 'text',
                    className: 'hsw-pod-whisper-in',
                    value: whisperDraft,
                    placeholder: t('v20.whisperPlaceholder'),
                    onChange: e => setWhisperDraft(e.target.value),
                    onKeyDown: e => {
                      if (isImeComposing(e)) return
                      if (e.key === 'Enter') sendPodWhisper(e)
                    }
                  },
                  'in'
                ),
                jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-ws-steer-btn is-on',
                    disabled: podBusy || !whisperDraft.trim(),
                    onClick: sendPodWhisper,
                    children: t('v20.sendWhisper')
                  },
                  'go'
                )
              ]
            },
            'pod-whisper-form'
          )
        : whisperNote
          ? jsx('div', { className: 'hsw-dim hsw-pod-note', children: whisperNote }, 'pod-note')
          : null,
      activeAct
        ? jsxs(
            'div',
            {
              className: 'hsw-ws-whisper',
              title: activeAct.detail || activeAct.label,
              children: [
                jsx(ActivityIcon, { kind: activeAct.kind }, 'ico'),
                jsx('span', { className: 'hsw-ellipsis', children: activeAct.label }, 'lbl')
              ]
            },
            'whisper'
          )
        : ws.description && !(() => {
              if (!shownMembers.length) return false
              const mNames = new Set(wsMembers.map(mm => String(mm.name || mm.role || '').trim().toLowerCase()).filter(Boolean))
              const toks = String(ws.description || '').split(/[,;|]+/).map(x => x.trim().replace(/^@/, '').toLowerCase()).filter(Boolean)
              return toks.length > 0 && toks.every(tok => mNames.has(tok))
            })()
          ? jsx('div', { className: 'hsw-ws-desc', children: ws.description }, 'desc')
          : null
    ]
  })
})

const TeamCard = memo(function TeamCard({ t, tm, tel, compact = false, isPaused = false, onSelectMember }) {
  const name = String(tm.name || tm.role || 'Coordinator').trim()
  const actInfo = useMemberLiveActivity(tm)
  const retired = actInfo.retired
  const dormant = actInfo.dormant
  const settled = actInfo.settled
  const working = actInfo.working
  const isStandby = actInfo.isStandby
  const parked = !retired && !settled && !working && isParkedState(tm.display_state || tm.state)
  const liveAct = actInfo.liveAct
  const preview = String(tm.last_message_preview || tm.objective || '').trim()
  const waitClean = cleanHandle(tm.waiting_on_label)
  const mTel = tel || tm.telemetry || {}
  const callsCount = memberStepsCount(mTel)
  const toolCallsCount = memberToolCallsCount(mTel)
  const tokCount = Number(mTel.tokens || mTel.proc) || 0
  const lastSeq = Number(tm.last_seq) || 0
  const callsOrigin = useZeroOrigin(callsCount)
  const tokOrigin = useZeroOrigin(tokCount)
  const seqOrigin = useZeroOrigin(lastSeq)
  const memberDoneCount = Number(
    tm.steps_done ??
      tm.tasks_done ??
      (Array.isArray(tm.task_history)
        ? tm.task_history.filter(h => String((h && (h.status || h.state)) || '').toLowerCase() === 'done').length
        : 0)
  ) || 0
  const badges = isPaused
    ? []
    : filterEarnedBadges(Array.isArray(tm.badges) ? tm.badges : [], {
        memberDone: memberDoneCount,
        role: tm.role_profile || tm.avatar_role || tm.role || name,
        toolCalls: callsCount
      })
  const avatarRole = normalizeAvatarRole(tm.avatar_role, tm.role_profile, name)

  return jsxs('button', {
    type: 'button',
    className: cn('hsw-card hsw-team-card', working && 'is-live', isStandby && 'is-standby'),
    'data-standby': isStandby ? '1' : '0',
    'data-dormant': dormant ? '1' : '0',
    'data-settled': settled ? '1' : '0',
    onClick: () => tm.session && onSelectMember(tm.session),
    children: [
      isStandby ? jsx('span', { className: 'hsw-standby-veil', 'aria-hidden': 'true' }, 'veil') : null,
      jsx(
        RoleAvatar,
        {
          role: avatarRole,
          memberName: name,
          size: compact ? 48 : 64,
          retired,
          state: tm.display_state || tm.state || '',
          phase: actInfo.phase,
          activityKind: actInfo.activityKind,
          seed: tm.session || name,
          animated: true,
          inspectLabel: t('mascot.inspectHint', name),
          inspectData: {
            session: tm.session || '',
            name,
            member: tm,
            tel: mTel
          }
        },
        'av'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-team-info',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-team-top',
                children: [
                  jsx('span', { className: 'hsw-team-name', children: name }, 'name'),
                  tm.state || tm.display_state ? jsx(StateDot, { m: tm }, 'dot') : null,
                  !isStandby && !retired && !settled
                    ? jsx(
                        MascotActivityBubble,
                        {
                          t,
                          animState: actInfo.animState,
                          detail: liveAct ? '' : actInfo.activityDetail,
                          toolName: liveAct ? '' : actInfo.toolName
                        },
                        'bub'
                      )
                    : isCancelledState(tm.display_state || tm.state) || (retired && isCancelledState(memberFinalStepState(tm)))
                      ? jsx('span', { className: 'hsw-chip is-cancelled', children: t('state.cancelled') }, 'canc')
                      : null,
                  parked && !liveAct && actInfo.waitingOnWorkers.length === 0
                    ? jsx('span', { className: 'hsw-parked-chip', title: t('members.parkedHint'), children: t('members.parkedBadge') }, 'pk')
                    : null,
                  waitClean
                    ? jsx('span', { className: 'hsw-handoff-chip', children: t('overview.waitingOn', waitClean) }, 'wo')
                    : null,
                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                  callsCount > 0
                    ? jsx(
                        AbsorbMetric,
                        {
                          rawValue: callsCount,
                          format: v => t('panel.callsCompact', num(Math.round(v))),
                          deltaFormat: d => num(Math.round(d)),
                          tone: 'muted',
                          gainTone: 'tools',
                          placement: 'compact',
                          animateFrom: callsOrigin,
                          metricKey: `tm:${tm.session || name}:calls`,
                          title: toolCallsCount > 0 && toolCallsCount !== callsCount ? `${t('panel.callsTitle')} · ${num(toolCallsCount)} tools` : t('panel.callsTitle'),
                          className: 'hsw-mono hsw-dim'
                        },
                        'calls'
                      )
                    : null,
                  tokCount > 0
                    ? jsx(
                        AbsorbMetric,
                        {
                          rawValue: tokCount,
                          format: v => t('panel.tokensCompact', num(Math.round(v))),
                          deltaFormat: d => num(Math.round(d)),
                          tone: 'muted',
                          gainTone: 'tokens',
                          placement: 'compact',
                          animateFrom: tokOrigin,
                          metricKey: `tm:${tm.session || name}:tok`,
                          className: 'hsw-mono hsw-dim'
                        },
                        'tok'
                      )
                    : null,
                  lastSeq > 0
                    ? jsx(
                        AbsorbMetric,
                        {
                          rawValue: lastSeq,
                          format: v => `#${Math.round(v)}`,
                          deltaFormat: d => Math.round(d),
                          tone: 'dim',
                          gainTone: 'posts',
                          placement: 'compact',
                          animateFrom: seqOrigin,
                          metricKey: `tm:${tm.session || name}:seq`,
                          className: 'hsw-mono hsw-dim hsw-seq-ltr'
                        },
                        'seq'
                      )
                    : null
                ]
              },
              'top'
            ),
            badges.length > 0 ? jsx(BadgeRow, { badges, max: 2 }, 'bdg') : null,
            liveAct ? jsx(LiveActivityPill, { activity: liveAct, working: working || actInfo.animState === 'waiting_tool' }, 'act') : null,
            preview ? jsx('div', { className: 'hsw-team-preview', children: preview }, 'prev') : null
          ]
        },
        'info'
      )
    ]
  })
})

const isWatchdogEscalation = esc =>
  Boolean(
    esc &&
      (/watchdog\s*pause/i.test(String(esc.summary || '')) ||
        /watchdog\s*pause/i.test(String(esc.body || '')) ||
        String(esc.kind || '').toLowerCase() === 'watchdog_pause' ||
        esc.is_watchdog)
  )

const isCheckFileEntry = item => {
  const kind = String((item && item.kind) || '').toLowerCase()
  const type = String((item && item.type) || '').toLowerCase()
  const name = String((item && (item.name || item.path)) || '').toLowerCase()
  if (
    type === 'evidence' ||
    kind === 'evidence' ||
    kind === 'verdict' ||
    kind === 'check' ||
    kind === 'test' ||
    kind === 'log' ||
    kind === 'stdout' ||
    kind === 'stderr'
  ) {
    return true
  }
  return /\.(log)$/i.test(name)
}

const isNoteFileEntry = item => {
  if (!item || typeof item !== 'object') return false
  if (isRasterImageAttachment(item) || isCheckFileEntry(item)) return false
  const cat = String(item.category || '').toLowerCase().trim()
  if (cat === 'note' || cat === 'notes' || cat === 'report' || cat === 'summary') return true
  const fk = String(item.friendly_kind || '').toLowerCase().trim()
  if (fk === 'note' || fk === 'notes' || fk === 'report' || fk === 'summary') return true
  const tp = String(item.type || item.kind || '').toLowerCase().trim()
  const nm = String(item.name || item.path || '').toLowerCase().trim()
  if (tp === 'note' || tp === 'notes' || tp === 'summary' || tp === 'report') return true
  if ((nm === 'submit' || nm === 'summary' || nm === 'report') && !isDiffAttachment(item, String(item.text || item.body || ''))) {
    return true
  }
  return false
}

const INTERNAL_PLUMBING_NAME_RE = /^(submit|structured-output-\d+|chore_sweep:|completion-receipt\.json|brief:|evidence:)/i
const INTERNAL_PLUMBING_TYPES = new Set(['context_pack', 'scope_digest'])
const PROOF_ARTIFACT_TYPES = new Set(['image', 'screenshot', 'visual_diff', 'proof_log', 'proof_report', 'media'])

const classifyFileTier = item => {
  if (!item || typeof item !== 'object') return 'internal'
  const explicit = String(item.tier || '').toLowerCase().trim()
  if (explicit === 'deliverable' || explicit === 'proof' || explicit === 'internal') return explicit
  const tp = String(item.type || item.kind || '').toLowerCase().trim()
  const nm = String(item.name || item.path || '').trim()
  const sz = Number(item.bytes ?? item.byte_size ?? 0) || 0
  if (isRasterImageAttachment(item) || PROOF_ARTIFACT_TYPES.has(tp)) return 'proof'
  if (INTERNAL_PLUMBING_TYPES.has(tp) || INTERNAL_PLUMBING_NAME_RE.test(nm)) return 'internal'
  if (isDiffAttachment(item, String(item.text || item.body || ''))) return 'deliverable'
  if (tp === 'evidence') return nm && /\.(log|txt|md|json|html|csv)$/i.test(nm) ? 'proof' : 'internal'
  if (tp === 'delta') return 'internal'
  if (/^artifact\.md$/i.test(nm) && sz < 256) return 'internal'
  if (tp === 'verdict') return 'internal'
  return 'deliverable'
}

const unwrapFactKV = item => {
  if (!item || typeof item !== 'object') return { key: '', value: '' }
  let k = String(item.title || item.key || item.name || '').trim()
  let v =
    item.summary ??
    item.statement ??
    (item.value !== undefined && item.value !== null
      ? typeof item.value === 'object'
        ? JSON.stringify(item.value)
        : String(item.value)
      : null) ??
    item.body ??
    item.cmd ??
    ''
  v = String(v || '').trim()
  // Unwrap legacy malformed dict-in-key strings (e.g. `{"key": "slug", "value": "head` + tail `..."}`).
  if (k.startsWith('{') && /["']key["']\s*:/.test(k)) {
    try {
      const parsed = JSON.parse(k)
      if (parsed && typeof parsed === 'object') {
        k = String(parsed.key || parsed.name || '').trim()
        const pv = String(parsed.value ?? parsed.body ?? '').trim()
        v = pv && v && v !== pv ? `${pv} ${v}` : pv || v
      }
    } catch {
      const km = k.match(/["']key["']\s*:\s*["']([^"']{1,80})["']/)
      const vm = k.match(/["']value["']\s*:\s*["']([\s\S]*)$/)
      if (km) k = km[1].trim()
      if (vm) {
        const tailClean = v.replace(/^["'`]+|["'`}]+$/g, '').trim()
        const headClean = vm[1].replace(/\\"/g, '"').trim()
        v = tailClean ? `${headClean} ${tailClean}` : headClean
      }
    }
  }
  // Unwrap colon-packed prose keys longer than 64 chars so the badge stays a compact slug.
  if (k.length > 64 && k.includes(':')) {
    const idx = k.indexOf(':')
    const slug = k.slice(0, idx).trim()
    const rest = k.slice(idx + 1).trim()
    if (slug && slug.length <= 48 && !/\s{2,}/.test(slug)) {
      k = slug
      v = rest && v ? `${rest}; ${v}` : rest || v
    }
  }
  return { key: cleanUiText(k), value: cleanUiText(v.replace(/^["']|["']$/g, '').replace(/\\"/g, '"')) }
}

function normalizeFilesData(data) {
  const d = data || {}
  const serverFiles = d.files && typeof d.files === 'object' ? d.files : null
  const overview = d.overview || {}
  const claimsSummary = overview.claims_summary || {}
  const rawPool = []
  const serverList = serverFiles
    ? Array.isArray(serverFiles.items)
      ? serverFiles.items
      : Array.isArray(serverFiles.all)
        ? serverFiles.all
        : null
    : null
  if (serverList) {
    rawPool.push(...serverList)
  } else {
    if (Array.isArray(d.artifacts)) rawPool.push(...d.artifacts)
    if (Array.isArray(claimsSummary.deliverables)) rawPool.push(...claimsSummary.deliverables)
    for (const m of Array.isArray(d.messages) ? d.messages : []) {
      if (!m || !Array.isArray(m.attachments)) continue
      for (const att of m.attachments) {
        if (!att || typeof att !== 'object') continue
        rawPool.push({
          ...att,
          board_seq: m.board_seq ?? m.seq,
          producer_label: att.producer_label || m.sender_label || m.sender_name || '',
          producer_session: att.producer_session || m.sender_session || '',
          scope_id: att.scope_id || m.scope_id || '',
          scope_label: att.scope_label || m.scope_label || ''
        })
      }
    }
  }
  if (serverFiles && Array.isArray(serverFiles.proof_gallery)) rawPool.push(...serverFiles.proof_gallery)
  if (serverFiles && Array.isArray(serverFiles.deliverables)) rawPool.push(...serverFiles.deliverables)
  if (serverFiles && Array.isArray(serverFiles.internal_logs)) rawPool.push(...serverFiles.internal_logs)

  const byKey = new Map()
  for (const item of rawPool) {
    if (!item || typeof item !== 'object') continue
    const attId = item.artifact_id || item.id || ''
    const sha = String(item.sha256 || '').trim()
    const nm = String(item.name || item.path || attId || '').trim()
    if (!nm && !sha && !attId) continue
    const tp = String(item.type || item.kind || '').toLowerCase()
    const bodySig = String(item.body || item.cmd || '').trim().slice(0, 120)
    const key = sha
      ? `sha:${sha}`
      : !sha && (tp === 'evidence' || EVIDENCE_SLUG_RE.test(nm)) && bodySig
        ? `ev:${tp}:${nm}:${bodySig}`
        : attId
          ? `id:${attId}`
          : `nm:${nm}:${item.producer_session || item.producer_label || ''}`
    const prev = byKey.get(key)
    byKey.set(key, prev ? { ...prev, ...item } : item)
  }

  const all = [...byKey.values()].map(item => ({
    ...item,
    artifact_id: item.artifact_id || item.id,
    kind: item.kind || item.type || (isRasterImageAttachment(item) ? 'image' : 'file'),
    tier: classifyFileTier(item)
  }))
  const proofGallery =
    (serverFiles && Array.isArray(serverFiles.proof_gallery) && serverFiles.proof_gallery.length
      ? serverFiles.proof_gallery.map(it => ({ ...it, artifact_id: it.artifact_id || it.id, tier: 'proof' }))
      : null) || all.filter(it => it.tier === 'proof')
  const deliverables =
    (serverFiles && Array.isArray(serverFiles.deliverables) && serverFiles.deliverables.length
      ? serverFiles.deliverables.map(it => ({ ...it, artifact_id: it.artifact_id || it.id, tier: 'deliverable' }))
      : null) || all.filter(it => it.tier === 'deliverable')
  const internalLogs =
    (serverFiles && Array.isArray(serverFiles.internal_logs) && serverFiles.internal_logs.length
      ? serverFiles.internal_logs.map(it => ({ ...it, artifact_id: it.artifact_id || it.id, tier: 'internal' }))
      : null) || all.filter(it => it.tier === 'internal')
  const verdicts = all.filter(it => String(it.type || it.kind || '').toLowerCase() === 'verdict')
  const images = (serverFiles && Array.isArray(serverFiles.images) ? serverFiles.images : null) || all.filter(isRasterImageAttachment)
  const checks = (serverFiles && Array.isArray(serverFiles.checks) ? serverFiles.checks : null) || all.filter(it => !isRasterImageAttachment(it) && isCheckFileEntry(it))
  const notes = (serverFiles && Array.isArray(serverFiles.notes) ? serverFiles.notes : null) || all.filter(it => !isRasterImageAttachment(it) && !isCheckFileEntry(it) && isNoteFileEntry(it))
  const rawDiffs = (serverFiles && Array.isArray(serverFiles.diffs) ? serverFiles.diffs : null) || all.filter(it => !isRasterImageAttachment(it) && !isCheckFileEntry(it) && !isNoteFileEntry(it))
  const diffs = serverFiles && Array.isArray(serverFiles.notes) ? rawDiffs : rawDiffs.filter(it => !isNoteFileEntry(it))
  const locks = (serverFiles && Array.isArray(serverFiles.locks) ? serverFiles.locks : null) || (claimsSummary.active || d.claims || [])
  return { all, images, diffs, notes, checks, locks, proofGallery, deliverables, internalLogs, verdicts }
}

function normalizeBlackboardData(data) {
  const d = data || {}
  const bb = d.blackboard && typeof d.blackboard === 'object' ? d.blackboard : null
  const awaiting = d.awaiting || {}
  const overview = d.overview || {}
  const closed = Boolean((d.status || {}).closed)

  const rawOpen = bb && Array.isArray(bb.open_decisions)
    ? bb.open_decisions
    : closed
      ? []
      : [
          ...(Array.isArray(awaiting.human_escalations) ? awaiting.human_escalations : []),
          ...(Array.isArray(awaiting.internal_escalations) ? awaiting.internal_escalations : [])
        ]
  const rawResolved = bb && Array.isArray(bb.resolved_decisions)
    ? bb.resolved_decisions
    : (Array.isArray(awaiting.escalations_resolved) ? awaiting.escalations_resolved.filter(e => e && e.resolved) : [])

  const dedup = list => {
    const seen = new Set()
    const out = []
    for (const item of list) {
      if (!item || typeof item !== 'object') continue
      const k = String(item.seq ?? item.id ?? item.key ?? JSON.stringify(item))
      if (seen.has(k)) continue
      seen.add(k)
      out.push(item)
    }
    return out
  }

  const anchor = overview.vision_anchor || (d.active_scope || {}).vision_anchor
  const fallbackFacts = []
  if (anchor && (anchor.title || anchor.anchor)) {
    fallbackFacts.push({
      id: 'vision-anchor',
      title: anchor.title || anchor.anchor,
      body: anchor.summary || anchor.body || '',
      kind: 'contract',
      owner_label: anchor.owner_label || 'coordinator'
    })
  }
  const fallbackReviews = []
  for (const m of Array.isArray(d.messages) ? d.messages : []) {
    if (!m) continue
    const kind = String(m.kind || '').toLowerCase()
    if (kind === 'verdict' || kind === 'verdict_pass' || kind === 'verdict_fail') {
      fallbackReviews.push({
        seq: m.board_seq ?? m.seq,
        kind,
        sender_label: m.sender_label || m.sender_name || '',
        summary: clipText(m.body || '', 120)
      })
    } else if (kind === 'fact' || kind === 'contract') {
      fallbackFacts.push({
        seq: m.board_seq ?? m.seq,
        kind,
        sender_label: m.sender_label || m.sender_name || '',
        summary: clipText(m.body || '', 120)
      })
    }
  }

  const rawBbChecks = bb
    ? Array.isArray(bb.checks)
      ? bb.checks
      : bb.checks && Array.isArray(bb.checks.items)
        ? bb.checks.items
        : []
    : []
  const rawBbReviews = bb && Array.isArray(bb.reviews)
    ? bb.reviews.map(rv => ({
        ...rv,
        kind: rv.kind || 'review',
        title: rv.title || (rv.artifact_ref ? `Review: ${shortPath(rv.artifact_ref)}` : `Review #${rv.id || ''}`.trim()),
        summary:
          rv.summary ||
          `${rv.state || 'open'} · round ${rv.round || 1}/${rv.max_rounds || 2} · ${Number(rv.votes_count) || 0} votes${rv.blind && rv.state === 'open' ? ' (sealed)' : ''}`
      }))
    : []

  const facts = dedup([
    ...(bb && Array.isArray(bb.facts) ? bb.facts : []),
    ...(bb && Array.isArray(bb.contracts) ? bb.contracts : []),
    ...(bb ? [] : fallbackFacts)
  ])
  const checks = (() => {
    const raw = [
      ...rawBbChecks,
      ...rawBbReviews,
      ...(bb
        ? []
        : [
            ...fallbackReviews,
            ...((d.artifacts || []).filter(isCheckFileEntry).map(a => ({
              id: a.id || a.artifact_id || a.name,
              name: a.name,
              cmd: (a.meta && (a.meta.cmd || a.meta.command)) || '',
              body: a.body || '',
              summary: a.summary || '',
              sender_label: a.producer_label || '',
              kind: a.type || a.kind || 'check'
            })))
          ])
    ]
    const seen = new Set()
    const out = []
    for (const item of raw) {
      if (!item || typeof item !== 'object') continue
      const disp = humanizeCheckDisplay(item)
      const semKey =
        disp.isSlug || String(item.kind || '').toLowerCase() === 'evidence'
          ? `chk:${String(item.kind || 'check').toLowerCase()}:${disp.title}:${String(item.status || '').toLowerCase()}:${item.exit_code ?? ''}`
          : String(item.seq ?? item.id ?? item.key ?? JSON.stringify(item))
      if (seen.has(semKey)) continue
      seen.add(semKey)
      out.push(item)
    }
    return out
  })()

  return {
    open: dedup(rawOpen),
    resolved: dedup(rawResolved),
    facts,
    checks
  }
}

function exportSwarmBundle(data, telemetry) {
  if (typeof Blob === 'undefined' || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function' || typeof document === 'undefined') {
    return false
  }
  const d = data || {}
  const swarm = d.root_swarm || d.swarm || {}
  const payload = {
    version: resolvePluginVersion(d),
    exported_at: new Date().toISOString(),
    swarm,
    active_scope: d.active_scope || null,
    status: d.status || null,
    overview: d.overview || null,
    members: d.members || [],
    steps: d.steps || [],
    files: d.files || normalizeFilesData(d),
    blackboard: d.blackboard || normalizeBlackboardData(d),
    messages: d.messages || [],
    telemetry: telemetry || null
  }
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  try {
    const a = document.createElement('a')
    a.href = url
    a.download = `hermes-swarm-${String(swarm.short || 'bundle').replace(/[^a-z0-9_-]+/gi, '-')}.json`
    a.style.display = 'none'
    document.body.appendChild(a)
    a.click()
    a.remove()
  } finally {
    URL.revokeObjectURL(url)
  }
  return true
}

const BlackboardPanel = memo(function BlackboardPanel({
  t,
  ctx,
  data,
  escHandled = {},
  escSending = null,
  escReplySeq = null,
  escReplyDraft = '',
  onSetReplySeq,
  onSetReplyDraft,
  onSubmitDecision,
  onSubmitWatchdog,
  onOpenBoardSeq,
  onSelectMember,
  onOpenBoardDecisions
}) {
  const bb = useMemo(() => normalizeBlackboardData(data), [data])
  const totalCount = bb.open.length + bb.resolved.length + bb.facts.length + bb.checks.length
  const [section, setSection] = useState(() => (bb.open.length ? 'open' : bb.facts.length ? 'facts' : bb.checks.length ? 'checks' : 'resolved'))
  const [showAll, setShowAll] = useState(false)
  const [expandedRows, setExpandedRows] = useState({})

  useEffect(() => {
    const counts = { open: bb.open.length, resolved: bb.resolved.length, facts: bb.facts.length, checks: bb.checks.length }
    if ((counts[section] || 0) === 0 && totalCount > 0) {
      const next = ['open', 'facts', 'checks', 'resolved'].find(k => counts[k] > 0)
      if (next) setSection(next)
    }
  }, [bb.open.length, bb.resolved.length, bb.facts.length, bb.checks.length, totalCount, section])

  const openOrigin = useZeroOrigin(bb.open.length)

  if (totalCount === 0) return null

  const items = bb[section] || []
  const shown = showAll ? items : items.slice(0, 6)
  const members = data.members || []

  const jumpToSender = row => {
    if (!onSelectMember || !row) return
    if (row.sender_session || row.author_session) {
      onSelectMember(row.sender_session || row.author_session)
      return
    }
    const target = cleanHandle(row.sender_label || row.author_label || row.owner_label || row.producer_label || '').toLowerCase()
    if (!target) return
    const hit = members.find(m => cleanHandle(m.name || m.role || '').toLowerCase() === target)
    if (hit && hit.session) onSelectMember(hit.session)
  }

  return jsxs('section', {
    className: 'hsw-card hsw-bb-card',
    'aria-label': t('blackboard.title'),
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-bb-head',
          children: [
            jsx('span', { className: 'hsw-section-label-inline', children: t('blackboard.title') }, 'lbl'),
            bb.open.length > 0
              ? jsx(
                  AbsorbMetric,
                  {
                    rawValue: bb.open.length,
                    format: v => String(Math.round(v)),
                    deltaFormat: d => Math.round(d),
                    tone: 'wait',
                    gainTone: 'attention',
                    dropTone: 'activated',
                    bidirectional: true,
                    placement: 'compact',
                    animateFrom: openOrigin,
                    metricKey: scopeMetricKey(data, 'bb-open'),
                    className: 'hsw-pill'
                  },
                  'cnt'
                )
              : null,
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            onOpenBoardDecisions
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link',
                    onClick: onOpenBoardDecisions,
                    children: t('blackboard.viewAll')
                  },
                  'all'
                )
              : null
          ]
        },
        'hd'
      ),
      jsx(
        'div',
        {
          className: 'hsw-seg hsw-bb-tabs',
          role: 'tablist',
          'aria-label': t('blackboard.title'),
          children: [
            { id: 'open', label: t('blackboard.tabOpen'), count: bb.open.length },
            { id: 'resolved', label: t('blackboard.tabResolved'), count: bb.resolved.length },
            { id: 'facts', label: t('blackboard.tabFacts'), count: bb.facts.length },
            { id: 'checks', label: t('blackboard.tabChecks'), count: bb.checks.length }
          ].map(tb => {
            const isEmpty = tb.count === 0
            return jsxs(
              'button',
              {
                type: 'button',
                role: 'tab',
                'aria-selected': section === tb.id,
                disabled: isEmpty,
                'aria-disabled': isEmpty ? 'true' : undefined,
                className: cn('hsw-seg-btn', section === tb.id && 'is-on', isEmpty && 'is-disabled'),
                onClick: isEmpty
                  ? undefined
                  : () => {
                      setSection(tb.id)
                      setShowAll(false)
                    },
                children: [
                  jsx('span', { children: tb.label }, 't'),
                  tb.count > 0 ? jsx('span', { className: 'hsw-mono hsw-dim', children: ` ${tb.count}` }, 'c') : null
                ]
              },
              tb.id
            )
          })
        },
        'tabs'
      ),
      jsx(
        'div',
        {
          className: 'hsw-bb-sub',
          children:
            section === 'open'
              ? t('blackboard.subOpen')
              : section === 'resolved'
                ? t('blackboard.subResolved')
                : section === 'facts'
                  ? t('blackboard.subFacts')
                  : t('blackboard.subChecks')
        },
        'sub'
      ),
      shown.length
        ? jsxs(
            'div',
            {
              className: 'hsw-bb-list',
              children: [
                ...shown.map((item, idx) => {
                  const seq = Number(item.seq || item.evidence_ref || item.board_seq || 0)
                  const handled = seq ? escHandled[seq] : ''
                  const sending = seq && escSending === seq
                  const replyOpen = seq && escReplySeq === seq
                  const who = cleanHandle(item.sender_label || item.author_label || item.owner_label || item.producer_label || item.author || '')
                  const isCheckRow = section === 'checks'
                  const isFactRow = section === 'facts'
                  const checkDisp = isCheckRow ? humanizeCheckDisplay(item, t) : null
                  const factKV = isFactRow ? unwrapFactKV(item) : null
                  const headTitle = isCheckRow
                    ? checkDisp.title
                    : isFactRow
                      ? factKV.key
                      : cleanUiText(item.title || item.key || item.name || '')
                  const rawVal = isCheckRow
                    ? checkDisp.detail
                    : isFactRow
                      ? factKV.value
                      : item.summary ??
                        item.statement ??
                        (item.value !== undefined && item.value !== null
                          ? typeof item.value === 'object'
                            ? JSON.stringify(item.value)
                            : String(item.value)
                          : null) ??
                        item.body ??
                        item.cmd ??
                        ''
                  const detailTxt = cleanUiText(rawVal)
                  const showTitle = Boolean(headTitle && headTitle !== detailTxt)
                  const body = detailTxt || (showTitle ? '' : headTitle)
                  const rowKey = String(item.seq || item.id || headTitle || idx)
                  const isLongVal = Boolean(body && body.length > 180)
                  const isExpandedVal = Boolean(expandedRows[rowKey])
                  const stLower = String(item.status || item.state || '').toLowerCase()
                  const isVerified = Boolean(item.verified || stLower === 'verified' || stLower === 'passed' || stLower === 'converged')
                  const isFailed = !isVerified && (stLower === 'failed' || stLower === 'error')
                  const showActions = section === 'open' && seq > 0 && ctx
                  return jsxs(
                    'div',
                    {
                      className: 'hsw-bb-row',
                      children: [
                        jsxs(
                          'div',
                          {
                            className: 'hsw-bb-row-top',
                            children: [
                              seq > 0
                                ? jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: 'hsw-esc-chip hsw-mono',
                                      onClick: () => onOpenBoardSeq && onOpenBoardSeq(seq),
                                      children: jsx('bdi', { dir: 'ltr', className: 'hsw-seq-ltr', children: `#${seq}` }, 'b')
                                    },
                                    'seq'
                                  )
                                : null,
                              item.kind
                                ? jsx('span', { className: 'hsw-chip', children: friendlyArtifactType(t, item.kind) }, 'kd')
                                : null,
                              isVerified
                                ? jsx('span', { className: 'hsw-chip is-kind-verdict', 'aria-label': t('overview.verified'), children: '✓' }, 'ver')
                                : null,
                              isFailed
                                ? jsx(
                                    'span',
                                    {
                                      className: 'hsw-chip is-kind-fail hsw-mono',
                                      'aria-label': t('blackboard.checkFailed'),
                                      children: item.exit_code != null ? `✕ ${item.exit_code}` : '✕'
                                    },
                                    'fail'
                                  )
                                : null,
                              who
                                ? jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: 'hsw-link hsw-mono',
                                      onClick: () => jumpToSender(item),
                                      children: `@${who}`
                                    },
                                    'who'
                                  )
                                : null,
                              showTitle
                                ? isFactRow
                                  ? jsx('code', { className: 'hsw-bb-key', children: jsx('bdi', { dir: 'ltr', children: headTitle }) }, 'ttl')
                                  : jsx('strong', { className: cn('hsw-bb-title', isCheckRow && 'hsw-mono'), children: headTitle }, 'ttl')
                                : null,
                              body
                                ? jsx(
                                    'span',
                                    {
                                      className: cn(isFactRow ? 'hsw-bb-val' : 'hsw-bb-text', isLongVal && !isExpandedVal && 'is-clamped'),
                                      children: body
                                    },
                                    'txt'
                                  )
                                : null,
                              isLongVal
                                ? jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: 'hsw-bb-more-btn',
                                      onClick: () => setExpandedRows(prev => ({ ...prev, [rowKey]: !isExpandedVal })),
                                      children: isExpandedVal ? t('blackboard.showLess') : t('blackboard.showMore')
                                    },
                                    'more'
                                  )
                                : null
                            ]
                          },
                          'top'
                        ),
                        showActions
                          ? jsxs(
                              'div',
                              {
                                className: 'hsw-esc-actions',
                                children: [
                                  jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: cn('hsw-esc-btn is-approve', handled === 'approved' && 'is-done'),
                                      disabled: Boolean(handled || sending),
                                      onClick: () => onSubmitDecision(item, t('overview.approveBody', seq), 'approved'),
                                      children: handled === 'approved' ? t('overview.approved') : t('overview.approve')
                                    },
                                    'app'
                                  ),
                                  jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: cn('hsw-esc-btn', replyOpen && 'is-open', handled === 'replied' && 'is-done'),
                                      disabled: Boolean(handled || sending),
                                      onClick: () => {
                                        onSetReplySeq(cur => (cur === seq ? null : seq))
                                        onSetReplyDraft('')
                                      },
                                      children: handled === 'replied' ? t('overview.replied') : t('feed.reply')
                                    },
                                    'rep'
                                  ),
                                  isWatchdogEscalation(item)
                                    ? jsx(
                                        'button',
                                        {
                                          type: 'button',
                                          className: cn('hsw-esc-btn is-dismiss', handled === 'dismissed' && 'is-done'),
                                          disabled: Boolean(handled || sending),
                                          onClick: () => onSubmitWatchdog(item, 'dismiss_watchdog', 'dismissed'),
                                          children: handled === 'dismissed' ? t('overview.dismissed') : t('overview.dismissWatchdog')
                                        },
                                        'wd-dismiss'
                                      )
                                    : null,
                                  isWatchdogEscalation(item)
                                    ? jsx(
                                        'button',
                                        {
                                          type: 'button',
                                          className: cn('hsw-esc-btn is-cancel', handled === 'cancelled' && 'is-done'),
                                          disabled: Boolean(handled || sending),
                                          onClick: () => onSubmitWatchdog(item, 'cancel_scope', 'cancelled'),
                                          children: handled === 'cancelled' ? t('overview.cancelled') : t('overview.cancelSwarm')
                                        },
                                        'wd-cancel'
                                      )
                                    : null
                                ]
                              },
                              'acts'
                            )
                          : null,
                        showActions && replyOpen && !handled
                          ? jsxs(
                              'div',
                              {
                                className: 'hsw-esc-reply-row',
                                children: [
                                  jsx(
                                    'input',
                                    {
                                      type: 'text',
                                      className: 'hsw-say-input',
                                      value: escReplyDraft,
                                      placeholder: t('overview.replyPlaceholder', seq),
                                      'aria-label': t('overview.replyPlaceholder', seq),
                                      onChange: ev => onSetReplyDraft(ev.target.value),
                                      onKeyDown: ev => {
                                        if (isImeComposing(ev)) return
                                        if (ev.key === 'Enter' && escReplyDraft.trim()) {
                                          ev.preventDefault()
                                          onSubmitDecision(item, escReplyDraft, 'replied')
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
                                      onClick: () => onSubmitDecision(item, escReplyDraft, 'replied'),
                                      children: t('say.send')
                                    },
                                    'snd'
                                  )
                                ]
                              },
                              'rrow'
                            )
                          : null
                      ]
                    },
                    `bb-${section}-${item.seq || item.id || idx}`
                  )
                }),
                items.length > 6
                  ? jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-link',
                        onClick: () => setShowAll(v => !v),
                        children: showAll ? t('lane.collapse') : t('attachments.showAll', items.length)
                      },
                      'more'
                    )
                  : null
              ]
            },
            'list'
          )
        : jsx('div', { className: 'hsw-bb-empty hsw-dim', children: t('blackboard.empty') }, 'emp')
    ]
  })
})


// ── Wave 28.8: First-class Workstreams + one-click [Land Workstream Now] partial harvest ──

const wsFirstClassRecords = data => {
  const d = data || {}
  const ov = d.overview || {}
  const top = Array.isArray(d.workstream_records) ? d.workstream_records : []
  if (top.length) return top
  return Array.isArray(ov.workstream_records) ? ov.workstream_records : []
}

const wsFirstClassScope = (data, scopeId) => {
  const active = (data && data.active_scope) || {}
  const raw = String(scopeId && scopeId !== 'all' ? scopeId : active.scope_id || '').trim()
  if (raw && raw !== 'all') return raw
  const root = (data && (data.root_swarm || data.swarm)) || {}
  return String(root.id || root.root_swarm_id || '').trim()
}

const FirstClassWorkstreamsPanel = memo(function FirstClassWorkstreamsPanel({
  t,
  data,
  ctx = null,
  viewer = '',
  scopeId = '',
  onMutate = null
}) {
  const records = useMemo(() => wsFirstClassRecords(data), [data])
  const [busySlug, setBusySlug] = useState('')
  const [note, setNote] = useState('')
  const [fcLimit, setFcLimit] = useState(4)
  if (!records.length) return null
  const activeRecords = records.filter(r => String((r && r.state) || '').toLowerCase() !== 'landed')
  const landedRecords = records.filter(r => String((r && r.state) || '').toLowerCase() === 'landed')
  const visibleRecords = activeRecords.slice(0, fcLimit)
  const hiddenCount = Math.max(0, activeRecords.length - visibleRecords.length)
  const fallbackScope = wsFirstClassScope(data, scopeId)
  const landNow = async rec => {
    const slug = String((rec && (rec.slug || rec.workstream)) || '').trim()
    if (!slug || busySlug || !ctx || typeof ctx.rest !== 'function' || !viewer) return
    setBusySlug(slug)
    setNote('')
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: String((rec && rec.scope_id) || fallbackScope || '').trim(),
          action: 'land_workstream',
          workstream: slug
        })
      })
      if (out && out.ok) {
        const landedLbl = t('overview.landSuccess', slug, out.landed_count || 0)
        setNote(
          landedLbl && landedLbl !== 'overview.landSuccess'
            ? landedLbl
            : `Landed ${slug}${out.landed_count ? ` · ${out.landed_count} branch(es)` : ''}`
        )
        if (typeof onMutate === 'function') onMutate()
      } else {
        const errText = (out && out.error) || 'blocked'
        const failLbl = t('overview.landFailed', slug, errText)
        setNote(failLbl && failLbl !== 'overview.landFailed' ? failLbl : `Could not land ${slug}: ${errText}`)
      }
    } catch {
      const failLbl = t('overview.landFailed', slug, '')
      setNote(failLbl && failLbl !== 'overview.landFailed' ? failLbl : `Could not land ${slug}.`)
    } finally {
      setBusySlug('')
    }
  }
  return jsxs('section', {
    className: 'hsw-section hsw-ws-firstclass',
    'data-ws-firstclass': '1',
    children: [
      jsx('div', {
        className: 'hsw-section-label',
        children: (() => {
          const v = t('overview.wsHarvestTitle')
          return v && v !== 'overview.wsHarvestTitle' ? v : 'Ready to land'
        })()
      }, 'lbl'),
      note
        ? jsx('div', { className: 'hsw-ws-fc-note hsw-dim', role: 'status', children: note }, 'note')
        : null,
      jsx(
        'div',
        {
          className: 'hsw-ws-fc-grid',
          children: visibleRecords.map(rec => {
            const slug = String((rec && (rec.slug || rec.workstream)) || '').trim()
            const gate = (rec && rec.contract_gate) || {}
            const unlocked = rec && rec.contracts_unlocked !== undefined ? Boolean(rec.contracts_unlocked) : gate.unlocked !== false
            const pending = Number((rec && rec.contracts_pending) ?? gate.pending_count ?? 0) || 0
            const approved = Number(gate.approved_count ?? 0) || 0
            const required = Number(gate.required ?? 0) || 0
            const globs = Array.isArray(rec && rec.owned_globs) ? rec.owned_globs : []
            const branch = String((rec && (rec.integrate_branch || rec.staging_branch)) || '')
            const channel = String((rec && (rec.channel_handle || `#ws:${slug}`)) || `#ws:${slug}`)
            const state = String((rec && rec.state) || 'planned')
            const verified = Boolean(rec && rec.verified)
            const health = (rec && rec.health && typeof rec.health === 'object' && rec.health) || {}
            const steps = (rec && rec.step_counts) || {}
            const busy = busySlug === slug
            const landAction = (rec && rec.land_action) || ((rec && rec.actions) || []).find(a => a && a.id === 'land_workstream') || {}
            const canLand = Boolean(ctx && typeof ctx.rest === 'function' && viewer && slug)
            const disabled = !canLand || busy || unlocked === false || state === 'landed' || landAction.enabled === false
            return jsxs(
              'div',
              {
                className: cn('hsw-card hsw-ws-fc-card', !unlocked && 'is-locked', verified && 'is-verified'),
                'data-ws-slug': slug,
                'data-ws-state': state,
                'data-ws-unlocked': unlocked ? '1' : '0',
                children: [
                  jsxs('div', {
                    className: 'hsw-ws-fc-top',
                    children: [
                      jsx('span', { className: 'hsw-ws-fc-title', children: String((rec && rec.title) || slug) }, 'title'),
                      jsx('span', { className: 'hsw-pill hsw-ws-fc-state', 'data-ws-state-pill': state, children: state.replace(/[_-]+/g, ' ').replace(/\b\w/g, c => c.toUpperCase()) }, 'state'),
                      jsx('span', {
                        className: cn('hsw-pill hsw-ws-fc-verified', verified ? 'is-ok' : 'is-muted'),
                        'data-ws-verified': verified ? '1' : '0',
                        children: verified ? t('overview.verified') : t('overview.unverified')
                      }, 'ver')
                    ]
                  }, 'top'),
                  jsx('div', {
                    className: 'hsw-ws-fc-meta',
                    children: [
                      jsx('span', { className: 'hsw-mono', 'data-ws-channel': channel, children: channel }, 'ch'),
                      branch ? jsx('span', { className: 'hsw-mono hsw-muted', 'data-ws-branch': branch, children: t('overview.stagingBranch', branch) }, 'br') : null,
                      jsx('span', { className: 'hsw-muted', children: t('overview.stepsRatio', Number(steps.done || 0), Number(steps.total || 0)) }, 'st')
                    ]
                  }, 'meta'),
                  globs.length
                    ? jsx('div', {
                        className: 'hsw-ws-fc-globs',
                        children: jsx('span', { className: 'hsw-muted', children: t('overview.ownedGlobs', `${globs.slice(0, 4).join(', ')}${globs.length > 4 ? '…' : ''}`) }, 'g')
                      }, 'globs')
                    : null,
                  jsxs('div', {
                    className: 'hsw-ws-fc-gate',
                    'data-ws-contract-gate': unlocked ? 'approved' : 'locked',
                    children: [
                      jsx('span', {
                        className: cn('hsw-pill', unlocked ? 'hsw-pill-ok' : 'hsw-pill-wait'),
                        children: unlocked
                          ? t('overview.contractsApproved', approved, required || approved)
                          : t('overview.contractsLocked', pending)
                      }, 'gate'),
                      health.progress !== undefined
                        ? jsx('span', { className: 'hsw-muted', children: t('overview.healthPct', Math.round(Number(health.progress || 0) * 100)) }, 'hp')
                        : null
                    ]
                  }, 'gate'),
                  jsxs('div', {
                    className: 'hsw-ws-fc-actions',
                    children: [
                      jsx('button', {
                        type: 'button',
                        className: 'hsw-btn hsw-ws-land-now',
                        'data-ws-land': '1',
                        'data-ws-land-slug': slug,
                        'data-ws-land-command': landAction.command || `/swarm land --workstream ${slug}`,
                        title: landAction.command || `/swarm land --workstream ${slug}`,
                        disabled,
                        onClick: ev => {
                          ev.stopPropagation()
                          landNow(rec)
                        },
                        children: busy ? t('overview.landingBusy') : t('overview.landWorkstreamNow')
                      }, 'land')
                    ]
                  }, 'actions')
                ]
              },
              `ws-fc-${slug}`
            )
          })
        },
        'grid'
      ),
      hiddenCount > 0 || (fcLimit > 4 && activeRecords.length > 4)
        ? jsxs('div', {
            className: 'hsw-more-bar',
            children: [
              hiddenCount > 0
                ? jsx('button', {
                    type: 'button',
                    className: 'hsw-more-btn',
                    onClick: () => setFcLimit(v => v + 6),
                    children: t('overview.showMorePlus', Math.min(6, hiddenCount))
                  }, 'more')
                : null,
              fcLimit > 4
                ? jsx('button', {
                    type: 'button',
                    className: 'hsw-more-btn',
                    onClick: () => setFcLimit(4),
                    children: t('overview.rev.showLess')
                  }, 'less')
                : null
            ]
          }, 'fc-more')
        : null,
      landedRecords.length > 0
        ? jsxs('details', {
            className: 'hsw-ws-fc-landed',
            children: [
              jsx('summary', { className: 'hsw-dim', children: t('overview.landedWorkstreams', landedRecords.length) }, 'sum'),
              jsx('div', { className: 'hsw-dim hsw-mono', children: landedRecords.map(r => String(r.title || r.slug || '')).join(' · ') }, 'list')
            ]
          }, 'fc-landed')
        : null
    ]
  })
})

export const ShippedSummaryCard = memo(function ShippedSummaryCard({
  t,
  ctx = null,
  viewer = '',
  scopeId = '',
  data,
  telemetry = null,
  onOpenFiles = null
}) {
  const [copied, setCopied] = useState(false)
  const [pathFeedback, setPathFeedback] = useState('')
  const files = useMemo(() => normalizeFilesData(data), [data])
  const closed = Boolean(data && data.status && data.status.closed)
  const cancelled = isSwarmCancelled(data)
  if (!closed || cancelled) return null
  const capsule =
    (data && data.completion_receipt && typeof data.completion_receipt === 'object' ? data.completion_receipt : null) ||
    (data && data.review_receipt && typeof data.review_receipt === 'object' ? data.review_receipt : null) ||
    (data && data.proof_capsule && typeof data.proof_capsule === 'object' ? data.proof_capsule : null) ||
    (data && data.overview && data.overview.completion_receipt && typeof data.overview.completion_receipt === 'object'
      ? data.overview.completion_receipt
      : null) ||
    (data && data.overview && data.overview.shipped && typeof data.overview.shipped === 'object'
      ? data.overview.shipped
      : null) ||
    {}
  const summary = cleanUiText(
    capsule.summary || (data && data.status && data.status.summary) || (data && data.overview && data.overview.summary) || ''
  )
  const verified = Boolean(capsule.verified ?? (data && data.status && data.status.verified))
  const runCmd = String(
    capsule.run_cmd ||
      capsule.how_to_run ||
      (capsule.launch && capsule.launch.cmd) ||
      (data && data.overview && data.overview.run_cmd) ||
      ''
  ).trim()
  const spacePath = String(
    capsule.space_path ||
      capsule.project_root ||
      (data &&
        (data.space_path ||
          data.project_root ||
          (data.active_scope && (data.active_scope.space_path || data.active_scope.project_root)) ||
          (data.overview && (data.overview.space_path || data.overview.project_root)))) ||
      ''
  ).trim()
  const deliverablePaths = (() => {
    const out = []
    const seen = new Set()
    const push = val => {
      const s = String(val || '').trim()
      if (s && !seen.has(s)) {
        seen.add(s)
        out.push(s)
      }
    }
    const rawCap = Array.isArray(capsule.deliverables) ? capsule.deliverables : []
    for (const d of rawCap) {
      if (typeof d === 'string') push(d)
      else if (d && typeof d === 'object') push(d.path || d.uri || d.name)
    }
    for (const f of files.deliverables || []) {
      if (f && typeof f === 'object') push(f.path || f.uri || f.name)
    }
    return out
  })()
  const budget =
    (data &&
      ((data.active_scope && data.active_scope.budget_summary) ||
        (data.status && data.status.budget_summary) ||
        data.budget_summary)) ||
    {}
  const usage = budget && budget.usage && typeof budget.usage === 'object' ? budget.usage : {}
  const liveTeleTotals = (telemetry && telemetry.totals) || null
  const teleTotals = liveTeleTotals || (data && data.telemetry && data.telemetry.totals) || {}
  const teleSum = (data && data.telemetry_summary) || {}
  const totalTok =
    Number(
      teleTotals.proc ??
        capsule.total_tokens ??
        usage.tokens ??
        usage.spent_tokens ??
        (typeof budget.usage === 'number' ? budget.usage : null) ??
        teleSum.total_tokens ??
        teleSum.tokens ??
        0
    ) || 0
  const proofThumbs = files.proofGallery.filter(isRasterImageAttachment).slice(0, 6)
  const delivCount = Number(capsule.deliverables_count ?? files.deliverables.length) || 0
  const proofCount = Number(capsule.proof_count ?? files.proofGallery.length) || 0

  if (!summary && !runCmd && !spacePath && !delivCount && !proofCount && !verified) return null

  const tr = (key, fallback) => {
    const lbl = t(key)
    return lbl && lbl !== key ? lbl : fallback
  }

  const handleReveal = () => {
    if (!spacePath) return
    try {
      const h = typeof host !== 'undefined' && host ? host : null
      if (h && typeof h.revealPath === 'function') {
        Promise.resolve(h.revealPath(spacePath)).catch(() => {})
        setPathFeedback(tr('overview.shippedOpened', 'Opened'))
      } else if (h && typeof h.openPath === 'function') {
        Promise.resolve(h.openPath(spacePath)).catch(() => {})
        setPathFeedback(tr('overview.shippedOpened', 'Opened'))
      } else if (h && h.shell && typeof h.shell.showItemInFolder === 'function') {
        Promise.resolve(h.shell.showItemInFolder(spacePath)).catch(() => {})
        setPathFeedback(tr('overview.shippedOpened', 'Opened'))
      } else if (typeof SdkNs !== 'undefined' && SdkNs && typeof SdkNs.revealPath === 'function') {
        Promise.resolve(SdkNs.revealPath(spacePath)).catch(() => {})
        setPathFeedback(tr('overview.shippedOpened', 'Opened'))
      } else if (typeof SdkNs !== 'undefined' && SdkNs && typeof SdkNs.openPath === 'function') {
        Promise.resolve(SdkNs.openPath(spacePath)).catch(() => {})
        setPathFeedback(tr('overview.shippedOpened', 'Opened'))
      } else if (typeof SdkNs !== 'undefined' && SdkNs && typeof SdkNs.writeClipboardText === 'function') {
        Promise.resolve(SdkNs.writeClipboardText(spacePath)).catch(() => {})
        setPathFeedback(tr('overview.shippedCopied', 'Copied'))
      } else if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(spacePath).catch(() => {})
        setPathFeedback(tr('overview.shippedCopied', 'Copied'))
      }
      setTimeout(() => setPathFeedback(''), 1500)
    } catch {
      /* reveal/clipboard unavailable */
    }
  }

  const handleCopy = () => {
    if (!runCmd) return
    try {
      if (typeof SdkNs !== 'undefined' && SdkNs && typeof SdkNs.writeClipboardText === 'function') {
        Promise.resolve(SdkNs.writeClipboardText(runCmd)).catch(() => {})
      } else if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(runCmd).catch(() => {})
      }
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      /* clipboard unavailable */
    }
  }

  const handleContinueIterate = () => {
    if (!viewer || typeof host === 'undefined' || !host || !host.composer || typeof host.composer.insertText !== 'function') return
    const goalText = cleanUiText(
      (data && data.overview && (data.overview.goal_title || data.overview.goal)) || summary || ''
    ).slice(0, 120)
    const promptText = goalText ? `/swarm continue "${goalText}": ` : '/swarm continue: '
    try {
      host.composer.insertText(viewer, promptText, { mode: 'prefix' })
      if (typeof host.composer.focus === 'function') host.composer.focus(viewer)
    } catch {
      /* composer unavailable */
    }
  }
  const canContinue = Boolean(viewer && typeof host !== 'undefined' && host && host.composer && typeof host.composer.insertText === 'function')
  const continueLbl = (() => {
    const lbl = t('overview.continueIterate')
    return lbl && lbl !== 'overview.continueIterate' ? lbl : 'Continue / Iterate'
  })()

  return jsxs('section', {
    className: cn('hsw-shipped-card', verified && 'is-verified'),
    'data-hsw-shipped': '1',
    'data-hsw-verified': verified ? '1' : '0',
    'aria-label': t('overview.shippedTitle'),
    children: [
      jsxs('div', {
        className: 'hsw-shipped-head',
        children: [
          jsx('span', { className: 'hsw-shipped-title', children: `${verified ? '✓' : '■'} ${t('overview.shippedTitle')}` }, 'ttl'),
          verified
            ? jsx('span', { className: 'hsw-chip hsw-pill-ok', children: t('overview.shippedVerified') }, 'ver')
            : null,
          jsxs('div', {
            className: 'hsw-shipped-meta hsw-mono',
            children: [
              delivCount > 0 ? jsx('span', { children: t('overview.shippedDeliverables', delivCount) }, 'dc') : null,
              proofCount > 0 ? jsx('span', { children: t('overview.shippedProofs', proofCount) }, 'pc') : null,
              totalTok > 0 ? jsx('span', { children: t('overview.shippedCost', num(totalTok)) }, 'tok') : null
            ]
          }, 'meta')
        ]
      }, 'hd'),
      summary ? jsx('div', { className: 'hsw-shipped-summary', children: summary }, 'sum') : null,
      proofThumbs.length > 0
        ? jsx('div', {
            className: 'hsw-shipped-proofs',
            children: proofThumbs.map((img, idx) =>
              jsx(AttachmentThumb, { t, ctx, viewer, scopeId: img.scope_id || (scopeId === 'all' ? '' : scopeId || ''), att: img }, `sp-${img.sha256 || img.id || idx}`)
            )
          }, 'proofs')
        : null,
      spacePath
        ? jsxs('div', {
            className: 'hsw-shipped-run',
            children: [
              jsx('span', { className: 'hsw-section-label-inline', children: tr('overview.shippedFolder', 'Folder') }, 'lbl'),
              jsxs('div', {
                className: 'hsw-shipped-cmd hsw-mono',
                children: [
                  jsx('code', { children: jsx('bdi', { dir: 'ltr', children: spacePath }) }, 'p'),
                  jsx('button', {
                    type: 'button',
                    className: 'hsw-shipped-copy',
                    'data-hsw-reveal-folder': '1',
                    onClick: handleReveal,
                    children: pathFeedback || tr('overview.shippedReveal', 'Reveal folder')
                  }, 'rv')
                ]
              }, 'row')
            ]
          }, 'loc')
        : null,
      deliverablePaths.length > 0
        ? jsx('div', {
            className: 'hsw-deliv-list',
            children: deliverablePaths.slice(0, 6).map((dp, idx) =>
              jsx('div', {
                className: 'hsw-deliv-row hsw-mono hsw-muted',
                children: jsx('bdi', { dir: 'ltr', children: dp })
              }, `dp-${idx}`)
            )
          }, 'dpaths')
        : null,
      runCmd
        ? jsxs('div', {
            className: 'hsw-shipped-run',
            children: [
              jsx('span', { className: 'hsw-section-label-inline', children: t('overview.shippedHowToRun') }, 'lbl'),
              jsxs('div', {
                className: 'hsw-shipped-cmd hsw-mono',
                children: [
                  jsx('code', { children: jsx('bdi', { dir: 'ltr', children: runCmd }) }, 'c'),
                  jsx('button', {
                    type: 'button',
                    className: 'hsw-shipped-copy',
                    onClick: handleCopy,
                    children: copied ? t('overview.shippedCopied') : t('overview.shippedCopyCmd')
                  }, 'cp')
                ]
              }, 'row')
            ]
          }, 'run')
        : null,
      (typeof onOpenFiles === 'function' && (delivCount > 0 || proofCount > 0)) || canContinue
        ? jsxs('div', {
            className: 'hsw-shipped-foot',
            children: [
              typeof onOpenFiles === 'function' && (delivCount > 0 || proofCount > 0)
                ? jsx('button', {
                    type: 'button',
                    className: 'hsw-link',
                    onClick: onOpenFiles,
                    children: t('overview.shippedOpenFiles')
                  }, 'open')
                : null,
              canContinue
                ? jsx('button', {
                    type: 'button',
                    className: 'hsw-shipped-copy',
                    'data-hsw-continue-iterate': '1',
                    onClick: handleContinueIterate,
                    children: continueLbl
                  }, 'cont')
                : null
            ]
          }, 'ft')
        : null
    ]
  })
})

// ── Past runs history drawer, artifact/report inspector, and outbox tray ───

const HistoryAndArtifactDrawer = ({ ctx, sessionKey = '', state, onControl, busy, inspectReq = null }) => {
  const [open, setOpen] = useState(false)
  const [runs, setRuns] = useState([])
  const [artifact, setArtifact] = useState(null)
  const [artifactErr, setArtifactErr] = useState('')

  const runId = state && state.run ? state.run.id : ''
  const outboxPending = state && Array.isArray(state.outboxPending) ? state.outboxPending : []
  const outboxRecent = state && Array.isArray(state.outboxRecent) ? state.outboxRecent : []

  const loadRuns = useCallback(async () => {
    const list = await fetchSwarmRuns(ctx, 12, sessionKey)
    setRuns(list)
  }, [ctx, sessionKey])

  const loadArtifact = useCallback(
    async (targetRunId, kind, workerId = '') => {
      setArtifactErr('')
      const res = await fetchSwarmArtifact(ctx, targetRunId, kind, workerId)
      if (res) {
        setArtifact(res)
      } else {
        setArtifact(null)
        setArtifactErr(`Artifact (${kind}) not found for ${targetRunId}`)
      }
    },
    [ctx]
  )

  useEffect(() => {
    if (open) loadRuns()
  }, [open, loadRuns])

  useEffect(() => {
    if (inspectReq && inspectReq.kind && runId) {
      setOpen(true)
      loadArtifact(runId, inspectReq.kind, inspectReq.workerId || '')
    }
  }, [inspectReq, runId, loadArtifact])

  return h(
    'div',
    { className: 'hsw-history-wrap', 'data-hsw-history-drawer': open ? 'open' : 'closed' },
    h(
      'div',
      { className: 'hsw-section-head' },
      h(
        'button',
        { type: 'button', className: 'hsw-btn', onClick: () => setOpen(v => !v) },
        open ? 'Hide History & Artifacts' : 'History & Artifacts'
      ),
      runId
        ? h(
            'button',
            {
              type: 'button',
              className: 'hsw-btn',
              onClick: () => {
                setOpen(true)
                loadArtifact(runId, 'handover')
              }
            },
            'Handover'
          )
        : null,
      runId
        ? h(
            'button',
            {
              type: 'button',
              className: 'hsw-btn',
              onClick: () => {
                setOpen(true)
                loadArtifact(runId, 'proof')
              }
            },
            'Proof Capsule'
          )
        : null
    ),
    outboxPending.length > 0
      ? h(
          'div',
          { className: 'hsw-settings-card', 'data-hsw-outbox-pending': String(outboxPending.length) },
          h('strong', null, `Action Outbox (${outboxPending.length} pending)`),
          h(
            'ul',
            { className: 'hsw-worker-list' },
            outboxPending.map(item =>
              h(
                'li',
                { key: item.item_id, className: 'hsw-worker-row' },
                h('span', { className: 'hsw-pill hsw-tone-muted hsw-mono' }, item.action_type),
                h('span', { className: 'hsw-mono' }, item.worker_id || 'worker'),
                h('span', null, item.summary),
                item.payload && Object.keys(item.payload).length > 0
                  ? h('code', { className: 'hsw-mono' }, clipText(JSON.stringify(item.payload), 60))
                  : null,
                h(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-btn',
                    disabled: busy,
                    onClick: () => onControl('approve_outbox', { itemIds: [item.item_id] })
                  },
                  'Approve'
                ),
                h(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-btn hsw-btn-danger',
                    disabled: busy,
                    onClick: () => onControl('dismiss_outbox', { itemIds: [item.item_id] })
                  },
                  'Dismiss'
                )
              )
            )
          ),
          h(
            'div',
            { className: 'hsw-header-actions' },
            h(
              'button',
              { type: 'button', className: 'hsw-btn', disabled: busy, onClick: () => onControl('approve_outbox') },
              'Approve All'
            ),
            h(
              'button',
              { type: 'button', className: 'hsw-btn hsw-btn-danger', disabled: busy, onClick: () => onControl('dismiss_outbox') },
              'Dismiss All'
            )
          )
        )
      : null,
    open
      ? h(
          'div',
          { className: 'hsw-settings-card' },
          runs.length > 0
            ? h(
                'ul',
                { className: 'hsw-worker-list' },
                runs.map(r =>
                  h(
                    'li',
                    { key: r.run_id, className: 'hsw-worker-row' },
                    h('span', { className: 'hsw-mono' }, clipText(r.run_id, 18)),
                    h('span', { className: 'hsw-pill hsw-tone-muted' }, r.status),
                    h('span', null, clipText(r.goal || '', 38)),
                    h(
                      'button',
                      { type: 'button', className: 'hsw-btn', onClick: () => loadArtifact(r.run_id, 'handover') },
                      'Handover'
                    ),
                    h(
                      'button',
                      { type: 'button', className: 'hsw-btn', onClick: () => loadArtifact(r.run_id, 'proof') },
                      'Proof'
                    )
                  )
                )
              )
            : h('p', { className: 'hsw-settings-desc' }, 'No past runs recorded yet.'),
          outboxRecent.length > 0
            ? h(
                'p',
                { className: 'hsw-settings-desc hsw-mono' },
                `Decided outbox: ${outboxRecent.map(x => `${x.action_type}:${x.status}`).join(', ')}`
              )
            : null,
          artifactErr
            ? h('p', { className: 'hsw-control-error', role: 'alert' }, artifactErr)
            : null,
          artifact
            ? h('pre', { className: 'hsw-artifact-pre hsw-mono' }, String(artifact.content || '').slice(0, 6000))
            : null
        )
      : null
  )
}

// ── Past runs history drawer, artifact/report inspector, and outbox tray ───

const HistoryAndArtifactDrawer = ({
  ctx,
  sessionKey = '',
  state,
  onControl,
  busy,
  inspectReq = null,
  initialOpen = false,
  initialArtifact = null
}) => {
  const t = useSwarmText()
  const { dir } = useSwarmLocale()
  const [open, setOpen] = useState(Boolean(initialOpen))
  const [runs, setRuns] = useState([])
  const [artifact, setArtifact] = useState(initialArtifact)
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
        setArtifactErr(t('panel.artifactMissing', kind, targetRunId))
      }
    },
    [ctx, t]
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
    { className: 'hsw-history-wrap', dir, 'data-hsw-history-drawer': open ? 'open' : 'closed' },
    h(
      'div',
      { className: 'hsw-section-head' },
      h(
        'button',
        { type: 'button', className: 'hsw-btn', onClick: () => setOpen(v => !v) },
        open ? t('panel.historyHide') : t('panel.historyShow')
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
            t('panel.handover')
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
            t('panel.proofCapsule')
          )
        : null
    ),
    outboxPending.length > 0
      ? h(
          'div',
          { className: 'hsw-settings-card', 'data-hsw-outbox-pending': String(outboxPending.length) },
          h('strong', null, t('panel.outboxTitle', outboxPending.length)),
          h(
            'ul',
            { className: 'hsw-worker-list' },
            outboxPending.map(item =>
              h(
                'li',
                { key: item.item_id, className: 'hsw-worker-row' },
                h('span', { className: 'hsw-pill hsw-tone-muted hsw-mono' }, item.action_type),
                h('span', { className: 'hsw-mono' }, h('bdi', { dir: 'ltr' }, item.worker_id || 'worker')),
                h('span', null, item.summary),
                item.payload && Object.keys(item.payload).length > 0
                  ? h('code', { className: 'hsw-mono' }, h('bdi', { dir: 'ltr' }, clipText(JSON.stringify(item.payload), 60)))
                  : null,
                h(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-btn',
                    disabled: busy,
                    onClick: () => onControl('approve_outbox', { itemIds: [item.item_id] })
                  },
                  t('panel.approve')
                ),
                h(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-btn hsw-btn-danger',
                    disabled: busy,
                    onClick: () => onControl('dismiss_outbox', { itemIds: [item.item_id] })
                  },
                  t('panel.dismiss')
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
              t('panel.approveAll')
            ),
            h(
              'button',
              { type: 'button', className: 'hsw-btn hsw-btn-danger', disabled: busy, onClick: () => onControl('dismiss_outbox') },
              t('panel.dismissAll')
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
                    h('span', { className: 'hsw-mono' }, h('bdi', { dir: 'ltr' }, clipText(r.run_id, 18))),
                    h('span', { className: 'hsw-pill hsw-tone-muted' }, r.status),
                    h('span', null, clipText(r.goal || '', 38)),
                    h(
                      'button',
                      { type: 'button', className: 'hsw-btn', onClick: () => loadArtifact(r.run_id, 'handover') },
                      t('panel.handover')
                    ),
                    h(
                      'button',
                      { type: 'button', className: 'hsw-btn', onClick: () => loadArtifact(r.run_id, 'proof') },
                      t('panel.proof')
                    )
                  )
                )
              )
            : h('p', { className: 'hsw-settings-desc' }, t('panel.noPastRuns')),
          outboxRecent.length > 0
            ? h(
                'p',
                { className: 'hsw-settings-desc hsw-mono' },
                t('panel.decidedOutbox', outboxRecent.map(x => `${x.action_type}:${x.status}`).join(', '))
              )
            : null,
          artifactErr
            ? h('p', { className: 'hsw-control-error', role: 'alert' }, artifactErr)
            : null,
          artifact
            ? (() => {
                const artifactText = String(artifact.content || '').slice(0, 6000)
                const hasLogView = Boolean(SdkNs && typeof SdkNs.LogView === 'function')
                const hasCopyButton = Boolean(SdkNs && typeof SdkNs.CopyButton === 'function')
                return h(
                  'div',
                  { className: 'hsw-artifact-wrap', 'data-hsw-artifact-viewer': '1' },
                  hasCopyButton || artifact.path
                    ? h(
                        'div',
                        { className: 'hsw-artifact-head' },
                        artifact.path
                          ? h('span', { className: 'hsw-mono hsw-artifact-path' }, h('bdi', { dir: 'ltr' }, clipText(artifact.path, 56)))
                          : h('span', null),
                        hasCopyButton
                          ? h(SdkNs.CopyButton, {
                              text: artifactText,
                              appearance: 'button',
                              buttonSize: 'sm'
                            })
                          : null
                      )
                    : null,
                  hasLogView
                    ? h(SdkNs.LogView, { className: 'hsw-artifact-pre hsw-mono', dir: 'ltr' }, artifactText)
                    : h('pre', { className: 'hsw-artifact-pre hsw-mono', dir: 'ltr' }, artifactText)
                )
              })()
            : null
        )
      : null
  )
}

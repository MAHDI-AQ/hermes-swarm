// ── Past runs history drawer, artifact/report inspector, and outbox tray ───

const HistoryAndArtifactDrawer = ({
  ctx,
  t,
  dir = 'ltr',
  sessionKey = '',
  state,
  onControl,
  busy,
  inspectReq = null,
  initialOpen = false,
  initialArtifact = null
}) => {
  const [open, setOpen] = useState(Boolean(initialOpen))
  const [runs, setRuns] = useState([])
  const [artifact, setArtifact] = useState(initialArtifact)
  const [artifactErr, setArtifactErr] = useState('')

  const runId = state && state.run ? state.run.id : ''
  const outboxPending = state && Array.isArray(state.outbox_pending) ? state.outbox_pending : []
  const outboxRecent = state && Array.isArray(state.outbox_recent) ? state.outbox_recent : []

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

  return jsx(
    'div',
    { className: 'hsw-history-wrap', dir, 'data-hsw-history-drawer': open ? 'open' : 'closed' },
    jsx(
      'div',
      { className: 'hsw-section-head' },
      jsx(
        'button',
        { type: 'button', className: 'hsw-btn', onClick: () => setOpen(v => !v) },
        open ? t('panel.historyHide') : t('panel.historyShow')
      ),
      runId
        ? jsx(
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
        ? jsx(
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
      ? jsx(
          'div',
          { className: 'hsw-settings-card', 'data-hsw-outbox-pending': String(outboxPending.length) },
          jsx('strong', null, t('panel.outboxTitle', outboxPending.length)),
          jsx(
            'ul',
            { className: 'hsw-worker-list' },
            outboxPending.map(item =>
              jsx(
                'li',
                { key: item.item_id, className: 'hsw-worker-row' },
                jsx('span', { className: 'hsw-pill hsw-tone-muted hsw-mono' }, item.action_type),
                jsx('span', { className: 'hsw-mono' }, jsx('bdi', { dir: 'ltr' }, item.worker_id || 'worker')),
                jsx('span', null, item.summary),
                item.payload && Object.keys(item.payload).length > 0
                  ? jsx('code', { className: 'hsw-mono' }, jsx('bdi', { dir: 'ltr' }, clipText(JSON.stringify(item.payload), 60)))
                  : null,
                jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-btn',
                    disabled: busy,
                    onClick: () => onControl('approve_outbox', { itemIds: [item.item_id] })
                  },
                  t('panel.approve')
                ),
                jsx(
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
          jsx(
            'div',
            { className: 'hsw-header-actions' },
            jsx(
              'button',
              { type: 'button', className: 'hsw-btn', disabled: busy, onClick: () => onControl('approve_outbox') },
              t('panel.approveAll')
            ),
            jsx(
              'button',
              { type: 'button', className: 'hsw-btn hsw-btn-danger', disabled: busy, onClick: () => onControl('dismiss_outbox') },
              t('panel.dismissAll')
            )
          )
        )
      : null,
    open
      ? jsx(
          'div',
          { className: 'hsw-settings-card' },
          runs.length > 0
            ? jsx(
                'ul',
                { className: 'hsw-worker-list' },
                runs.map(r =>
                  jsx(
                    'li',
                    { key: r.run_id, className: 'hsw-worker-row' },
                    jsx('span', { className: 'hsw-mono' }, jsx('bdi', { dir: 'ltr' }, clipText(r.run_id, 18))),
                    jsx('span', { className: 'hsw-pill hsw-tone-muted' }, r.status),
                    jsx('span', null, clipText(r.goal || '', 38)),
                    jsx(
                      'button',
                      { type: 'button', className: 'hsw-btn', onClick: () => loadArtifact(r.run_id, 'handover') },
                      t('panel.handover')
                    ),
                    jsx(
                      'button',
                      { type: 'button', className: 'hsw-btn', onClick: () => loadArtifact(r.run_id, 'proof') },
                      t('panel.proof')
                    )
                  )
                )
              )
            : jsx('p', { className: 'hsw-settings-desc' }, t('panel.noPastRuns')),
          outboxRecent.length > 0
            ? jsx(
                'p',
                { className: 'hsw-settings-desc hsw-mono' },
                t('panel.decidedOutbox', outboxRecent.map(x => `${x.action_type}:${x.status}`).join(', '))
              )
            : null,
          artifactErr
            ? jsx('p', { className: 'hsw-control-error', role: 'alert' }, artifactErr)
            : null,
          artifact
            ? (() => {
                const artifactText = String(artifact.content || '').slice(0, 6000)
                const hasLogView = Boolean(SdkNs && typeof SdkNs.LogView === 'function')
                const hasCopyButton = Boolean(SdkNs && typeof SdkNs.CopyButton === 'function')
                return jsx(
                  'div',
                  { className: 'hsw-artifact-wrap', 'data-hsw-artifact-viewer': '1' },
                  hasCopyButton || artifact.path
                    ? jsx(
                        'div',
                        { className: 'hsw-artifact-head' },
                        artifact.path
                          ? jsx('span', { className: 'hsw-mono hsw-artifact-path' }, jsx('bdi', { dir: 'ltr' }, clipText(artifact.path, 56)))
                          : jsx('span', null),
                        hasCopyButton
                          ? jsx(SdkNs.CopyButton, {
                              text: artifactText,
                              appearance: 'button',
                              buttonSize: 'sm'
                            })
                          : null
                      )
                    : null,
                  hasLogView
                    ? jsx(SdkNs.LogView, { className: 'hsw-artifact-pre hsw-mono', dir: 'ltr' }, artifactText)
                    : jsx('pre', { className: 'hsw-artifact-pre hsw-mono', dir: 'ltr' }, artifactText)
                )
              })()
            : null
        )
      : null
  )
}

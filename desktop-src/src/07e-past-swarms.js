// ── Past swarms: cross-session history drawer (Wave 2.1) ────────────────────
//
// One owner-only surface, two mount points: the "Past" tab in the cockpit panel and a floating
// drawer opened from the composer action so a fresh chat (no open swarm) can still reach history.
// Reads `GET /swarms` and `GET /swarms/detail`; the single mutation is `POST /swarms/pin`.
// Fork/Continue re-opens an archived swarm through the existing `POST /fork` time-travel route.
// Nothing here talks to the store directly: worker isolation is enforced by the gateway gate.

const PAST_LIMIT = 50

const pastRowId = row => String((row && (row.root_swarm_id || row.swarm_id)) || '').trim()

const pastWhen = row => {
  const raw = String((row && (row.closed_at || row.created_at)) || '')
  return raw ? raw.slice(0, 10) : ''
}

const pastStateWord = (t, row) => {
  if (!row) return ''
  if (row.verified) return t('past.verified')
  const state = String(row.state || '').toLowerCase()
  if (state === 'open') return t('past.stateOpen')
  if (state === 'failed' || state === 'cancelled' || state === 'canceled') return t('past.stateStopped')
  return t('past.stateClosed')
}

const pastMetaLine = (t, row) => {
  const bits = []
  if (row.repo_label) bits.push(row.repo_label)
  const when = pastWhen(row)
  if (when) bits.push(when)
  bits.push(pastStateWord(t, row))
  const total = Number(row.steps_total) || 0
  const done = Number(row.steps_done) || 0
  bits.push(total ? t('past.progress', done, total) : t('past.noTasks'))
  const cost = Number(row.cost_usd) || 0
  if (cost > 0) bits.push(`$${cost.toFixed(2)}`)
  if (row.mine) bits.push(t('past.yours'))
  if (row.available === false) bits.push(t('past.pruned'))
  return bits.filter(Boolean).join(' · ')
}

function usePastSwarms(ctx, viewer, storedSession, filters) {
  const { repo, query, mine, pinned } = filters
  const q = useQuery({
    queryKey: [ID, 'past', viewer || '', storedSession || '', repo || 'current', query || '', mine ? 1 : 0, pinned ? 1 : 0],
    queryFn: () => {
      const qs = new URLSearchParams()
      qs.set('viewer', viewer)
      if (storedSession) qs.set('stored_session', storedSession)
      qs.set('repo', repo === 'all' ? 'all' : 'current')
      qs.set('limit', String(PAST_LIMIT))
      if (query && query.trim()) qs.set('q', query.trim())
      if (mine) qs.set('mine', '1')
      if (pinned) qs.set('pinned', '1')
      return ctx.rest(`/swarms?${qs.toString()}`)
    },
    enabled: Boolean(viewer && ctx && typeof ctx.rest === 'function'),
    refetchInterval: false,
    refetchOnWindowFocus: false,
    staleTime: 15000,
    retry: 0
  })
  const payload = q.data && typeof q.data === 'object' ? q.data : null
  const data = payload && payload.ok !== false ? payload : null
  const refused = Boolean(payload && payload.refused)
  const error = refused
    ? ''
    : payload && payload.ok === false
      ? stateErrorMessage(q) || String(payload.error || '')
      : q.isError
        ? stateErrorMessage(q)
        : ''
  return {
    data,
    refused,
    loading: Boolean(q.isLoading) || (!payload && !q.isError),
    error,
    reload: () => {
      if (typeof q.refetch === 'function') q.refetch()
    }
  }
}

function usePastDetail(ctx, viewer, storedSession, swarmId) {
  const q = useQuery({
    queryKey: [ID, 'past-detail', viewer || '', storedSession || '', swarmId || ''],
    queryFn: () => {
      const qs = new URLSearchParams()
      qs.set('viewer', viewer)
      if (storedSession) qs.set('stored_session', storedSession)
      qs.set('swarm_id', swarmId)
      qs.set('limit', '40')
      return ctx.rest(`/swarms/detail?${qs.toString()}`)
    },
    enabled: Boolean(viewer && swarmId && ctx && typeof ctx.rest === 'function'),
    refetchInterval: false,
    refetchOnWindowFocus: false,
    staleTime: 15000,
    retry: 0
  })
  const payload = q.data && typeof q.data === 'object' ? q.data : null
  const data = payload && payload.ok !== false ? payload : null
  const error = payload && payload.ok === false ? stateErrorMessage(q) || String(payload.error || '') : q.isError ? stateErrorMessage(q) : ''
  return { loading: Boolean(q.isLoading) || (!payload && !q.isError), data, error }
}

const PastSwarmDetail = memo(function PastSwarmDetail({ t, ctx, viewer, storedSession, row, onClose, onPinned, onMutate, onOpenForked = null }) {
  const swarmId = pastRowId(row)
  const detail = usePastDetail(ctx, viewer, storedSession, swarmId)
  const [forkBusy, setForkBusy] = useState(false)
  const [forkNote, setForkNote] = useState('')
  const [forkedScopeId, setForkedScopeId] = useState('')
  const [pinBusy, setPinBusy] = useState(false)
  const [pinErr, setPinErr] = useState('')
  const [pinnedLocal, setPinnedLocal] = useState(null)
  useEffect(() => {
    setPinnedLocal(null)
    setPinErr('')
    setForkedScopeId('')
    setForkNote('')
  }, [swarmId])
  const data = detail.data || null
  const swarm = (data && data.swarm) || row || {}
  const available = data ? data.available !== false : row.available !== false
  const pinned =
    pinnedLocal !== null
      ? pinnedLocal
      : Boolean((data && data.swarm && data.swarm.pinned) || row.pinned)
  const verdicts = (data && Array.isArray(data.verdicts) && data.verdicts) || []
  const artifacts = (data && Array.isArray(data.artifacts) && data.artifacts) || []
  const diffs = artifacts.filter(a => /^(diff|patch|worktree_diff)$/i.test(String((a && a.type) || '')))
  const base = String((data && data.git_base_sha) || row.git_base_sha || '')
  const landed = String((data && data.git_landed_sha) || row.git_landed_sha || '')
  const branch = String((data && data.integrate_branch) || row.integrate_branch || '')
  const steps = (data && data.steps && typeof data.steps === 'object' && data.steps) || {}
  const scopes = (data && Array.isArray(data.scopes) && data.scopes) || []

  const togglePin = useCallback(async () => {
    if (!ctx || typeof ctx.rest !== 'function' || pinBusy || !swarmId) return
    setPinBusy(true)
    setPinErr('')
    const pinFailMsg = () => {
      const v = t('past.pinError')
      return v && v !== 'past.pinError' ? v : 'Could not update pin.'
    }
    try {
      const res = await ctx.rest('/swarms/pin', {
        method: 'POST',
        body: { viewer, stored_session: storedSession || '', swarm_id: swarmId, pinned: !pinned }
      })
      if (res && res.ok !== false) {
        setPinnedLocal(Boolean(res.pinned))
        if (typeof onPinned === 'function') onPinned(swarmId, Boolean(res.pinned))
      } else {
        setPinErr(pinFailMsg())
      }
    } catch {
      setPinErr(pinFailMsg())
    } finally {
      setPinBusy(false)
    }
  }, [ctx, viewer, storedSession, swarmId, pinned, pinBusy, onPinned, t])

  const forkContinue = useCallback(async () => {
    if (!ctx || typeof ctx.rest !== 'function' || forkBusy || !swarmId) return
    setForkBusy(true)
    setForkNote('')
    setForkedScopeId('')
    try {
      const headSeq = Number((data && data.head_seq) || row.head_seq || 0)
      const forkBody = {
        viewer,
        stored_session: storedSession || '',
        swarm: swarmId,
        scope_id: swarmId,
        override_goal: String((data && data.goal) || row.goal || '').slice(0, 500) || undefined,
        steer_note: t('past.forkSteer')
      }
      if (Number.isFinite(headSeq) && headSeq > 0) forkBody.at_seq = Math.floor(headSeq)
      const res = await ctx.rest('/fork', {
        method: 'POST',
        body: forkBody
      })
      const forked = res && (res.forked_scope_id || res.scope_id || res.fork_scope_id)
      if (res && res.ok !== false && forked) {
        const fid = String(forked)
        setForkedScopeId(fid)
        setForkNote(t('past.forkOk', fid))
        if (typeof onMutate === 'function') onMutate()
      } else {
        const err = String((res && (res.error || res.message)) || '')
        setForkNote(err ? t('past.forkFail', err) : t('past.forkOwner'))
      }
    } catch (e) {
      setForkNote(t('past.forkFail', String((e && e.message) || e || '')))
    } finally {
      setForkBusy(false)
    }
  }, [ctx, viewer, storedSession, swarmId, data, row, forkBusy, onMutate, t])

  return jsxs('div', {
    className: 'hsw-past-detail',
    'data-swarm-id': swarmId,
    children: [
      jsxs('div', {
        className: 'hsw-past-detail-head',
        children: [
          jsx('button', {
            type: 'button',
            className: 'hsw-past-back',
            onClick: onClose,
            title: t('past.backTitle'),
            children: `‹ ${t('past.back')}`
          }, 'back'),
          jsx('span', {
            className: 'hsw-past-detail-goal',
            title: String(swarm.goal || ''),
            children: String(swarm.goal || t('past.noGoal'))
          }, 'goal'),
          jsx('button', {
            type: 'button',
            className: cn('hsw-past-pin', pinned && 'is-on'),
            onClick: togglePin,
            disabled: pinBusy,
            'aria-pressed': pinned,
            title: pinned ? t('past.unpinTitle') : t('past.pinTitle'),
            children: pinned ? `★ ${t('past.pinned')}` : `☆ ${t('past.pin')}`
          }, 'pin')
        ]
      }, 'head'),
      pinErr ? jsx('div', { className: 'hsw-inline-error', role: 'alert', 'data-past-pin-err': '1', children: pinErr }, 'pin-err') : null,
      detail.loading && !data ? jsx('div', { className: 'hsw-past-empty', children: t('past.loading') }, 'load') : null,
      detail.error ? jsx('div', { className: 'hsw-past-empty is-error', children: detail.error }, 'err') : null,
      jsxs('div', {
        className: 'hsw-past-meta',
        children: [
          jsx('span', { className: 'hsw-mono hsw-dim', children: swarmId }, 'id'),
          jsx('span', { children: pastMetaLine(t, swarm) }, 'meta')
        ]
      }, 'meta'),
      available === false
        ? jsx('div', { className: 'hsw-past-tombstone', children: t('past.tombstone') }, 'tomb')
        : null,
      data && data.summary
        ? jsxs('div', { className: 'hsw-past-block', children: [
            jsx('div', { className: 'hsw-past-block-title', children: t('past.summary') }, 't'),
            jsx('div', { className: 'hsw-past-summary', children: String(data.summary) }, 'b')
          ] }, 'summary')
        : null,
      Object.keys(steps).length
        ? jsxs('div', { className: 'hsw-past-block', children: [
            jsx('div', { className: 'hsw-past-block-title', children: t('past.steps') }, 't'),
            jsx('div', { className: 'hsw-past-chips', children: Object.keys(steps).map(k => {
              const stepLbl = String(k || '').replace(/[_-]+/g, ' ').replace(/\b\w/g, c => c.toUpperCase())
              return jsx('span', { className: 'hsw-past-chip', children: `${stepLbl} ${steps[k]}` }, k)
            }) }, 'c')
          ] }, 'steps')
        : null,
      scopes.length
        ? jsxs('div', { className: 'hsw-past-block', children: [
            jsx('div', { className: 'hsw-past-block-title', children: t('past.board') }, 't'),
            jsx('div', { className: 'hsw-past-chips', children: scopes.slice(0, 16).map((sc, i) => {
              const rootLblRaw = t('past.rootScope')
              const rootLbl = rootLblRaw && rootLblRaw !== 'past.rootScope' ? rootLblRaw : 'Main'
              const stRaw = String(sc.state || '').trim().toLowerCase()
              const stLbl =
                stRaw === 'open'
                  ? t('past.stateOpen')
                  : stRaw === 'closed'
                    ? t('past.stateClosed')
                    : stRaw === 'cancelled' || stRaw === 'canceled' || stRaw === 'stopped' || stRaw === 'failed'
                      ? t('past.stateStopped')
                      : stRaw.replace(/[_-]+/g, ' ').replace(/\b\w/g, c => c.toUpperCase())
              return jsx('span', {
                className: 'hsw-past-chip',
                children: `${sc.depth ? '↳'.repeat(Math.min(Number(sc.depth) || 0, 3)) : rootLbl} ${stLbl}`.trim()
              }, String(sc.scope_id || i))
            }) }, 'c')
          ] }, 'board')
        : null,
      verdicts.length
        ? jsxs('div', { className: 'hsw-past-block', children: [
            jsx('div', { className: 'hsw-past-block-title', children: t('past.verdicts', verdicts.length) }, 't'),
            jsx('div', { className: 'hsw-past-rows', children: verdicts.slice(0, 12).map((v, i) => {
              const isSelf = Boolean(v && v.self_verdict)
              const exactV = String((v && v.verdict) || '').trim().toUpperCase()
              const vCls = !isSelf && exactV === 'PASS' ? 'hsw-pill-ok' : exactV === 'FAIL' ? 'is-kind-fail' : ''
              const vLbl = exactV === 'PASS' ? (isSelf ? `${t('v20.rubricPass')} (self-check)` : t('v20.rubricPass')) : exactV === 'FAIL' ? t('v20.rubricFail') : exactV ? exactV.replace(/[_-]+/g, ' ') : t('past.recorded')
              return jsxs('div', { className: 'hsw-past-verdict', children: [
                jsx('span', { className: 'hsw-mono hsw-dim', children: jsx('bdi', { dir: 'ltr', children: `#${v.step_id || '?'}` }) }, 's'),
                jsx('span', { className: cn('hsw-chip hsw-past-verdict-word', vCls), children: vLbl }, 'v'),
                jsx('span', { className: 'hsw-dim', children: jsx('bdi', { dir: 'ltr', children: `@${v.judge || '?'}` }) }, 'j')
              ] }, `${v.artifact_id || i}`)
            }) }, 'l')
          ] }, 'verdicts')
        : null,
      diffs.length || artifacts.length
        ? jsxs('div', { className: 'hsw-past-block', children: [
            jsx('div', { className: 'hsw-past-block-title', children: t('past.diffs', diffs.length || artifacts.length) }, 't'),
            jsx('div', { className: 'hsw-past-rows', children: (diffs.length ? diffs : artifacts).slice(0, 12).map((a, i) =>
              jsxs('div', { className: 'hsw-past-artifact', children: [
                jsx('span', { className: 'hsw-past-artifact-name', children: String(a.name || a.type || '') }, 'n'),
                jsx('span', { className: 'hsw-dim hsw-mono', children: String(a.type || '') }, 'ty')
              ] }, `${a.artifact_id || i}`)
            ) }, 'l')
          ] }, 'diffs')
        : null,
      base || landed
        ? jsxs('div', { className: 'hsw-past-block', children: [
            jsx('div', { className: 'hsw-past-block-title', children: t('past.git') }, 't'),
            jsx('div', { className: 'hsw-past-git hsw-mono', children: jsx('bdi', { dir: 'ltr', children: `${base.slice(0, 12) || '?'} → ${landed.slice(0, 12) || '?'}${branch ? ` · ${branch}` : ''}` }) }, 'b')
          ] }, 'git')
        : null,
      jsxs('div', {
        className: 'hsw-past-actions',
        children: [
          jsx('button', {
            type: 'button',
            className: 'hsw-past-fork',
            onClick: forkContinue,
            disabled: forkBusy,
            title: t('past.forkTitle'),
            children: forkBusy ? t('past.forking') : `⑂ ${t('past.fork')}`
          }, 'fork'),
          forkedScopeId
            ? jsx('button', {
                type: 'button',
                className: 'hsw-btn hsw-btn-primary',
                'data-past-open-forked': forkedScopeId,
                onClick: () => {
                  if (typeof onOpenForked === 'function') onOpenForked(forkedScopeId)
                  else {
                    if (typeof onMutate === 'function') onMutate()
                    if (typeof onClose === 'function') onClose()
                  }
                },
                children: (() => {
                  const v = t('past.openForked')
                  return v && v !== 'past.openForked' ? v : 'Open forked swarm'
                })()
              }, 'open-forked')
            : null,
          forkNote ? jsx('span', { className: 'hsw-past-note', role: 'status', children: forkNote }, 'note') : null
        ]
      }, 'actions')
    ]
  })
})

const PastSwarmsPanel = memo(function PastSwarmsPanel({
  t,
  ctx,
  viewer,
  storedSession,
  onMutate,
  initialRepo = 'current',
  initialSelectedId = '',
  selectedId,
  onSelect = null,
  onOpenForked = null
}) {
  const [repo, setRepo] = useState(initialRepo === 'all' ? 'all' : 'current')
  const [query, setQuery] = useState('')
  const [mine, setMine] = useState(false)
  const [pinnedOnly, setPinnedOnly] = useState(false)
  const controlled = selectedId !== undefined
  const [localSelected, setLocalSelected] = useState(initialSelectedId || null)
  const selected = controlled ? String(selectedId || '') : localSelected
  const pick = useCallback(
    id => {
      if (controlled) {
        if (typeof onSelect === 'function') onSelect(String(id || ''))
      } else {
        setLocalSelected(String(id || '') || null)
      }
    },
    [controlled, onSelect]
  )
  const [pinBusy, setPinBusy] = useState('')
  const [pinErr, setPinErr] = useState('')
  const [pinOverrides, setPinOverrides] = useState({})

  const list = usePastSwarms(ctx, viewer, storedSession, { repo, query, mine, pinned: pinnedOnly })
  const rawRows = (list.data && Array.isArray(list.data.swarms) && list.data.swarms) || []
  const rows = rawRows.map(row => {
    const id = pastRowId(row)
    return id && id in pinOverrides ? { ...row, pinned: Boolean(pinOverrides[id]) } : row
  })
  const errorText = list.error || ''
  const refused = Boolean(list.refused)

  useEffect(() => {
    if (!controlled) setLocalSelected(null)
  }, [repo, query, mine, pinnedOnly, controlled])

  const applyPin = useCallback(
    async (row, next) => {
      const id = pastRowId(row)
      if (!id || pinBusy || !ctx || typeof ctx.rest !== 'function') return
      setPinBusy(id)
      setPinErr('')
      try {
        const res = await ctx.rest('/swarms/pin', {
          method: 'POST',
          body: { viewer, stored_session: storedSession || '', swarm_id: id, pinned: !!next }
        })
        if (res && res.ok !== false) {
          // The response is authoritative for the flag; keep it locally until the next load.
          setPinOverrides(prev => ({ ...prev, [id]: Boolean(res.pinned) }))
        } else {
          setPinErr(t('budget.actionFailed', (res && res.error) || ''))
        }
      } catch (err) {
        setPinErr(t('budget.actionFailed', (err && err.message) || ''))
      } finally {
        setPinBusy('')
      }
    },
    [ctx, viewer, storedSession, pinBusy, t]
  )

  if (selected) {
    const selectedRow =
      rows.find(r => pastRowId(r) === selected) || { swarm_id: selected, root_swarm_id: selected }
    return jsx(PastSwarmDetail, {
      t,
      ctx,
      viewer,
      storedSession,
      row: selectedRow,
      onClose: () => pick(''),
      onPinned: (id, flag) => setPinOverrides(prev => ({ ...prev, [id]: Boolean(flag) })),
      onMutate,
      onOpenForked
    })
  }

  if (refused) {
    return jsx(PanelEmpty, {
      icon: 'lock',
      title: t('past.ownerOnlyTitle'),
      description: t('past.ownerOnly')
    })
  }

  return jsxs('div', {
    className: 'hsw-past',
    'data-repo': repo,
    children: [
      jsxs('div', {
        className: 'hsw-past-toolbar',
        children: [
          pinErr ? jsx('div', { className: 'hsw-inline-err hsw-mono', role: 'alert', children: pinErr }, 'perr') : null,
          jsxs('div', {
            className: 'hsw-past-seg',
            role: 'tablist',
            'aria-label': t('past.repoLabel'),
            children: [
              jsx('button', {
                type: 'button',
                role: 'tab',
                'aria-selected': repo === 'current',
                className: cn('hsw-past-seg-btn', repo === 'current' && 'is-on'),
                onClick: () => setRepo('current'),
                children: t('past.repoCurrent')
              }, 'cur'),
              jsx('button', {
                type: 'button',
                role: 'tab',
                'aria-selected': repo === 'all',
                className: cn('hsw-past-seg-btn', repo === 'all' && 'is-on'),
                onClick: () => setRepo('all'),
                children: t('past.repoAll')
              }, 'all')
            ]
          }, 'seg'),
          jsx('div', {
            className: 'hsw-past-search',
            children: jsx(SearchField, {
              value: query,
              onChange: setQuery,
              placeholder: t('past.search'),
              'aria-label': t('past.search')
            })
          }, 'search'),
          jsx('button', {
            type: 'button',
            className: cn('hsw-past-toggle', mine && 'is-on'),
            'aria-pressed': mine,
            onClick: () => setMine(v => !v),
            children: t('past.mine')
          }, 'mine'),
          jsx('button', {
            type: 'button',
            className: cn('hsw-past-toggle', pinnedOnly && 'is-on'),
            'aria-pressed': pinnedOnly,
            onClick: () => setPinnedOnly(v => !v),
            children: `★ ${t('past.pinnedOnly')}`
          }, 'pinned'),
          jsx('button', {
            type: 'button',
            className: 'hsw-past-toggle',
            onClick: list.reload,
            disabled: list.loading,
            title: t('past.refresh'),
            children: list.loading ? '…' : '↻'
          }, 'reload')
        ]
      }, 'toolbar'),
      errorText
        ? jsxs('div', {
            className: 'hsw-past-empty is-error',
            children: [
              jsx('div', { children: errorText }, 'e'),
              jsx('button', { type: 'button', className: 'hsw-past-retry', onClick: list.reload, children: t('past.retry') }, 'r')
            ]
          }, 'error')
        : list.loading && !list.data
          ? jsx('div', { className: 'hsw-past-empty', children: t('past.loading') }, 'load')
          : rows.length === 0
            ? jsx(PanelEmpty, {
                icon: 'history',
                title: t('past.empty'),
                description: repo === 'all' ? t('past.emptyAll') : t('past.emptyHere')
              }, 'empty')
            : jsx('div', {
                className: 'hsw-past-list',
                role: 'list',
                children: rows.map(row => {
                  const id = pastRowId(row)
                  return jsxs('div', {
                    className: cn('hsw-past-row', row.available === false && 'is-pruned'),
                    role: 'listitem',
                    'data-swarm-id': id,
                    children: [
                      jsx('button', {
                        type: 'button',
                        className: cn('hsw-past-row-pin', row.pinned && 'is-on'),
                        'aria-pressed': Boolean(row.pinned),
                        title: row.pinned ? t('past.unpinTitle') : t('past.pinTitle'),
                        disabled: pinBusy === id,
                        onClick: () => applyPin(row, !row.pinned),
                        children: row.pinned ? '★' : '☆'
                      }, 'pin'),
                      jsxs('button', {
                        type: 'button',
                        className: 'hsw-past-row-main',
                        onClick: () => pick(id),
                        title: t('past.inspectTitle'),
                        children: [
                          jsx('span', { className: 'hsw-past-row-goal', children: String(row.goal || t('past.noGoal')) }, 'g'),
                          jsx('span', { className: 'hsw-past-row-meta', children: pastMetaLine(t, row) }, 'm')
                        ]
                      }, 'main'),
                      jsx('button', {
                        type: 'button',
                        className: 'hsw-past-row-open',
                        onClick: () => pick(id),
                        children: `${t('past.inspect')} ›`
                      }, 'open')
                    ]
                  }, id)
                })
              }, 'list'),
      list.data && list.data.truncated
        ? jsx('div', { className: 'hsw-past-foot', children: t('past.more') }, 'more')
        : null
    ]
  })
})

function PastSwarmsDrawer({ t, ctx, viewer, storedSession, onClose, onMutate, initialRepo = 'current', onOpenForked = null }) {
  const drawerRef = useRef(null)
  useModalFocusTrap(drawerRef, true, onClose)
  return jsxs('div', {
    className: 'hsw-past-overlay',
    role: 'dialog',
    'aria-modal': 'true',
    'aria-label': t('past.title'),
    onPointerDown: event => {
      if (event && event.target === event.currentTarget) onClose()
    },
    children: [
      jsxs('div', {
        ref: drawerRef,
        tabIndex: -1,
        className: 'hsw-past-drawer',
        children: [
          jsxs('div', {
            className: 'hsw-past-drawer-head',
            children: [
              jsx('span', { className: 'hsw-past-drawer-title', children: t('past.title') }, 't'),
              jsx('span', { className: 'hsw-past-drawer-hint', children: t('past.drawerHint') }, 'h'),
              jsx('button', {
                type: 'button',
                className: 'hsw-icon-btn',
                onClick: onClose,
                'aria-label': t('past.close'),
                title: t('past.close'),
                children: '✕'
              }, 'x')
            ]
          }, 'head'),
          jsx(PastSwarmsPanel, { t, ctx, viewer, storedSession, onMutate, initialRepo, onOpenForked }, 'body')
        ]
      }, 'drawer')
    ]
  })
}

// Composer-area entry point: a fresh chat has no room, so the cockpit band stays invisible and
// history has to be reachable from here instead.
function SwarmPastAction({ ctx }) {
  const t = usePluginI18n(ID)
  const session = useComposerSession() || {}
  const viewer = session.sessionId || ''
  const storedSession = session.storedSessionId || ''
  const swarmStatusMap = useSyncExternalStore($swarmStatus.subscribe, $swarmStatus.get, $swarmStatus.get)
  const activeEntry =
    (viewer && swarmStatusMap && swarmStatusMap[viewer]) ||
    (storedSession && swarmStatusMap && swarmStatusMap[storedSession]) ||
    null
  const hasRoom = Boolean(activeEntry && activeEntry.hasRoom)
  const hasOpenSwarm = Boolean(activeEntry && activeEntry.known && activeEntry.open)
  const [open, setOpen] = useState(false)
  if (!viewer || hasRoom || hasOpenSwarm) return null
  return jsxs('span', {
    className: 'hsw-past-action',
    children: [
      jsx('button', {
        type: 'button',
        className: 'hsw-composer-btn hsw-past-open',
        onClick: () => setOpen(true),
        title: t('past.openTitle'),
        'aria-label': t('past.openTitle'),
        'aria-haspopup': 'dialog',
        'aria-expanded': open,
        children: [
          jsx('span', { className: 'hsw-past-open-ico', 'aria-hidden': 'true', children: '↺' }, 'ico'),
          jsx('span', { children: t('past.open') }, 'lbl')
        ]
      }, 'btn'),
      open
        ? jsx(PastSwarmsDrawer, {
            t,
            ctx,
            viewer,
            storedSession,
            onClose: () => setOpen(false)
          }, 'drawer')
        : null
    ]
  })
}

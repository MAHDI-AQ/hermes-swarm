// ── the band (collapsed composer strip) ────────────────────────────────────

function Band({ t, data, telemetry, expanded, onToggle, offline }) {
  const counts = data.tree_counts || data.counts || {}
  const active = Number(counts.active) || 0
  const total = Number(counts.members) || 0
  const unread = Number((data.viewer || {}).unread) || 0
  const swarmInfo = data.root_swarm || data.swarm || {}
  const short = swarmInfo.short || ''
  const closed = Boolean((data.status || {}).closed)
  const scopeCancelled = isSwarmCancelled(data)
  const needsYou = !closed && Boolean((data.awaiting || {}).needs_you ?? (data.overview || {}).needs_you)
  const awaiting = closed ? 0 : Number((data.awaiting || {}).total) || 0
  const totals = (telemetry || {}).totals || {}
  const headSeq = Number(data.board_head_seq ?? data.head_seq) || 0
  const callsVal = Number(totals.tool_calls || totals.calls) || 0
  const tokVal = Number(totals.proc) || 0
  const cachePct = Math.round((Number(totals.cacheHitRate) || 0) * 100)
  const unreadOrigin = useZeroOrigin(unread)
  const awaitOrigin = useZeroOrigin(awaiting)
  const bandKey = swarmInfo.scope_id || short || 'room'
  const showTele = !closed && (headSeq > 0 || callsVal > 0 || tokVal > 0 || cachePct > 0)

  return jsxs('button', {
    type: 'button',
    className: 'hsw-band',
    'aria-expanded': expanded,
    'aria-controls': `hsw-panel-${short}`,
    'aria-label': t('band.label', short, active, total),
    onClick: onToggle,
    'data-state': expanded ? 'open' : 'closed',
    children: [
      jsx(
        StatusDot,
        {
          tone: closed ? (scopeCancelled ? 'warn' : 'muted') : needsYou ? 'warn' : active > 0 ? 'good' : 'muted',
          className: 'hsw-band-dot',
          'aria-hidden': 'true'
        },
        'dot'
      ),
      jsx('span', { className: 'hsw-band-title', children: t('band.title') }, 'title'),
      jsx('span', { className: 'hsw-mono hsw-band-room', children: short }, 'room'),
      closed
        ? jsx(
            'span',
            {
              className: cn('hsw-band-count', scopeCancelled && 'is-cancelled'),
              children: scopeCancelled ? t('band.cancelled') : t('band.closed')
            },
            'count'
          )
        : jsx(
            DualAbsorbMetric,
            {
              primary: active,
              secondary: total,
              format: (a, b) => {
                const ra = Math.round(a)
                const rb = Math.round(b)
                return ra > 0 ? t('band.active', ra, rb) : t('band.idle', rb)
              },
              tone: 'muted',
              primaryGainTone: 'activated',
              primaryDropTone: 'standby',
              secondaryGainTone: 'activated',
              secondaryDropTone: 'retiring',
              bidirectional: true,
              animate: !expanded,
              placement: 'above',
              metricKey: `band:${bandKey}:counts`,
              className: 'hsw-band-count'
            },
            'count'
          ),
      showTele
        ? jsxs(
            'span',
            {
              className: 'hsw-band-tele',
              children: [
                tokVal > 0
                  ? jsx(
                      AbsorbMetric,
                      {
                        rawValue: tokVal,
                        format: v => t('panel.tokensCompact', num(Math.round(v))),
                        deltaFormat: d => num(Math.round(d)),
                        tone: 'neutral',
                        gainTone: 'tokens',
                        animate: !expanded,
                        placement: 'above',
                        metricKey: `band:${bandKey}:tok`,
                        title: t('foot.tokensTitle'),
                        className: 'hsw-mono hsw-band-m hsw-band-m-tok'
                      },
                      'btok'
                    )
                  : null,
                callsVal > 0
                  ? jsx(
                      AbsorbMetric,
                      {
                        rawValue: callsVal,
                        format: v => t('panel.callsCompact', num(Math.round(v))),
                        deltaFormat: d => num(Math.round(d)),
                        tone: 'neutral',
                        gainTone: 'tools',
                        animate: !expanded,
                        placement: 'above',
                        metricKey: `band:${bandKey}:calls`,
                        title: t('panel.callsTitle'),
                        className: 'hsw-mono hsw-band-m hsw-band-m-calls'
                      },
                      'bcalls'
                    )
                  : null,
                headSeq > 0
                  ? jsx(
                      AbsorbMetric,
                      {
                        rawValue: headSeq,
                        format: v => `#${Math.round(v)}`,
                        deltaFormat: d => String(Math.round(d)),
                        tone: 'neutral',
                        gainTone: 'posts',
                        animate: !expanded,
                        placement: 'above',
                        metricKey: `band:${bandKey}:seq`,
                        title: t('foot.postsTitle'),
                        className: 'hsw-mono hsw-band-m hsw-band-m-posts'
                      },
                      'bseq'
                    )
                  : null,
                cachePct > 0
                  ? jsx(
                      AbsorbMetric,
                      {
                        rawValue: cachePct,
                        format: v => `${Math.round(v)}%`,
                        deltaFormat: d => `${Math.round(d)}%`,
                        tone: 'neutral',
                        gainTone: 'good',
                        dropTone: 'warn',
                        bidirectional: true,
                        animate: !expanded,
                        placement: 'above',
                        metricKey: `band:${bandKey}:cache`,
                        title: t('foot.cacheTitle'),
                        className: 'hsw-mono hsw-band-m hsw-band-m-cache'
                      },
                      'bcache'
                    )
                  : null
              ]
            },
            'tele'
          )
        : null,
      needsYou
        ? jsx(
            'span',
            {
              className: 'hsw-pill hsw-pill-wait',
              title: t('overview.needsYou'),
              children: `? ${t('overview.needsYouBadge')}`
            },
            'needs'
          )
        : null,
      unread > 0
        ? jsx(
            AbsorbMetric,
            {
              rawValue: unread,
              format: v => String(Math.round(v)),
              deltaFormat: d => String(Math.round(d)),
              tone: 'info',
              gainTone: 'posts',
              animate: !expanded,
              placement: 'above',
              animateFrom: unreadOrigin,
              metricKey: `band:${bandKey}:unread`,
              title: t('band.unread', unread),
              className: 'hsw-pill'
            },
            'unread'
          )
        : null,
      !needsYou && awaiting > 0
        ? jsx(
            AbsorbMetric,
            {
              rawValue: awaiting,
              format: v => `⏳ ${Math.round(v)}`,
              deltaFormat: d => String(Math.round(d)),
              tone: 'warn',
              gainTone: 'attention',
              animate: !expanded,
              placement: 'above',
              animateFrom: awaitOrigin,
              metricKey: `band:${bandKey}:await`,
              title: t('await', awaiting),
              className: 'hsw-pill hsw-pill-wait'
            },
            'await'
          )
        : null,
      offline ? jsx('span', { className: 'hsw-band-offline', children: t('band.offline') }, 'offline') : null,
      jsx('span', { className: 'hsw-band-caret', 'aria-hidden': 'true', children: expanded ? '⌄' : '⌃' }, 'caret')
    ]
  })
}

// ── panel chrome & scope selector ──────────────────────────────────────────

const Head = memo(function Head({ t, data, tab, onTab, onClose, onOpenPalette = null, onExportBundle = null }) {
  const counts = data.counts || {}
  const headerCounts = data.tree_counts || counts
  const closed = Boolean((data.status || {}).closed)
  const scopeCancelled = isSwarmCancelled(data)
  const overview = data.overview || {}
  const needsYou = !closed && Boolean((data.awaiting || {}).needs_you ?? overview.needs_you)
  const swarmInfo = data.root_swarm || data.swarm || {}
  const activeScope = data.active_scope || {}
  const goalTitle = overview.goal_title || splitGoalFallback(overview.goal).title
  const panelHeading = goalTitle || `${t('panel.title')} ${swarmInfo.short || ''}`.trim()
  const activeMembers = Number(headerCounts.active) || 0
  const fxMode = useFxMode()
  const isLite = fxMode === 'lite'

  const boardCnt = Number(counts.messages) || (data.messages || []).length || 0
  const membersCnt = Number(counts.members) || (data.members || []).length || 0
  const filesCnt = useMemo(() => {
    const f = data.files
    if (f && Number.isFinite(Number((f.counts || {}).all))) return Number(f.counts.all)
    if (f && Array.isArray(f.items)) return f.items.length
    if (f && Array.isArray(f.all)) return f.all.length
    return normalizeFilesData(data).all.length
  }, [data])
  const boardOrigin = useZeroOrigin(boardCnt)
  const membersOrigin = useZeroOrigin(membersCnt)
  const filesOrigin = useZeroOrigin(filesCnt)

  const tabCount = name => {
    if (name === 'board') return boardCnt
    if (name === 'members') return membersCnt
    if (name === 'files') return filesCnt
    return 0
  }

  return jsxs('header', {
    className: 'hsw-head-wrap',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-head',
          children: [
            jsx('span', { className: 'hsw-head-title', title: overview.goal || panelHeading, children: panelHeading }, 'title'),
            activeScope.scope_id && activeScope.scope_id !== 'all' && activeScope.label
              ? jsx('span', { className: 'hsw-head-scope', children: activeScope.label }, 'scope')
              : null,
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            jsxs(
              'span',
              {
                className: cn(
                  'hsw-live-badge',
                  closed ? (scopeCancelled ? 'is-cancelled' : 'is-closed') : activeMembers > 0 ? 'is-live' : 'is-idle'
                ),
                children: [
                  jsx('span', { className: 'hsw-live-dot', 'aria-hidden': 'true' }, 'dot'),
                  jsx(
                    'span',
                    {
                      className: 'hsw-live-label',
                      children: closed ? (scopeCancelled ? t('band.cancelled') : t('band.closed')) : t('panel.live')
                    },
                    'lbl'
                  )
                ]
              },
              'live'
            ),
            onOpenPalette
              ? jsxs(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-head-btn hsw-head-tool-btn',
                    onClick: onOpenPalette,
                    title: t('panel.paletteHint'),
                    'aria-label': t('panel.paletteHint'),
                    children: [
                      jsx('span', { className: 'hsw-head-tool-lbl', children: t('panel.paletteBtn') }, 'lbl'),
                      jsx('kbd', { className: 'hsw-kbd', children: '⌘K' }, 'kbd')
                    ]
                  },
                  'palette'
                )
              : null,
            onExportBundle
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-head-btn hsw-head-tool-btn hsw-export-btn',
                    onClick: onExportBundle,
                    title: t('panel.exportHint'),
                    'aria-label': t('panel.exportHint'),
                    children: t('panel.exportBtn')
                  },
                  'export'
                )
              : null,
            jsx(
              'button',
              {
                type: 'button',
                className: cn('hsw-fx-btn', !isLite && 'is-on'),
                onClick: () => setFxMode(isLite ? 'full' : 'lite'),
                'aria-pressed': !isLite,
                title: t('panel.fxTitle'),
                'aria-label': t('panel.fxTitle'),
                children: t(isLite ? 'panel.fxLite' : 'panel.fxFull')
              },
              'fx'
            ),
            jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-icon-btn',
                onClick: onClose,
                'aria-label': t('panel.close'),
                title: t('panel.close'),
                children: '✕'
              },
              'close'
            )
          ]
        },
        'top'
      ),
      jsx(
        'div',
        {
          className: 'hsw-tabs',
          role: 'tablist',
          'aria-label': t('panel.tabs'),
          children: TABS.map(name => {
            const cnt = tabCount(name)
            const origin = name === 'board' ? boardOrigin : name === 'members' ? membersOrigin : name === 'files' ? filesOrigin : null
            const dpVocab = (data && data.domain_pack && data.domain_pack.ui_vocabulary && typeof data.domain_pack.ui_vocabulary === 'object') ? data.domain_pack.ui_vocabulary : null
            const tabLabel = (dpVocab && typeof dpVocab[name] === 'string' && dpVocab[name].trim()) ? dpVocab[name].trim() : t(`tab.${name}`)
            return jsx(
              'button',
              {
                type: 'button',
                role: 'tab',
                'aria-selected': tab === name,
                className: cn('hsw-tab', tab === name && 'is-on', name === 'overview' && needsYou && 'has-alert'),
                onClick: () => onTab(name),
                children: [
                  jsx('span', { children: tabLabel }, 'lbl'),
                  name === 'overview' && needsYou
                    ? jsx('span', { className: 'hsw-tab-alert', children: '!' }, 'alert')
                    : cnt > 0
                      ? jsx(
                          AbsorbMetric,
                          {
                            rawValue: cnt,
                            format: v => num(Math.round(v)),
                            deltaFormat: d => num(Math.round(d)),
                            tone: 'muted',
                            gainTone: name === 'members' ? 'activated' : name === 'board' ? 'posts' : 'info',
                            placement: 'above',
                            animateFrom: origin,
                            metricKey: scopeMetricKey(data, `tab-${name}`),
                            className: 'hsw-tab-n'
                          },
                          'cnt'
                        )
                      : null
                ]
              },
              name
            )
          })
        },
        'tabs'
      )
    ]
  })
})

function Breadcrumbs({ t, data, onSelectScope }) {
  const activeScope = data.active_scope || {}
  const tree = data.scopes_tree || []
  if (tree.length <= 1) return null

  const treeCounts = data.tree_counts || data.counts || {}
  const isAll = activeScope.scope_id === 'all'
  const allTotal = Number(treeCounts.members ?? tree.reduce((acc, s) => acc + (Number(s.member_count) || 0), 0)) || 0

  return jsxs('nav', {
    className: 'hsw-breadcrumbs',
    'aria-label': t('scope.breadcrumbs'),
    children: [
      jsxs(
        'button',
        {
          type: 'button',
          className: cn('hsw-crumb', isAll && 'is-active'),
          'aria-current': isAll ? 'page' : undefined,
          onClick: () => onSelectScope('all'),
          children: [
            jsx('span', { className: 'hsw-crumb-lbl', children: t('scope.all') }, 'lbl'),
            jsx(
              AbsorbMetric,
              {
                rawValue: allTotal,
                format: v => `(${Math.round(v)})`,
                deltaFormat: d => Math.round(d),
                tone: 'muted',
                gainTone: 'activated',
                dropTone: 'retiring',
                bidirectional: true,
                placement: 'compact',
                metricKey: `${((data.root_swarm || data.swarm || {}).scope_id || 'room')}:crumb-all`,
                className: 'hsw-crumb-count'
              },
              'cnt'
            )
          ]
        },
        'all-btn'
      ),
      jsx('span', { className: 'hsw-crumb-sep', 'aria-hidden': 'true', children: '|' }, 'sep-all'),
      ...tree.map((s, idx) => {
        const isCurrent = activeScope.scope_id === s.scope_id
        const showIter = Number(s.max_attempts) > 1 || Number(s.attempt) > 1 || Number(s.depth) > 0
        const sActive = Number(s.active_count) || 0
        const sTotal = Number(s.member_count) || 0
        return jsxs(
          'span',
          {
            className: 'hsw-crumb-group',
            children: [
              idx > 0 ? jsx('span', { className: 'hsw-crumb-sep', 'aria-hidden': 'true', children: '▸' }, 'sep') : null,
              jsxs(
                'button',
                {
                  type: 'button',
                  className: cn('hsw-crumb', isCurrent && 'is-active'),
                  'aria-current': isCurrent ? 'page' : undefined,
                  onClick: () => onSelectScope(s.scope_id),
                  children: [
                    jsx('span', { className: 'hsw-crumb-lbl', children: s.label || s.scope_id }, 'lbl'),
                    jsx(
                      DualAbsorbMetric,
                      {
                        primary: sActive,
                        secondary: sTotal,
                        format: (a, b) => (Math.round(a) > 0 ? `(${Math.round(a)}/${Math.round(b)})` : `(${Math.round(b)})`),
                        tone: 'muted',
                        primaryGainTone: 'activated',
                        primaryDropTone: 'standby',
                        secondaryGainTone: 'activated',
                        secondaryDropTone: 'retiring',
                        bidirectional: true,
                        placement: 'compact',
                        metricKey: `crumb:${s.scope_id}`,
                        className: 'hsw-crumb-count'
                      },
                      'cnt'
                    ),
                    showIter
                      ? jsx(
                          'span',
                          {
                            className: 'hsw-crumb-iter',
                            children: t('scope.tryCount', Number(s.attempt) || 1, Number(s.max_attempts) || 1)
                          },
                          'iter'
                        )
                      : null
                  ]
                },
                'btn'
              )
            ]
          },
          s.scope_id
        )
      })
    ]
  })
}

const Foot = memo(function Foot({ t, data, telemetry, now = 0, lastSyncMs = 0 }) {
  const status = data.status || {}
  const totals = (telemetry || {}).totals || {}
  const counts = data.tree_counts || data.counts || {}
  const activeAgents = Number(counts.active) || 0
  const totalAgents = Number(counts.members) || 0
  const headSeq = Number(data.board_head_seq ?? data.head_seq) || 0
  const callsVal = Number(totals.tool_calls || totals.calls) || 0
  const tokVal = Number(totals.proc) || 0
  const costVal = Number(totals.cost_usd ?? totals.cost) || 0
  const hasCost = Boolean(money(costVal))
  const costZeroOrigin = useZeroOrigin(quantizeCents(costVal))
  const cachePct = Math.round((Number(totals.cacheHitRate) || 0) * 100)
  const scopeCancelled = isSwarmCancelled(data)
  const rawRunSt = String(status.run_status || 'empty').toLowerCase()
  const runSt =
    scopeCancelled && ['closed', 'done', 'idle', 'empty', ''].includes(rawRunSt)
      ? 'cancelled'
      : !status.closed && (rawRunSt === 'closed' || (Boolean(status.reopened) && rawRunSt === 'done'))
        ? activeAgents > 0
          ? 'running'
          : 'idle'
        : status.run_status || 'empty'

  return jsxs('footer', {
    className: 'hsw-foot',
    children: [
      jsx(
        DualAbsorbMetric,
        {
          primary: activeAgents,
          secondary: totalAgents,
          format: (a, b) => t('panel.counts', Math.round(a), Math.round(b)),
          tone: 'neutral',
          primaryGainTone: 'activated',
          primaryDropTone: 'standby',
          secondaryGainTone: 'activated',
          secondaryDropTone: 'retiring',
          bidirectional: true,
          placement: 'above',
          metricKey: scopeMetricKey(data, 'foot-counts'),
          title: t('panel.countsTitle')
        },
        'counts'
      ),
      jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }, 'sep-seq'),
      jsx(
        AbsorbMetric,
        {
          rawValue: headSeq,
          tone: 'neutral',
          gainTone: 'posts',
          format: v => t('foot.posts', Math.round(v)),
          deltaFormat: d => num(Math.round(d)),
          placement: 'above',
          metricKey: scopeMetricKey(data, 'foot-posts'),
          title: t('foot.postsTitle'),
          className: !headSeq ? 'is-zero' : ''
        },
        'posts'
      ),
      jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }, 'sep-calls'),
      jsx(
        AbsorbMetric,
        {
          rawValue: callsVal,
          tone: 'neutral',
          gainTone: 'tools',
          format: v => t('panel.calls', num(Math.round(v))),
          deltaFormat: d => num(Math.round(d)),
          placement: 'above',
          metricKey: scopeMetricKey(data, 'foot-calls'),
          title: t('panel.callsTitle'),
          className: !callsVal ? 'is-zero' : ''
        },
        'calls'
      ),
      jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }, 'sep-tok'),
      jsx(
        AbsorbMetric,
        {
          rawValue: tokVal,
          tone: 'neutral',
          gainTone: 'tokens',
          format: v => t('foot.tokens', num(Math.round(v))),
          deltaFormat: d => num(Math.round(d)),
          placement: 'above',
          metricKey: scopeMetricKey(data, 'foot-tok'),
          title: t('foot.tokensTitle'),
          className: !tokVal ? 'is-zero' : ''
        },
        'tok'
      ),
      hasCost ? jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: '·' }, 'sep-cost') : null,
      hasCost
        ? jsx(
            AbsorbMetric,
            {
              rawValue: costVal,
              quantize: quantizeCents,
              tone: 'warn',
              gainTone: 'tokens',
              format: c => money(c / 100) || '$0.00',
              deltaFormat: c => (c >= 1 ? `$${(c / 100).toFixed(2)}` : ''),
              animateFrom: costZeroOrigin,
              placement: 'above',
              metricKey: scopeMetricKey(data, 'foot-cost'),
              title: t('foot.costTitle')
            },
            'cost'
          )
        : null,
      jsx(
        AbsorbMetric,
        {
          rawValue: cachePct,
          tone: 'neutral',
          gainTone: 'good',
          dropTone: 'warn',
          bidirectional: true,
          format: v => t('foot.cache', Math.round(v)),
          deltaFormat: d => `${Math.round(d)}%`,
          placement: 'above',
          metricKey: scopeMetricKey(data, 'foot-cache'),
          title: t('foot.cacheTitle'),
          className: cn('hsw-foot-right hsw-foot-cache', !cachePct && 'is-zero')
        },
        'cache'
      ),
      jsx(
        StatusPulse,
        {
          runSt,
          label: statusLabel(t, runSt),
          title: t('foot.statusTitle')
        },
        'status'
      ),
      now > 0
        ? jsxs(
            'span',
            {
              className: 'hsw-foot-now-wrap',
              children: [
                jsx('span', { className: 'hsw-sep hsw-foot-sep-now', 'aria-hidden': 'true', children: ' · ' }, 'sep-now'),
                jsx('span', { className: 'hsw-foot-updated', children: t('foot.updated', now) }, 'updated')
              ]
            },
            'now'
          )
        : jsx(FootUpdated, { t, lastSyncMs }, 'now')
    ]
  })
})

// ── overview ──────────────────────────────────────────────────────────────

function deriveWorkstreamsFallback(data) {
  const overview = data.overview || {}
  if (Array.isArray(overview.workstreams) && overview.workstreams.length) {
    return overview.workstreams
  }
  const threads = overview.threads || []
  if (threads.length && threads.length <= 6) {
    return threads.map(th => ({
      id: String(th.id || th.title),
      title: String(th.title || th.id || ''),
      description: th.owner ? `@${th.owner}` : '',
      state: th.state || 'queued',
      done: Number(th.done) || (th.state === 'done' ? 1 : 0),
      total: Number(th.total) || 1,
      scope_id: th.scope_id || '',
      is_child_scope: Boolean(th.scope_id && th.scope_id !== (data.root_swarm || {}).id && th.total != null),
      step_ids: []
    }))
  }
  const steps = data.steps || []
  if (!steps.length) return []
  const done = steps.filter(s => String(s.status || s.state || '').toLowerCase() === 'done').length
  const cancelled = steps.filter(s => isCancelledState(s.status || s.state)).length
  const blocked = steps.some(s => ['failed', 'blocked', 'error'].includes(String(s.status || s.state || '').toLowerCase()))
  const active = steps.some(s => isWorkingState(s.status || s.state))
  const allStopped = !active && !blocked && cancelled > 0 && done + cancelled >= steps.length
  return [
    {
      id: 'all-work',
      title: 'Swarm workstream',
      description:
        cancelled > 0
          ? `${done} of ${steps.length} done · ${cancelled} stopped`
          : `${done} of ${steps.length} steps completed`,
      state: active ? 'active' : blocked ? 'blocked' : allStopped ? 'cancelled' : done === steps.length ? 'done' : 'queued',
      has_issues: blocked,
      issue_count: blocked ? steps.filter(s => ['failed', 'blocked', 'error'].includes(String(s.status || s.state || '').toLowerCase())).length : 0,
      done,
      cancelled,
      total: steps.length,
      scope_id: (data.active_scope || {}).scope_id || '',
      is_child_scope: false,
      step_ids: steps.map(s => s.id)
    }
  ]
}

function progressTone(state, done, total, cancelled = 0) {
  const s = String(state || '').toLowerCase()
  if (s === 'active' || s === 'working') return 'active'
  if (s === 'review') return 'review'
  if (s === 'blocked' || s === 'failed' || s === 'error') return 'bad'
  if (isCancelledState(s)) return 'cancelled'
  if (s === 'done' || (total > 0 && done >= total && cancelled <= 0)) return 'good'
  if (s === 'waiting_escalation') return 'warn'
  return 'muted'
}

function resolveWorkstreamDisplay(ws, done = 0, total = 0, cancelled = 0) {
  const rawMembers = Array.isArray(ws && ws.members) ? ws.members : []
  const workingMember = rawMembers.some(mm => !isRetiredMember(mm) && isWorkingState(mm.display_state || mm.state))
  const rawState = String((ws && ws.state) || '').toLowerCase()
  const effCancelled = Math.max(Number(cancelled) || 0, Number(ws && (ws.cancelled ?? ws.skipped)) || 0)
  const isWorking = workingMember || rawState === 'active' || rawState === 'working'
  const isCancelled =
    !isWorking &&
    (isCancelledState(rawState) ||
      (effCancelled > 0 && done < total && rawState !== 'blocked' && rawState !== 'failed' && rawState !== 'error' && rawState !== 'review'))
  const state = isWorking ? 'active' : isCancelled ? 'cancelled' : rawState || 'queued'
  const rawIssues = Number(ws && ws.issue_count) || 0
  const memberErr = rawMembers.some(mm => {
    const ms = String((mm && (mm.display_state || mm.state)) || '').toLowerCase()
    return ms === 'blocked' || ms === 'failed' || ms === 'error'
  })
  const staleIssue = rawState === 'blocked' || rawState === 'failed' || rawState === 'error'
  const hasIssues = Boolean((ws && ws.has_issues) || rawIssues > 0 || (isWorking && (staleIssue || memberErr)))
  const issueCount = rawIssues || (hasIssues ? 1 : 0)
  return {
    state,
    isWorking,
    isCancelled,
    hasIssues,
    issueCount,
    pTone: progressTone(state, done, total, effCancelled)
  }
}

function buildWorkstreamFilterIndex(data) {
  const list = deriveWorkstreamsFallback(data)
  const byId = new Map()
  const allMembers = (data && data.members) || []
  const byWsItem = list.map(ws => {
    const id = String(ws.id)
    const sessions = new Set()
    for (const s of ws.member_sessions || []) if (s) sessions.add(String(s))
    for (const mm of ws.members || []) if (mm && mm.session) sessions.add(String(mm.session))
    for (const m of allMembers) {
      if (!m || !m.session) continue
      const mWs = m.workstream_id ? String(m.workstream_id) : ''
      const mList = Array.isArray(m.workstream_ids) ? m.workstream_ids.map(String) : []
      if (mWs === id || mList.includes(id) || (ws.is_child_scope && ws.scope_id && m.scope_id === ws.scope_id)) {
        sessions.add(String(m.session))
      }
    }
    const wsCancelled = Number(ws.cancelled ?? ws.skipped) || 0
    const done = Number(ws.done_only ?? ws.done) || 0
    const rawTotal = Number(ws.total) || 0
    const total = wsCancelled > 0 ? Math.max(rawTotal, done + wsCancelled) : Number(ws.active_total ?? rawTotal) || 0
    const entry = {
      id,
      title: String(ws.title || id),
      scope_id: ws.scope_id || '',
      is_child_scope: Boolean(ws.is_child_scope),
      sessions,
      disp: resolveWorkstreamDisplay(ws, done, total, wsCancelled)
    }
    byId.set(id, entry)
    return entry
  })
  return { list: byWsItem, byId }
}

function matchesWorkstreamFilter(item, filterId, memberBySession, wsIndex, { isBoard = false } = {}) {
  if (!filterId || filterId === 'all' || !item) return true
  if (item.workstream_id && String(item.workstream_id) === filterId) return true
  if (Array.isArray(item.workstream_ids) && item.workstream_ids.some(x => String(x) === filterId)) return true
  const ws = wsIndex && wsIndex.byId ? wsIndex.byId.get(filterId) : null
  if (!ws) return true
  if (!isBoard) {
    if (item.session && ws.sessions.has(String(item.session))) return true
    if (ws.is_child_scope && ws.scope_id && item.scope_id === ws.scope_id) return true
    return false
  }
  const ss = item.sender_session ? String(item.sender_session) : ''
  const ts = item.to_session ? String(item.to_session) : ''
  if (ss && ws.sessions.has(ss)) return true
  if (ts && ws.sessions.has(ts)) return true
  if (ws.is_child_scope && ws.scope_id && item.scope_id === ws.scope_id) return true
  if (memberBySession) {
    const sm = ss ? memberBySession.get(ss) : null
    const tm = ts ? memberBySession.get(ts) : null
    if (sm && matchesWorkstreamFilter(sm, filterId, null, wsIndex)) return true
    if (tm && matchesWorkstreamFilter(tm, filterId, null, wsIndex)) return true
  }
  return false
}

const WorkstreamFilterBar = memo(function WorkstreamFilterBar({ t, wsIndex, value, onChange }) {
  if (!wsIndex || !Array.isArray(wsIndex.list) || !wsIndex.list.length || typeof onChange !== 'function') return null
  const activeId = value && wsIndex.byId.has(value) ? value : 'all'
  return jsxs('div', {
    className: 'hsw-ws-filter-bar',
    role: 'group',
    'aria-label': t('overview.threads'),
    children: [
      jsx(
        'button',
        {
          type: 'button',
          className: cn('hsw-filter-pill hsw-ws-filter-pill', activeId === 'all' && 'is-on'),
          'aria-pressed': activeId === 'all',
          'data-ws-filter': 'all',
          onClick: () => onChange('all'),
          children: t('feed.all')
        },
        'all'
      ),
      ...wsIndex.list.map(ws => {
        const isOn = activeId === ws.id
        return jsxs(
          'button',
          {
            type: 'button',
            className: cn('hsw-filter-pill hsw-ws-filter-pill', isOn && 'is-on'),
            'aria-pressed': isOn,
            'data-ws-filter': ws.id,
            title: ws.title,
            onClick: () => onChange(isOn ? 'all' : ws.id),
            children: [
              jsx(StateDot, { state: ws.disp.state }, 'dot'),
              jsx('span', { className: 'hsw-ws-filter-txt', children: ws.title }, 'txt')
            ]
          },
          ws.id
        )
      })
    ]
  })
})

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
  const [whisperDraft, setWhisperDraft] = useState('')
  const [whisperNote, setWhisperNote] = useState('')
  const isPodPaused = localPaused !== null ? localPaused : Boolean(podPaused)
  const podLabel = String(ws.title || ws.id || '').trim()
  const canSteerPod = Boolean(ctx && typeof ctx.rest === 'function' && podLabel)

  const togglePodPause = async e => {
    e.stopPropagation()
    if (!canSteerPod || podBusy) return
    const nextPaused = !isPodPaused
    setPodBusy(true)
    setLocalPaused(nextPaused)
    try {
      await ctx.rest('/say', {
        method: 'POST',
        body: {
          viewer,
          scope_id: scopeId,
          action: nextPaused ? 'pause_pod' : 'resume_pod',
          pod_label: podLabel
        }
      })
      if (typeof onMutate === 'function') onMutate()
    } catch {
      setLocalPaused(!nextPaused)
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
      await ctx.rest('/say', {
        method: 'POST',
        body: {
          viewer,
          scope_id: scopeId,
          action: 'steer_pod',
          pod_label: podLabel,
          message: msg
        }
      })
      setWhisperDraft('')
      setWhisperOpen(false)
      setWhisperNote(t('v20.podWhisperSent'))
      if (typeof onMutate === 'function') onMutate()
    } catch {
      setWhisperNote(t('v20.actionFailed'))
    } finally {
      setPodBusy(false)
    }
  }
  const wsCancelled = Number(ws.cancelled ?? ws.skipped) || 0
  const done = Number(ws.done_only ?? ws.done) || 0
  const rawTotal = Number(ws.total) || 0
  const total = wsCancelled > 0 ? Math.max(rawTotal, done + wsCancelled) : Number(ws.active_total ?? rawTotal) || 0
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0
  const wsDisp = resolveWorkstreamDisplay(ws, done, total, wsCancelled)
  const pTone = wsDisp.pTone
  const wsMembers = Array.isArray(ws.members) ? ws.members : []
  const isLive = wsDisp.isWorking
  let memCalls = 0
  let memTok = 0
  if (telFor) {
    for (const mm of wsMembers) {
      const mt = (mm.session && telFor[mm.session]) || null
      if (!mt) continue
      memCalls += Number(mt.tool_calls || mt.calls) || 0
      memTok += Number(mt.tokens || mt.proc) || 0
    }
  }
  const tele = ws.telemetry || {}
  const calls = Math.max(Number(tele.tool_calls || tele.calls) || 0, memCalls)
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
            jsx(StateDot, { state: wsDisp.state }, 'dot'),
            jsx('span', { className: 'hsw-ws-title', children: ws.title }, 'title'),
            jsx('span', { className: cn('hsw-ws-state', `is-${pTone}`), children: stateWord(t, { state: wsDisp.state }) }, 'st'),
            wsCancelled > 0
              ? jsx('span', { className: 'hsw-stopped-pill hsw-mono', children: t('overview.stoppedTag', wsCancelled) }, 'stp')
              : null,
            wsDisp.isWorking && wsDisp.hasIssues
              ? jsx('span', { className: 'hsw-issue-pill', children: t('overview.issueCount', wsDisp.issueCount) }, 'iss')
              : null,
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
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
            ),
            canSteerPod
              ? jsx(
                  'span',
                  {
                    role: 'button',
                    tabIndex: 0,
                    className: cn('hsw-ws-steer-btn', isPodPaused && 'is-paused'),
                    'aria-disabled': podBusy,
                    onClick: togglePodPause,
                    onKeyDown: e => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        togglePodPause(e)
                      }
                    },
                    children: isPodPaused ? t('v20.resumePod') : t('v20.pausePod')
                  },
                  'pod-pause'
                )
              : null,
            canSteerPod
              ? jsx(
                  'span',
                  {
                    role: 'button',
                    tabIndex: 0,
                    className: cn('hsw-ws-steer-btn', whisperOpen && 'is-on'),
                    'aria-disabled': podBusy,
                    onClick: e => {
                      e.stopPropagation()
                      setWhisperOpen(v => !v)
                      setWhisperNote('')
                    },
                    onKeyDown: e => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.stopPropagation()
                        e.preventDefault()
                        setWhisperOpen(v => !v)
                        setWhisperNote('')
                      }
                    },
                    children: t('v20.whisperPod')
                  },
                  'pod-whisp'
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
                  const chipTone = wsChipTone(mm)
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
                        jsx('span', { children: `@${chipName}` }, 'n')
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
                      if (e.key === 'Enter') sendPodWhisper(e)
                    }
                  },
                  'in'
                ),
                jsx(
                  'span',
                  {
                    role: 'button',
                    tabIndex: 0,
                    className: 'hsw-ws-steer-btn is-on',
                    'aria-disabled': podBusy || !whisperDraft.trim(),
                    onClick: sendPodWhisper,
                    onKeyDown: e => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        sendPodWhisper(e)
                      }
                    },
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
        : ws.description
          ? jsx('div', { className: 'hsw-ws-desc', children: ws.description }, 'desc')
          : null
    ]
  })
})

const TeamCard = memo(function TeamCard({ t, tm, tel, compact = false, onSelectMember }) {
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
  const callsCount = Number(mTel.tool_calls || mTel.calls) || 0
  const tokCount = Number(mTel.tokens || mTel.proc) || 0
  const lastSeq = Number(tm.last_seq) || 0
  const callsOrigin = useZeroOrigin(callsCount)
  const tokOrigin = useZeroOrigin(tokCount)
  const seqOrigin = useZeroOrigin(lastSeq)
  const badges = Array.isArray(tm.badges) ? tm.badges : []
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
                  !isStandby && !retired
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
                          className: 'hsw-mono hsw-dim'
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
    kind: item.kind || item.type || (isRasterImageAttachment(item) ? 'image' : 'file')
  }))
  const images = (serverFiles && Array.isArray(serverFiles.images) ? serverFiles.images : null) || all.filter(isRasterImageAttachment)
  const checks = (serverFiles && Array.isArray(serverFiles.checks) ? serverFiles.checks : null) || all.filter(it => !isRasterImageAttachment(it) && isCheckFileEntry(it))
  const notes = (serverFiles && Array.isArray(serverFiles.notes) ? serverFiles.notes : null) || all.filter(it => !isRasterImageAttachment(it) && !isCheckFileEntry(it) && isNoteFileEntry(it))
  const rawDiffs = (serverFiles && Array.isArray(serverFiles.diffs) ? serverFiles.diffs : null) || all.filter(it => !isRasterImageAttachment(it) && !isCheckFileEntry(it) && !isNoteFileEntry(it))
  const diffs = serverFiles && Array.isArray(serverFiles.notes) ? rawDiffs : rawDiffs.filter(it => !isNoteFileEntry(it))
  const locks = (serverFiles && Array.isArray(serverFiles.locks) ? serverFiles.locks : null) || (claimsSummary.active || d.claims || [])
  return { all, images, diffs, notes, checks, locks }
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
                  const checkDisp = isCheckRow ? humanizeCheckDisplay(item, t) : null
                  const headTitle = isCheckRow ? checkDisp.title : cleanUiText(item.title || item.key || item.name || '')
                  const rawVal = isCheckRow
                    ? checkDisp.detail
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
                                      children: `#${seq}`
                                    },
                                    'seq'
                                  )
                                : null,
                              item.kind
                                ? jsx('span', { className: 'hsw-chip', children: friendlyArtifactType(t, item.kind) }, 'kd')
                                : null,
                              isVerified
                                ? jsx('span', { className: 'hsw-chip is-kind-verdict', 'aria-label': 'Verified', children: '✓' }, 'ver')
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
                              showTitle ? jsx('strong', { className: cn('hsw-bb-title', isCheckRow && 'hsw-mono'), children: headTitle }, 'ttl') : null,
                              body ? jsx('span', { className: 'hsw-bb-text', children: body }, 'txt') : null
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
    try {
      await ctx.rest('/campaign/control', {
        method: 'POST',
        body: { viewer, scope_id: scopeId || '', campaign_id: campId, action }
      })
      if (typeof onMutate === 'function') onMutate()
    } catch {
      /* ignore transient error */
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
  const pctBudget = budget && Number(budget.pct) >= 0 ? Math.min(100, Math.round(Number(budget.pct))) : budgetState === 'freeze_100' ? 100 : budgetState === 'warn_80' ? 80 : 0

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
              ? jsx('span', { className: 'hsw-mono hsw-dim', children: `E${curEpoch}/${maxEpochs}` }, 'epc')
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
                const tip = slot.ep && slot.ep.summary ? `E${slot.num}: ${cleanUiText(slot.ep.summary)}` : `Epoch ${slot.num} (${slot.st})`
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
                          children: `E${slot.num} ${glyph}`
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
      budget
        ? jsxs(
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
                                      jsx('span', { className: 'hsw-mono', children: `E${ep.epoch_num ?? '?'}` }, 'n'),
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
  onMutate = null
}) {
  const [auditLive, setAuditLive] = useState(null)
  const [auditBusy, setAuditBusy] = useState(false)
  const [resolvedMap, setResolvedMap] = useState({})
  const [resolvingId, setResolvingId] = useState(null)

  const pack = data && data.domain_pack && typeof data.domain_pack === 'object' && data.domain_pack.label ? data.domain_pack : null
  const auditBase = data && data.audit_chain_status && typeof data.audit_chain_status === 'object' ? data.audit_chain_status : null
  const audit = auditLive || auditBase
  const mergeQ = Array.isArray(data && data.merge_queue) ? data.merge_queue : []
  const raceGroups = Array.isArray(data && data.race_groups) ? data.race_groups : []
  const approvals = Array.isArray(data && data.pending_approvals) ? data.pending_approvals : []

  if (!pack && !audit && !mergeQ.length && !raceGroups.length && !approvals.length) return null

  const verifyAuditNow = async () => {
    if (!ctx || typeof ctx.rest !== 'function' || auditBusy) return
    setAuditBusy(true)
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
      }
    } catch {
      /* isolate transient error */
    } finally {
      setAuditBusy(false)
    }
  }

  const resolveApproval = async (id, action) => {
    if (!ctx || typeof ctx.rest !== 'function' || resolvingId === id) return
    setResolvingId(id)
    try {
      await ctx.rest('/approvals/resolve', {
        method: 'POST',
        body: { viewer, scope_id: scopeId || '', id, action }
      })
      setResolvedMap(prev => ({ ...prev, [id]: action }))
      if (typeof onMutate === 'function') onMutate()
    } catch {
      /* isolate transient error */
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
      pack || audit || mergeQ.length || raceGroups.length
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
      approvals.length > 0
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
                                    ? jsx('span', { className: 'hsw-chip hsw-mono', children: `E${item.epoch_num}` }, 'ep')
                                    : null,
                                  shaShort ? jsx('span', { className: 'hsw-mono hsw-dim', children: shaShort }, 'sh') : null,
                                  item.reason ? jsx('span', { className: 'hsw-muted hsw-ellipsis', children: cleanUiText(item.reason) }, 'rs') : null
                                ]
                              },
                              'inf'
                            ),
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
                                  )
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
  const [goalExpanded, setGoalExpanded] = useState(false)
  const [escHandled, setEscHandled] = useState({})
  const [escReplySeq, setEscReplySeq] = useState(null)
  const [escReplyDraft, setEscReplyDraft] = useState('')
  const [escSending, setEscSending] = useState(null)
  const [ovCompletedOpen, setOvCompletedOpen] = useState(null)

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
  const humanEscalations = useMemo(() => {
    if (isClosed) return []
    const explicit = Array.isArray(awaiting.human_escalations) ? awaiting.human_escalations : []
    if (explicit.length) return explicit.slice(-2).reverse()
    return (awaiting.escalations_resolved || [])
      .filter(e => e.audience === 'human' && !e.resolved)
      .slice(-2)
      .reverse()
  }, [isClosed, awaiting.human_escalations, awaiting.escalations_resolved])
  const internalEscalations = useMemo(() => {
    if (isClosed) return []
    return Array.isArray(awaiting.internal_escalations) ? awaiting.internal_escalations.slice(-3).reverse() : []
  }, [isClosed, awaiting.internal_escalations])
  const workstreams = useMemo(() => deriveWorkstreamsFallback(data), [data])
  const steps = data.steps || []
  const claims = (overview.claims_summary && overview.claims_summary.active) || data.claims || []
  const telFor = useMemo(() => {
    const map = {}
    for (const entry of (telemetry || {}).members || []) if (entry && entry.session) map[entry.session] = entry.telemetry || {}
    return map
  }, [telemetry])

  const teamPreview = useMemo(() => {
    if (Array.isArray(overview.team_preview) && overview.team_preview.length) return overview.team_preview
    const members = data.members || []
    if (!members.length) return []
    const preferred = members.filter(m =>
      ['coordinator', 'lead', 'primary', 'architect'].includes(normalizeAvatarRole(m.avatar_role, m.role_profile, m.name))
    )
    return (preferred.length ? preferred : members).slice(0, 3)
  }, [overview.team_preview, data.members])

  const { uiPrefs } = useContext(PaneContext)
  const collapseThreshold = Math.max(1, Number((uiPrefs && uiPrefs.collapse_completed_threshold) || 8) || 8)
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
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: esc.scope_id || (data.active_scope && data.active_scope.id) || (scopeId === 'all' ? '' : scopeId) || '',
          action,
          reply_to_seq: esc.seq
        })
      })
      if (out && out.ok) {
        setEscHandled(prev => ({ ...prev, [esc.seq]: statusTag }))
        if (onMutate) onMutate()
      }
    } finally {
      setEscSending(null)
    }
  }

  const submitEscalationDecision = async (esc, bodyText, statusTag) => {
    const body = String(bodyText || '').trim()
    if (!body || !ctx || typeof ctx.rest !== 'function' || !viewer || escSending === esc.seq) return
    setEscSending(esc.seq)
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: esc.scope_id || (data.active_scope && data.active_scope.id) || (scopeId === 'all' ? '' : scopeId) || '',
          to: esc.sender_session || esc.sender_label || 'coordinator',
          action: 'say',
          wake: true,
          kind: 'steer',
          reply_to_seq: esc.seq,
          body
        })
      })
      if (out && out.ok) {
        setEscHandled(prev => ({ ...prev, [esc.seq]: statusTag }))
        if (escReplySeq === esc.seq) {
          setEscReplySeq(null)
          setEscReplyDraft('')
        }
        if (onMutate) onMutate()
      }
    } finally {
      setEscSending(null)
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

  return jsxs('div', {
    className: 'hsw-rows hsw-overview',
    children: [
      jsx(MissionPhaseHud, { t, data }, 'mission-hud'),
      jsx(GovernanceAndDomainStrip, { t, ctx, viewer, scopeId, data, onMutate }, 'gov-v19'),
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
                                                  jsx('span', { className: 'hsw-mono', children: `#${esc.seq}` }, 'seq'),
                                                  jsx('span', { children: `@${esc.sender_label || t('common.assistant')}` }, 'snd'),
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
                                                      jsx(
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
                                                      ),
                                                      jsx(
                                                        'button',
                                                        {
                                                          type: 'button',
                                                          className: cn('hsw-esc-btn', replyOpen && 'is-open', handled === 'replied' && 'is-done'),
                                                          disabled: Boolean(handled || sending),
                                                          onClick: () => {
                                                            setEscReplySeq(cur => (cur === esc.seq ? null : esc.seq))
                                                            setEscReplyDraft('')
                                                          },
                                                          children: handled === 'replied' ? t('overview.replied') : t('feed.reply')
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
                                                              className: cn('hsw-esc-btn is-cancel', handled === 'cancelled' && 'is-done'),
                                                              disabled: Boolean(handled || sending),
                                                              onClick: () => submitWatchdogAction(esc, 'cancel_scope', 'cancelled'),
                                                              children: handled === 'cancelled' ? t('overview.cancelled') : t('overview.cancelSwarm')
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
                                                    type: 'text',
                                                    className: 'hsw-say-input',
                                                    value: escReplyDraft,
                                                    placeholder: t('overview.replyPlaceholder', esc.seq),
                                                    'aria-label': t('overview.replyPlaceholder', esc.seq),
                                                    onChange: ev => setEscReplyDraft(ev.target.value),
                                                    onKeyDown: ev => {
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
                                        : null
                                    ]
                                  },
                                  String(esc.seq)
                                )
                              })
                            },
                            'list'
                          )
                        : jsx('span', { className: 'hsw-muted', children: t('overview.needsYouHint') }, 'hint')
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
                        jsx('span', { className: 'hsw-mono hsw-muted', children: `· ${t('feed.postTag', esc.seq)}` }, 'seq')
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
                          format: (d, tot) =>
                            cancelledTasks > 0
                              ? t('overview.tasksDoneStopped', Math.round(d), Math.round(tot), cancelledTasks)
                              : t('overview.tasksDone', Math.round(d), Math.round(tot)),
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
                          ...steps.map(s => {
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
                              String(s.id || s.step_id)
                            )
                          }),
                          claims.length > 0
                            ? jsxs(
                                'div',
                                {
                                  className: 'hsw-locks-strip',
                                  children: [
                                    jsx('span', { className: 'hsw-section-label-inline', children: t('overview.locksBadge', claims.length) }, 'lbl'),
                                    ...claims.map(c => {
                                      const rawItem = String(c.item || c.path || '')
                                      const dispItem = c.display_path || shortPath(rawItem)
                                      return jsxs(
                                        'span',
                                        {
                                          className: 'hsw-lock-pill',
                                          title: rawItem || dispItem,
                                          children: [
                                            jsx('span', { 'aria-hidden': 'true', children: '🔒' }, 'ico'),
                                            jsx('span', { className: 'hsw-mono', children: dispItem }, 'it'),
                                            c.holder_label ? jsx('span', { className: 'hsw-muted', children: `@${c.holder_label}` }, 'hl') : null
                                          ]
                                        },
                                        String(c.item || dispItem)
                                      )
                                    })
                                  ]
                                },
                                'locks'
                              )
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

      workstreams.length
        ? jsxs(
            'section',
            {
              className: 'hsw-section',
              children: [
                jsx('div', { className: 'hsw-section-label', children: t('overview.threads') }, 'lbl'),
                jsx(
                  'div',
                  {
                    className: 'hsw-ws-grid',
                    children: workstreams.map(ws =>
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
                            data.paused_pods.includes(String(ws.title || ws.id || '').trim()),
                          onMutate
                        },
                        String(ws.id)
                      )
                    )
                  },
                  'grid'
                )
              ]
            },
            'threads'
          )
        : null,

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

      teamPreview.length
        ? jsxs(
            'section',
            {
              className: 'hsw-section',
              children: [
                jsx('div', { className: 'hsw-section-label', children: t('overview.team') }, 'lbl'),
                totalSwarmMembers <= collapseThreshold || teamGrouped.settled.length === 0
                  ? jsx(
                      'div',
                      {
                        className: cn('hsw-team-grid', `is-${ovTeamDensity}`),
                        'data-mc-mode': ovTeamDensity,
                        children: teamPreview.map(tm =>
                          ovTeamDensity === 'matrix'
                            ? jsx(
                                MemberMatrixCell,
                                { t, m: tm, tel: telFor[tm.session], active: false, onSelect: mem => mem.session && onSelectMember(mem.session) },
                                String(tm.session || tm.name || tm.role || 'Coordinator')
                              )
                            : jsx(
                                TeamCard,
                                { t, tm, tel: telFor[tm.session], compact: ovTeamDensity === 'tiles', onSelectMember },
                                String(tm.session || tm.name || tm.role || 'Coordinator')
                              )
                        )
                      },
                      'grid'
                    )
                  : [
                      teamGrouped.active.length
                        ? jsx(
                            'div',
                            {
                              className: cn('hsw-team-grid', `is-${ovTeamDensity}`),
                              'data-mc-mode': ovTeamDensity,
                              children: teamGrouped.active.map(tm =>
                                ovTeamDensity === 'matrix'
                                  ? jsx(
                                      MemberMatrixCell,
                                      { t, m: tm, tel: telFor[tm.session], active: false, onSelect: mem => mem.session && onSelectMember(mem.session) },
                                      String(tm.session || tm.name || tm.role || 'Coordinator')
                                    )
                                  : jsx(
                                      TeamCard,
                                      { t, tm, tel: telFor[tm.session], compact: ovTeamDensity === 'tiles', onSelectMember },
                                      String(tm.session || tm.name || tm.role || 'Coordinator')
                                    )
                              )
                            },
                            'grid-act'
                          )
                        : null,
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
                              children: teamGrouped.settled.map(tm =>
                                jsx(
                                  TeamCard,
                                  { t, tm, tel: telFor[tm.session], compact: teamGrouped.settled.length >= 9, onSelectMember },
                                  String(tm.session || tm.name || tm.role || 'Coordinator')
                                )
                              )
                            },
                            'grid-done'
                          )
                        : null
                    ]
              ]
            },
            'team'
          )
        : null
    ]
  })
})


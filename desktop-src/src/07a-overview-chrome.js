// ── Wave 28.9B: CriticalSteps speedup telemetry badge ──────────────────────

function topologyTelemetry(data) {
  const graph = (data && data.graph) || {}
  const tl = (graph && graph.timeline) || {}
  const overview = (data && data.overview) || {}
  const metrics = (data && data.scope_metrics) || overview.scope_metrics || {}
  const ct = graph.critical_telemetry || tl.critical_telemetry || {}
  const scope = (data && data.active_scope) || {}
  const loop = (scope && scope.loop_spec) || {}
  const rawMode =
    loop.selected_topology ||
    loop.topology ||
    loop.orchestration_mode ||
    graph.topology ||
    tl.mode ||
    ct.mode ||
    metrics.topology ||
    (data && data.topology) ||
    ''
  const mode = modeText(rawMode)
  const numPick = (...vals) => {
    for (const v of vals) {
      if (v === undefined || v === null || v === '') continue
      const n = Number(v)
      if (Number.isFinite(n)) return n
    }
    return null
  }
  const criticalSteps = numPick(
    tl.critical_steps,
    ct.critical_steps,
    graph.critical_steps,
    metrics.critical_steps,
    data && data.critical_steps
  )
  const totalSteps = numPick(
    tl.total_steps,
    ct.total_steps,
    graph.total_steps,
    metrics.total_steps,
    data && data.total_steps
  )
  const speedup = numPick(
    tl.parallel_speedup_factor,
    ct.parallel_speedup_factor,
    graph.parallel_speedup_factor,
    metrics.parallel_speedup_factor,
    data && data.parallel_speedup_factor
  )
  const visible = Boolean(mode) || criticalSteps !== null || totalSteps !== null || speedup !== null
  return { mode, criticalSteps, totalSteps, speedup, visible }
}

function modeText(raw) {
  const s = String(raw || '').trim()
  if (!s || s.toLowerCase() === 'auto') return ''
  return s
}

function fmtTeleMetric(v) {
  if (v === null || v === undefined) return ''
  const n = Number(v)
  if (!Number.isFinite(n)) return String(v)
  return Math.abs(n - Math.round(n)) < 1e-9 ? String(Math.round(n)) : String(Math.round(n * 100) / 100)
}

// (TopologyTelemetryBadge removed in Iteration 2B — unused vanity telemetry)

// ── the band (collapsed composer strip) ────────────────────────────────────

//: Panel densities a seat profile can ask for (``profile.ui.surface``, plan 3.1).
const SWARM_SURFACES = [
  'status',
  'inbox_board',
  'board',
  'workstreams',
  'cockpit',
  'divisions',
  'enterprise',
  'federated',
  'corporation',
  'portfolio'
]

/**
 * The UI surface this room asked for, so panel density follows the seat profile.
 *
 * Sources, in order: the scope's recorded elastic decision (``active_scope.loop_spec``,
 * written by ``hive_scope(action='launch')``), an additive board ``profile`` slice, then
 * ``ui_prefs``. Unknown or absent -> ``cockpit`` (the full five-tab mission control), so an
 * older gateway never loses the cockpit.
 */
function swarmSurface(data) {
  const scope = (data && data.active_scope) || {}
  const loop =
    scope.loop_spec && typeof scope.loop_spec === 'object'
      ? scope.loop_spec
      : data && data.loop_spec && typeof data.loop_spec === 'object'
        ? data.loop_spec
        : {}
  const prof = data && data.profile && typeof data.profile === 'object' ? data.profile : {}
  const profUi = prof.ui && typeof prof.ui === 'object' ? prof.ui : {}
  const prefs = data && data.ui_prefs && typeof data.ui_prefs === 'object' ? data.ui_prefs : {}
  const raw = String(loop.ui_surface || profUi.surface || prefs.surface || '')
    .trim()
    .toLowerCase()
  return SWARM_SURFACES.includes(raw) ? raw : 'cockpit'
}

/** Pocket/status swarms render the compact pill; everything else the full band. */
function isStatusSurface(data) {
  return swarmSurface(data) === 'status'
}

function statusPillAvatars(data) {
  const members = Array.isArray(data && data.members) ? data.members : []
  const usable = members.filter(m => m && (m.name || m.role))
  const live = usable.filter(m => ['active', 'spawning', 'waiting'].includes(String(m.state || '')))
  const rest = usable.filter(m => !live.includes(m))
  return [...live, ...rest].slice(0, 3)
}

function statusPillDiff(data) {
  const fileCounts = (data && data.files && data.files.counts) || {}
  const diffs = Number(fileCounts.diffs) || 0
  const checks = Number(fileCounts.checks) || 0
  const claims = Array.isArray(data && data.claims)
    ? data.claims.length
    : Number((((data && data.overview) || {}).claims_summary || {}).active?.length) || 0
  return { diffs, checks, claims }
}

/**
 * Compact three-avatar pill for ``profile.ui.surface: status`` (P3 pocket).
 *
 * A flat pocket swarm does not get a five-tab cockpit by default: it gets a one-line pill
 * with who is live, a live diff/check summary, and an explicit *Expand mission control*
 * toggle that opens the full view. The band is a div (not a button) so the toggle is a real,
 * separately focusable button.
 */
function StatusPillBand({ t, data, expanded, onToggle }) {
  const swarmInfo = data.root_swarm || data.swarm || {}
  const fullId = String(swarmInfo.id || swarmInfo.scope_id || swarmInfo.short || '').trim()
  const short = fullId || swarmInfo.short || ''
  const counts = data.tree_counts || data.counts || {}
  const active = Number(counts.active) || 0
  const total = Number(counts.members) || 0
  const closed = Boolean((data.status || {}).closed)
  const scopeCancelled = isSwarmCancelled(data)
  const needsYou = !closed && Boolean((data.awaiting || {}).needs_you ?? (data.overview || {}).needs_you)
  const avatars = statusPillAvatars(data)
  const overflow = Math.max(0, total - avatars.length)
  const diff = statusPillDiff(data)
  const scope = data.active_scope || {}
  const profileName = String(
    (scope.loop_spec && scope.loop_spec.profile) || (data.profile && data.profile.profile) || ''
  ).trim()
  return jsxs('div', {
    className: 'hsw-status-pill',
    'data-hsw-density': 'status',
    'data-hsw-surface': 'status',
    'data-hsw-profile': profileName,
    role: 'group',
    'aria-label': t('band.pillLabel', short, active, total),
    children: [
      jsx(
        StatusDot,
        {
          tone: closed ? 'muted' : needsYou ? 'warn' : active > 0 ? 'good' : 'muted',
          className: 'hsw-band-dot',
          'aria-hidden': 'true'
        },
        'dot'
      ),
      jsx('span', { className: 'hsw-mono hsw-band-room', children: short }, 'room'),
      jsx(
        'span',
        {
          className: 'hsw-status-avatars',
          'data-avatar-count': String(avatars.length),
          title: t('band.statusAvatars', avatars.length, total),
          children: [
            ...avatars.map((m, i) => {
              const label = String(m.name || m.role || '').trim()
              return jsx(
                'span',
                {
                  className: 'hsw-status-avatar',
                  'data-role': String(m.avatar_role || m.role_profile || m.role || ''),
                  title: label,
                  children: (label[0] || '·').toUpperCase()
                },
                `av-${i}-${label}`
              )
            }),
            overflow > 0
              ? jsx('span', { className: 'hsw-status-avatar is-more', children: `+${overflow}` }, 'more')
              : null
          ]
        },
        'avatars'
      ),
      jsx(
        'span',
        {
          className: 'hsw-status-diff hsw-mono',
          'data-diff-summary': `${diff.diffs}/${diff.checks}/${diff.claims}`,
          title: t('band.statusDiffTitle', diff.diffs, diff.checks, diff.claims),
          children: t('band.statusDiff', diff.diffs, diff.checks)
        },
        'diff'
      ),
      closed
        ? jsx(
            'span',
            {
              className: cn('hsw-band-count', scopeCancelled && 'is-cancelled'),
              'data-hsw-cancelled': scopeCancelled ? '1' : '0',
              children: scopeCancelled ? t('band.cancelled') : t('band.closed')
            },
            scopeCancelled ? 'cancelled' : 'closed'
          )
        : needsYou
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
      jsx(
        'button',
        {
          type: 'button',
          className: 'hsw-pill hsw-status-expand',
          'aria-expanded': expanded,
          'aria-controls': `hsw-panel-${short}`,
          'data-hsw-expand': 'mission-control',
          onClick: onToggle,
          children: expanded ? t('band.collapse') : t('band.expand')
        },
        'expand'
      )
    ]
  })
}

function Band({ t, data, telemetry, expanded, onToggle, offline }) {
  const transportMode = useSyncExternalStore($transport.subscribe, $transport.get, $transport.get)
  const channel = transportMode
  const skew = stateVersionSkew(data)
  const counts = data.tree_counts || data.counts || {}
  const active = Number(counts.active) || 0
  const total = Number(counts.members) || 0
  const unread = Number((data.viewer || {}).unread) || 0
  const swarmInfo = data.root_swarm || data.swarm || {}
  const short = String(swarmInfo.id || swarmInfo.scope_id || swarmInfo.short || '').trim()
  const closed = Boolean((data.status || {}).closed)
  const scopeCancelled = isSwarmCancelled(data)
  const needsYou = !closed && Boolean((data.awaiting || {}).needs_you ?? (data.overview || {}).needs_you)
  const awaiting = closed ? 0 : Number((data.awaiting || {}).total) || 0
  const totals = (telemetry || {}).totals || {}
  const headSeq = Number(data.board_head_seq ?? data.head_seq) || 0
  const callsVal = memberStepsCount(totals)
  const toolCallsVal = memberToolCallsCount(totals)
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
      offline || channel !== 'live'
        ? jsx(
            'span',
            {
              className: cn('hsw-band-transport', `is-${channel}`),
              'data-transport': channel,
              title: t(`transport.${channel}Title`),
              children: t(`transport.${channel}`)
            },
            'transport'
          )
        : jsx(
            'span',
            {
              'data-transport': channel,
              title: t(`transport.${channel}Title`),
              'aria-hidden': 'true'
            },
            'transport-tip'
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
                        title: toolCallsVal > 0 && toolCallsVal !== callsVal ? `${t('panel.callsTitle')} · ${num(toolCallsVal)} tools` : t('panel.callsTitle'),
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
      skew
        ? jsx(
            'span',
            {
              className: 'hsw-band-skew',
              'data-version-skew': String(skew.api),
              title: t('notice.versionBandTitle', `v${skew.api}`, `v${skew.expected}`),
              children: t('notice.versionPill', `v${skew.api}`, `v${skew.expected}`)
            },
            'skew'
          )
        : null,
      jsx('span', { className: 'hsw-band-caret', 'aria-hidden': 'true', children: expanded ? '⌄' : '⌃' }, 'caret')
    ]
  })
}

/**
 * Always-visible first-load surface. When `/state` has no payload yet the cockpit used to render
 * 0 bytes: a slow gateway looked identical to a broken one and a 503 gave the user nothing to act
 * on. This keeps a one-line chip in the composer band with the real error text and a Retry.
 */
function SwarmBandStandby({ t, expanded = false, loading = false, error = '', transport = 'poll', onRetry = null, onToggle = null, dir = 'ltr', locale = 'en' }) {
  // A session outside any swarm resolves /state in one round-trip; never flash a chip for that.
  // SSR renders the loading chip straight away (no timers), the live client waits ~900ms.
  const [delayed, setDelayed] = useState(() => typeof window === 'undefined')
  useEffect(() => {
    if (!loading) {
      setDelayed(true)
      return undefined
    }
    if (delayed) return undefined
    const timer = setTimeout(() => setDelayed(true), 900)
    return () => clearTimeout(timer)
  }, [loading, delayed])
  const detail = String(error || '').trim()
  const failed = !loading
  if (loading && !delayed) return null
  const errLower = detail.toLowerCase()
  const errKind = /\b401\b|unauthorized|session\s+expired/.test(errLower)
    ? 'auth'
    : /\b403\b|forbidden|access\s+denied/.test(errLower)
      ? 'forbidden'
      : /\b50[234]\b|bad\s+gateway|service\s+unavailable|restarting/.test(errLower)
        ? 'restarting'
        : 'network'
  const allowRetry = failed && onRetry && errKind !== 'auth' && errKind !== 'forbidden'
  const errTitle =
    errKind === 'auth'
      ? t('band.authExpired')
      : errKind === 'forbidden'
        ? t('band.forbiddenRoom')
        : errKind === 'restarting'
          ? t('band.gatewayRestarting')
          : t('band.loadErrorTitle')
  return jsx('div', {
    className: 'hsw-root hsw-root--standby',
    dir: dir === 'rtl' ? 'rtl' : 'ltr',
    lang: locale || undefined,
    'data-hsw-standby': failed ? 'error' : 'loading',
    'data-hsw-err-kind': failed ? errKind : '',
    children: jsxs('div', {
      className: cn('hsw-band-state', failed ? 'is-error' : 'is-loading'),
      role: 'status',
      'aria-live': 'polite',
      children: [
        jsx(StatusDot, { tone: failed ? 'warn' : 'muted', className: 'hsw-band-dot', 'aria-hidden': 'true' }, 'dot'),
        jsx(
          'span',
          {
            className: cn('hsw-band-state-mode', `is-${transport}`),
            'data-transport': transport,
            title: t(`transport.${transport}Title`),
            children: t(`transport.${transport}`)
          },
          'mode'
        ),
        jsx(
          'span',
          { className: 'hsw-band-state-title', children: failed ? errTitle : t('band.connecting') },
          'title'
        ),
        failed && detail
          ? jsx('span', { className: 'hsw-band-state-msg hsw-mono', title: detail, children: detail }, 'msg')
          : null,
        !failed
          ? jsx('span', { className: 'hsw-band-state-hint', children: t('band.connectingHint') }, 'hint')
          : null,
        jsx('span', { className: 'hsw-spacer' }, 'sp'),
        allowRetry
          ? jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-band-retry',
                'data-band-retry': '1',
                onClick: event => {
                  if (event && typeof event.stopPropagation === 'function') event.stopPropagation()
                  onRetry()
                },
                children: t('band.retry')
              },
              'retry'
            )
          : null,
        !failed && onToggle
          ? jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-band-retry is-quiet',
                'data-band-toggle': '1',
                onClick: event => {
                  if (event && typeof event.stopPropagation === 'function') event.stopPropagation()
                  onToggle()
                },
                children: t(expanded ? 'panel.close' : 'band.open')
              },
              'toggle'
            )
          : null
      ]
    })
  })
}

/**
 * Persistent, non-blocking contract banner: shows when the gateway's Board API version (or plugin
 * version) disagrees with this bundle. Read-only tabs keep working underneath.
 */
function VersionBanner({ t, data }) {
  const skew = stateVersionSkew(data)
  const pSkew = pluginVersionSkew(data)
  const partial = !skew && isSkeletalState(data)
  if (!skew && !pSkew && !partial) return null
  const lines = []
  if (skew) lines.push(t('notice.apiLine', `v${skew.api}`, `v${skew.expected}`))
  if (pSkew) lines.push(t('notice.pluginLine', pSkew.announced, pSkew.bundled))
  if (partial) lines.push(t('notice.partialLine'))
  return jsxs('div', {
    className: cn('hsw-version-banner', skew && 'is-newer', partial && 'is-partial'),
    role: 'status',
    'data-version-skew': skew ? String(skew.api) : '0',
    'data-version-expected': String(STATE_API_VERSION),
    children: [
      jsx('span', { className: 'hsw-version-k', children: t('notice.versionTitle') }, 'k'),
      jsx('span', { className: 'hsw-version-body', children: lines.join(' · ') }, 'body'),
      jsx('span', { className: 'hsw-version-fix', children: t('notice.versionFix') }, 'fix')
    ]
  })
}

/**
 * Surfaces OBS-05 (`status.waiting_reason`) and SILENT-01 (`status.config_warnings`) from the
 * backend status block directly in the Overview chrome whenever present.
 */
function DiagnosticsBanner({ t, data }) {
  const status = (data && data.status) || {}
  const closed = Boolean(status.closed)
  const wr = !closed && status.waiting_reason && typeof status.waiting_reason === 'object' ? status.waiting_reason : null
  const wrCode = wr ? String(wr.code || '').trim() : ''
  const wrLabel = wr ? String(wr.label || wr.code || '').trim() : ''
  const cw = status.config_warnings && typeof status.config_warnings === 'object' ? status.config_warnings : null
  const cwYaml = cw ? String(cw.yaml || '').trim() : ''
  const cwMsg = cw ? String(cw.message || '').trim() : ''
  const cwCount = cw ? (Number(cw.internal_warnings) || 0) + (Number(cw.internal_bus) || 0) : 0
  const hasConfigWarn = Boolean(
    cwMsg ||
      cwCount > 0 ||
      (cwYaml && ['parse_error', 'missing', 'read_error'].includes(cwYaml.toLowerCase()))
  )
  const hasWaiting = Boolean(wrCode || wrLabel)
  if (!hasWaiting && !hasConfigWarn) return null
  return jsxs('div', {
    className: 'hsw-diag-wrap',
    'data-hsw-diagnostics': '1',
    children: [
      hasConfigWarn
        ? jsxs(
            'div',
            {
              className: 'hsw-diag-banner is-config-warn',
              role: 'alert',
              'data-hsw-config-warning': cwYaml || 'internal',
              children: [
                jsx('span', { className: 'hsw-diag-k', children: t('diag.configWarnTitle') }, 'k'),
                jsx(
                  'span',
                  {
                    className: 'hsw-diag-body',
                    children: cwMsg || t('diag.internalWarnings', cwCount)
                  },
                  'body'
                )
              ]
            },
            'cfg-warn'
          )
        : null,
      hasWaiting
        ? jsxs(
            'div',
            {
              className: 'hsw-diag-banner is-waiting',
              role: 'status',
              'data-hsw-waiting-reason': wrCode || 'waiting',
              children: [
                jsx('span', { className: 'hsw-diag-k', children: t('diag.waitingTitle') }, 'k'),
                jsx('span', { className: 'hsw-diag-body', children: wrLabel || wrCode }, 'body')
              ]
            },
            'waiting'
          )
        : null
    ]
  })
}

// ── panel chrome & scope selector ──────────────────────────────────────────
const Head = memo(function Head({ t, data, tab, onTab, onClose, onOpenPalette = null, onExportBundle = null, dir = 'ltr', locale = 'en', onToggleLocale = null, onSetPlacement = null }) {
  const isRtlLocale = String(locale || '').toLowerCase().startsWith('ar')
  const counts = data.counts || {}
  const headerCounts = data.tree_counts || counts
  const closed = Boolean((data.status || {}).closed)
  const scopeCancelled = isSwarmCancelled(data)
  const overview = data.overview || {}
  const needsYou = !closed && Boolean((data.awaiting || {}).needs_you ?? overview.needs_you)
  const swarmInfo = data.root_swarm || data.swarm || {}
  const activeScope = data.active_scope || {}
  const goalTitle = overview.goal_title || splitGoalFallback(overview.goal).title
  const panelHeading = goalTitle || `${t('panel.title')} ${swarmInfo.id || swarmInfo.short || ''}`.trim()
  const activeMembers = Number(headerCounts.active) || 0
  const fxMode = useFxMode()
  const isLite = fxMode === 'lite'
  const transport = useSyncExternalStore($transport.subscribe, $transport.get, $transport.get)
  const placement = useUiPlacement()
  const effectivePlacement = resolveEffectivePlacement(placement)
  const [menuOpen, setMenuOpen] = useState(false)
  const menuWrapRef = useRef(null)
  const moreBtnRef = useRef(null)
  const closeMenu = (returnFocus = false) => {
    setMenuOpen(false)
    if (returnFocus && moreBtnRef.current && typeof moreBtnRef.current.focus === 'function') {
      try { moreBtnRef.current.focus() } catch { /* ignore */ }
    }
  }

  useEffect(() => {
    if (!menuOpen || typeof document === 'undefined') return undefined
    const onDocDown = ev => {
      if (menuWrapRef.current && ev && ev.target && !menuWrapRef.current.contains(ev.target)) {
        setMenuOpen(false)
      }
    }
    const onKey = ev => {
      if (ev && ev.key === 'Escape') closeMenu(true)
    }
    document.addEventListener('mousedown', onDocDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDocDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [menuOpen])

  const choosePlacement = next => {
    const mode = typeof onSetPlacement === 'function' ? onSetPlacement(next) : setUiPlacement(next)
    closeMenu(true)
    return mode
  }

  const placementOptions = [
    { id: 'sidecar', label: t('placement.sidecar') },
    { id: 'composer', label: t('placement.composer') },
    { id: 'chat', label: t('placement.chat') }
  ]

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
            (() => {
              const scopeSpec = (activeScope.loop_spec && typeof activeScope.loop_spec === 'object' && activeScope.loop_spec) || {}
              const stObj = (data && data.status && typeof data.status === 'object' && data.status) || {}
              const bsObj =
                (activeScope.budget_summary && typeof activeScope.budget_summary === 'object' && activeScope.budget_summary) ||
                (stObj.budget_summary && typeof stObj.budget_summary === 'object' && stObj.budget_summary) ||
                null
              const isPausedHead =
                !closed &&
                Boolean(
                  scopeSpec.suspended ||
                    stObj.suspended ||
                    stObj.budget_frozen ||
                    String(stObj.run_status || '').toLowerCase() === 'paused' ||
                    (bsObj && (bsObj.frozen || String(bsObj.status || '').toLowerCase() === 'freeze_100'))
                )
              const liveLbl = (k, fb) => {
                const v = t(k)
                return v && v !== k ? v : fb
              }
              const badgeCls = closed
                ? scopeCancelled
                  ? 'is-cancelled'
                  : 'is-closed'
                : isPausedHead
                  ? 'is-paused'
                  : activeMembers > 0
                    ? 'is-live'
                    : 'is-idle'
              const badgeText = closed
                ? scopeCancelled
                  ? t('band.cancelled')
                  : t('band.closed')
                : isPausedHead
                  ? liveLbl('overview.livePaused', 'Paused')
                  : activeMembers > 0
                    ? t('panel.live')
                    : liveLbl('overview.liveConnected', 'Connected')
              const badgeTip = isPausedHead
                ? liveLbl('overview.livePausedTip', 'Event stream connected · swarm is paused')
                : `${t(`transport.${transport}Title`)}`
              return jsxs(
                'span',
                {
                  className: cn('hsw-live-badge', badgeCls),
                  'data-hsw-live-state': closed ? (scopeCancelled ? 'cancelled' : 'closed') : isPausedHead ? 'paused' : activeMembers > 0 ? 'live' : 'idle',
                  title: badgeTip,
                  children: [
                    jsx('span', { className: 'hsw-live-dot', 'aria-hidden': 'true' }, 'dot'),
                    jsx('span', { className: 'hsw-live-label', children: badgeText }, 'lbl')
                  ]
                },
                'live'
              )
            })(),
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
                      jsx('kbd', { className: 'hsw-kbd', children: '⌘K' }, 'kbd')
                    ]
                  },
                  'palette'
                )
              : null,
            jsxs(
              'div',
              {
                ref: menuWrapRef,
                className: 'hsw-head-menu-wrap',
                children: [
                  jsx(
                    'button',
                    {
                      ref: moreBtnRef,
                      type: 'button',
                      className: cn('hsw-icon-btn hsw-head-more-btn', menuOpen && 'is-open'),
                      'aria-haspopup': 'menu',
                      'aria-expanded': menuOpen,
                      'aria-label': t('overview.moreOptions'),
                      title: t('overview.moreOptions'),
                      'data-hsw-head-more': '1',
                      onClick: () => setMenuOpen(v => !v),
                      children: '⋯'
                    },
                    'more'
                  ),
                  menuOpen
                    ? jsxs(
                        'div',
                        {
                          className: 'hsw-head-menu',
                          role: 'menu',
                          'data-hsw-head-menu': '1',
                          children: [
                            jsxs(
                              'div',
                              {
                                className: 'hsw-head-menu-group',
                                role: 'group',
                                'aria-label': t('overview.placementHeading'),
                                children: [
                                  jsx('div', { className: 'hsw-head-menu-label', children: t('placement.label') }, 'lbl'),
                                  ...placementOptions.map(opt =>
                                    jsxs(
                                      'button',
                                      {
                                        type: 'button',
                                        role: 'menuitemradio',
                                        'aria-checked': effectivePlacement === opt.id,
                                        'data-hsw-placement-opt': opt.id,
                                        className: cn('hsw-head-menu-item', effectivePlacement === opt.id && 'is-active'),
                                        onClick: () => choosePlacement(opt.id),
                                        children: [
                                          jsx('span', { className: 'hsw-head-menu-check', 'aria-hidden': 'true', children: effectivePlacement === opt.id ? '✓' : '' }, 'chk'),
                                          jsx('span', { children: opt.label }, 'txt')
                                        ]
                                      },
                                      opt.id
                                    )
                                  )
                                ]
                              },
                              'placement-grp'
                            ),
                            jsx('div', { className: 'hsw-head-menu-sep', role: 'separator' }, 'sep1'),
                            onExportBundle
                              ? jsx(
                                  'button',
                                  {
                                    type: 'button',
                                    role: 'menuitem',
                                    className: 'hsw-head-menu-item',
                                    'data-hsw-menu-export': '1',
                                    onClick: () => {
                                      closeMenu(true)
                                      onExportBundle()
                                    },
                                    children: t('panel.exportBtn')
                                  },
                                  'export'
                                )
                              : null,
                            jsxs(
                              'button',
                              {
                                type: 'button',
                                role: 'menuitem',
                                className: 'hsw-head-menu-item',
                                'data-hsw-menu-fx': '1',
                                onClick: () => setFxMode(isLite ? 'full' : 'lite'),
                                children: [
                                  jsx('span', { className: 'hsw-head-menu-check', 'aria-hidden': 'true', children: !isLite ? '✓' : '' }, 'chk'),
                                  jsx('span', { children: `${t('panel.fxTitle')}: ${t(isLite ? 'panel.fxLite' : 'panel.fxFull')}` }, 'txt')
                                ]
                              },
                              'fx'
                            ),
                            typeof onToggleLocale === 'function'
                              ? jsxs(
                                  'button',
                                  {
                                    type: 'button',
                                    role: 'menuitem',
                                    className: 'hsw-head-menu-item',
                                    'data-hsw-menu-locale': '1',
                                    onClick: () => {
                                      closeMenu(true)
                                      onToggleLocale()
                                    },
                                    children: [
                                      jsx('span', { className: 'hsw-head-menu-check', 'aria-hidden': 'true', children: isRtlLocale ? 'AR' : 'EN' }, 'chk'),
                                      jsx(
                                        'span',
                                        {
                                          children: (() => {
                                            const lbl = t('head.switchLanguage')
                                            return lbl && lbl !== 'head.switchLanguage' ? lbl : 'Switch language'
                                          })()
                                        },
                                        'txt'
                                      )
                                    ]
                                  },
                                  'locale'
                                )
                              : null,
                            jsxs(
                              'div',
                              {
                                className: 'hsw-head-menu-meta',
                                children: [
                                  jsx('span', { className: 'hsw-dim', children: (() => { const lbl = t('transport.label'); return lbl && lbl !== 'transport.label' ? lbl : 'Transport' })() }, 'tl'),
                                  jsx(
                                    'span',
                                    {
                                      className: cn('hsw-transport-pill', `is-${transport}`),
                                      'data-transport': transport,
                                      title: t(`transport.${transport}Title`),
                                      children: t(`transport.${transport}`)
                                    },
                                    'tp'
                                  )
                                ]
                              },
                              'meta'
                            )
                          ]
                        },
                        'menu'
                      )
                    : null
                ]
              },
              'menu-wrap'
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
      jsx(VersionBanner, { t, data }, 'version'),
      jsx(DiagnosticsBanner, { t, data }, 'diagnostics'),
      jsx(
        'div',
        {
          className: 'hsw-tabs',
          role: 'tablist',
          'aria-orientation': 'horizontal',
          'aria-label': t('panel.tabs'),
          onKeyDown: event => {
            const currentRtl =
              dir === 'rtl' ||
              Boolean(event && event.currentTarget && typeof event.currentTarget.closest === 'function' && (event.currentTarget.closest('[dir]') || {}).getAttribute && (event.currentTarget.closest('[dir]') || {}).getAttribute('dir') === 'rtl')
            const next = typeof resolveTablistNavigation === 'function' ? resolveTablistNavigation(event, tab, currentRtl) : null
            if (!next) return
            event.preventDefault()
            event.stopPropagation()
            onTab(next)
            try {
              setTimeout(() => {
                const node = typeof document !== 'undefined' ? document.getElementById(`hsw-tab-${next}`) : null
                if (node && typeof node.focus === 'function') node.focus()
              }, 0)
            } catch {
              /* focus move is best-effort */
            }
          },
          children: TABS.map((name, idx) => {
            const cnt = tabCount(name)
            const outboxPendingCnt = (() => {
              if (name !== 'overview') return 0
              const raw = Number(
                (data && (data.outbox_pending_count ?? (data.active_scope && data.active_scope.outbox_pending_count) ?? (data.counts && data.counts.outbox_pending))) ?? 0
              )
              if (Number.isFinite(raw) && raw > 0) return raw
              if (typeof outboxCardsFromData === 'function' && typeof outboxIsPending === 'function') {
                return outboxCardsFromData(data).filter(outboxIsPending).length
              }
              return 0
            })()
            const origin = name === 'board' ? boardOrigin : name === 'members' ? membersOrigin : name === 'files' ? filesOrigin : null
            const dpVocab = (data && data.domain_pack && data.domain_pack.ui_vocabulary && typeof data.domain_pack.ui_vocabulary === 'object') ? data.domain_pack.ui_vocabulary : null
            const tabLabel = (dpVocab && typeof dpVocab[name] === 'string' && dpVocab[name].trim()) ? dpVocab[name].trim() : t(`tab.${name}`)
            return jsxs(
              'button',
              {
                type: 'button',
                id: `hsw-tab-${name}`,
                role: 'tab',
                'aria-selected': tab === name,
                'aria-controls': `hsw-tabpanel-${name}`,
                'aria-keyshortcuts': idx < 6 ? String(idx + 1) : undefined,
                tabIndex: tab === name ? 0 : -1,
                'data-hsw-tab-index': idx + 1,
                className: cn('hsw-tab', tab === name && 'is-on', name === 'overview' && (needsYou || outboxPendingCnt > 0) && 'has-alert'),
                onClick: () => onTab(name),
                children: [
                  jsx('span', { children: tabLabel }, 'lbl'),
                  name === 'overview' && needsYou
                    ? jsxs('span', { className: 'hsw-tab-alert', children: [jsx('span', { 'aria-hidden': 'true', children: '!' }, 'g'), jsx('span', { className: 'hsw-sr', children: t('overview.needsYouBadge') }, 'sr')] }, 'alert')
                    : name === 'overview' && outboxPendingCnt > 0
                      ? jsx(
                          'span',
                          {
                            className: 'hsw-tab-n hsw-pill-wait',
                            'data-outbox-tab-badge': String(outboxPendingCnt),
                            title: t('outbox.pendingCount', outboxPendingCnt),
                            children: num(outboxPendingCnt)
                          },
                          'ob-cnt'
                        )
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
  const callsVal = memberStepsCount(totals)
  const toolCallsVal = memberToolCallsCount(totals)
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
          title: toolCallsVal > 0 && toolCallsVal !== callsVal ? `${t('panel.callsTitle')} · ${num(toolCallsVal)} tools` : t('panel.callsTitle'),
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

function deriveWorkstreamsFallback(data, t = null) {
  const _tr = typeof t === 'function' ? t : null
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
      title: _tr ? _tr('overview.defaultWorkstream') : 'Swarm workstream',
      description:
        cancelled > 0
          ? _tr
            ? _tr('overview.tasksDoneStopped', done, steps.length, cancelled)
            : `${done}/${steps.length} tasks done (${cancelled} stopped)`
          : _tr
            ? _tr('overview.stepsCompleted', done, steps.length)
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
  const rawIsTerminal =
    Boolean(ws && ws.is_terminal) ||
    isCancelledState(rawState) ||
    ['done', 'closed', 'retired', 'skipped'].includes(rawState)
  const isWorking = !rawIsTerminal && (workingMember || rawState === 'active' || rawState === 'working')
  const isCancelled =
    !isWorking &&
    (isCancelledState(rawState) ||
      Boolean(ws && ws.scope_cancelled) ||
      (effCancelled > 0 && done === 0 && rawState !== 'blocked' && rawState !== 'failed' && rawState !== 'error' && rawState !== 'review'))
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
  const [showAll, setShowAll] = useState(false)
  if (!wsIndex || !Array.isArray(wsIndex.list) || !wsIndex.list.length || typeof onChange !== 'function') return null
  const activeId = value && wsIndex.byId.has(value) ? value : 'all'
  const cap = 6
  const list = showAll || wsIndex.list.length <= cap ? wsIndex.list : wsIndex.list.slice(0, cap)
  const hidden = Math.max(0, wsIndex.list.length - list.length)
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
      ...list.map(ws => {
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
      }),
      hidden > 0
        ? jsx('button', {
            type: 'button',
            className: 'hsw-filter-pill hsw-ws-filter-more',
            onClick: () => setShowAll(true),
            children: t('overview.plusMore', hidden)
          }, 'more')
        : wsIndex.list.length > cap
          ? jsx('button', {
              type: 'button',
              className: 'hsw-filter-pill hsw-ws-filter-more',
              onClick: () => setShowAll(false),
              children: t('overview.less')
            }, 'less')
          : null
    ]
  })
})


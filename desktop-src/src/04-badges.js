// ── Track M6 core badges, circuit-breaker banner & display mode toggle ─────

const renderStatusDot = tone => {
  if (SdkNs && typeof SdkNs.StatusDot === 'function') {
    return jsx(SdkNs.StatusDot, { tone, className: 'hsw-dot' })
  }
  return jsx('span', { className: joinClasses('hsw-dot', `hsw-dot-${tone}`), 'aria-hidden': 'true' })
}

const workerTone = status => {
  if (status === 'failed' || status === 'error' || status === 'refused') return 'bad'
  if (status === 'blocked' || status === 'paused') return 'warn'
  if (
    status === 'running' ||
    status === 'active' ||
    status === 'dispatched' ||
    status === 'completed' ||
    status === 'done' ||
    status === 'integrated'
  ) return 'good'
  return 'muted'
}

// 1. Concurrency & Topology Badge (`Active / M` workers, `Flat` vs `Pyramid` vs `Elastic`)
const ScalingTopologyBadge = ({ scaling, t }) => {
  if (!scaling) return null
  const modeLabel =
    scaling.mode === 'pyramid'
      ? t('scaling.pyramid')
      : scaling.mode === 'elastic'
        ? t('scaling.elastic')
        : t('scaling.flat')
  const countText = t('scaling.workers', scaling.activeWorkers, scaling.maxConcurrentChildren)
  const modeTone = scaling.mode === 'pyramid' ? 'hsw-tone-violet' : 'hsw-tone-info'
  return jsx(
    'span',
    {
      className: 'hsw-badge hsw-badge-scaling',
      'data-hsw-badge': 'scaling-topology',
      role: 'status',
      title: t('scaling.title'),
      'aria-label': `Concurrency ${countText}, ${modeLabel} topology`
    },
    jsx('span', { className: 'hsw-badge-strong hsw-mono' }, countText),
    jsx('span', { className: joinClasses('hsw-pill', modeTone) }, modeLabel)
  )
}

// 2. Workspace Mode Badge (`Git Worktree` vs `Non-Git Workspace` + conflict/scope health)
const WorkspaceModeBadge = ({ workspace, t }) => {
  if (!workspace) return null
  const modeLabel = workspace.isRemoteScoped
    ? t('workspace.remoteScoped')
    : workspace.isGitWorktree
      ? t('workspace.gitWorktree')
      : t('workspace.nonGit')
  const modeClass = workspace.isGitWorktree ? 'hsw-tone-good' : workspace.isRemoteScoped ? 'hsw-tone-violet' : 'hsw-tone-info'
  let healthText = t('workspace.healthy')
  let healthClass = 'hsw-tone-good'
  if (workspace.conflicts > 0) {
    healthText = t('workspace.conflicts', workspace.conflicts)
    healthClass = 'hsw-tone-bad'
  } else if (!workspace.scopeHealthy) {
    healthText = t('workspace.scopeWarn')
    healthClass = 'hsw-tone-warn'
  }
  return jsx(
    'span',
    {
      className: 'hsw-badge hsw-badge-workspace',
      'data-hsw-badge': 'workspace-mode',
      role: 'status',
      title: `Workspace mode: ${workspace.mode}`,
      'aria-label': `${modeLabel}, ${healthText}`
    },
    jsx('span', { className: joinClasses('hsw-pill', modeClass) }, modeLabel),
    jsx('span', { className: joinClasses('hsw-pill', healthClass) }, healthText)
  )
}

// 3. Active Route / Model Badge per worker (advanced-delegation route or standalone default)
const WorkerRouteBadge = ({ worker, t }) => {
  if (!worker) return null
  const hasNamedRoute = Boolean(worker.route)
  const routeLabel = hasNamedRoute ? worker.route : t('route.defaultLabel')
  const modelText = worker.model || t('route.defaultLabel')
  const routeTone = worker.routeRefused
    ? 'hsw-tone-bad'
    : worker.routeFallback
      ? 'hsw-tone-warn'
      : hasNamedRoute
        ? 'hsw-tone-violet'
        : 'hsw-tone-muted'
  return jsx(
    'span',
    {
      className: 'hsw-route-group',
      'data-hsw-badge': 'worker-route',
      'aria-label': `Route ${routeLabel}, model ${modelText}${worker.provider ? `, provider ${worker.provider}` : ''}`
    },
    jsx('span', { className: joinClasses('hsw-pill', routeTone) }, jsx('bdi', { dir: 'ltr' }, routeLabel)),
    jsx('span', { className: 'hsw-model-chip hsw-mono' }, jsx('bdi', { dir: 'ltr' }, modelText)),
    worker.provider
      ? jsx('span', { className: 'hsw-provider-chip' }, jsx('bdi', { dir: 'ltr' }, worker.provider))
      : null,
    worker.routeRefused ? jsx('span', { className: 'hsw-pill hsw-tone-bad' }, t('route.refused')) : null,
    worker.routeFallback ? jsx('span', { className: 'hsw-pill hsw-tone-warn' }, t('route.fallback')) : null
  )
}

// 4a. Context & Cache Efficiency Indicator
const CacheEfficiencyIndicator = ({ telemetry, t }) => {
  if (!telemetry) return null
  const pctText = formatPercent(telemetry.cacheHitPct)
  const savedText = formatCompact(telemetry.yieldTokensSaved)
  const cacheTone =
    telemetry.cacheHitPct >= 75
      ? 'hsw-tone-good'
      : telemetry.cacheHitPct >= 40
        ? 'hsw-tone-warn'
        : 'hsw-tone-muted'
  return jsx(
    'span',
    {
      className: 'hsw-badge hsw-badge-cache',
      'data-hsw-badge': 'cache-efficiency',
      role: 'status',
      'aria-label': `${t('telemetry.cacheHit', pctText)}, ${t('telemetry.yieldSaved', savedText)}`
    },
    jsx('span', { className: joinClasses('hsw-pill', cacheTone, 'hsw-mono') }, t('telemetry.cacheHit', pctText)),
    jsx('span', { className: 'hsw-cache-saved hsw-mono' }, t('telemetry.yieldSaved', savedText))
  )
}

// 4b. Circuit-Breaker Alert Banner (402 billing/quota, 429 rate limit, merge conflict)
const isBillingOrAuthBreaker = category => {
  const cat = String(category || '').trim().toLowerCase()
  return (
    cat === 'billing_or_auth' ||
    cat.includes('402') ||
    cat.includes('401') ||
    cat.includes('403') ||
    cat.includes('bill') ||
    cat.includes('quota') ||
    cat.includes('auth')
  )
}

const classifyBreaker = (category, t) => {
  const cat = String(category || '').toLowerCase()
  if (isBillingOrAuthBreaker(cat)) {
    return { title: t('breaker.billing'), toneClass: 'hsw-alert-danger', isBillingOrAuth: true }
  }
  if (cat.includes('429') || cat.includes('rate') || cat.includes('transient') || cat.includes('capacity') || cat.includes('529')) {
    return { title: t('breaker.rateLimit'), toneClass: 'hsw-alert-warn', isBillingOrAuth: false }
  }
  if (cat.includes('merge') || cat.includes('conflict')) {
    return { title: t('breaker.conflict'), toneClass: 'hsw-alert-danger', isBillingOrAuth: false }
  }
  return { title: t('breaker.generic'), toneClass: 'hsw-alert-danger', isBillingOrAuth: false }
}

const CircuitBreakerBanner = ({ circuitBreaker, onControl, busy, controlError, t }) => {
  if (!circuitBreaker || !circuitBreaker.tripped) return null
  const { title, toneClass, isBillingOrAuth } = classifyBreaker(circuitBreaker.category, t)
  const primaryAction = isBillingOrAuth ? 'reset_breaker' : 'resume'
  const primaryLabel = isBillingOrAuth ? t('panel.resetBreaker') : t('panel.resume')
  return jsx(
    'div',
    {
      className: joinClasses('hsw-alert', toneClass),
      'data-hsw-badge': 'circuit-breaker',
      role: 'alert',
      'aria-live': 'assertive'
    },
    jsx(
      'div',
      { className: 'hsw-alert-head' },
      jsx('span', { className: 'hsw-alert-title' }, title),
      circuitBreaker.retryAfterS !== null && circuitBreaker.retryAfterS > 0
        ? jsx('span', { className: 'hsw-pill hsw-tone-warn hsw-mono' }, t('breaker.retryIn', circuitBreaker.retryAfterS))
        : null
    ),
    circuitBreaker.reason ? jsx('div', { className: 'hsw-alert-reason' }, circuitBreaker.reason) : null,
    controlError ? jsx('div', { className: 'hsw-control-error', role: 'alert' }, controlError) : null,
    typeof onControl === 'function'
      ? jsx(
          'div',
          { className: 'hsw-alert-actions' },
          jsx(
            'button',
            {
              type: 'button',
              className: 'hsw-btn',
              'data-hsw-action': primaryAction,
              disabled: busy,
              onClick: () => onControl(primaryAction)
            },
            primaryLabel
          ),
          jsx(
            'button',
            {
              type: 'button',
              className: 'hsw-btn hsw-btn-danger',
              'data-hsw-action': 'stop',
              disabled: busy,
              onClick: () => onControl('stop')
            },
            t('panel.stop')
          )
        )
      : null
  )
}

// 5. Accessible segmented toggle for Mascot & Gamification display mode (zero native <select>)
const DisplayModeToggle = ({ mode, onChange, t, compact = false }) => {
  const active = normalizeDisplayMode(mode)
  if (SdkNs && typeof SdkNs.SegmentedControl === 'function') {
    return jsx(
      'div',
      {
        className: joinClasses('hsw-mode-toggle', compact && 'hsw-mode-toggle-compact'),
        role: 'group',
        'aria-label': t('gamification.displayLabel'),
        'data-hsw-display-mode': active
      },
      jsx(SdkNs.SegmentedControl, {
        options: DISPLAY_MODES.map(opt => ({
          id: opt,
          label: jsx('span', { 'data-hsw-mode-opt': opt }, opt)
        })),
        value: active,
        onChange,
        sizing: 'content'
      })
    )
  }
  return jsx(
    'div',
    {
      className: joinClasses('hsw-mode-toggle', compact && 'hsw-mode-toggle-compact'),
      role: 'radiogroup',
      'aria-label': t('gamification.displayLabel'),
      'data-hsw-display-mode': active
    },
    DISPLAY_MODES.map(opt =>
      jsx(
        'button',
        {
          key: opt,
          type: 'button',
          role: 'radio',
          'aria-checked': active === opt,
          className: joinClasses('hsw-mode-btn', active === opt && 'hsw-mode-btn-active'),
          'data-hsw-mode-opt': opt,
          onClick: () => onChange(opt)
        },
        opt
      )
    )
  )
}

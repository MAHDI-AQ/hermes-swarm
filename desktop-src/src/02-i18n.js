// ── localized strings (registered via ctx.i18n.register) ───────────────────

const EN = {
  panel: {
    title: 'Hermes Swarm',
    emptyTitle: 'No active swarm run',
    emptyBody: 'Start a swarm with /swarm in chat to inspect concurrency, workspace isolation, routes, cache efficiency, living mascots, and XP telemetry here.',
    expand: 'Expand swarm cockpit',
    collapse: 'Collapse swarm cockpit',
    openSidecar: 'Open panel',
    pause: 'Pause',
    resume: 'Resume',
    resetBreaker: 'Reset Breaker',
    stop: 'Stop',
    controlError: 'Control request failed.',
    workersHeading: 'Workers',
    leadsHeading: 'Pyramid Leads',
    leavesHeading: 'Leaf Workers',
    spotlightHint: (live, total) => `${live} animated · ${total - live} static 60 FPS`,
    showMore: n => `Show all (${n})`,
    showLess: 'Show fewer'
  },
  scaling: {
    flat: 'Flat',
    pyramid: 'Pyramid',
    elastic: 'Elastic',
    workers: (active, cap) => (cap > 0 ? `${active} / ${cap} workers` : `${active} active`),
    title: 'Concurrency ceiling inherited from Hermes delegation.max_concurrent_children'
  },
  workspace: {
    gitWorktree: 'Git Worktree',
    nonGit: 'Non-Git Workspace',
    remoteScoped: 'Remote Scoped',
    healthy: 'Healthy',
    scopeWarn: 'Scope warning',
    conflicts: n => (n === 1 ? '1 conflict' : `${n} conflicts`)
  },
  route: {
    defaultLabel: 'Default',
    fallback: 'Fallback',
    refused: 'Refused',
    saved: tok => `${tok} saved`
  },
  telemetry: {
    cacheHit: pct => `Cache ${pct}`,
    yieldSaved: tok => `Yield saved ${tok} tok`,
    steps: n => `${n} steps`,
    tokensSaved: tok => `${tok} tok saved`
  },
  breaker: {
    billing: 'Billing / Quota Halt (402)',
    rateLimit: 'Rate Limit Backoff (429)',
    conflict: 'Merge Conflict Halt',
    generic: 'Circuit Breaker Tripped',
    retryIn: s => `Retry in ${s}s`
  },
  mascot: {
    state: {
      thinking: 'Thinking',
      writing: 'Writing',
      reading: 'Reading',
      searching: 'Searching',
      running: 'Running',
      waiting_tool: 'Waiting',
      coordinating: 'Coordinating',
      reviewing: 'Reviewing',
      standby: 'Standby',
      done: 'Done',
      celebrating: 'Celebrating',
      blocked: 'Blocked'
    },
    reaction: {
      '402': '402 Quota Halt',
      '429': '429 Backoff',
      conflict: 'Merge Conflict',
      error: 'Error'
    },
    idle: {
      coffee: 'Sipping coffee',
      phone: 'Checking updates',
      music: 'Listening to music'
    },
    studioTitle: name => `Mascot Studio — ${name}`,
    previewStates: 'Preview states',
    idleVignette: 'Standby vignette',
    persona: 'Persona',
    telemetry: 'Telemetry',
    liveMode: 'Live',
    close: 'Close',
    inspect: name => `Inspect ${name} mascot`
  },
  gamification: {
    hudLabel: 'Swarm progression and gamification',
    displayLabel: 'Mascot & Gamification',
    levelShort: lvl => `Lv.${lvl}`,
    xpProgress: (cur, next) => `${cur} / ${next} XP`,
    streak: n => `${n} streak`,
    waveCompleteTitle: 'Wave Complete!',
    waveCompleteSub: (done, total, xp) => `${done}/${total} packets integrated · +${xp} XP earned`,
    phase: {
      launch: 'Launch',
      plan: 'Plan',
      build: 'Build',
      verify: 'Verify',
      shipped: 'Shipped'
    },
    badges: {
      first_wave: { label: 'First Wave', proof: 'Completed first swarm work packet' },
      cache_master: { label: 'Cache Whisperer', proof: 'Reached >= 80% prompt-cache hit rate' },
      yield_saver: { label: 'Token Alchemist', proof: 'Saved >= 25k tokens via compact yields' },
      clean_sweep: { label: 'Clean Sweep', proof: 'Completed run with zero failures and zero conflicts' },
      pyramid_commander: { label: 'Pyramid Commander', proof: 'Orchestrated a multi-tier Pyramid swarm (> 12 workers)' },
      streak_flame: { label: 'Hot Streak', proof: 'Reached a 5+ clean completion streak' },
      conflict_resolver: { label: 'Zero-Conflict Merge', proof: 'Landed Git Worktree run with zero conflicts' },
      resilient_recovery: { label: 'Breaker Survivor', proof: 'Preserved completed work across a provider halt' }
    }
  },
  cmd: {
    toggle: 'Toggle Hermes Swarm Cockpit',
    keywords: 'swarm cockpit workers topology route cache mascot gamification'
  },
  settings: {
    title: 'Hermes Swarm',
    subtitle: 'Zero-config multi-agent orchestration built on hermes_sdk.',
    ceilingNote: 'Concurrency ceiling M is inherited directly from Hermes delegation.max_concurrent_children (single source of truth).',
    displayTitle: 'Mascot & Gamification Display',
    displayDesc: 'Controls 64x64 crispEdges pixel-art mascots, WAAPI animations, delta pop-ups, XP progression, and achievement badges. Stored locally via plugin SDK ctx.storage.'
  }
}

const lookupKey = (bundle, key) =>
  String(key || '')
    .split('.')
    .reduce((acc, part) => (acc && typeof acc === 'object' ? acc[part] : undefined), bundle)

const fallbackTranslate = (key, ...args) => {
  const val = lookupKey(EN, key)
  if (typeof val === 'function') return String(val(...args))
  if (typeof val === 'string') return val
  return String(key || '')
}

const useSwarmText = () => {
  const sdkT = SdkNs && typeof SdkNs.usePluginI18n === 'function' ? SdkNs.usePluginI18n(ID) : null
  return useCallback(
    (key, ...args) => {
      if (typeof sdkT === 'function') {
        try {
          const out = sdkT(key, ...args)
          if (out && out !== key) return out
        } catch {
          /* fall back to built-in EN bundle */
        }
      }
      return fallbackTranslate(key, ...args)
    },
    [sdkT]
  )
}

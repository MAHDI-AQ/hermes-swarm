// ── Hermes Desktop plugin registration (100% @hermes/plugin-sdk) ───────────

const SIDECAR_WORKSPACE_ID = 'hermes-swarm:cockpit'

const resolveArea = (primary, fallback) => (typeof primary === 'string' && primary ? primary : fallback)

const HermesSwarmPlugin = {
  id: ID,
  name: 'Hermes Swarm',
  version: PLUGIN_VERSION_FALLBACK,
  description:
    'SDK-pure multi-agent swarm cockpit with 64x64 crispEdges living mascots, WAAPI animations, gamification telemetry, topology/workspace/route badges, and circuit-breaker alerts.',
  defaultEnabled: true,

  register(ctx) {
    ensureStyle(fn => ctx.onDispose(fn))
    ctx.onDispose(() => {
      disposeAvatarFx()
      disposeFxLayer()
      closeMascotStudio()
    })

    if (ctx.i18n && typeof ctx.i18n.register === 'function') {
      ctx.i18n.register({ en: EN, ar: AR })
    }

    if (ctx.storage && typeof ctx.storage.get === 'function') {
      const savedUi = ctx.storage.get(UI_STORAGE_KEY, null)
      if (savedUi && typeof savedUi === 'object') $ui.set(pruneUiState(savedUi))
      const stopUiPersist = $ui.listen(next => {
        try {
          ctx.storage.set(UI_STORAGE_KEY, next)
        } catch {
          /* ignore plugin storage write errors */
        }
      })
      ctx.onDispose(stopUiPersist)

      const savedGamify = ctx.storage.get(GAMIFICATION_STORAGE_KEY, null)
      if (savedGamify && typeof savedGamify === 'object') {
        $gamification.set(normalizeGamificationProfile(savedGamify))
      }
      const stopGamifyPersist = $gamification.listen(next => {
        try {
          ctx.storage.set(GAMIFICATION_STORAGE_KEY, next)
        } catch {
          /* ignore plugin storage write errors */
        }
      })
      ctx.onDispose(stopGamifyPersist)
    }

    let closeSidecarHandle = null
    const closeSidecar = () => {
      if (typeof closeSidecarHandle === 'function') {
        const fn = closeSidecarHandle
        closeSidecarHandle = null
        try {
          fn()
        } catch {
          /* ignore */
        }
      }
      setSidecarOpen(false)
    }

    const hostT = (key, ...args) => {
      if (ctx.i18n && typeof ctx.i18n.t === 'function') {
        try {
          const out = ctx.i18n.t(key, ...args)
          if (out && out !== key) return out
        } catch {
          /* fall back to built-in bundle */
        }
      }
      return fallbackTranslate(key, ...args)
    }

    const openSidecar = () => {
      if (SdkNs && SdkNs.host && typeof SdkNs.host.openWorkspace === 'function') {
        if (closeSidecarHandle) return
        closeSidecarHandle = SdkNs.host.openWorkspace(SIDECAR_WORKSPACE_ID, {
          title: hostT('panel.title'),
          surface: 'tool-panel',
          minWidth: '22rem',
          render: () => h(SwarmSidecarSurface, { ctx }),
          onClose: () => {
            closeSidecarHandle = null
            setSidecarOpen(false)
          }
        })
        setSidecarOpen(true)
        return
      }
      const key = resolveSessionKey() || 'default'
      setExpanded(key, true)
    }

    const toggleCockpit = () => {
      if (closeSidecarHandle) {
        closeSidecar()
        return
      }
      if (SdkNs && SdkNs.host && typeof SdkNs.host.openWorkspace === 'function') {
        openSidecar()
        return
      }
      const key = resolveSessionKey() || 'default'
      setExpanded(key, !$ui.get().expanded[key])
    }

    ctx.onDispose(closeSidecar)

    if (typeof ctx.onEvent === 'function') {
      const stopEvents = ctx.onEvent('*', ev => {
        const type = String((ev && ev.type) || '')
        if (!type.startsWith(`plugin.${ID}.`)) return
        if (SdkNs && SdkNs.queryClient && typeof SdkNs.queryClient.invalidateQueries === 'function') {
          SdkNs.queryClient.invalidateQueries({ queryKey: [SWARM_QUERY_KEY_PREFIX] })
        }
      })
      if (typeof stopEvents === 'function') ctx.onDispose(stopEvents)
    }

    const composerTop = resolveArea(
      SdkNs && SdkNs.COMPOSER_AREAS && SdkNs.COMPOSER_AREAS.top,
      'composer.top'
    )
    const statusBarRight = resolveArea(
      SdkNs && SdkNs.STATUSBAR_AREAS && SdkNs.STATUSBAR_AREAS.right,
      'statusBar.right'
    )
    const kanbanBadges = resolveArea(
      SdkNs && SdkNs.KANBAN_CARD_AREAS && SdkNs.KANBAN_CARD_AREAS.badges,
      'kanban.card.badges'
    )
    const paletteArea = resolveArea(SdkNs && SdkNs.PALETTE_AREA, 'palette')
    const keybindsArea = resolveArea(SdkNs && SdkNs.KEYBINDS_AREA, 'keybinds')

    ctx.register({
      id: 'composer-surface',
      area: composerTop,
      render: () => h(SwarmComposerBand, { ctx, onOpenSidecar: openSidecar })
    })

    ctx.register({
      id: 'statusbar-pill',
      area: statusBarRight,
      render: () => h(SwarmStatusBarPill, { ctx, onToggle: toggleCockpit })
    })

    ctx.register({
      id: 'kanban-badges',
      area: kanbanBadges,
      data: {
        decorate: card => {
          const runId = String((card && (card.run_id || card.swarm_id)) || '').trim()
          if (!runId) return null
          return { label: `Swarm ${runId.slice(0, 8)}`, tone: 'blue' }
        }
      }
    })

    if (typeof ctx.registerMany === 'function') {
      ctx.registerMany([
        {
          id: 'palette-toggle',
          area: paletteArea,
          data: {
            id: 'hermes-swarm.toggle',
            action: 'hermes-swarm.toggle',
            label: hostT('cmd.toggle'),
            keywords: hostT('cmd.keywords').split(' '),
            run: toggleCockpit
          }
        },
        {
          id: 'keybind-toggle',
          area: keybindsArea,
          data: {
            id: 'hermes-swarm.toggle',
            category: 'view',
            defaults: ['mod+alt+s'],
            label: hostT('cmd.toggle'),
            run: toggleCockpit
          }
        }
      ])
    }

    if (typeof ctx.registerSettingsPage === 'function') {
      ctx.registerSettingsPage({
        id: 'swarm-settings',
        title: hostT('settings.title'),
        icon: 'organization',
        order: 40,
        render: () => h(SwarmSettingsSummary)
      })
    }
  }
}

export {
  $gamification,
  $ui,
  AR,
  AbsorbMetric,
  AchievementBadgeRow,
  CacheEfficiencyIndicator,
  CircuitBreakerBanner,
  CockpitContext,
  DISPLAY_MODES,
  DisplayModeToggle,
  EN,
  GAMIFICATION_STORAGE_KEY,
  GamificationHud,
  HistoryAndArtifactDrawer,
  MASCOT_STATES,
  MAX_ANIMATED_MASCOTS,
  MascotActivityBubble,
  MascotStudioModal,
  MissionPhaseHud,
  PLUGIN_VERSION_FALLBACK,
  PixelMascotGlyph,
  RANK_TIERS,
  RoleAvatar,
  ScalingTopologyBadge,
  SwarmCockpitPanel,
  SwarmComposerBand,
  SwarmErrorBoundary,
  SwarmSettingsSummary,
  SwarmStatusBarPill,
  UI_STORAGE_KEY,
  WaveGanttChart,
  WorkerRouteBadge,
  WorkspaceModeBadge,
  applySwarmSnapshotToGamification,
  attachPixelMascotWaapi,
  buildCharacterLayers,
  closeMascotStudio,
  computeTelemetryDeltas,
  createEmptyGamificationProfile,
  extractControlError,
  fetchSwarmState,
  getAvatarPalette,
  getMemberPersona,
  getRankForXp,
  isRtlLocale,
  normalizeSwarmState,
  openMascotStudio,
  partitionPyramidWorkers,
  prefersReducedMotion,
  resolveHostLocale,
  resolveAvatarAnimState,
  resolveMascotReaction,
  selectAnimatedWorkerIds,
  sendSwarmControl,
  setDisplayMode,
  toggleShowAllWorkers,
  useSwarmLocale
}
export default HermesSwarmPlugin

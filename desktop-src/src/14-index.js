// ── registration ──────────────────────────────────────────────────────────

const HermesSwarmPlugin = {
  id: ID,
  name: 'Hermes Swarm',
  description:
    'Multi-agent swarm cockpit (Sidecar right panel, Composer band, or In-Chat overlay): Overview, Board, Members, Files, Graph, and Past.',
  defaultEnabled: true,

  register(ctx) {
    ensureStyle(fn => ctx.onDispose(fn))
    ctx.onDispose(disposeFxLayer)
    ctx.onDispose(disposeAvatarFx)
    ctx.i18n.register({ en: EN, ar: AR })

    // UX-07 — notifications are observed at the plugin root, not inside a mounted surface: the
    // observer is keyed on (root_swarm_id, transition, seq) and survives collapse, remount and a
    // second live swarm. A lifecycle event flushes anything a collapsed band could not surface.
    const notifyHooks = () => makeRootSwarmNotifyHooks(ctx, (key, ...args) => ctx.i18n.t(key, ...args))
    ctx.onDispose(resetRootSwarmNotifications)

    hydratePrefs(ctx.storage)
    const saved = ctx.storage.get(UI_KEY, null)
    if (saved && typeof saved === 'object') $ui.set(prune(saved))
    const stopPersist = $ui.listen(state => {
      try {
        ctx.storage.set(UI_KEY, state)
      } catch {
        /* ignore plugin storage errors */
      }
    })
    ctx.onDispose(stopPersist)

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

    // Pillar 5 — hydrate $placement from ctx.storage using shared UI_PLACEMENT_KEY (default 'sidecar').
    const placementKey = typeof UI_PLACEMENT_KEY !== 'undefined' ? UI_PLACEMENT_KEY : 'hsw:uiPlacement'
    const savedPlacement = ctx.storage.get(placementKey, null)
    if (savedPlacement !== null && savedPlacement !== undefined && savedPlacement !== '') {
      if (typeof setUiPlacement === 'function') {
        setUiPlacement(savedPlacement, { persist: false, storage: ctx.storage })
      }
    }
    // Mirror any placement change (e.g. Header [⋯] menu calling setUiPlacement without storage) into ctx.storage.
    if (typeof $placement !== 'undefined' && $placement && typeof $placement.subscribe === 'function') {
      const stopPlacementPersist = $placement.subscribe(() => {
        try {
          ctx.storage.set(placementKey, getCurrentPlacement())
        } catch {
          /* ignore plugin storage errors */
        }
      })
      if (typeof stopPlacementPersist === 'function') ctx.onDispose(stopPlacementPersist)
    }

    const placementController = createPlacementController({
      ctx,
      getTitle: () => {
        try {
          return ctx.i18n.t('panel.title')
        } catch {
          return 'Swarm'
        }
      }
    })
    ctx.onDispose(() => placementController.dispose())

    if (typeof ctx.onEvent === 'function') {
      const prefix = `plugin.${ID}.`
      const stopEvents = ctx.onEvent('*', ev => {
        const type = String((ev && ev.type) || '')
        if (!type.startsWith(prefix)) return
        noteLiveEventSeen()
        const evtName = type.slice(prefix.length)
        const payload = ev && ev.payload && typeof ev.payload === 'object' ? ev.payload : ev || {}
        if (
          evtName === 'activity.update' ||
          evtName === 'activity.clear' ||
          evtName === 'tool.generating'
        ) {
          if (!isStreamEventForMountedSurface(evtName, payload)) return
          applyLiveActivityEvent(evtName, payload)
          return
        }
        if (
          evtName === 'reasoning.delta' ||
          evtName === 'thinking.delta' ||
          evtName === 'stream.delta' ||
          evtName === 'tool.start' ||
          evtName === 'tool.complete' ||
          evtName === 'stream.settled' ||
          evtName === 'stream.clear'
        ) {
          if (!isStreamEventForMountedSurface(evtName, payload)) return
          applyLiveStreamEvent(evtName, payload)
          applyLiveActivityEvent(evtName, payload)
          return
        }
        if (evtName.startsWith('step.') || evtName === 'scope.closed' || evtName === 'scope_closed') {
          if (isStreamEventForMountedSurface(evtName, payload)) {
            applyLiveActivityEvent(evtName, payload)
          }
        }
        if (
          evtName === 'scope.opened' ||
          evtName === 'scope_opened' ||
          evtName === 'run.planned' ||
          evtName === 'run.dispatched' ||
          (typeof isScopeReopenEvent === 'function' && isScopeReopenEvent(evtName))
        ) {
          // RACE-09: only auto-open the Sidecar when the opened/reopened scope belongs to the
          // currently focused session (fail closed on foreign or unlabelled events so blank chats
          // are never hijacked by another tab's swarm).
          const focusedSid =
            typeof host !== 'undefined' && host && host.state && host.state.focusedSessionId
              ? String(host.state.focusedSessionId.get() || '')
              : ''
          const focusedStored =
            typeof host !== 'undefined' && host && host.state && host.state.focusedStoredSessionId
              ? String(host.state.focusedStoredSessionId.get() || '')
              : ''
          const activeKeys = new Set([
            ...(typeof sessionKeyVariants === 'function' ? sessionKeyVariants(focusedSid) : focusedSid ? [focusedSid] : []),
            ...(typeof sessionKeyVariants === 'function' ? sessionKeyVariants(focusedStored) : focusedStored ? [focusedStored] : [])
          ])
          const evKeys = [
            payload.session_id,
            payload.owner_session,
            payload.owner_session_id,
            payload.stored_session_id,
            payload.stored_session,
            payload.viewer_session_id,
            payload.session
          ]
            .flatMap(v => (typeof sessionKeyVariants === 'function' ? sessionKeyVariants(v) : String(v || '').trim() ? [String(v || '').trim()] : []))
            .filter(Boolean)
          if (activeKeys.size > 0 && evKeys.some(k => activeKeys.has(k))) {
            placementController.notifyRoomAvailable()
          }
        }
        if (
          evtName.startsWith('board.') ||
          evtName.startsWith('lifecycle.') ||
          evtName.startsWith('scope.') ||
          evtName.startsWith('scope_') ||
          evtName.startsWith('step.') ||
          evtName.startsWith('telemetry.') ||
          evtName.startsWith('run.') ||
          evtName.startsWith('worker.') ||
          evtName.startsWith('packet.') ||
          evtName.startsWith('control.') ||
          evtName.startsWith('circuit_breaker.') ||
          evtName.startsWith('delegation.') ||
          evtName.startsWith('budget.')
        ) {
          if (SdkQueryClient && typeof SdkQueryClient.invalidateQueries === 'function') {
            try {
              SdkQueryClient.invalidateQueries({ queryKey: [ID, 'state'] })
            } catch {
              /* query client invalidation is best-effort */
            }
          }
          for (const fn of boardFallbackListeners) {
            try {
              fn(evtName, payload)
            } catch {
              /* isolate */
            }
          }
          try {
            flushRootSwarmNotifications(notifyHooks())
          } catch {
            /* notifications never break the event pump */
          }
        }
      })
      if (typeof stopEvents === 'function') ctx.onDispose(stopEvents)

      // Wave 28.21B — live settings reload: `plugin.hermes-swarm.settings.changed` fans out to the
      // Settings page and mounted surfaces (refetch + motion pref + placement) without reloading.
      const settingsEvent = 'plugin.hermes-swarm.settings.changed'
      const stopSettings = ctx.onEvent('plugin.hermes-swarm.settings.changed', ev => {
        const type = String((ev && ev.type) || '')
        if (type && type !== settingsEvent) return
        const payload = ev && ev.payload && typeof ev.payload === 'object' ? ev.payload : ev || {}
        applySwarmSettingsChanged(payload)
      })
      if (typeof stopSettings === 'function') ctx.onDispose(stopSettings)
    }

    const toggleFocused = () => {
      const eff = resolveEffectivePlacement(getCurrentPlacement())
      if (eff === 'sidecar') {
        placementController.toggleSidecar()
        return
      }
      const key = host.state.focusedStoredSessionId.get() || host.state.focusedSessionId.get()
      if (!key) return
      setExpanded(key, !$ui.get().expanded[key])
    }

    const labels = () =>
      ctx.registerMany([
        {
          id: 'toggle',
          area: PALETTE_AREA,
          data: {
            id: 'hermes-swarm.toggle',
            action: 'hermes-swarm.toggle',
            label: ctx.i18n.t('cmd.toggle'),
            keywords: ctx.i18n.t('cmd.toggleKeywords').split(' '),
            run: toggleFocused
          }
        },
        {
          id: 'placement-sidecar',
          area: PALETTE_AREA,
          data: {
            id: 'hermes-swarm.placement.sidecar',
            action: 'hermes-swarm.placement.sidecar',
            label: ctx.i18n.t('placement.cmdSidecar'),
            keywords: ['swarm', 'sidecar', 'panel', 'right', 'placement'],
            run: () => placementController.setPlacement('sidecar', { persist: true, syncGateway: true })
          }
        },
        {
          id: 'placement-composer',
          area: PALETTE_AREA,
          data: {
            id: 'hermes-swarm.placement.composer',
            action: 'hermes-swarm.placement.composer',
            label: ctx.i18n.t('placement.cmdComposer'),
            keywords: ['swarm', 'composer', 'split', 'placement'],
            run: () => placementController.setPlacement('composer', { persist: true, syncGateway: true })
          }
        },
        {
          id: 'placement-chat',
          area: PALETTE_AREA,
          data: {
            id: 'hermes-swarm.placement.chat',
            action: 'hermes-swarm.placement.chat',
            label: ctx.i18n.t('placement.cmdChat'),
            keywords: ['swarm', 'chat', 'overlay', 'floating', 'placement'],
            run: () => placementController.setPlacement('chat', { persist: true, syncGateway: true })
          }
        },
        {
          id: 'placement-cycle',
          area: PALETTE_AREA,
          data: {
            id: 'hermes-swarm.placement.cycle',
            action: 'hermes-swarm.placement.cycle',
            label: ctx.i18n.t('placement.cmdCycle'),
            keywords: ['swarm', 'move', 'dock', 'placement', 'cycle'],
            run: () => placementController.cyclePlacement({ persist: true, syncGateway: true })
          }
        },
        {
          id: 'toggle-key',
          area: KEYBINDS_AREA,
          data: {
            id: 'hermes-swarm.toggle',
            category: 'view',
            defaults: ['mod+alt+s'],
            label: ctx.i18n.t('cmd.toggle'),
            run: toggleFocused
          }
        }
      ])

    // 1. Composer surface (full cockpit in 'composer', companion reopen pill in 'sidecar' when closed, null otherwise).
    ctx.register({
      id: 'surface',
      area: resolveComposerTopArea(),
      render: () => jsx(SwarmComposerSurface, { ctx, controller: placementController })
    })

    // 2. Floating in-chat overlay surface (only registered when host exposes CHAT_OVERLAY_AREA).
    if (hasChatOverlayArea()) {
      const stopOverlay = ctx.register({
        id: 'chat-surface',
        area: SdkNs.CHAT_OVERLAY_AREA,
        render: () => jsx(SwarmChatOverlaySurface, { ctx })
      })
      if (typeof stopOverlay === 'function') ctx.onDispose(stopOverlay)
    }

    // 3. Composer action pills.
    ctx.register({
      id: 'swarm-action',
      area: 'composer.actions',
      render: () => jsx(SwarmActionButton, { ctx })
    })

    if (typeof SwarmPastAction === 'function') {
      ctx.register({
        id: 'swarm-past',
        area: 'composer.actions',
        render: () => jsx(SwarmPastAction, { ctx })
      })
    }

    // 4. Official StatusBar right-slot contribution via ctx.register + STATUSBAR_AREAS.right.
    const stopSb = ctx.register({
      id: 'swarm-status',
      area: resolveStatusBarArea(),
      render: () => jsx(SwarmStatusBarControl, { ctx, controller: placementController })
    })
    if (typeof stopSb === 'function') ctx.onDispose(stopSb)

    // 5. Official Kanban card badge data contribution via ctx.register + KANBAN_CARD_AREAS.badges.
    const stopKb = ctx.register({
      id: 'swarm-kanban-badges',
      area: resolveKanbanBadgesArea(),
      data: {
        decorate: card => {
          const id = String((card && (card.swarm_id || card.scope_id)) || '').trim()
          if (!id) return null
          const rawTitle = String((card && (card.goal_title || card.swarm_title || card.goal || card.title)) || '').trim()
          const cleanTitle = rawTitle ? rawTitle.replace(/\s+/g, ' ').slice(0, 42) : ''
          return { label: cleanTitle || `Swarm ${id.slice(0, 8)}`, tone: 'blue' }
        }
      }
    })
    if (typeof stopKb === 'function') ctx.onDispose(stopKb)

    // UX-10 — a real Settings ▸ Plugins page: placement selector + five quick engine controls +
    // collapsible schema-driven Advanced section for every remaining manifest key.
    if (typeof ctx.registerSettingsPage === 'function') {
      const stopSet = ctx.registerSettingsPage({
        id: 'swarm-settings',
        title: ctx.i18n.t('v20.settingsTitle'),
        icon: 'organization',
        order: 40,
        render: () => jsx(SwarmSettingsPage, { ctx })
      })
      if (typeof stopSet === 'function') ctx.onDispose(stopSet)
    }

    // INV-B4: never auto-open an empty Sidecar pane on a cold chat with no active swarm.
    // The Sidecar opens automatically when a room appears (`scope.opened` / `notifyRoomAvailable`),
    // or on demand via StatusBar pill, companion pill, `mod+alt+s`, Settings, or `⌘K`.
    if (resolveEffectivePlacement(getCurrentPlacement()) !== 'sidecar') {
      placementController.closeSidecar()
    }

    let dispose = labels()
    const stopLocale = ctx.i18n.onLocaleChange(() => {
      dispose()
      dispose = labels()
    })
    if (typeof stopLocale === 'function') ctx.onDispose(stopLocale)
    ctx.onDispose(() => dispose())
  }
}

export default HermesSwarmPlugin

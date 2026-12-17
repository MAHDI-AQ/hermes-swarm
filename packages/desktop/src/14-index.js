// ── registration ──────────────────────────────────────────────────────────

const HermesSwarmPlugin = {
  id: ID,
  name: 'Hermes Swarm',
  description:
    'In-session swarm cockpit above this session’s composer: Overview, Board, Members, and interactive Graph.',
  defaultEnabled: true,
  standalone: {
    budgetBytes: STANDALONE_MOUNT_BUDGET_BYTES,
    createContext: createStandaloneContext,
    mount: (target, options = {}) => executeStandaloneMount(HermesSwarmPlugin, target, options),
    readConfig: readStandaloneConfig
  },

  register(ctx) {
    ensureStyle(fn => ctx.onDispose(fn))
    ctx.onDispose(disposeFxLayer)
    ctx.onDispose(disposeAvatarFx)
    ctx.i18n.register({ en: EN, ar: AR })
    if (ctx && ctx.standalone) {
      const cfg = readStandaloneConfig()
      if (cfg.locale || cfg.dir) {
        try {
          if (ctx.i18n && typeof ctx.i18n.setLocale === 'function') ctx.i18n.setLocale(cfg.locale || 'en', cfg.dir)
        } catch {
          /* standalone locale setter is best-effort */
        }
      }
    }

    // UX-07 — notifications are observed at the plugin root, not inside a mounted surface: the
    // observer is keyed on (root_swarm_id, transition, seq) and survives collapse, remount and a
    // second live swarm. A lifecycle event flushes anything a collapsed band could not surface.
    const notifyHooks = () => makeRootSwarmNotifyHooks(ctx, (key, ...args) => ctx.i18n.t(key, ...args))
    ctx.onDispose(resetRootSwarmNotifications)

    const saved = ctx.storage.get(UI_KEY, null)
    if (saved && typeof saved === 'object') $ui.set(prune(saved))
    const stopPersist = $ui.listen(state => ctx.storage.set(UI_KEY, state))
    ctx.onDispose(stopPersist)

    if (typeof ctx.onEvent === 'function') {
      const prefix = `plugin.${ID}.`
      const stopEvents = ctx.onEvent('*', ev => {
        const type = String((ev && ev.type) || '')
        if (!type.startsWith(prefix)) return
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
          evtName.startsWith('board.') ||
          evtName.startsWith('lifecycle.') ||
          evtName.startsWith('scope.') ||
          evtName.startsWith('scope_') ||
          evtName.startsWith('step.') ||
          evtName.startsWith('telemetry.')
        ) {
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
      // Settings page and mounted surfaces (refetch + motion pref) without reloading Hermes.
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

    ctx.register({
      id: 'surface',
      area: 'composer.top',
      render: () => jsx(SwarmSurface, { ctx })
    })

    ctx.register({
      id: 'swarm-action',
      area: 'composer.actions',
      render: () => jsx(SwarmActionButton, { ctx })
    })

    ctx.register({
      id: 'swarm-past',
      area: 'composer.actions',
      render: () => jsx(SwarmPastAction, { ctx })
    })

    if (typeof ctx.registerStatusBarItem === 'function') {
      const stopSb = ctx.registerStatusBarItem({
        id: 'swarm-status',
        align: 'right',
        render: () => jsx(SwarmStatusBarPill, { ctx })
      })
      if (typeof stopSb === 'function') ctx.onDispose(stopSb)
    } else if (typeof ctx.registerSlot === 'function') {
      const stopSb = ctx.registerSlot('statusBar.right', {
        id: 'swarm-status',
        render: () => jsx(SwarmStatusBarPill, { ctx })
      })
      if (typeof stopSb === 'function') ctx.onDispose(stopSb)
    }

    if (typeof ctx.registerKanbanCardBadges === 'function') {
      const stopKb = ctx.registerKanbanCardBadges({
        id: 'swarm-kanban-badges',
        resolve: card => {
          const id = String((card && (card.swarm_id || card.scope_id)) || '').trim()
          if (!id) return []
          return [{ id: 'swarm-badge', label: `Swarm ${id.slice(0, 8)}`, tone: 'accent' }]
        }
      })
      if (typeof stopKb === 'function') ctx.onDispose(stopKb)
    }

    // UX-10 — a real Settings ▸ Plugins page: five quick engine controls plus the collapsible
    // schema-driven Advanced section for every remaining manifest key.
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

    let dispose = labels()
    ctx.i18n.onLocaleChange(() => {
      dispose()
      dispose = labels()
    })
    ctx.onDispose(() => dispose())
  }
}

export default HermesSwarmPlugin

/** Standalone `GET /ui` shell entry point (see 13c-standalone.js). */
export function mountStandalone(target, options = {}) {
  return executeStandaloneMount(HermesSwarmPlugin, target, options)
}

export function standaloneAutoMount() {
  return scheduleStandaloneMount(HermesSwarmPlugin)
}

if (typeof window !== 'undefined') {
  try {
    window.HermesSwarmStandalone = {
      budgetBytes: STANDALONE_MOUNT_BUDGET_BYTES,
      createContext: createStandaloneContext,
      mount: mountStandalone,
      plugin: HermesSwarmPlugin,
      readConfig: readStandaloneConfig
    }
    window.__HSW_STANDALONE_MOUNT__ = mountStandalone
  } catch {
    /* ignore frozen globals */
  }
  scheduleStandaloneMount(HermesSwarmPlugin)
}

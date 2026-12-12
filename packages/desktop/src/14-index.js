// ── registration ──────────────────────────────────────────────────────────

export default {
  id: ID,
  name: 'Hermes Swarm',
  description:
    'In-session swarm cockpit above this session’s composer: Overview, Board, Members, and interactive Graph.',
  defaultEnabled: true,

  register(ctx) {
    ensureStyle(fn => ctx.onDispose(fn))
    ctx.onDispose(disposeFxLayer)
    ctx.onDispose(disposeAvatarFx)
    ctx.i18n.register({ en: EN, ar: AR })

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
        }
      })
      if (typeof stopEvents === 'function') ctx.onDispose(stopEvents)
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

    if (typeof ctx.registerSettingsPage === 'function') {
      const stopSet = ctx.registerSettingsPage({
        id: 'swarm-settings',
        title: ctx.i18n.t('v20.settingsTitle'),
        render: () =>
          jsxs('div', {
            className: 'hsw-section',
            children: [
              jsx('div', { className: 'hsw-section-label', children: ctx.i18n.t('v20.settingsTitle') }, 't'),
              jsx('div', { className: 'hsw-dim', children: ctx.i18n.t('v20.settingsDesc', resolvePluginVersion()) }, 'd')
            ]
          })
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

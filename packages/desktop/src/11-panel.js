// ── files cockpit & command palette ──────────────────────────────────────

const FilesTab = memo(function FilesTab({ t, ctx, viewer = '', scopeId, data, onSelectMember, onOpenBoardSeq, onSelectScope }) {
  const [filter, setFilter] = useState('all')
  const [query, setQuery] = useState('')
  const [openKey, setOpenKey] = useState('')

  const files = useMemo(() => normalizeFilesData(data), [data])
  const members = data.members || []
  const isAllView = (data.scopes_tree || []).length > 1
  const q = query.trim().toLowerCase()

  useEffect(() => {
    const counts = {
      all: files.all.length + files.locks.length,
      images: files.images.length,
      diffs: files.diffs.length,
      notes: files.notes.length,
      checks: files.checks.length
    }
    if (filter !== 'all' && (counts[filter] || 0) === 0) setFilter('all')
  }, [filter, files.all.length, files.locks.length, files.images.length, files.diffs.length, files.notes.length, files.checks.length])

  const resolveProducerSession = item => {
    if (!item) return ''
    if (item.producer_session) return String(item.producer_session)
    const target = cleanHandle(item.producer_label || '').toLowerCase()
    if (!target) return ''
    const hit = members.find(m => cleanHandle(m.name || m.role || '').toLowerCase() === target)
    return hit && hit.session ? String(hit.session) : ''
  }

  const matchesQuery = item => {
    if (!q) return true
    return [item.name, item.path, item.producer_label, item.type, item.kind, item.friendly_kind, item.summary, item.scope_label]
      .some(v => String(v || '').toLowerCase().includes(q))
  }

  const filteredImages = useMemo(() => {
    if (filter !== 'all' && filter !== 'images') return []
    return files.images.filter(matchesQuery)
  }, [files.images, filter, q])

  const filteredList = useMemo(() => {
    const src =
      filter === 'images'
        ? []
        : filter === 'diffs'
          ? files.diffs
          : filter === 'notes'
            ? files.notes
            : filter === 'checks'
              ? files.checks
              : [...files.diffs, ...files.notes, ...files.checks]
    return src.filter(matchesQuery)
  }, [files.diffs, files.notes, files.checks, filter, q])

  if (!files.all.length && !files.locks.length) {
    return jsx(PanelEmpty, {
      icon: 'file',
      title: t('files.empty'),
      description: t('files.emptyHint')
    })
  }

  const filterOptions = [
    { id: 'all', label: t('files.filterAll'), count: files.all.length },
    { id: 'images', label: t('files.filterImages'), count: files.images.length },
    { id: 'diffs', label: t('files.filterDiffs'), count: files.diffs.length },
    { id: 'notes', label: t('files.filterNotes'), count: files.notes.length },
    { id: 'checks', label: t('files.filterChecks'), count: files.checks.length }
  ]

  const shownAny = filteredImages.length > 0 || filteredList.length > 0 || (filter === 'all' && files.locks.length > 0 && !q)

  return jsxs('div', {
    className: 'hsw-files',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-toolbar',
          children: [
            jsx(
              'div',
              {
                className: 'hsw-search-wrap',
                children: jsx(SearchField, {
                  value: query,
                  onChange: setQuery,
                  variant: 'box',
                  placeholder: t('files.search'),
                  'aria-label': t('files.search'),
                  containerClassName: 'hsw-search'
                })
              },
              'search'
            ),
            jsx(
              'div',
              {
                className: 'hsw-triage-bar',
                role: 'tablist',
                'aria-label': t('files.title'),
                children: filterOptions.map(opt => {
                  const isEmpty = opt.id !== 'all' && opt.count === 0
                  return jsxs(
                    'button',
                    {
                      type: 'button',
                      role: 'tab',
                      'aria-selected': filter === opt.id,
                      disabled: isEmpty,
                      'aria-disabled': isEmpty ? 'true' : undefined,
                      className: cn('hsw-filter-pill', filter === opt.id && 'is-on', isEmpty && 'is-disabled'),
                      onClick: isEmpty ? undefined : () => setFilter(opt.id),
                      children: [
                        jsx('span', { children: opt.label }, 'l'),
                        opt.count > 0 ? jsx('span', { className: 'hsw-mono hsw-dim', children: ` ${opt.count}` }, 'c') : null
                      ]
                    },
                    opt.id
                  )
                })
              },
              'filters'
            )
          ]
        },
        'bar'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-files-scroll',
          children: [
            files.locks.length > 0 && filter === 'all' && !q
              ? jsxs(
                  'div',
                  {
                    className: 'hsw-locks-strip hsw-card',
                    children: [
                      jsx('span', { className: 'hsw-section-label-inline', children: t('files.locksTitle', files.locks.length) }, 'lbl'),
                      ...files.locks.map((lk, idx) => {
                        const holder = cleanHandle(lk.holder_label || lk.owner_label || '')
                        const sid = resolveProducerSession({ producer_session: lk.holder_session, producer_label: holder })
                        const rawLockPath = String(lk.item || lk.path || '')
                        const dispLockPath = lk.display_path || shortPath(rawLockPath)
                        return jsxs(
                          'span',
                          {
                            className: 'hsw-lock-pill',
                            title: rawLockPath || dispLockPath,
                            children: [
                              jsx('span', { 'aria-hidden': 'true', children: '🔒' }, 'ico'),
                              jsx('span', { className: 'hsw-mono', children: dispLockPath }, 'it'),
                              holder
                                ? sid && onSelectMember
                                  ? jsx(
                                      'button',
                                      {
                                        type: 'button',
                                        className: 'hsw-link hsw-mono',
                                        onClick: () => onSelectMember(sid),
                                        children: `@${holder}`
                                      },
                                      'hl'
                                    )
                                  : jsx('span', { className: 'hsw-muted', children: `@${holder}` }, 'hl')
                                : null
                            ]
                          },
                          `lk-${lk.item || idx}`
                        )
                      })
                    ]
                  },
                  'locks'
                )
              : null,
            filteredImages.length > 0
              ? jsxs(
                  'section',
                  {
                    className: 'hsw-section',
                    children: [
                      jsx('div', { className: 'hsw-section-label', children: t('files.filterImages') }, 'lbl'),
                      jsx(
                        'div',
                        {
                          className: 'hsw-files-gallery',
                          children: filteredImages.map((img, idx) => {
                            const key = String(img.sha256 || img.artifact_id || img.id || img.name || idx)
                            const artScope = img.scope_id || (scopeId === 'all' ? '' : scopeId || '')
                            const sid = resolveProducerSession(img)
                            return jsxs(
                              'div',
                              {
                                className: 'hsw-card hsw-file-thumb-card',
                                children: [
                                  jsx(AttachmentThumb, { t, ctx, viewer, scopeId: artScope, att: img }, 'th'),
                                  jsxs(
                                    'div',
                                    {
                                      className: 'hsw-file-thumb-meta',
                                      children: [
                                        jsx('span', { className: 'hsw-file-thumb-name hsw-mono', title: img.name || '', children: shortPath(img.name || img.caption || t('attachments.image')) }, 'nm'),
                                        img.producer_label
                                          ? sid && onSelectMember
                                            ? jsx(
                                                'button',
                                                {
                                                  type: 'button',
                                                  className: 'hsw-link hsw-mono',
                                                  onClick: () => onSelectMember(sid),
                                                  children: `@${cleanHandle(img.producer_label)}`
                                                },
                                                'pr'
                                              )
                                            : jsx('span', { className: 'hsw-muted hsw-mono', children: `@${cleanHandle(img.producer_label)}` }, 'pr')
                                          : null
                                      ]
                                    },
                                    'mt'
                                  )
                                ]
                              },
                              `img-${key}`
                            )
                          })
                        },
                        'gal'
                      )
                    ]
                  },
                  'img-sec'
                )
              : null,
            filteredList.length > 0
              ? jsx(
                  'div',
                  {
                    className: 'hsw-files-list',
                    children: filteredList.map((item, idx) => {
                      const key = String(item.sha256 || item.artifact_id || item.id || `${item.name || 'f'}-${idx}`)
                      const artScope = item.scope_id || (scopeId === 'all' ? '' : scopeId || '')
                      const canOpen = Boolean(item.sha256 || item.artifact_id || item.id || item.text || item.body)
                      const isOpen = openKey === key
                      const sid = resolveProducerSession(item)
                      return jsxs(
                        'div',
                        {
                          className: 'hsw-card hsw-file-card',
                          children: [
                            jsxs(
                              'div',
                              {
                                className: 'hsw-file-card-top',
                                children: [
                                  jsx('span', { className: cn('hsw-chip', isNoteFileEntry(item) && 'is-kind-note'), children: item.friendly_kind || friendlyArtifactType(t, item.type || item.kind, item) }, 'tp'),
                                  jsx(
                                    FileChip,
                                    {
                                      t,
                                      ctx,
                                      scopeId: artScope,
                                      att: item,
                                      expanded: isOpen,
                                      onToggle: canOpen ? () => setOpenKey(cur => (cur === key ? '' : key)) : undefined
                                    },
                                    'fc'
                                  ),
                                  item.lock_holder
                                    ? jsx('span', { className: 'hsw-chip', title: `Locked by @${cleanHandle(item.lock_holder)}`, children: `🔒 @${cleanHandle(item.lock_holder)}` }, 'lk')
                                    : null,
                                  Number(item.annotations_count) > 0
                                    ? jsx('span', { className: 'hsw-chip hsw-mono', title: t('files.annotations'), children: `💬 ${Number(item.annotations_count)}` }, 'ac')
                                    : null,
                                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                                  isAllView && item.scope_label && item.scope_id && onSelectScope
                                    ? jsx(
                                        'button',
                                        {
                                          type: 'button',
                                          className: 'hsw-chip hsw-scope-chip',
                                          onClick: () => onSelectScope(item.scope_id),
                                          children: item.scope_label
                                        },
                                        'sc'
                                      )
                                    : null,
                                  item.board_seq && onOpenBoardSeq
                                    ? jsx(
                                        'button',
                                        {
                                          type: 'button',
                                          className: 'hsw-esc-chip hsw-mono',
                                          onClick: () => onOpenBoardSeq(item.board_seq),
                                          children: `#${item.board_seq}`
                                        },
                                        'seq'
                                      )
                                    : null,
                                  item.producer_label
                                    ? sid && onSelectMember
                                      ? jsx(
                                          'button',
                                          {
                                            type: 'button',
                                            className: 'hsw-link hsw-mono',
                                            onClick: () => onSelectMember(sid),
                                            children: `@${cleanHandle(item.producer_label)}`
                                          },
                                          'pr'
                                        )
                                      : jsx('span', { className: 'hsw-muted hsw-mono', children: `@${cleanHandle(item.producer_label)}` }, 'pr')
                                    : null
                                ]
                              },
                              'top'
                            ),
                            Array.isArray(item.rubric || (item.meta && item.meta.rubric)) &&
                            (item.rubric || item.meta.rubric).length
                              ? jsx(
                                  'div',
                                  {
                                    className: 'hsw-rubric-card',
                                    children: (item.rubric || item.meta.rubric).map((ax, rIdx) => {
                                      const sc = Number(ax.score ?? 0) || 0
                                      const mx = Math.max(1, Number(ax.max ?? ax.max_score ?? 100) || 100)
                                      const pct = Math.max(0, Math.min(100, Math.round((sc / mx) * 100)))
                                      const passed = ax.pass != null ? Boolean(ax.pass) : pct >= 70
                                      return jsxs(
                                        'div',
                                        {
                                          className: 'hsw-rubric-row',
                                          children: [
                                            jsx('span', { className: 'hsw-rubric-axis hsw-ellipsis', children: String(ax.axis || ax.name || `Axis ${rIdx + 1}`) }, 'ax'),
                                            jsx(
                                              'span',
                                              {
                                                className: cn('hsw-rubric-pill', passed ? 'is-pass' : 'is-fail'),
                                                children: passed ? t('v20.rubricPass') : t('v20.rubricFail')
                                              },
                                              'pf'
                                            ),
                                            jsx(
                                              'div',
                                              {
                                                className: 'hsw-rubric-bar',
                                                children: jsx('div', { className: cn('hsw-rubric-fill', passed ? 'is-pass' : 'is-fail'), style: { width: `${pct}%` } }, 'fl')
                                              },
                                              'br'
                                            ),
                                            jsx('span', { className: 'hsw-mono hsw-dim hsw-tabular', children: `${sc}/${mx}` }, 'sc')
                                          ]
                                        },
                                        `rb-${rIdx}`
                                      )
                                    })
                                  },
                                  'rubric'
                                )
                              : null,
                            isOpen && canOpen
                              ? jsx(
                                  FilePreviewDrawer,
                                  {
                                    t,
                                    ctx,
                                    viewer,
                                    scopeId: artScope,
                                    att: item,
                                    onClose: () => setOpenKey('')
                                  },
                                  'pv'
                                )
                              : null
                          ]
                        },
                        `fl-${key}`
                      )
                    })
                  },
                  'list-sec'
                )
              : null,
            !shownAny
              ? jsx(PanelEmpty, {
                  icon: 'search',
                  title: t('files.noMatch'),
                  description: t('files.emptyHint')
                }, 'nomatch')
              : null
          ]
        },
        'scroll'
      )
    ]
  })
})

const CommandPalette = memo(function CommandPalette({
  t,
  open,
  data,
  onClose,
  onSelectTab,
  onSelectGraphMode,
  onSelectMember,
  onSelectWorkstream,
  onToggleFx,
  onExportBundle
}) {
  const [query, setQuery] = useState('')
  const [activeIdx, setActiveIdx] = useState(0)
  const inputRef = useRef(null)

  const allItems = useMemo(() => {
    const d = data || {}
    const out = []
    for (const tb of TABS) {
      out.push({
        id: `tab:${tb}`,
        section: t('palette.sectionNav'),
        label: t(`tab.${tb}`),
        meta: tb === 'graph' ? t('graph.hive') : '',
        run: () => onSelectTab(tb)
      })
    }
    out.push({
      id: 'graph:mentions',
      section: t('palette.sectionNav'),
      label: `${t('tab.graph')} · ${t('graph.mentions')}`,
      meta: '',
      run: () => onSelectGraphMode('mentions')
    })
    out.push({
      id: 'graph:timeline',
      section: t('palette.sectionNav'),
      label: `${t('tab.graph')} · ${t('graph.timeline')}`,
      meta: '',
      run: () => onSelectGraphMode('timeline')
    })
    out.push({
      id: 'act:fx',
      section: t('palette.sectionActions'),
      label: t('palette.actionMotion'),
      meta: '',
      run: onToggleFx
    })
    out.push({
      id: 'act:export',
      section: t('palette.sectionActions'),
      label: t('palette.actionExport'),
      meta: 'JSON',
      run: onExportBundle
    })
    for (const ws of deriveWorkstreamsFallback(d)) {
      out.push({
        id: `ws:${ws.id}`,
        section: t('palette.sectionThreads'),
        label: String(ws.title || ws.id),
        meta: stateWord(t, { state: (ws.status || (ws.disp && ws.disp.state) || '') }),
        run: () => onSelectWorkstream(ws.id)
      })
    }
    for (const m of d.members || []) {
      const nm = cleanHandle(label(m))
      if (!nm || !m.session) continue
      out.push({
        id: `mem:${m.session}`,
        section: t('palette.sectionMembers'),
        label: `@${nm}`,
        meta: friendlyRoleLabel(m.role_profile || m.kind || ''),
        run: () => onSelectMember(m.session)
      })
    }
    return out
  }, [data, t, onSelectTab, onSelectGraphMode, onSelectMember, onSelectWorkstream, onToggleFx, onExportBundle])

  const q = query.trim().toLowerCase()
  const filtered = useMemo(() => {
    if (!q) return allItems
    return allItems.filter(it => `${it.section} ${it.label} ${it.meta}`.toLowerCase().includes(q))
  }, [allItems, q])

  useEffect(() => {
    if (!open) return undefined
    setQuery('')
    setActiveIdx(0)
    const id = typeof requestAnimationFrame === 'function' ? requestAnimationFrame(() => inputRef.current && inputRef.current.focus()) : null
    return () => {
      if (id && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(id)
    }
  }, [open])

  useEffect(() => {
    if (activeIdx >= filtered.length) setActiveIdx(Math.max(0, filtered.length - 1))
  }, [filtered.length, activeIdx])

  if (!open) return null

  const runItem = item => {
    if (!item) return
    onClose()
    item.run()
  }

  return jsx('div', {
    className: 'hsw-palette-backdrop',
    role: 'presentation',
    onClick: e => {
      if (e.target === e.currentTarget) onClose()
    },
    children: jsxs('div', {
      className: 'hsw-palette-dialog',
      role: 'dialog',
      'aria-modal': 'true',
      'aria-label': t('palette.label'),
      onKeyDown: ev => {
        if (ev.key === 'Escape') {
          ev.stopPropagation()
          onClose()
          return
        }
        if (ev.key === 'ArrowDown') {
          ev.preventDefault()
          if (filtered.length) setActiveIdx(i => (i + 1) % filtered.length)
          return
        }
        if (ev.key === 'ArrowUp') {
          ev.preventDefault()
          if (filtered.length) setActiveIdx(i => (i - 1 + filtered.length) % filtered.length)
          return
        }
        if (ev.key === 'Enter' && filtered[activeIdx]) {
          ev.preventDefault()
          runItem(filtered[activeIdx])
        }
      },
      children: [
        jsxs(
          'div',
          {
            className: 'hsw-palette-input-wrap',
            children: [
              jsx('span', { className: 'hsw-dim hsw-mono', 'aria-hidden': 'true', children: '⌘K' }, 'ico'),
              jsx(
                'input',
                {
                  ref: inputRef,
                  type: 'text',
                  className: 'hsw-palette-input',
                  value: query,
                  placeholder: t('palette.placeholder'),
                  'aria-label': t('palette.placeholder'),
                  onChange: ev => {
                    setQuery(ev.target.value)
                    setActiveIdx(0)
                  }
                },
                'inp'
              )
            ]
          },
          'top'
        ),
        jsx(
          'div',
          {
            className: 'hsw-palette-list',
            role: 'listbox',
            children: filtered.length
              ? filtered.map((it, idx) =>
                  jsxs(
                    'button',
                    {
                      type: 'button',
                      role: 'option',
                      'aria-selected': idx === activeIdx,
                      className: cn('hsw-palette-item', idx === activeIdx && 'is-active'),
                      onMouseEnter: () => setActiveIdx(idx),
                      onClick: () => runItem(it),
                      children: [
                        jsx('span', { className: 'hsw-palette-sec', children: it.section }, 'sc'),
                        jsx('span', { className: 'hsw-palette-lbl', children: it.label }, 'lb'),
                        it.meta ? jsx('span', { className: 'hsw-palette-meta hsw-mono', children: it.meta }, 'mt') : null
                      ]
                    },
                    it.id
                  )
                )
              : jsx('div', { className: 'hsw-palette-empty hsw-dim', children: t('palette.empty') }, 'emp')
          },
          'list'
        ),
        jsx('div', { className: 'hsw-palette-foot hsw-dim', children: t('palette.hint') }, 'foot')
      ]
    })
  })
})

// ── the panel ─────────────────────────────────────────────────────────────

const Panel = memo(function Panel({
  t,
  ctx,
  viewer,
  scopeId,
  data,
  ui,
  uiKey,
  tab,
  height,
  wsLive,
  selectedMember,
  onSelectMember,
  onTab,
  onSelectScope,
  onClose,
  onAsk,
  onOpenSession,
  onMutate,
  onLoadOlderBoard,
  telemetry,
  storedSession = '',
  surface = 'cockpit'
}) {
  const [activeWorkstreamId, setActiveWorkstreamId] = useState(null)
  const [workstreamFilter, setWorkstreamFilter] = useState('all')
  const [highlightSeq, setHighlightSeq] = useState(null)
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [pastOpen, setPastOpen] = useState(false)
  const [graphLaunch, setGraphLaunch] = useState({ mode: 'hive', nonce: 0 })
  const [lastSyncMs, setLastSyncMs] = useState(0)
  const { mountId } = useContext(PaneContext)
  const fxMode = useFxMode()
  const ref = useRef(null)
  const dragRef = useRef(null)
  useCelebrationWatcher(ref, data, fxMode)

  useEffect(() => {
    _mountedPanes.add(mountId)
    return () => {
      _mountedPanes.delete(mountId)
      if (_lastActivePaneId === mountId) _lastActivePaneId = ''
      closeMascotInspector(mountId)
      closeLightbox(mountId)
    }
  }, [mountId])

  useEffect(() => {
    setWorkstreamFilter('all')
  }, [scopeId])

  useEffect(() => {
    setActiveWorkstreamId(null)
    setWorkstreamFilter('all')
    setHighlightSeq(null)
    setPaletteOpen(false)
    setPastOpen(false)
    closeMascotInspector(mountId)
    closeLightbox(mountId)
  }, [viewer, mountId])

  useEffect(() => {
    setLastSyncMs(Date.now())
  }, [data, telemetry])

  useEffect(() => {
    if (tab !== 'members') onSelectMember(null)
    if (tab !== 'overview') setActiveWorkstreamId(null)
  }, [tab, onSelectMember])

  useEffect(() => {
    const onGlobalKey = event => {
      if ((event.ctrlKey || event.metaKey) && String(event.key || '').toLowerCase() === 'k') {
        const rootEl = ref.current
        const activeEl = typeof document !== 'undefined' ? document.activeElement : null
        const isFocusedHere = Boolean(rootEl && activeEl && rootEl.contains(activeEl))
        const isSinglePane = _mountedPanes.size <= 1
        const isLastActive = Boolean(_lastActivePaneId && _lastActivePaneId === mountId)
        if (!isFocusedHere && !isSinglePane && !isLastActive) return
        event.preventDefault()
        event.stopPropagation()
        setPaletteOpen(v => !v)
        return
      }
      if (event.key === 'Escape' && paletteOpen) {
        event.preventDefault()
        event.stopPropagation()
        setPaletteOpen(false)
      }
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('keydown', onGlobalKey)
      return () => window.removeEventListener('keydown', onGlobalKey)
    }
    return undefined
  }, [paletteOpen, mountId])

  useEffect(() => {
    const onKey = event => {
      if (event.key !== 'Escape') return
      if (pastOpen) {
        event.stopPropagation()
        setPastOpen(false)
        return
      }
      if (paletteOpen) {
        event.stopPropagation()
        setPaletteOpen(false)
        return
      }
      if (getMascotInspectorFor(mountId)) {
        event.stopPropagation()
        closeMascotInspector(mountId)
        return
      }
      if (getLightboxFor(mountId)) {
        event.stopPropagation()
        closeLightbox(mountId)
        return
      }
      if (selectedMember) {
        event.stopPropagation()
        onSelectMember(null)
        return
      }
      if (activeWorkstreamId) {
        event.stopPropagation()
        setActiveWorkstreamId(null)
        return
      }
      onClose()
    }
    const node = ref.current
    if (!node) return undefined
    node.addEventListener('keydown', onKey)
    return () => node.removeEventListener('keydown', onKey)
  }, [pastOpen, paletteOpen, selectedMember, activeWorkstreamId, onClose, onSelectMember, mountId])

  const onPointerDown = useCallback(
    event => {
      event.preventDefault()
      const startY = event.clientY
      const startH = ref.current ? ref.current.getBoundingClientRect().height : Number(height) || DEFAULT_H
      dragRef.current = { startY, startH }
      const move = e => {
        const delta = dragRef.current.startY - e.clientY
        const next = Math.max(MIN_H, Math.min(window.innerHeight * MAX_FRACTION, dragRef.current.startH + delta))
        if (uiKey) setHeight(uiKey, Math.round(next))
      }
      const up = () => {
        window.removeEventListener('pointermove', move)
        window.removeEventListener('pointerup', up)
      }
      window.addEventListener('pointermove', move)
      window.addEventListener('pointerup', up)
    },
    [height, uiKey]
  )

  const openMemberDrawer = useCallback(
    session => {
      if (!session) return
      onTab('members')
      onSelectMember(session)
    },
    [onTab, onSelectMember]
  )

  const openBoardSeq = useCallback(
    seq => {
      onTab('board')
      if (seq) setHighlightSeq(Number(seq))
    },
    [onTab]
  )

  const openWorkstream = useCallback(
    wsId => {
      onTab('overview')
      setActiveWorkstreamId(wsId || null)
    },
    [onTab]
  )

  const filterWorkstreamTab = useCallback(
    (wsId, targetTab) => {
      setWorkstreamFilter(wsId || 'all')
      if (targetTab === 'members') onSelectMember(null)
      if (targetTab) onTab(targetTab)
    },
    [onTab, onSelectMember]
  )

  const handleToggleFx = useCallback(() => {
    setFxMode($fxMode.get() === 'lite' ? 'full' : 'lite')
  }, [])

  const handleExportBundle = useCallback(() => {
    exportSwarmBundle(data, telemetry)
  }, [data, telemetry])

  const handleSelectGraphMode = useCallback(
    modeName => {
      setGraphLaunch(prev => ({ mode: modeName || 'hive', nonce: prev.nonce + 1 }))
      onTab('graph')
    },
    [onTab]
  )

  const body =
    tab === 'overview'
      ? jsx(Overview, {
          t,
          ctx,
          viewer,
          scopeId,
          data,
          telemetry,
          activeWorkstreamId,
          onSelectWorkstream: setActiveWorkstreamId,
          onSelectScope,
          onSelectMember: openMemberDrawer,
          onOpenBoardSeq: openBoardSeq,
          onFilterBoard: wsId => filterWorkstreamTab(wsId, 'board'),
          onFilterMembers: wsId => filterWorkstreamTab(wsId, 'members'),
          onOpenFiles: () => onTab('files'),
          onMutate
        })
      : tab === 'board'
        ? jsx(Board, {
            t,
            ctx,
            viewer,
            scopeId,
            data,
            onAsk,
            onSelectScope,
            highlightSeq,
            onClearHighlight: () => setHighlightSeq(null),
            onLoadOlderBoard,
            workstreamFilter,
            onWorkstreamFilter: setWorkstreamFilter
          })
        : tab === 'members'
          ? jsx(Members, {
              t,
              ctx,
              viewer,
              scopeId,
              data,
              telemetry,
              wsLive,
              selected: selectedMember,
              onSelect: m => onSelectMember(m ? m.session : null),
              onSelectScope,
              onAsk,
              onOpenSession,
              onMutate,
              workstreamFilter,
              onWorkstreamFilter: setWorkstreamFilter
            })
          : tab === 'files'
            ? jsx(FilesTab, {
                t,
                ctx,
                viewer,
                scopeId,
                data,
                onSelectMember: openMemberDrawer,
                onOpenBoardSeq: openBoardSeq,
                onSelectScope
              })
            : tab === 'past'
              ? jsx(PastSwarmsPanel, {
                  t,
                  ctx,
                  viewer,
                  storedSession,
                  onMutate,
                  selectedId: uiAt(ui, uiKey, 'pastSwarm') || '',
                  onSelect: id => setPastSwarm(uiKey, id)
                })
              : jsx(GraphTab, {
                state: data,
                onSelectMember: openMemberDrawer,
                onOpenBoardSeq: openBoardSeq,
                onSelectWorkstream: openWorkstream,
                initialMode: graphLaunch.mode,
                modeNonce: graphLaunch.nonce,
                ctx,
                viewer,
                scopeId,
                onMutate,
                t
              })

  const swarmShort = ((data.root_swarm || data.swarm || {}).short) || 'room'
  const panelHeight = height ? `${Math.max(MIN_H, Number(height) || DEFAULT_H)}px` : `${DEFAULT_H}px`

  return jsxs('section', {
    ref,
    id: `hsw-panel-${swarmShort}`,
    className: 'hsw-panel',
    role: 'region',
    'aria-label': t('panel.label'),
    'data-mount-id': mountId,
    'data-hsw-surface': surface,
    onPointerDownCapture: () => {
      _lastActivePaneId = mountId
    },
    onFocusCapture: () => {
      _lastActivePaneId = mountId
    },
    style: { height: panelHeight },
    children: [
      jsx(
        'div',
        {
          className: 'hsw-resize',
          role: 'separator',
          'aria-orientation': 'horizontal',
          'aria-label': t('panel.resize'),
          onPointerDown
        },
        'resize'
      ),
      jsx(
        Head,
        {
          t,
          data,
          tab,
          onTab,
          onClose,
          onOpenPalette: () => setPaletteOpen(true),
          onExportBundle: handleExportBundle,
          onOpenPast: () => setPastOpen(true)
        },
        'head'
      ),
      jsx(Breadcrumbs, { t, data, onSelectScope }, 'crumbs'),
      jsx('div', { className: 'hsw-body', children: body }, 'body'),
      jsx(Foot, { t, data, telemetry, now: 0, lastSyncMs }, 'foot'),
      jsx(MediaLightbox, { t, ctx, viewer, fxMode }, 'lightbox'),
      jsx(MascotStudioModal, { t, data, telemetry, onSelectMember: openMemberDrawer, fxMode }, 'studio'),
      jsx(
        CommandPalette,
        {
          t,
          open: paletteOpen,
          data,
          onClose: () => setPaletteOpen(false),
          onSelectTab: onTab,
          onSelectGraphMode: handleSelectGraphMode,
          onSelectMember: openMemberDrawer,
          onSelectWorkstream: openWorkstream,
          onToggleFx: handleToggleFx,
          onExportBundle: handleExportBundle
        },
        'palette'
      ),
      pastOpen
        ? jsx(
            PastSwarmsDrawer,
            {
              t,
              ctx,
              viewer,
              storedSession,
              onMutate,
              onClose: () => setPastOpen(false)
            },
            'past'
          )
        : null
    ]
  })
})

function useSwarmHostNotifications(ctx, data, t) {
  const prevRef = useRef(null)
  const lastKeyRef = useRef('')

  useEffect(() => {
    if (!data || data.ok !== true) return
    const status = data.status || {}
    const awaiting = data.awaiting || {}
    const camp = data.campaign && typeof data.campaign === 'object' ? data.campaign : null
    const prefs = data.ui_prefs && typeof data.ui_prefs === 'object' ? data.ui_prefs : {}
    const allowNotify = prefs.notify_on_complete !== false
    const closed = Boolean(status.closed)
    const needsYou = !closed && Boolean(awaiting.needs_you ?? (data.overview && data.overview.needs_you))
    const campState = camp ? String(camp.state || '').toLowerCase() : ''
    const curEpoch = camp ? Number(camp.current_epoch) || 0 : 0
    const budgetSt = camp && camp.budget_status ? String(camp.budget_status.status || '').toLowerCase() : ''
    const title = String((data.root_swarm && data.root_swarm.title) || (data.overview && data.overview.goal_title) || 'Hermes Swarm')
    const prog = (data.overview && data.overview.summary_progress) || {}
    const done = Number(prog.done_only ?? prog.done) || 0
    const total = Number(prog.total) || 0

    const prev = prevRef.current
    prevRef.current = { closed, needsYou, campState, curEpoch, budgetSt }
    if (!prev) return

    const emitNotify = (key, body) => {
      if (!allowNotify || lastKeyRef.current === key) return
      lastKeyRef.current = key
      try {
        if (ctx && ctx.os && typeof ctx.os.notify === 'function') {
          ctx.os.notify({ title, body })
        }
      } catch {
        /* isolate host notify */
      }
    }
    const emitPet = text => {
      try {
        if (ctx && ctx.pet && typeof ctx.pet.say === 'function') {
          ctx.pet.say(text)
        }
      } catch {
        /* isolate host pet */
      }
    }

    if (!prev.closed && closed) {
      const msg = t ? t('campaign.notifyComplete', done, total) : `Swarm completed (${done}/${total} tasks).`
      emitNotify(`closed:${done}:${total}`, msg)
      emitPet(msg)
    } else if (camp && prev.campState !== campState && (campState === 'converged' || campState === 'completed')) {
      const msg = t ? t('campaign.notifyConverged', curEpoch) : `Campaign converged at Epoch E${curEpoch}.`
      emitNotify(`converged:${curEpoch}`, msg)
      emitPet(msg)
    } else if (!prev.needsYou && needsYou) {
      emitNotify(`needs_you:${data.board_head_seq || 0}`, t ? t('campaign.notifyNeedsYou') : 'Swarm needs your decision.')
    } else if (camp && ((prev.budgetSt !== 'freeze_100' && budgetSt === 'freeze_100') || (prev.campState !== 'paused' && campState === 'paused'))) {
      emitNotify(`paused:${curEpoch}:${budgetSt}`, t ? t('campaign.notifyPaused') : 'Campaign paused (budget or user stop).')
    } else if (camp && curEpoch > prev.curEpoch && prev.curEpoch > 0) {
      emitPet(t ? t('campaign.petEpoch', prev.curEpoch, curEpoch) : `Epoch E${prev.curEpoch} verified — advancing to E${curEpoch}!`)
    }
  }, [ctx, data, t])
}

// ── surface ───────────────────────────────────────────────────────────────

function SwarmSurface({ ctx }) {
  const t = usePluginI18n(ID)
  const { sessionId, storedSessionId } = useComposerSession()
  const viewer = sessionId || ''
  const effStoredSession = storedSessionId || ''
  const uiKey = effStoredSession || viewer
  const ui = useValue($ui)
  const fxMode = useFxMode()
  const expanded = Boolean(uiKey && uiAt(ui, uiKey, 'expanded'))
  const rawTab = uiAt(ui, uiKey, 'tab')
  const tab = TABS.includes(rawTab) ? rawTab : 'overview'
  const rawScopeId = uiKey ? uiAt(ui, uiKey, 'scopeId') : undefined
  const scopeId = rawScopeId !== undefined ? String(rawScopeId || '') : 'all'
  const height = uiKey ? uiAt(ui, uiKey, 'height') || 0 : 0
  const scopeKey = `${viewer}|${scopeId || 'all'}`
  const [selectedMember, setSelectedMember] = useState(null)
  const [pushedState, setPushedState] = useState(null)
  const [pushedTele, setPushedTele] = useState(null)
  const committedRef = useRef({ key: '', rootId: '', headSeq: -1, liveRev: -1, rev: '', data: null })
  const refetchRef = useRef(null)
  const mountIdRef = useRef(null)
  if (mountIdRef.current === null) mountIdRef.current = `hsw-m-${++_mountSeq}`

  useEffect(() => {
    setPushedState(null)
    setPushedTele(null)
  }, [scopeKey])

  useEffect(() => {
    setSelectedMember(null)
    committedRef.current = { key: '', rootId: '', headSeq: -1, liveRev: -1, rev: '', data: null }
    setPushedState(null)
    setPushedTele(null)
  }, [viewer])

  const onStateHint = useCallback(msg => {
    if (msg && (msg.type === 'heartbeat' || msg.type === 'ping')) return
    const force = Boolean(msg && (msg.forceRefresh || isScopeLifecycleEvent(msg.type)))
    if (!force && msg && msg.rev && committedRef.current.rev && String(msg.rev) === committedRef.current.rev) {
      return
    }
    if (typeof refetchRef.current === 'function') refetchRef.current()
  }, [])

  const onScopeReopened = useCallback(
    payload => {
      const stateKey = [ID, 'state', viewer, scopeId || '']
      committedRef.current = { ...committedRef.current, liveRev: -1, rev: '' }
      if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
        SdkQueryClient.setQueryData(stateKey, prev => applyOptimisticReopenState(prev, payload))
      } else {
        setPushedState(prev =>
          prev && prev.key === scopeKey && prev.data ? { key: scopeKey, data: applyOptimisticReopenState(prev.data, payload) } : prev
        )
      }
      if (viewer || effStoredSession) {
        const cur = $swarmStatus.get()
        const keys = [viewer, effStoredSession].filter(Boolean)
        let changed = false
        const next = { ...cur }
        for (const k of keys) {
          if (!cur[k] || cur[k].known !== true || cur[k].open !== true) {
            next[k] = { known: true, open: true }
            changed = true
          }
        }
        if (changed) $swarmStatus.set(next)
      }
    },
    [viewer, effStoredSession, scopeId, scopeKey]
  )

  const onPushPatch = useCallback(
    msg => {
      if (!msg || typeof msg !== 'object') return
      const stateKey = [ID, 'state', viewer, scopeId || '']
      const teleKey = [ID, 'telemetry', viewer, scopeId || '']
      if (msg.type === 'hello') {
        const nextSt = msg.state
        if (nextSt && typeof nextSt === 'object') {
          if (nextSt.ok) syncLiveStreamsFromMembers(nextSt.members)
          if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
            SdkQueryClient.setQueryData(stateKey, prev => reconcileStateData(prev, nextSt))
          } else {
            setPushedState(prev => ({ key: scopeKey, data: reconcileStateData(prev && prev.key === scopeKey ? prev.data : null, nextSt) }))
          }
        }
        if (msg.telemetry && msg.telemetry.ok) {
          if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
            SdkQueryClient.setQueryData(teleKey, msg.telemetry)
          } else {
            setPushedTele({ key: scopeKey, data: msg.telemetry })
          }
        }
        return
      }
      if (msg.type === 'patch') {
        const curBase =
          (SdkQueryClient && typeof SdkQueryClient.getQueryData === 'function' ? SdkQueryClient.getQueryData(stateKey) : null) ||
          (committedRef.current.key === scopeKey ? committedRef.current.data : null)
        const merged = mergeStatePatch(curBase, msg)
        if (merged) {
          if (Array.isArray(merged.members)) syncLiveStreamsFromMembers(merged.members)
          if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
            SdkQueryClient.setQueryData(stateKey, merged)
          } else {
            setPushedState({ key: scopeKey, data: merged })
          }
        } else if (typeof refetchRef.current === 'function') {
          refetchRef.current()
        }
        if (msg.telemetry && msg.telemetry.ok) {
          if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
            SdkQueryClient.setQueryData(teleKey, msg.telemetry)
          } else {
            setPushedTele({ key: scopeKey, data: msg.telemetry })
          }
        }
      }
    },
    [viewer, scopeId, scopeKey]
  )

  const onLaneDelta = useCallback(
    msg => {
      if (!msg || !msg.session_id) return
      const sid = String(msg.session_id)
      const tail = Array.isArray(msg.transcript_tail) ? msg.transcript_tail : []
      const newHead = Number(msg.head) || 0
      const targetScope = scopeId === 'all' ? '' : scopeId || ''
      const memMatch =
        committedRef.current.data && Array.isArray(committedRef.current.data.members)
          ? committedRef.current.data.members.find(m => m && (m.session === sid || m.tip_session_id === sid))
          : null
      const effScope = (memMatch && memMatch.scope_id) || targetScope
      const cacheKey = `${viewer || ''}|${(memMatch && memMatch.session) || sid}|${effScope || ''}`
      const cached = txCacheByKey.get(cacheKey)
      const prevHead = Number((cached && cached.head) || 0)

      const mergedOk = tail.length > 0 && Boolean(cached && cached.ok)
      if (mergedOk) {
        const merged = mergeTranscriptData(cached, { ok: true, items: tail, head: newHead }, cacheKey, { isIncremental: true })
        if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
          SdkQueryClient.setQueryData([ID, 'lane', viewer, (memMatch && memMatch.session) || sid, effScope || ''], merged)
        }
      }
      const lastTailId = tail.length ? Number((tail[tail.length - 1] && tail[tail.length - 1].id) || 0) : 0
      const hasHiddenToolRow = newHead > lastTailId && tail.some(it => Array.isArray(it.tool_calls) && it.tool_calls.length > 0)
      const needsToolSync = !mergedOk ? newHead > prevHead : hasHiddenToolRow
      if (needsToolSync) {
        const notify = laneSyncListeners.get((memMatch && memMatch.session) || sid) || laneSyncListeners.get(sid)
        if (notify) notify()
      }
    },
    [viewer, scopeId]
  )

  const curCommitted = committedRef.current.key === scopeKey ? committedRef.current.data : null
  const activeBindingMeta = useMemo(() => collectBindingScopeAndMembers(curCommitted), [curCommitted])
  const activeRootId = getRootSwarmId(curCommitted)

  const events = useSwarmEvents(ctx, viewer, Boolean(viewer), onStateHint, {
    scopeId,
    storedSessionId: effStoredSession,
    mountId: mountIdRef.current,
    rootSwarmId: activeRootId,
    scopeIds: activeBindingMeta.scopeIds,
    onPushPatch,
    onLaneDelta,
    onScopeReopened
  })
  const query = useSwarm(ctx, viewer, scopeId, expanded, events.live, effStoredSession)
  const rawQueryData = query.data && query.data.ok === true ? query.data : null
  const rawData = pushedState && pushedState.key === scopeKey && pushedState.data && pushedState.data.ok === true ? pushedState.data : rawQueryData

  const [olderBoard, setOlderBoard] = useState({ key: '', items: [], hasOlder: undefined, loading: false })
  const olderBoardKeyRef = useRef(scopeKey)
  olderBoardKeyRef.current = scopeKey
  useEffect(() => {
    setOlderBoard({ key: scopeKey, items: [], hasOlder: undefined, loading: false })
  }, [scopeKey])

  const loadOlderBoard = useCallback(async () => {
    const curData = committedRef.current.key === scopeKey ? committedRef.current.data : null
    if (!curData || !viewer || !ctx || typeof ctx.rest !== 'function') return null
    const ob = olderBoard.key === scopeKey ? olderBoard : { items: [], hasOlder: undefined, loading: false }
    if (ob.loading) return null
    const hasMore = ob.hasOlder !== undefined ? ob.hasOlder : Boolean(curData.board_has_older)
    if (!hasMore) return null
    const curList = ob.items.length ? ob.items : Array.isArray(curData.messages) ? curData.messages : []
    const firstMsg = curList[0]
    const beforeId = Number(
      (ob.items.length
        ? firstMsg && (firstMsg.db_id || firstMsg.board_seq || firstMsg.seq)
        : curData.board_oldest_id || (firstMsg && (firstMsg.db_id || firstMsg.board_seq || firstMsg.seq))) || 0
    )
    if (!beforeId) return null
    const reqKey = scopeKey
    const scopeParam = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
    const storedParam = storedSessionQueryParam(viewer, effStoredSession)
    setOlderBoard(prev => ({
      ...(prev.key === reqKey ? prev : { items: [], hasOlder: undefined }),
      key: reqKey,
      loading: true
    }))
    try {
      const res = await ctx.rest(
        `/state?viewer=${encodeURIComponent(viewer)}${scopeParam}${storedParam}&board_before=${beforeId}&board_limit=100`
      )
      if (olderBoardKeyRef.current !== reqKey) return null
      const fetched = res && Array.isArray(res.messages) ? res.messages : []
      setOlderBoard(prev => {
        const base = prev.key === reqKey && prev.items.length ? prev.items : []
        const byId = new Map()
        for (const m of fetched) if (m) byId.set(String(m.db_id || m.board_seq || m.seq), m)
        for (const m of base) if (m) byId.set(String(m.db_id || m.board_seq || m.seq), m)
        const combined = [...byId.values()].sort(
          (a, b) => (Number(a.board_seq ?? a.seq ?? a.db_id) || 0) - (Number(b.board_seq ?? b.seq ?? b.db_id) || 0)
        )
        return {
          key: reqKey,
          items: combined,
          hasOlder: Boolean(res && res.board_has_older),
          loading: false
        }
      })
      return res
    } catch {
      if (olderBoardKeyRef.current === reqKey) {
        setOlderBoard(prev => ({
          ...(prev.key === reqKey ? prev : { items: [], hasOlder: undefined }),
          key: reqKey,
          loading: false
        }))
      }
      return null
    }
  }, [viewer, effStoredSession, scopeId, scopeKey, ctx, olderBoard])

  const baseData = useMemo(() => {
    if (!rawData) return committedRef.current.key === scopeKey ? committedRef.current.data : null
    const headSeq = Number(rawData.board_head_seq ?? rawData.head_seq ?? 0) || 0
    const liveRev = Number(rawData.live_rev ?? 0) || 0
    const rev = String(rawData.rev || '')
    const nextRootId = getRootSwarmId(rawData)
    const prev = committedRef.current
    const prevRootId = prev.rootId || getRootSwarmId(prev.data)
    const sameSwarm = Boolean(nextRootId && prevRootId ? nextRootId === prevRootId : !nextRootId && !prevRootId)
    const reopenedTransition = Boolean(
      prev.data &&
        (((prev.data.status || {}).closed && !(rawData.status || {}).closed) ||
          (prev.data._optimisticReopen && !rawData._optimisticReopen))
    )
    if (prev.key === scopeKey && prev.data && sameSwarm && !reopenedTransition) {
      if (headSeq < prev.headSeq || (headSeq === prev.headSeq && liveRev < prev.liveRev)) {
        return prev.data
      }
      if (rev && prev.rev && rev === prev.rev) {
        return prev.data
      }
    }
    const reconciled = reconcileStateData(prev.key === scopeKey && sameSwarm && !reopenedTransition ? prev.data : null, rawData)
    committedRef.current = { key: scopeKey, rootId: nextRootId, headSeq, liveRev, rev, data: reconciled }
    return reconciled
  }, [rawData, scopeKey])

  const data = useMemo(() => {
    if (!baseData) return baseData
    const ob = olderBoard.key === scopeKey ? olderBoard : null
    if (!ob || (!ob.items.length && ob.hasOlder === undefined && !ob.loading)) return baseData
    const liveMsgs = Array.isArray(baseData.messages) ? baseData.messages : []
    if (!ob.items.length) {
      return {
        ...baseData,
        board_has_older: ob.hasOlder !== undefined ? ob.hasOlder : Boolean(baseData.board_has_older),
        board_loading_older: Boolean(ob.loading)
      }
    }
    const byId = new Map()
    for (const m of ob.items) if (m) byId.set(String(m.db_id || m.board_seq || m.seq), m)
    for (const m of liveMsgs) if (m) byId.set(String(m.db_id || m.board_seq || m.seq), m)
    const mergedMsgs = [...byId.values()].sort(
      (a, b) => (Number(a.board_seq ?? a.seq ?? a.db_id) || 0) - (Number(b.board_seq ?? b.seq ?? b.db_id) || 0)
    )
    return {
      ...baseData,
      messages: mergedMsgs,
      board_has_older: ob.hasOlder !== undefined ? ob.hasOlder : Boolean(baseData.board_has_older),
      board_loading_older: Boolean(ob.loading)
    }
  }, [baseData, olderBoard, scopeKey])

  useEffect(() => {
    const mid = mountIdRef.current
    const meta = collectBindingScopeAndMembers(data)
    const rootId = getRootSwarmId(data)
    if (viewer) {
      mountedSessions.set(mid, {
        viewer,
        storedSessionId: effStoredSession,
        rootSwarmId: rootId,
        scopeIds: meta.scopeIds,
        memberSessions: meta.memberSessions
      })
    } else {
      mountedSessions.delete(mid)
    }
    pruneLiveStreamsToMounted()
    return undefined
  }, [viewer, effStoredSession, data])

  useEffect(() => {
    const mid = mountIdRef.current
    return () => {
      mountedSessions.delete(mid)
      pruneLiveStreamsToMounted()
    }
  }, [])

  useEffect(() => {
    if (!viewer && !effStoredSession) return
    const ok = Boolean(data && data.ok === true)
    const resolvedKnown = ok || Boolean(query.data && query.data.ok === false)
    if (!resolvedKnown) return
    const open = Boolean(ok && !(data.status || {}).closed)
    const cur = $swarmStatus.get()
    const keys = [viewer, effStoredSession].filter(Boolean)
    let changed = false
    const next = { ...cur }
    for (const k of keys) {
      const prev = cur[k]
      if (!prev || prev.known !== true || prev.open !== open) {
        next[k] = { known: true, open }
        changed = true
      }
    }
    if (changed) $swarmStatus.set(next)
  }, [viewer, effStoredSession, data, query.data])

  const telemetry = useTelemetry(ctx, viewer, scopeId, Boolean(data), events.live, effStoredSession)
  const tele =
    pushedTele && pushedTele.key === scopeKey && pushedTele.data && pushedTele.data.ok === true
      ? pushedTele.data
      : telemetry.data && telemetry.data.ok === true
        ? telemetry.data
        : null

  refetchRef.current = () => {
    if (typeof query.refetch === 'function') query.refetch()
    if (typeof telemetry.refetch === 'function') telemetry.refetch()
  }

  const onMutate = useCallback(() => {
    if (typeof refetchRef.current === 'function') refetchRef.current()
  }, [])

  const onToggle = useCallback(() => {
    if (!uiKey) return
    setExpanded(uiKey, !expanded)
  }, [uiKey, expanded])

  const onClose = useCallback(() => {
    if (!uiKey) return
    setExpanded(uiKey, false)
  }, [uiKey])

  const onSelectScope = useCallback(
    nextScopeId => {
      if (!uiKey) return
      setScopeId(uiKey, String(nextScopeId || ''))
    },
    [uiKey]
  )

  const onTabChange = useCallback(
    name => {
      if (!uiKey) return
      setTab(uiKey, name)
    },
    [uiKey]
  )

  const onAsk = useCallback(
    member => {
      if (!viewer) return
      const name = String(member.name || member.role || '').trim()
      if (!name) return
      host.composer.insertText(viewer, `@${name} `, { mode: 'prefix' })
      host.composer.focus(viewer)
    },
    [viewer]
  )

  const onOpenSession = useCallback(member => {
    const sid = String((member && (member.tip_session_id || member.session)) || '')
    if (!sid) return
    host.openSession(sid, { intent: 'tab' })
  }, [])

  useEffect(() => retainFxLayer(), [])

  useSwarmHostNotifications(ctx, data, t)

  useEffect(() => {
    if (!viewer) return undefined
    const counts = (data && (data.tree_counts || data.counts)) || {}
    const camp = data && data.campaign && typeof data.campaign === 'object' ? data.campaign : null
    const ov = (data && data.overview) || {}
    const tTotal = (tele && tele.total) || {}
    const cachePct = Number(ov.cache_hit_pct ?? tTotal.cache_pct ?? 0) || 0
    const open = Boolean(data && data.ok === true && !(data.status || {}).closed)
    const cur = $statusBarSummary.get() || {}
    const nextEntry = {
      open,
      active: Number(counts.active) || 0,
      total: Number(counts.members) || 0,
      epoch: camp ? Number(camp.current_epoch) || 0 : 0,
      cachePct: Math.round(cachePct)
    }
    const prev = cur[viewer]
    if (
      !prev ||
      prev.open !== nextEntry.open ||
      prev.active !== nextEntry.active ||
      prev.total !== nextEntry.total ||
      prev.epoch !== nextEntry.epoch ||
      prev.cachePct !== nextEntry.cachePct
    ) {
      $statusBarSummary.set({ ...cur, [viewer]: nextEntry })
    }
    return undefined
  }, [viewer, data, tele])

  const paneCtxValue = useMemo(() => {
    const prefs = (data && data.ui_prefs && typeof data.ui_prefs === 'object') ? data.ui_prefs : {}
    const rawMotion = String(prefs.mascot_motion || 'smooth').toLowerCase()
    const mascotMotion = rawMotion === 'off' || rawMotion === 'minimal' ? rawMotion : 'smooth'
    return { mountId: mountIdRef.current, mascotMotion, uiPrefs: prefs }
  }, [data])

  if (!viewer) return null

  if (!data) {
    // No payload yet. A resolved "no room here" answer still renders nothing (a session outside a
    // swarm must never grow a chip), but a slow first fetch or a failing gateway now says so in the
    // composer band with the server's own error text and a Retry — it used to render 0 bytes.
    const resolved = query.data
    if (isNoRoomState(resolved)) return null
    const failed = Boolean(query.isError) || Boolean(resolved && resolved.ok === false)
    return jsx(SwarmBandStandby, {
      t,
      expanded,
      loading: !failed,
      error: failed ? stateErrorMessage(query) : '',
      transport: events.transport,
      onRetry: () => {
        if (typeof query.refetch === 'function') query.refetch()
      },
      onToggle
    })
  }

  const surface = swarmSurface(data)
  const statusSurface = surface === 'status'
  return jsx(PaneContext.Provider, {
    value: paneCtxValue,
    children: jsxs('div', {
      className: 'hsw-root',
      'data-swarm-surface': (data.root_swarm || data.swarm || {}).short || '',
      'data-mount-id': mountIdRef.current,
      'data-hsw-fx': fxMode === 'lite' ? 'lite' : 'full',
      'data-hsw-surface': surface,
      'data-hsw-density': expanded ? 'cockpit' : statusSurface ? 'status' : 'full',
      children: [
        expanded
          ? jsx(
              Panel,
              {
                t,
                ctx,
                viewer,
                scopeId,
                data,
                ui,
                uiKey,
                tab,
                height,
                wsLive: events.live,
                selectedMember,
                onSelectMember: setSelectedMember,
                onTab: onTabChange,
                onSelectScope,
                onClose,
                onAsk,
                onOpenSession,
                onMutate,
                onLoadOlderBoard: loadOlderBoard,
                telemetry: tele,
                storedSession: effStoredSession,
                surface
              },
              'panel'
            )
          : null,
        statusSurface
          ? jsx(StatusPillBand, { t, data, expanded, onToggle }, 'band')
          : jsx(Band, { t, data, telemetry: tele, expanded, onToggle, offline: Boolean(query.isError) }, 'band')
      ]
    })
  })
}

function SwarmStatusBarPill({ ctx }) {
  const t = usePluginI18n(ID)
  const focusedSid = useSafeAtomValue(host?.state?.focusedSessionId)
  const focusedStored = useSafeAtomValue(host?.state?.focusedStoredSessionId)
  const summaries = useSyncExternalStore($statusBarSummary.subscribe, $statusBarSummary.get, $statusBarSummary.get)
  const sid = focusedSid || ''
  const entry = (sid && summaries && summaries[sid]) || null
  if (!entry || !entry.open) return null
  const key = focusedStored || sid
  const parts = [`${entry.active}/${entry.total}`]
  if (entry.epoch > 0) parts.push(`E${entry.epoch}`)
  if (entry.cachePct > 0) parts.push(`${entry.cachePct}%`)

  return jsxs('button', {
    type: 'button',
    className: 'hsw-sb-pill hsw-mono',
    title: t('cmd.toggle'),
    onClick: () => key && setExpanded(key, !$ui.get().expanded[key]),
    children: [
      jsx('span', { className: 'hsw-dot-pulse', 'aria-hidden': 'true' }, 'd'),
      jsx('span', { children: `Swarm · ${parts.join(' · ')}` }, 'txt')
    ]
  })
}

function SwarmActionButton({ ctx }) {
  const t = usePluginI18n(ID)
  const composerSess = useComposerSession() || {}
  const focusedSid = useSafeAtomValue(host?.state?.focusedSessionId)
  const focusedStored = useSafeAtomValue(host?.state?.focusedStoredSessionId)
  const activeSid = useSafeAtomValue(host?.state?.activeSessionId)
  const viewer = composerSess.sessionId || focusedSid || activeSid || composerSess.storedSessionId || focusedStored || ''
  const storedSid = composerSess.storedSessionId || focusedStored || ''
  const storedParam = storedSessionQueryParam(viewer, storedSid)
  const swarmStatus = useSyncExternalStore($swarmStatus.subscribe, $swarmStatus.get, $swarmStatus.get)
  const known = (viewer && swarmStatus[viewer]) || (storedSid && swarmStatus[storedSid]) || null
  const cachedState =
    !known && viewer && SdkQueryClient && typeof SdkQueryClient.getQueryData === 'function'
      ? SdkQueryClient.getQueryData([ID, 'state', viewer, 'all']) || SdkQueryClient.getQueryData([ID, 'state', viewer, ''])
      : null
  const query = useQuery({
    queryKey: [ID, 'state', viewer, 'all'],
    queryFn: () => ctx.rest(`/state?viewer=${encodeURIComponent(viewer)}&scope_id=all${storedParam}`),
    enabled: Boolean(viewer) && !known && !cachedState,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    staleTime: 30000,
    retry: 0
  })
  const effState = cachedState && cachedState.ok === true ? cachedState : query.data && query.data.ok === true ? query.data : null
  const hasOpenSwarm = known ? known.open : Boolean(effState && !(effState.status || {}).closed)

  const onClick = useCallback(async () => {
    const target = composerSess.sessionId || focusedSid || activeSid || viewer || null
    try {
      if (typeof host?.composer?.getDraft === 'function') {
        const cur = await host.composer.getDraft(target)
        if (typeof cur === 'string' && /^\s*\/swarm\b/i.test(cur)) {
          host.composer.focus?.(target)
          return
        }
      }
      await host?.composer?.insertText?.(target, '/swarm ', { mode: 'prefix' })
      host?.composer?.focus?.(target)
    } catch {
      /* host composer unavailable in stub/test */
    }
  }, [composerSess.sessionId, focusedSid, activeSid, viewer])

  if (hasOpenSwarm) return null

  return jsxs('button', {
    type: 'button',
    className: 'hsw-composer-btn',
    onClick,
    title: t('composer.swarmTitle'),
    'aria-label': t('composer.swarmTitle'),
    children: [
      jsxs(
        'svg',
        {
          viewBox: '0 0 16 16',
          width: '13',
          height: '13',
          fill: 'none',
          stroke: 'currentColor',
          strokeWidth: '1.4',
          strokeLinejoin: 'round',
          'aria-hidden': 'true',
          children: [
            jsx('polygon', { points: '8,1.5 13.5,4.7 13.5,11.3 8,14.5 2.5,11.3 2.5,4.7' }, 'poly'),
            jsx('circle', { cx: '8', cy: '8', r: '1.6', fill: 'currentColor', stroke: 'none' }, 'dot')
          ]
        },
        'ico'
      ),
      jsx('span', { children: t('composer.swarm') }, 'lbl')
    ]
  })
}


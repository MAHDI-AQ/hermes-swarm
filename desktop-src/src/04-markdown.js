// ── lightweight safe markdown renderer ────────────────────────────────────

function renderInlineMd(text, keyPrefix = 'in') {
  const parts = String(text || '').split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g)
  return parts
    .filter(p => p !== '')
    .map((part, idx) => {
      const k = `${keyPrefix}-${idx}`
      if (part.startsWith('`') && part.endsWith('`') && part.length >= 2) {
        return jsx('code', { className: 'hsw-md-code', children: part.slice(1, -1) }, k)
      }
      if (part.startsWith('**') && part.endsWith('**') && part.length >= 4) {
        return jsx('strong', { className: 'hsw-md-bold', children: part.slice(2, -2) }, k)
      }
      // Highlight @mentions and #seq tokens gently inside plain runs
      const tokens = part.split(/(@[a-zA-Z0-9_-]+|#[0-9]+\b)/g)
      if (tokens.length === 1) return part
      return tokens
        .filter(Boolean)
        .map((tok, j) => {
          const tk = `${k}-${j}`
          if (tok.startsWith('@')) return jsx('bdi', { dir: 'ltr', className: 'hsw-md-mention', children: tok }, tk)
          if (tok.startsWith('#') && /^#\d+$/.test(tok)) return jsx('bdi', { dir: 'ltr', className: 'hsw-md-seq', children: tok }, tk)
          return tok
        })
    })
}

const _mdParseCache = new Map()
const MD_CACHE_MAX_BYTES = 4 * 1024 * 1024
let _mdParseCacheBytes = 0

function parseMdBlocks(raw) {
  if (_mdParseCache.has(raw)) {
    const cached = _mdParseCache.get(raw)
    _mdParseCache.delete(raw)
    _mdParseCache.set(raw, cached)
    return cached
  }
  const blocks = []
  const segments = raw.split(/(```[\s\S]*?```)/g)
  segments.forEach((seg, segIdx) => {
    if (!seg) return
    if (seg.startsWith('```') && seg.endsWith('```') && seg.length >= 6) {
      const sliced = seg.slice(3, -3)
      const langMatch = sliced.match(/^([a-zA-Z0-9_-]+)\r?\n([\s\S]*)$/)
      const lang = langMatch ? langMatch[1].toLowerCase() : ''
      const inner = langMatch ? langMatch[2] : sliced.replace(/^[a-zA-Z0-9_-]+\r?\n/, '')
      blocks.push({
        type: lang === 'diff' || lang === 'patch' ? 'diff' : 'pre',
        lang,
        key: `pre-${segIdx}`,
        text: inner.trimEnd()
      })
      return
    }
    const lines = seg.split(/\r?\n/)
    let listItems = []
    const flushList = tag => {
      if (!listItems.length) return
      blocks.push({ type: 'list', key: `ul-${segIdx}-${tag}`, items: listItems })
      listItems = []
    }
    lines.forEach((line, lineIdx) => {
      const trimmed = line.trim()
      if (!trimmed) {
        flushList(lineIdx)
        return
      }
      const bullet = trimmed.match(/^(?:[-*•])\s+(.*)$/)
      if (bullet) {
        listItems.push(bullet[1])
        return
      }
      flushList(lineIdx)
      const heading = trimmed.match(/^#{1,3}\s+(.*)$/)
      if (heading) {
        blocks.push({ type: 'h', key: `h-${segIdx}-${lineIdx}`, text: heading[1] })
        return
      }
      blocks.push({ type: 'p', key: `p-${segIdx}-${lineIdx}`, text: line })
    })
    flushList('end')
  })
  const entryBytes = raw.length * 2
  while (
    _mdParseCache.size > 0 &&
    (_mdParseCache.size >= MD_CACHE_MAX || _mdParseCacheBytes + entryBytes > MD_CACHE_MAX_BYTES)
  ) {
    const oldest = _mdParseCache.keys().next().value
    if (oldest === undefined) break
    _mdParseCache.delete(oldest)
    _mdParseCacheBytes = Math.max(0, _mdParseCacheBytes - oldest.length * 2)
  }
  _mdParseCache.set(raw, blocks)
  _mdParseCacheBytes += entryBytes
  return blocks
}

function buildSplitDiffRows(lines) {
  const rows = []
  let i = 0
  while (i < lines.length) {
    const ln = lines[i]
    if (ln.startsWith('diff ') || ln.startsWith('+++') || ln.startsWith('---') || ln.startsWith('index ') || ln.startsWith('@@')) {
      const cls = ln.startsWith('@@') ? 'is-hunk' : 'is-meta'
      rows.push({ kind: 'meta', cls, left: ln, right: '' })
      i += 1
      continue
    }
    if (ln.startsWith('-')) {
      const dels = []
      while (i < lines.length && lines[i].startsWith('-') && !lines[i].startsWith('---')) {
        dels.push(lines[i])
        i += 1
      }
      const adds = []
      while (i < lines.length && lines[i].startsWith('+') && !lines[i].startsWith('+++')) {
        adds.push(lines[i])
        i += 1
      }
      const n = Math.max(dels.length, adds.length)
      for (let k = 0; k < n; k += 1) {
        rows.push({
          kind: 'pair',
          left: dels[k] != null ? dels[k] : '',
          leftCls: dels[k] != null ? 'is-del' : 'is-empty',
          right: adds[k] != null ? adds[k] : '',
          rightCls: adds[k] != null ? 'is-add' : 'is-empty'
        })
      }
      continue
    }
    if (ln.startsWith('+')) {
      rows.push({ kind: 'pair', left: '', leftCls: 'is-empty', right: ln, rightCls: 'is-add' })
      i += 1
      continue
    }
    rows.push({ kind: 'pair', left: ln, leftCls: 'is-ctx', right: ln, rightCls: 'is-ctx' })
    i += 1
  }
  return rows
}

const InlineDiffBlock = memo(function InlineDiffBlock({
  text,
  t,
  ctx = null,
  viewer = '',
  scopeId = '',
  artifactId = 0,
  path = '',
  onMutate = null
}) {
  const [viewMode, setViewMode] = useState('unified')
  const [expandAllHunks, setExpandAllHunks] = useState(false)
  const [selected, setSelected] = useState(null)
  const [draft, setDraft] = useState('')
  const [comments, setComments] = useState([])
  const [editing, setEditing] = useState(null)
  const [editDraft, setEditDraft] = useState('')
  const [busy, setBusy] = useState('')
  const [note, setNote] = useState('')
  const [failedSubmit, setFailedSubmit] = useState(false)
  const lines = useMemo(() => String(text || '').replace(/\r\n/g, '\n').split('\n'), [text])
  const hunkWindow = useMemo(() => windowDiffHunks(text), [text])
  const previewLines = useMemo(
    () => (hunkWindow.windowed && !expandAllHunks ? windowedDiffLines(hunkWindow) : lines),
    [hunkWindow, expandAllHunks, lines]
  )
  const splitRows = useMemo(() => (viewMode === 'split' ? buildSplitDiffRows(previewLines) : []), [previewLines, viewMode])
  const lblUnified = typeof t === 'function' ? t('v20.diffUnified') : 'Unified'
  const lblSplit = typeof t === 'function' ? t('v20.diffSplit') : 'Split'
  const lblProse = 'Prose'
  const lblRaw = 'Raw diff'
  const canPost = Boolean(ctx && typeof ctx.rest === 'function' && viewer)

  const lineMeta = useMemo(() => {
    let oldNo = 0
    let newNo = 0
    return previewLines.map((ln, idx) => {
      const hunk = String(ln).match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/)
      if (hunk) {
        oldNo = Math.max(0, parseInt(hunk[1], 10) - 1)
        newNo = Math.max(0, parseInt(hunk[2], 10) - 1)
        return { ln, idx, oldLine: 0, newLine: 0, line: 0, side: 'meta', kind: diffLineKind(ln) }
      }
      const kind = diffLineKind(ln)
      if (kind === 'is-meta' || kind === 'is-hunk') {
        return { ln, idx, oldLine: 0, newLine: 0, line: 0, side: 'meta', kind }
      }
      let oldLine = 0
      let newLine = 0
      let side = 'new'
      if (kind === 'is-del') {
        oldNo += 1
        oldLine = oldNo
        side = 'old'
      } else if (kind === 'is-add') {
        newNo += 1
        newLine = newNo
      } else {
        oldNo += 1
        newNo += 1
        oldLine = oldNo
        newLine = newNo
      }
      return { ln, idx, oldLine, newLine, line: newLine || oldLine, side, kind }
    })
  }, [previewLines])

  const proseNewText = useMemo(
    () =>
      previewLines
        .filter(ln => !/^(diff |index |\+\+\+|---|@@)/.test(ln) && !(ln.startsWith('-') && !ln.startsWith('---')))
        .map(ln => (ln.startsWith('+') || ln.startsWith(' ') ? ln.slice(1) : ln))
        .join('\n'),
    [previewLines]
  )
  const proseRemoved = useMemo(
    () => previewLines.filter(ln => ln.startsWith('-') && !ln.startsWith('---')).map(ln => ln.slice(1)),
    [previewLines]
  )

  const selectLine = meta => {
    if (!meta || meta.side === 'meta' || !(meta.line > 0)) return
    setSelected(meta)
    setEditing(null)
  }

  const addComment = () => {
    if (!selected || !draft.trim()) return
    const body = draft.trim()
    setComments(prev => [
      ...prev,
      {
        id: `c${prev.length + 1}`,
        path: path || '',
        line: Number(selected.line || 0),
        side: selected.side || 'new',
        severity: 'nit',
        body
      }
    ])
    setDraft('')
    setFailedSubmit(false)
  }

  const submitChanges = async () => {
    if (!canPost || !comments.length || busy) return
    setBusy('comments')
    setNote('')
    try {
      const requestId = `rev-${artifactId || path || 'diff'}-${comments.length}-${comments
        .map(c => `${c.line}:${c.body}`)
        .join('|')
        .slice(0, 120)}`
      const payload = withStoredSessionBody(viewer, {
        viewer,
        scope_id: scopeId || '',
        action: 'request_changes',
        artifact_id: artifactId || 0,
        path: path || '',
        request_id: requestId,
        comments: comments.map(c => ({
          path: c.path || path || '',
          line: c.line,
          side: c.side,
          severity: c.severity,
          body: c.body
        }))
      })
      const out = await ctx.rest('/say', { method: 'POST', body: payload })
      if (out && out.ok) {
        const label = out.label || `[Request Changes (${comments.length} comments)]`
        setComments([])
        setDraft('')
        setSelected(null)
        setFailedSubmit(false)
        setNote(label)
        if (typeof onMutate === 'function') onMutate()
      } else {
        setFailedSubmit(true)
        const failLabel = typeof t === 'function' ? t('files.changesFailed', labelFor(comments.length)) : `${labelFor(comments.length)} failed — retry`
        setNote((out && out.error) || failLabel)
      }
    } catch {
      setFailedSubmit(true)
      const failLabel = typeof t === 'function' ? t('files.changesFailed', labelFor(comments.length)) : `${labelFor(comments.length)} failed — retry`
      setNote(failLabel)
    } finally {
      setBusy('')
    }
  }

  const labelFor = n => `[Request Changes (${n} comments)]`

  const startQuickEdit = meta => {
    if (!meta || meta.side === 'old' || meta.side === 'meta' || !(meta.newLine > 0)) return
    setEditing(meta)
    setSelected(meta)
    setEditDraft(String(meta.ln || '').replace(/^[+\- ]/, ''))
  }

  const applyQuickEdit = async () => {
    if (!canPost || !editing || busy) return
    const lineNo = Number(editing.newLine || editing.line || 0)
    if (!lineNo) return
    setBusy('edit')
    setNote('')
    try {
      const body = withStoredSessionBody(viewer, {
        viewer,
        scope_id: scopeId || '',
        artifact_id: artifactId || 0,
        path: path || '',
        line: lineNo,
        new_text: editDraft
      })
      let out = null
      try {
        out = await ctx.rest('/artifact/inline-edit', { method: 'POST', body })
      } catch {
        out = null
      }
      if (!out || (out.ok === false && (out.error_code === 'not_found' || out.http_status === 404))) {
        out = await ctx.rest('/say', {
          method: 'POST',
          body: { ...body, action: 'inline_edit' }
        })
      }
      if (out && out.ok) {
        setNote(typeof t === 'function' ? t('files.quickEditLanded') : 'Quick edit landed')
        setEditing(null)
        setEditDraft('')
        if (typeof onMutate === 'function') onMutate()
      } else {
        setNote((out && out.error) || (typeof t === 'function' ? t('files.quickEditFailed') : 'Quick edit failed'))
      }
    } catch {
      setNote(typeof t === 'function' ? t('files.quickEditFailed') : 'Quick edit failed')
    } finally {
      setBusy('')
    }
  }

  const modeBtn = (mode, key, label) =>
    jsx(
      'button',
      {
        type: 'button',
        className: cn('hsw-diff-mode-btn', viewMode === mode && 'is-on'),
        'aria-pressed': viewMode === mode,
        'data-hsw-diff-mode': mode,
        onClick: () => setViewMode(mode),
        children: label
      },
      key
    )

  return jsxs('div', {
    className: 'hsw-diff-wrap',
    'data-hsw-diff-prose-toggle': '1',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-diff-bar',
          role: 'group',
          'aria-label': typeof t === 'function' && t('files.diffViewMode') !== 'files.diffViewMode' ? t('files.diffViewMode') : 'Diff view mode',
          children: [
            modeBtn('unified', 'u', lblUnified),
            modeBtn('split', 's', lblSplit),
            jsx(
              'button',
              {
                type: 'button',
                className: cn('hsw-diff-mode-btn', viewMode === 'prose' && 'is-on'),
                'aria-pressed': viewMode === 'prose',
                'data-hsw-diff-mode': 'prose',
                onClick: () => setViewMode(viewMode === 'prose' ? 'unified' : 'prose'),
                children: viewMode === 'prose' ? lblRaw : lblProse
              },
              'p'
            )
          ]
        },
        'bar'
      ),
      viewMode === 'prose'
        ? jsxs(
            'div',
            {
              className: 'hsw-prose-diff',
              'data-hsw-prose-diff': '1',
              children: [
                jsx('div', { className: 'hsw-prose-diff-new', children: jsx(MdText, { text: proseNewText }) }, 'new'),
                proseRemoved.length
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-prose-diff-old',
                        'data-hsw-prose-removed': String(proseRemoved.length),
                        children: [
                          jsx('div', { className: 'hsw-prose-diff-old-h', children: typeof t === 'function' ? t('files.removedProse') : 'Removed prose' }, 'hd'),
                          jsx(
                            'ul',
                            {
                              className: 'hsw-prose-diff-old-list',
                              children: proseRemoved.map((ln, idx) => jsx('li', { children: ln || ' ' }, `pr-${idx}`))
                            },
                            'list'
                          )
                        ]
                      },
                      'old'
                    )
                  : null
              ]
            },
            'prose'
          )
        : viewMode === 'split'
          ? jsx(
              'div',
              {
                className: 'hsw-diff-split',
                children: splitRows.map((row, idx) =>
                  row.kind === 'meta'
                    ? jsx('div', { className: cn('hsw-diff-line hsw-diff-split-meta', row.cls), children: row.left || ' ' }, `sr-${idx}`)
                    : jsxs(
                        'div',
                        {
                          className: 'hsw-diff-split-row',
                          children: [
                            jsx('span', { className: cn('hsw-diff-line hsw-diff-split-cell', row.leftCls), children: row.left || ' ' }, 'l'),
                            jsx('span', { className: cn('hsw-diff-line hsw-diff-split-cell', row.rightCls), children: row.right || ' ' }, 'r')
                          ]
                        },
                        `sr-${idx}`
                      )
                )
              },
              'split'
            )
          : jsx(
              'pre',
              {
                className: 'hsw-diff-block',
                'data-hsw-diff-windowed': hunkWindow.windowed && !expandAllHunks ? '1' : undefined,
                children: jsx('code', {
                  className: 'hsw-diff-code',
                  children: lineMeta.map(meta =>
                    jsx(
                      'span',
                      {
                        className: cn(
                          'hsw-diff-line',
                          meta.kind,
                          meta.side !== 'meta' && meta.line > 0 && 'hsw-diff-line-selectable',
                          selected && selected.idx === meta.idx && 'is-selected'
                        ),
                        'data-line': meta.line || undefined,
                        'data-side': meta.side,
                        role: meta.side !== 'meta' && meta.line > 0 ? 'button' : undefined,
                        tabIndex: meta.side !== 'meta' && meta.line > 0 ? 0 : undefined,
                        title: meta.line > 0 ? (typeof t === 'function' ? t('files.diffLineTitle', meta.line) : `Line ${meta.line} — click to comment or quick-edit`) : undefined,
                        onClick: () => selectLine(meta),
                        onKeyDown: ev => {
                          if (meta.side !== 'meta' && meta.line > 0 && (ev.key === 'Enter' || ev.key === ' ')) {
                            ev.preventDefault()
                            selectLine(meta)
                          }
                        },
                        children: meta.ln || ' '
                      },
                      `dl-${meta.idx}`
                    )
                  )
                })
              },
              'uni'
            ),
      hunkWindow.windowed
        ? jsxs(
            'div',
            {
              className: 'hsw-diff-more',
              'data-hsw-diff-window': expandAllHunks ? 'full' : 'windowed',
              children: [
                jsx('span', {
                  className: 'hsw-mono hsw-dim',
                  children:
                    typeof t === 'function'
                      ? t('files.diffHidden', hunkWindow.hiddenHunks, hunkWindow.hiddenLines, hunkWindow.totalLines)
                      : `${hunkWindow.hiddenHunks} more hunks · ${hunkWindow.hiddenLines} lines hidden of ${hunkWindow.totalLines}`
                }, 'lbl'),
                jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link',
                    'data-hsw-diff-expand': expandAllHunks ? 'collapse' : 'expand',
                    onClick: () => setExpandAllHunks(v => !v),
                    children:
                      typeof t === 'function'
                        ? expandAllHunks
                          ? t('files.diffCollapse')
                          : t('files.diffShowAll')
                        : expandAllHunks
                          ? 'Collapse hunks'
                          : 'Show all hunks'
                  },
                  'btn'
                )
              ]
            },
            'more'
          )
        : null,
      selected && selected.line > 0
        ? jsxs(
            'div',
            {
              className: 'hsw-diff-review',
              'data-hsw-diff-review': '1',
              children: [
                jsxs('div', {
                  className: 'hsw-diff-review-head',
                  children: [
                    jsx('span', { className: 'hsw-mono', children: jsx('bdi', { dir: 'ltr', children: `${path || 'diff'}:${selected.line}` }) }, 'loc'),
                    jsx('span', { className: 'hsw-dim', children: selected.side === 'old' ? (typeof t === 'function' ? ` (${t('files.removedLineTag')})` : ' (removed line)') : '' }, 'sd'),
                    jsx('span', { className: 'hsw-spacer' }, 'sp'),
                    selected.side !== 'old'
                      ? jsx(
                          'button',
                          {
                            type: 'button',
                            className: 'hsw-link',
                            'data-hsw-quick-edit-open': '1',
                            onClick: () => startQuickEdit(selected),
                            children: typeof t === 'function' ? t('files.quickEdit') : 'Quick edit'
                          },
                          'qe'
                        )
                      : null
                  ]
                }, 'hd'),
                editing
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-diff-quick-edit',
                        'data-hsw-quick-edit': '1',
                        children: [
                          jsx('textarea', {
                            className: 'hsw-diff-comment-input',
                            value: editDraft,
                            rows: 2,
                            'aria-label': typeof t === 'function' ? t('files.quickEditAria') : 'Quick edit line',
                            onChange: e => setEditDraft(e.target.value)
                          }, 'inp'),
                          jsxs('div', {
                            className: 'hsw-diff-review-actions',
                            children: [
                              jsx(
                                'button',
                                {
                                  type: 'button',
                                  className: 'hsw-link',
                                  disabled: Boolean(busy) || !canPost,
                                  'data-hsw-quick-edit-apply': '1',
                                  onClick: applyQuickEdit,
                                  children: busy === 'edit' ? (typeof t === 'function' ? t('files.savingEdit') : 'Saving…') : (typeof t === 'function' ? t('files.applyQuickEdit') : 'Apply quick edit')
                                },
                                'apply'
                              ),
                              jsx(
                                'button',
                                {
                                  type: 'button',
                                  className: 'hsw-link',
                                  onClick: () => setEditing(null),
                                  children: typeof t === 'function' ? t('files.cancel') : 'Cancel'
                                },
                                'cancel'
                              )
                            ]
                          }, 'act')
                        ]
                      },
                      'edit'
                    )
                  : jsxs(
                      'div',
                      {
                        className: 'hsw-diff-comment-box',
                        'data-hsw-comment-box': '1',
                        children: [
                          jsx('textarea', {
                            className: 'hsw-diff-comment-input',
                            value: draft,
                            rows: 2,
                            placeholder: typeof t === 'function' ? t('files.commentPlaceholder') : 'Line-anchored review comment for @coder…',
                            'aria-label': typeof t === 'function' ? t('files.commentAria') : 'Review comment',
                            'data-hsw-comment-input': '1',
                            onChange: e => setDraft(e.target.value)
                          }, 'inp'),
                          jsx(
                            'button',
                            {
                              type: 'button',
                              className: 'hsw-link',
                              disabled: !draft.trim(),
                              'data-hsw-comment-add': '1',
                              onClick: addComment,
                              children: typeof t === 'function' ? t('files.addComment') : 'Add comment'
                            },
                            'add'
                          )
                        ]
                      },
                      'comment'
                    )
              ]
            },
            `rv-${selected.idx}`
          )
        : null,
      comments.length
        ? jsxs(
            'div',
            {
              className: 'hsw-diff-comments',
              'data-hsw-diff-comments': String(comments.length),
              children: [
                jsx('ul', {
                  className: 'hsw-diff-comment-list',
                  children: comments.map(c =>
                    jsx(
                      'li',
                      {
                        children: [
                          jsx('bdi', { dir: 'ltr', children: `${c.path || path || 'file'}:${c.line}` }, 'loc'),
                          ` (${c.side}) ${c.body}`
                        ]
                      },
                      c.id
                    )
                  )
                }, 'list'),
                jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-esc-btn is-approve',
                    disabled: Boolean(busy) || !canPost,
                    'data-hsw-request-changes': String(comments.length),
                    onClick: submitChanges,
                    children: busy === 'comments' ? 'Sending…' : labelFor(comments.length)
                  },
                  'submit'
                )
              ]
            },
            'comments'
          )
        : null,
      failedSubmit && comments.length
        ? jsx(
            'button',
            {
              type: 'button',
              className: 'hsw-link',
              'data-hsw-request-changes-retry': '1',
              disabled: Boolean(busy) || !canPost,
              onClick: submitChanges,
              children: typeof t === 'function' ? t('files.retryRequestChanges') : 'Retry Request Changes'
            },
            'retry'
          )
        : null,
      note ? jsx('div', { className: 'hsw-dim hsw-mono hsw-diff-note', 'data-hsw-diff-note': note, children: note }, 'note') : null
    ]
  })
})

const MdText = memo(function MdText({ text }) {
  const raw = String(text || '')
  const parsed = useMemo(() => (raw.trim() ? parseMdBlocks(raw) : []), [raw])
  if (!parsed.length) return null
  const blocks = parsed.map(b => {
    if (b.type === 'diff') {
      return jsx(InlineDiffBlock, { text: b.text }, b.key)
    }
    if (b.type === 'pre') {
      return jsx('pre', { className: 'hsw-md-pre', children: jsx('code', { children: b.text }) }, b.key)
    }
    if (b.type === 'list') {
      return jsx(
        'ul',
        {
          className: 'hsw-md-list',
          children: b.items.map((li, i) => jsx('li', { children: renderInlineMd(li, `${b.key}-${i}`) }, i))
        },
        b.key
      )
    }
    if (b.type === 'h') {
      return jsx('div', { className: 'hsw-md-h', children: renderInlineMd(b.text, b.key) }, b.key)
    }
    return jsx('p', { className: 'hsw-md-p', children: renderInlineMd(b.text, b.key) }, b.key)
  })
  return jsxs('div', { className: 'hsw-md', children: blocks })
})

// ── multimodal attachments, inline diffs & WAAPI lightbox ─────────────────

const RASTER_MIMES = new Set(['image/png', 'image/jpeg', 'image/jpg', 'image/webp', 'image/gif'])

const isRasterImageAttachment = att => {
  if (!att || typeof att !== 'object') return false
  const mime = String(att.mime || att.mime_type || '').toLowerCase()
  const name = String(att.name || att.path || '').toLowerCase()
  const kind = String(att.kind || att.type || '').toLowerCase()
  if (mime.includes('svg') || name.endsWith('.svg')) return false
  if (RASTER_MIMES.has(mime)) return true
  if (/\.(png|jpe?g|webp|gif)$/i.test(name)) return true
  return kind === 'image' && !mime
}

const isDiffAttachment = (att, loadedText = '') => {
  if (!att || typeof att !== 'object') return false
  const kind = String(att.kind || att.type || '').toLowerCase()
  const mime = String(att.mime || att.mime_type || '').toLowerCase()
  const name = String(att.name || att.path || '').toLowerCase()
  if (kind === 'diff' || mime === 'text/x-diff' || mime === 'text/x-patch' || /\.(diff|patch)$/i.test(name)) return true
  return Boolean(loadedText && /^(?:diff --git |@@ -\d+|\+\+\+ |--- )/m.test(loadedText))
}

// ── OBS-06 diff hunk windowing ────────────────────────────────────────────
// A pathological diff (a regenerated lockfile, a 12k-line fixture) used to mount one <span> per
// line inside the cockpit. Above these thresholds the diff renders the first N hunks with a
// per-hunk line cap and a "show the rest" control, so a huge patch stays cheap and readable.
const DIFF_HUNK_PREVIEW_MAX = 3
const DIFF_HUNK_LINE_MAX = 60

const diffLineKind = ln =>
  ln.startsWith('diff ') || ln.startsWith('+++') || ln.startsWith('---') || ln.startsWith('index ')
    ? 'is-meta'
    : ln.startsWith('@@')
      ? 'is-hunk'
      : ln.startsWith('+')
        ? 'is-add'
        : ln.startsWith('-')
          ? 'is-del'
          : 'is-ctx'

/** Split a unified diff into its preamble ("diff --git", "index", file headers) and hunks. */
export function splitUnifiedDiff(text) {
  const lines = String(text || '').replace(/\r\n/g, '\n').split('\n')
  const meta = []
  const hunks = []
  let cur = null
  for (const line of lines) {
    if (line.startsWith('@@')) {
      cur = { header: line, lines: [] }
      hunks.push(cur)
      continue
    }
    if (cur) cur.lines.push(line)
    else meta.push(line)
  }
  return { hunks, meta }
}

/**
 * Window a diff: `{ windowed, meta, hunks, hiddenHunks, hiddenLines, totalLines }`. Below the
 * thresholds the caller gets the untouched lines back (`windowed: false`), so ordinary diffs render
 * byte-identically to before.
 */
export function windowDiffHunks(text, { maxHunks = DIFF_HUNK_PREVIEW_MAX, maxLines = DIFF_HUNK_LINE_MAX } = {}) {
  const { hunks, meta } = splitUnifiedDiff(text)
  const totalLines = meta.length + hunks.reduce((n, h) => n + h.lines.length + 1, 0)
  if (hunks.length <= maxHunks && totalLines <= maxLines) {
    return { hiddenHunks: 0, hiddenLines: 0, hunks, meta, totalLines, windowed: false }
  }
  const shown = hunks.slice(0, maxHunks).map(h => ({
    header: h.header,
    hiddenLines: Math.max(0, h.lines.length - maxLines),
    lines: h.lines.slice(0, maxLines)
  }))
  const overflowHunkLines = hunks.slice(maxHunks).reduce((n, h) => n + h.lines.length, 0)
  return {
    hiddenHunks: Math.max(0, hunks.length - maxHunks),
    hiddenLines: shown.reduce((n, h) => n + h.hiddenLines, 0) + overflowHunkLines,
    hunks: shown,
    meta: meta.slice(0, 40),
    totalLines,
    windowed: true
  }
}

/** Flat line list for one windowed diff (preamble, then each hunk header + its windowed lines). */
const windowedDiffLines = window =>
  window.meta.concat(...window.hunks.map(h => [h.header, ...h.lines]))


const formatBytesShort = bytes => {
  const n = Number(bytes) || 0
  if (n <= 0) return ''
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / (1024 * 1024)).toFixed(1)} MB`
}

const decodeBase64ToBlobUrl = (b64, mime) => {
  if (!b64 || typeof atob !== 'function' || typeof Blob === 'undefined' || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
    return ''
  }
  try {
    const clean = String(b64).replace(/^data:[^;]+;base64,/i, '').replace(/\s+/g, '')
    const bin = atob(clean)
    const len = bin.length
    const bytes = new Uint8Array(len)
    for (let i = 0; i < len; i++) bytes[i] = bin.charCodeAt(i)
    const safeMime = RASTER_MIMES.has(String(mime || '').toLowerCase()) ? String(mime).toLowerCase() : 'image/png'
    return URL.createObjectURL(new Blob([bytes], { type: safeMime }))
  } catch {
    return ''
  }
}

function resolveFallbackViewer(explicitViewer = '') {
  const v = String(explicitViewer || '').trim()
  if (v) return v
  for (const b of mountedSessions.values()) {
    if (b && b.viewer) return String(b.viewer)
  }
  return ''
}

function useAttachmentContent(ctx, scopeId, att, shouldLoad, viewer = '', storedSession = '') {
  const isImage = isRasterImageAttachment(att)
  const inlineText = typeof (att && (att.text ?? att.body)) === 'string' ? String(att.text ?? att.body) : ''
  const inlineB64 = att && typeof att.data_b64 === 'string' ? att.data_b64 : ''
  const sha = String((att && att.sha256) || '').trim()
  const artId = String((att && (att.artifact_id || att.id)) || '').trim()
  const attMime = String((att && (att.mime || att.mime_type)) || '')
  const attTruncated = Boolean(att && att.truncated)
  const effViewer = resolveFallbackViewer(viewer)
  const effStored = resolveStoredSessionForViewer(effViewer, storedSession)
  const restFn = ctx && typeof ctx.rest === 'function' ? ctx.rest : null
  const initAnnRef = useRef([])
  initAnnRef.current = Array.isArray(att && att.annotations) ? att.annotations : []

  const [state, setState] = useState(() => ({
    loading: false,
    error: '',
    text: inlineText,
    blobUrl: '',
    annotations: initAnnRef.current
  }))

  useEffect(() => {
    let cancelled = false
    let activeBlobUrl = ''
    const initAnnotations = initAnnRef.current

    const commitBlob = b64 => {
      const url = decodeBase64ToBlobUrl(b64, attMime)
      if (!url) return ''
      if (cancelled) {
        if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url)
        return ''
      }
      activeBlobUrl = url
      return url
    }

    if (inlineB64 && isImage) {
      const url = commitBlob(inlineB64)
      setState({ loading: false, error: url ? '' : 'decode_failed', text: '', blobUrl: url, annotations: initAnnotations })
      return () => {
        cancelled = true
        if (activeBlobUrl && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
          URL.revokeObjectURL(activeBlobUrl)
        }
      }
    }

    if (!isImage && inlineText && !attTruncated && (!artId || !shouldLoad || initAnnotations.length > 0)) {
      setState({ loading: false, error: '', text: inlineText, blobUrl: '', annotations: initAnnotations })
      return undefined
    }

    if (!shouldLoad || (!sha && !artId) || !restFn) {
      setState({ loading: false, error: '', text: inlineText, blobUrl: '', annotations: initAnnotations })
      return undefined
    }

    setState(prev => ({ ...prev, loading: true, error: '', blobUrl: '' }))
    const qsViewer = effViewer ? `&viewer=${encodeURIComponent(effViewer)}` : ''
    const qsStored = storedSessionQueryParam(effViewer, effStored)
    const qsScope = scopeId ? `&scope_id=${encodeURIComponent(scopeId)}` : ''
    const urlPath = sha
      ? `/attachment?sha256=${encodeURIComponent(sha)}${qsViewer}${qsStored}${qsScope}`
      : `/artifact?id=${encodeURIComponent(artId)}${qsViewer}${qsStored}${qsScope}`

    Promise.resolve(restFn(urlPath))
      .then(res => {
        if (cancelled) return
        if (!res || res.ok === false) {
          setState({
            loading: false,
            error: !inlineText || attTruncated ? String((res && res.error) || 'unavailable') : '',
            text: inlineText,
            blobUrl: '',
            annotations: initAnnotations
          })
          return
        }
        const rawText = typeof res.text === 'string' ? res.text : typeof res.body === 'string' ? res.body : inlineText
        const nextAnnotations = Array.isArray(res.annotations) ? res.annotations : initAnnotations
        if (isImage && res.data_b64) {
          const url = commitBlob(res.data_b64)
          setState({ loading: false, error: url ? '' : 'decode_failed', text: rawText, blobUrl: url, annotations: nextAnnotations })
          return
        }
        setState({ loading: false, error: '', text: rawText, blobUrl: '', annotations: nextAnnotations })
      })
      .catch(err => {
        if (cancelled) return
        setState({
          loading: false,
          error: !inlineText || attTruncated ? String((err && err.message) || 'unavailable') : '',
          text: inlineText,
          blobUrl: '',
          annotations: initAnnotations
        })
      })

    return () => {
      cancelled = true
      if (activeBlobUrl && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(activeBlobUrl)
      }
    }
  }, [shouldLoad, isImage, inlineText, inlineB64, sha, artId, attMime, attTruncated, scopeId, effViewer, effStored, restFn])

  return state
}

const AttachmentThumb = memo(function AttachmentThumb({ t, ctx, viewer = '', scopeId, att }) {
  const { mountId } = useContext(PaneContext)
  const name = String((att && (att.name || att.caption || att.path)) || t('attachments.image'))
  const bytesTxt = formatBytesShort(att && (att.bytes ?? att.byte_size))
  const content = useAttachmentContent(ctx, scopeId, att, true, viewer)

  return jsxs('button', {
    type: 'button',
    className: cn('hsw-attach-thumb', content.loading && 'is-loading', content.error && 'is-err'),
    title: att && att.caption ? `${name} — ${att.caption}` : name,
    'aria-label': `${t('attachments.openMedia')}: ${name}`,
    onClick: () => openLightbox({ att, scopeId, viewer }, mountId),
    children: [
      jsx(
        'div',
        {
          className: 'hsw-attach-frame',
          children: content.blobUrl
            ? jsx('img', { className: 'hsw-attach-img', src: content.blobUrl, alt: name, loading: 'lazy' }, 'img')
            : jsx(
                'span',
                {
                  className: 'hsw-attach-placeholder',
                  children: content.error ? '!' : '🖼'
                },
                'ph'
              )
        },
        'frame'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-attach-cap',
          children: [
            jsx('span', { className: 'hsw-ellipsis', children: shortPath(name) }, 'nm'),
            bytesTxt ? jsx('span', { className: 'hsw-mono hsw-dim', children: bytesTxt }, 'sz') : null
          ]
        },
        'cap'
      )
    ]
  })
})

const FileChip = memo(function FileChip({ t, ctx, scopeId, att, expanded, onToggle }) {
  const rawName = String((att && (att.name || att.path || att.artifact_id || att.id)) || t('attachments.file'))
  const name = EVIDENCE_SLUG_RE.test(rawName.trim()) ? humanizeCheckDisplay(att, t).title || rawName : rawName
  const bytesTxt = formatBytesShort(att && (att.bytes ?? att.byte_size))
  const canOpen = Boolean((att && (att.sha256 || att.artifact_id || att.id || att.text || att.body)) && onToggle)
  const kindLabel = String((att && (att.kind || att.type)) || '').toLowerCase()
  const iconChar = isDiffAttachment(att) || kindLabel === 'diff' ? '±' : kindLabel === 'log' ? '≡' : '📎'

  return jsxs('button', {
    type: 'button',
    className: cn('hsw-file-chip', expanded && 'is-open', isDiffAttachment(att) && 'is-diff'),
    'aria-expanded': canOpen ? Boolean(expanded) : undefined,
    title: name,
    onClick: canOpen ? onToggle : undefined,
    children: [
      jsx('span', { className: 'hsw-file-ico', 'aria-hidden': 'true', children: iconChar }, 'ico'),
      jsx('span', { className: 'hsw-file-name hsw-mono', children: EVIDENCE_SLUG_RE.test(rawName.trim()) ? name : shortPath(name) }, 'nm'),
      bytesTxt ? jsx('span', { className: 'hsw-file-bytes hsw-mono hsw-dim', children: bytesTxt }, 'sz') : null,
      canOpen ? jsx('span', { className: 'hsw-file-caret hsw-dim', 'aria-hidden': 'true', children: expanded ? '⌄' : '›' }, 'cr') : null
    ]
  })
})

const FilePreviewDrawer = memo(function FilePreviewDrawer({ t, ctx, viewer = '', scopeId, att, onClose }) {
  const content = useAttachmentContent(ctx, scopeId, att, true, viewer)
  const rawName = String((att && (att.name || att.path)) || t('attachments.file'))
  const name = EVIDENCE_SLUG_RE.test(rawName.trim()) ? humanizeCheckDisplay(att, t).title || rawName : rawName
  const bodyText = content.text || ''
  const isDiff = isDiffAttachment(att, bodyText)
  const isNote = isNoteFileEntry(att)

  return jsxs('div', {
    className: 'hsw-file-preview',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-file-preview-head',
          children: [
            jsx('span', { className: 'hsw-mono hsw-ellipsis', children: jsx('bdi', { dir: 'ltr', children: name }) }, 'nm'),
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            bodyText ? jsx(LaneCopyBtn, { text: bodyText, label: t('lane.copy') }, 'cp') : null,
            jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-copy-fallback',
                onClick: onClose,
                children: t('lane.collapse')
              },
              'cl'
            )
          ]
        },
        'hd'
      ),
      content.annotations && content.annotations.length
        ? jsxs(
            'div',
            {
              className: 'hsw-annotations',
              children: [
                jsx('span', { className: 'hsw-section-label-inline', children: t('files.annotations') }, 'lbl'),
                ...content.annotations.map((ann, idx) => {
                  const annLine = ann && typeof ann === 'object' ? (ann.anchor && ann.anchor.line != null ? ann.anchor.line : ann.line) : null
                  const annAuthor = ann && typeof ann === 'object' ? (ann.author_name || ann.author_session || ann.author || '') : ''
                  const annText = typeof ann === 'string' ? ann : (ann && (ann.body ?? ann.note ?? ann.text ?? ann.message)) || ''
                  return jsxs(
                    'div',
                    {
                      className: 'hsw-ann-row',
                      children: [
                        annLine != null && Number(annLine) > 0 ? jsx('span', { className: 'hsw-chip hsw-mono', children: `L${annLine}` }, 'ln') : null,
                        annAuthor ? jsx('span', { className: 'hsw-muted hsw-mono', children: `@${cleanHandle(annAuthor)}` }, 'au') : null,
                        jsx('span', { children: cleanUiText(annText) }, 'tx')
                      ]
                    },
                    `ann-${(ann && ann.id) || idx}`
                  )
                })
              ]
            },
            'ann'
          )
        : null,
      content.error && bodyText
        ? jsx('div', { className: 'hsw-file-preview-warn', role: 'status', children: t('attachments.truncatedWarn') }, 'twarn')
        : null,
      content.loading
        ? jsx('div', { className: 'hsw-file-preview-msg hsw-dim', children: t('attachments.loading') }, 'ld')
        : content.error && !bodyText
          ? jsx('div', { className: 'hsw-file-preview-msg hsw-dim', children: t('attachments.unavailable') }, 'err')
          : bodyText
            ? isDiff
              ? jsx(
                  InlineDiffBlock,
                  {
                    text: bodyText,
                    t,
                    ctx,
                    viewer: viewer || resolveFallbackViewer(viewer),
                    scopeId: (att && att.scope_id) || scopeId || '',
                    artifactId: (att && (att.artifact_id || att.id)) || 0,
                    path: (att && (att.path || att.name)) || ''
                  },
                  'diff'
                )
              : jsx('pre', { className: cn('hsw-attach-pre', isNote && 'is-note'), children: bodyText }, 'pre')
            : jsx('div', { className: 'hsw-file-preview-msg hsw-dim', children: t('attachments.emptyPreview') }, 'emp')
    ]
  })
})

const AttachmentStrip = memo(function AttachmentStrip({ t, ctx, viewer = '', scopeId, attachments, maxInitial = 6 }) {
  const list = useMemo(() => (Array.isArray(attachments) ? attachments.filter(Boolean) : []), [attachments])
  const [openKey, setOpenKey] = useState('')
  const [showAll, setShowAll] = useState(false)

  if (!list.length) return null
  const shown = showAll || list.length <= maxInitial ? list : list.slice(0, maxInitial)
  const activeEntry = shown.find((att, idx) => String(att.sha256 || att.artifact_id || att.id || att.name || idx) === openKey) || null

  return jsxs('div', {
    className: 'hsw-attach-strip-wrap',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-attach-strip',
          children: [
            ...shown.map((att, idx) => {
              const key = String(att.sha256 || att.artifact_id || att.id || att.name || idx)
              if (isRasterImageAttachment(att)) {
                return jsx(AttachmentThumb, { t, ctx, viewer, scopeId: att.scope_id || scopeId, att }, key)
              }
              return jsx(
                FileChip,
                {
                  t,
                  ctx,
                  scopeId: att.scope_id || scopeId,
                  att,
                  expanded: openKey === key,
                  onToggle: () => setOpenKey(cur => (cur === key ? '' : key))
                },
                key
              )
            }),
            !showAll && list.length > maxInitial
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link',
                    onClick: () => setShowAll(true),
                    children: t('attachments.showAll', list.length)
                  },
                  'all'
                )
              : showAll && list.length > maxInitial
                ? jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-link',
                      onClick: () => setShowAll(false),
                      children: t('lane.collapse')
                    },
                    'col'
                  )
                : null
          ]
        },
        'row'
      ),
      activeEntry
        ? jsx(
            FilePreviewDrawer,
            {
              t,
              ctx,
              viewer,
              scopeId: activeEntry.scope_id || scopeId,
              att: activeEntry,
              onClose: () => setOpenKey('')
            },
            `pv-${openKey}`
          )
        : null
    ]
  })
})

const isSafeCompareImageUrl = raw => {
  const u = String(raw || '').trim()
  if (!u || /[\x00-\x1f\x7f\\]/.test(u)) return ''
  if (u.startsWith('blob:')) {
    try {
      const origin = typeof window !== 'undefined' && window.location ? String(window.location.origin || '') : ''
      if (!origin || origin === 'null') return ''
      const inner = new URL(u.slice(5))
      if (inner.origin === origin) return u
    } catch {
      return ''
    }
    return ''
  }
  if (u.startsWith('/') && !u.startsWith('//')) {
    if (/(?:^|\/)\.\.(?:\/|$)/.test(u)) return ''
    try {
      const parsed = new URL(u, 'http://localhost')
      if (parsed.origin !== 'http://localhost') return ''
      const p = parsed.pathname || ''
      if (p.includes('//')) return ''
      if (
        p === '/attachment' ||
        p.startsWith('/attachment/') ||
        p === '/api/plugins/hermes-swarm/attachment' ||
        p.startsWith('/api/plugins/hermes-swarm/attachment/')
      ) {
        return p + parsed.search
      }
    } catch {
      return ''
    }
  }
  return ''
}

const LightboxVisualCompare = memo(function LightboxVisualCompare({ t, afterUrl, beforeUrl, alt }) {
  const [cmpMode, setCmpMode] = useState('swipe')
  const [pct, setPct] = useState(50)
  return jsxs('div', {
    className: 'hsw-cmp-wrap',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-cmp-bar',
          children: [
            jsx(
              'button',
              {
                type: 'button',
                className: cn('hsw-diff-mode-btn', cmpMode === 'swipe' && 'is-on'),
                'aria-pressed': cmpMode === 'swipe',
                onClick: () => setCmpMode('swipe'),
                children: t('v20.compareSwipe')
              },
              'sw'
            ),
            jsx(
              'button',
              {
                type: 'button',
                className: cn('hsw-diff-mode-btn', cmpMode === 'onion' && 'is-on'),
                'aria-pressed': cmpMode === 'onion',
                onClick: () => setCmpMode('onion'),
                children: t('v20.compareOnion')
              },
              'on'
            ),
            jsx(
              'input',
              {
                type: 'range',
                min: 0,
                max: 100,
                value: pct,
                className: 'hsw-cmp-slider',
                'aria-label': t('v20.compareSlider'),
                onChange: e => setPct(Number(e.target.value) || 0)
              },
              'rng'
            ),
            jsx('span', { className: 'hsw-mono hsw-dim hsw-tabular', children: `${pct}%` }, 'pct')
          ]
        },
        'bar'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-cmp-stage',
          children: [
            jsx('img', { className: 'hsw-lightbox-img hsw-cmp-base', src: beforeUrl, alt: `${alt} (before)` }, 'bef'),
            jsx(
              'img',
              {
                className: 'hsw-lightbox-img hsw-cmp-over',
                src: afterUrl,
                alt: `${alt} (after)`,
                style:
                  cmpMode === 'swipe'
                    ? { clipPath: `inset(0 ${Math.max(0, 100 - pct)}% 0 0)` }
                    : { opacity: pct / 100 }
              },
              'aft'
            ),
            cmpMode === 'swipe'
              ? jsx('span', { className: 'hsw-cmp-divider', style: { insetInlineStart: `${pct}%` }, 'aria-hidden': 'true' }, 'div')
              : null
          ]
        },
        'st'
      )
    ]
  })
})

const MediaLightbox = memo(function MediaLightbox({ t, ctx, viewer = '', fxMode }) {
  const { mountId } = useContext(PaneContext)
  const itemMap = useSyncExternalStore($lightbox.subscribe, $lightbox.get, $lightbox.get)
  const item = (itemMap && itemMap[mountId || 'default']) || null
  const cardRef = useRef(null)
  const att = item ? item.att : null
  const scopeId = item ? item.scopeId || '' : ''
  const itemViewer = (item && item.viewer) || viewer || ''
  const content = useAttachmentContent(ctx, scopeId, att, Boolean(att), itemViewer)
  const safeCompareUrl = att
    ? isSafeCompareImageUrl(att.compare_url) || isSafeCompareImageUrl(att.base_url) || isSafeCompareImageUrl(att.prev_url)
    : ''
  const rawBeforeSha = att && typeof att.before_sha256 === 'string' ? att.before_sha256.trim().toLowerCase() : ''
  const urlBeforeShaMatch = safeCompareUrl ? /[?&]sha256=([0-9a-f]{64})(?:&|$)/i.exec(safeCompareUrl) : null
  const beforeSha = /^[0-9a-f]{64}$/.test(rawBeforeSha)
    ? rawBeforeSha
    : urlBeforeShaMatch
      ? urlBeforeShaMatch[1].toLowerCase()
      : ''
  const beforeAtt = useMemo(
    () => (beforeSha ? { kind: 'image', mime: 'image/png', sha256: beforeSha } : null),
    [beforeSha]
  )
  const beforeContent = useAttachmentContent(ctx, scopeId, beforeAtt, Boolean(att && beforeSha), itemViewer)
  const resolvedBeforeUrl = beforeContent.blobUrl || (beforeSha ? '' : safeCompareUrl) || safeCompareUrl

  useModalFocusTrap(cardRef, Boolean(att), () => closeLightbox(mountId))

  useEffect(() => {
    const el = cardRef.current
    if (!att || !el || fxMode === 'lite' || prefersReducedMotion() || typeof el.animate !== 'function') return
    try {
      const anim = el.animate(
        [
          { opacity: 0, transform: 'scale(0.95)' },
          { opacity: 1, transform: 'scale(1)' }
        ],
        { duration: 180, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' }
      )
      return () => {
        try {
          anim.cancel()
        } catch {
          /* ignore */
        }
      }
    } catch {
      return undefined
    }
  }, [att, fxMode])

  if (!att) return null
  const name = String(att.name || att.path || t('attachments.image'))
  const bytesTxt = formatBytesShort(att.bytes ?? att.byte_size)
  const caption = String(att.caption || '').trim()

  return jsx('div', {
    className: 'hsw-lightbox',
    role: 'dialog',
    'aria-modal': 'true',
    'aria-label': name,
    onClick: e => {
      if (e.target === e.currentTarget) closeLightbox(mountId)
    },
    children: jsxs('div', {
      ref: cardRef,
      tabIndex: -1,
      className: 'hsw-lightbox-card',
      children: [
        jsxs(
          'div',
          {
            className: 'hsw-lightbox-head',
            children: [
              jsx('span', { className: 'hsw-mono hsw-ellipsis', children: jsx('bdi', { dir: 'ltr', children: name }) }, 'nm'),
              bytesTxt ? jsx('span', { className: 'hsw-mono hsw-dim', children: bytesTxt }, 'sz') : null,
              jsx('span', { className: 'hsw-spacer' }, 'sp'),
              jsx(
                'button',
                {
                  type: 'button',
                  className: 'hsw-retire-btn',
                  onClick: () => closeLightbox(mountId),
                  children: t('attachments.close')
                },
                'close'
              )
            ]
          },
          'hd'
        ),
        jsx(
          'div',
          {
            className: 'hsw-lightbox-body',
            children: content.loading
              ? jsx('div', { className: 'hsw-dim', children: t('attachments.loading') }, 'ld')
              : content.blobUrl
                ? resolvedBeforeUrl
                  ? jsx(
                      LightboxVisualCompare,
                      {
                        t,
                        afterUrl: content.blobUrl,
                        beforeUrl: resolvedBeforeUrl,
                        alt: name
                      },
                      'cmp'
                    )
                  : jsx('img', { className: 'hsw-lightbox-img', src: content.blobUrl, alt: name }, 'img')
                : content.text
                  ? isDiffAttachment(att, content.text)
                    ? jsx(
                        InlineDiffBlock,
                        {
                          text: content.text,
                          t,
                          ctx,
                          viewer: itemViewer,
                          scopeId,
                          artifactId: (att && (att.artifact_id || att.id)) || 0,
                          path: (att && (att.path || att.name)) || ''
                        },
                        'diff'
                      )
                    : jsx('pre', { className: 'hsw-attach-pre', children: content.text }, 'pre')
                  : jsx('div', { className: 'hsw-dim', children: t('attachments.unavailable') }, 'err')
          },
          'bd'
        ),
        caption ? jsx('div', { className: 'hsw-lightbox-cap', children: caption }, 'cap') : null
      ]
    })
  })
})


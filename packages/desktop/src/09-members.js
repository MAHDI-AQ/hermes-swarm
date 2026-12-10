// ── members & slide-over conversation drawer ──────────────────────────────

class ProseBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { failed: false }
  }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  render() {
    if (this.state.failed) return this.props.fallback
    return this.props.children
  }
}

const StreamingProse = memo(function StreamingProse({ text }) {
  const raw = String(text || '')
  if (!raw.trim()) return null
  return jsx('div', { className: 'hsw-stream-pre', children: raw })
})

const LaneProse = memo(function LaneProse({ text, streaming = false }) {
  const raw = String(text || '')
  if (!raw.trim()) return null
  if (streaming) return jsx(StreamingProse, { text: raw })
  const fallbackEl = jsx(MdText, { text: raw })
  if (typeof SdkMessageTextContent === 'function') {
    return jsx(ProseBoundary, {
      fallback: fallbackEl,
      children: jsx(SdkMessageTextContent, { text: raw, media: false, previewOnly: false })
    })
  }
  return fallbackEl
})

const LaneCopyBtn = memo(function LaneCopyBtn({ text, label = 'Copy', className = '' }) {
  const [copied, setCopied] = useState(false)
  const str = String(text || '')
  if (!str) return null
  if (typeof SdkCopyButton === 'function') {
    return jsx(SdkCopyButton, {
      text: str,
      appearance: 'inline',
      label,
      stopPropagation: true,
      className: cn('hsw-copy-btn', className)
    })
  }
  const onCopy = e => {
    e.stopPropagation()
    try {
      if (typeof SdkNs.writeClipboardText === 'function') {
        Promise.resolve(SdkNs.writeClipboardText(str)).catch(() => {})
      } else if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(str).catch(() => {})
      }
      setCopied(true)
      setTimeout(() => setCopied(false), 1200)
    } catch {
      /* clipboard unavailable */
    }
  }
  return jsx('button', {
    type: 'button',
    className: cn('hsw-copy-fallback', className),
    onClick: onCopy,
    title: label,
    'aria-label': label,
    children: copied ? '✓' : '⧉'
  })
})

const CaretIcon = ({ open, className = '' }) =>
  typeof SdkDisclosureCaret === 'function'
    ? jsx(SdkDisclosureCaret, { open: Boolean(open), size: '0.72rem', className })
    : jsx('span', { className: cn('hsw-item-caret', className), 'aria-hidden': 'true', children: open ? '⌄' : '›' })

const ToolSpinner = ({ label = 'Running' }) =>
  typeof SdkGlyphSpinner === 'function'
    ? jsx(SdkGlyphSpinner, { ariaLabel: label, spinner: 'braille', className: 'hsw-tool-spin' })
    : jsx('span', { className: 'hsw-dither-dot', 'aria-label': label, role: 'status' })

const parseJsonSafe = raw => {
  if (raw && typeof raw === 'object') return raw
  if (typeof raw !== 'string' || !raw.trim()) return null
  try {
    return JSON.parse(raw)
  } catch {
    return null
  }
}

const shortPath = p => {
  let s = String(p || '').trim()
  if (!s) return ''
  s = s.replace(/\\/g, '/')
  s = s.replace(/(?:^|\/)scratch\/sw-[a-z0-9_-]+\//gi, '/').replace(/^\/+/, '')
  s = s.replace(/^sw-[a-z0-9_-]+\//i, '')
  const parts = s.split('/').filter(Boolean)
  return parts.length <= 2 ? parts.join('/') || s : parts.slice(-2).join('/')
}

const stripDiffArgKeys = args => {
  if (!args || typeof args !== 'object') return null
  const omit = new Set([
    'diff',
    'patch',
    'old_string',
    'old_text',
    'OldString',
    'Target',
    'target',
    'new_string',
    'new_text',
    'NewString',
    'Replacement',
    'replacement',
    'edits',
    'Edits',
    'content',
    'Content',
    'text',
    'path',
    'Path',
    'target_file',
    'TargetFile',
    'file',
    'file_path'
  ])
  const rest = {}
  for (const [k, v] of Object.entries(args)) {
    if (!omit.has(k) && v !== undefined) rest[k] = v
  }
  return Object.keys(rest).length ? rest : null
}

const buildToolDiffMeta = (kind, parsedArgs) => {
  if (!parsedArgs || typeof parsedArgs !== 'object') return { diffText: '', writeLines: 0, compactArgs: parsedArgs }
  const targetPath = shortPath(
    parsedArgs.path || parsedArgs.Path || parsedArgs.target_file || parsedArgs.TargetFile || parsedArgs.file || ''
  )
  const fileLbl = targetPath || 'file'
  if (kind === 'edit') {
    const rawDiff =
      typeof parsedArgs.diff === 'string' && parsedArgs.diff.trim()
        ? parsedArgs.diff.trim()
        : typeof parsedArgs.patch === 'string' && parsedArgs.patch.trim()
          ? parsedArgs.patch.trim()
          : ''
    if (rawDiff) return { diffText: rawDiff, writeLines: 0, compactArgs: stripDiffArgKeys(parsedArgs) }
    const editsList = Array.isArray(parsedArgs.Edits)
      ? parsedArgs.Edits
      : Array.isArray(parsedArgs.edits)
        ? parsedArgs.edits
        : null
    const chunks = []
    if (editsList && editsList.length) {
      for (const ed of editsList) {
        if (!ed || typeof ed !== 'object') continue
        const oldTxt = ed.old_string ?? ed.old_text ?? ed.Target ?? ed.target
        const newTxt = ed.new_string ?? ed.new_text ?? ed.Replacement ?? ed.replacement
        if (typeof oldTxt !== 'string' && typeof newTxt !== 'string') continue
        chunks.push({ o: String(oldTxt || ''), n: String(newTxt || '') })
      }
    } else {
      const oldTxt = parsedArgs.old_string ?? parsedArgs.old_text ?? parsedArgs.Target ?? parsedArgs.target
      const newTxt = parsedArgs.new_string ?? parsedArgs.new_text ?? parsedArgs.Replacement ?? parsedArgs.replacement
      if (typeof oldTxt === 'string' || typeof newTxt === 'string') {
        chunks.push({ o: String(oldTxt || ''), n: String(newTxt || '') })
      }
    }
    if (chunks.length) {
      const out = [`--- ${fileLbl}`, `+++ ${fileLbl}`]
      let lineBudget = 160
      for (const ch of chunks) {
        const oLines = ch.o ? ch.o.replace(/\r\n/g, '\n').split('\n') : []
        const nLines = ch.n ? ch.n.replace(/\r\n/g, '\n').split('\n') : []
        out.push(`@@ -1,${oLines.length} +1,${nLines.length} @@`)
        for (const ln of oLines) {
          if (lineBudget-- <= 0) break
          out.push(`-${ln}`)
        }
        for (const ln of nLines) {
          if (lineBudget-- <= 0) break
          out.push(`+${ln}`)
        }
        if (lineBudget <= 0) {
          out.push('@@ truncated @@')
          break
        }
      }
      return { diffText: out.join('\n'), writeLines: 0, compactArgs: stripDiffArgKeys(parsedArgs) }
    }
  }
  if (kind === 'write') {
    const content = parsedArgs.content ?? parsedArgs.Content ?? parsedArgs.text
    if (typeof content === 'string' && content.length > 0) {
      const lines = content.replace(/\r\n/g, '\n').split('\n')
      const writeLines = lines.length
      const cap = 160
      const shown = lines.slice(0, cap).map(ln => `+${ln}`)
      if (lines.length > cap) shown.push(`@@ +${lines.length - cap} more lines @@`)
      const diffText = [`--- /dev/null`, `+++ ${fileLbl}`, `@@ -0,0 +1,${writeLines} @@`, ...shown].join('\n')
      return { diffText, writeLines, compactArgs: stripDiffArgKeys(parsedArgs) }
    }
  }
  return { diffText: '', writeLines: 0, compactArgs: parsedArgs }
}

const describeToolCall = (rawName, rawArgs, labelObj = null) => {
  let name = String(rawName || '').trim() || 'tool'
  let parsedArgs = parseJsonSafe(rawArgs)
  if (name === 'tool_call' && parsedArgs && Array.isArray(parsedArgs.calls) && parsedArgs.calls[0]) {
    const inner = parsedArgs.calls[0]
    if (inner && typeof inner === 'object') {
      name = String(inner.name || (inner.function && inner.function.name) || name)
      parsedArgs = parseJsonSafe(inner.arguments || (inner.function && inner.function.arguments)) || inner.arguments || parsedArgs
    }
  }
  const low = name.toLowerCase()
  let kind = 'think'
  let title = name
  let emoji = ''
  if (/read_file|view_file|read/.test(low)) {
    kind = 'read'
    title = 'Read'
  } else if (/edit|patch|replace/.test(low)) {
    kind = 'edit'
    title = 'Edit'
  } else if (/write_file|create/.test(low)) {
    kind = 'write'
    title = 'Write'
  } else if (/terminal|run_command|bash|shell|exec/.test(low)) {
    kind = 'run'
    title = 'Terminal'
  } else if (/search|grep|find|glob|rg/.test(low)) {
    kind = 'search'
    title = 'Search'
  } else if (/browser|web|fetch|navigate/.test(low)) {
    kind = 'browser'
    title = 'Web'
  } else if (/hive_post/.test(low)) {
    kind = 'post'
    title = 'Post'
  } else if (/hive_inbox/.test(low)) {
    kind = 'read'
    title = 'Inbox'
  } else if (/hive_spawn|hive_scope/.test(low)) {
    kind = 'spawn'
    title = low.includes('scope') ? 'Scope' : 'Spawn'
  } else if (/hive_submit/.test(low)) {
    kind = 'submit'
    title = 'Submit'
  } else if (/hive_memory/.test(low)) {
    kind = 'read'
    title = 'Memory'
  } else if (/hive_artifact/.test(low)) {
    kind = 'write'
    title = 'Artifact'
  } else if (/hive_task/.test(low)) {
    kind = 'post'
    title = 'Task'
  } else if (/hive_review/.test(low)) {
    kind = 'submit'
    title = 'Review'
  } else if (/hive_/.test(low)) {
    kind = 'post'
    title = name
  }

  let preview = ''
  const labelRows = Array.isArray(labelObj)
    ? labelObj.filter(x => x && typeof x === 'object')
    : labelObj && typeof labelObj === 'object'
      ? [labelObj]
      : []
  const firstLabel = labelRows[0] || null
  if (firstLabel) {
    if (firstLabel.emoji) emoji = String(firstLabel.emoji)
    const lblTitle = firstLabel.title || firstLabel.label || firstLabel.text
    if (lblTitle) title = String(lblTitle)
    const lblPreview = firstLabel.target || firstLabel.detail || firstLabel.preview
    if (lblPreview) preview = String(lblPreview)
    if (labelRows.length > 1) {
      const extraPreviews = labelRows
        .slice(1)
        .map(r => String(r.preview || r.target || r.text || '').trim())
        .filter(Boolean)
      if (extraPreviews.length) preview = `${preview ? `${preview} · ` : ''}+${labelRows.length - 1}`
    }
  } else if (typeof labelObj === 'string' && labelObj.trim()) {
    title = labelObj.trim()
  }

  if (!preview && parsedArgs && typeof parsedArgs === 'object') {
    const cand =
      parsedArgs.command ||
      parsedArgs.cmd ||
      parsedArgs.CommandLine ||
      parsedArgs.path ||
      parsedArgs.Path ||
      parsedArgs.target_file ||
      parsedArgs.TargetFile ||
      parsedArgs.pattern ||
      parsedArgs.query ||
      parsedArgs.url ||
      parsedArgs.name ||
      parsedArgs.action ||
      parsedArgs.to ||
      parsedArgs.objective ||
      parsedArgs.body ||
      ''
    if (cand) preview = parsedArgs.path || parsedArgs.Path || parsedArgs.TargetFile ? shortPath(cand) : String(cand)
  } else if (!preview && typeof rawArgs === 'string') {
    preview = rawArgs.trim()
  }
  preview = preview.replace(/\s+/g, ' ').trim().slice(0, 120)
  const cleanPreview =
    title && preview && preview.toLowerCase() === String(title).replace(/\s+/g, ' ').trim().toLowerCase() ? '' : preview
  const diffMeta = buildToolDiffMeta(kind, parsedArgs)
  const prettyArgs =
    diffMeta.compactArgs && typeof diffMeta.compactArgs === 'object'
      ? JSON.stringify(diffMeta.compactArgs, null, 2)
      : parsedArgs && typeof parsedArgs === 'object' && !diffMeta.diffText
        ? JSON.stringify(parsedArgs, null, 2)
        : typeof rawArgs === 'string' && !diffMeta.diffText
          ? rawArgs
          : ''
  return {
    name,
    kind,
    emoji,
    title,
    preview: cleanPreview,
    prettyArgs,
    diffText: diffMeta.diffText,
    writeLines: diffMeta.writeLines
  }
}

const dedupToolPreview = (title, preview) => {
  const tNorm = String(title || '').replace(/\s+/g, ' ').trim().toLowerCase()
  const pClean = String(preview || '').replace(/\s+/g, ' ').trim()
  if (!pClean) return ''
  if (tNorm && pClean.toLowerCase() === tNorm) return ''
  return pClean
}

const parseToolOutput = rawContent => {
  const text = String(rawContent || '').trim()
  if (!text) return { ok: true, exitCode: null, stdout: '', stderr: '', diff: '', text: '' }
  const parsed = parseJsonSafe(text)
  if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
    const exitCode = parsed.exit_code ?? parsed.returncode ?? parsed.code ?? null
    const ok =
      parsed.ok === false || (exitCode !== null && Number(exitCode) !== 0) || Boolean(parsed.error) ? false : true
    const stdout = typeof parsed.stdout === 'string' ? parsed.stdout : ''
    const stderr = typeof parsed.stderr === 'string' ? parsed.stderr : typeof parsed.error === 'string' ? parsed.error : ''
    const rawDiff =
      typeof parsed.diff === 'string'
        ? parsed.diff
        : typeof parsed.patch === 'string'
          ? parsed.patch
          : typeof parsed.unified_diff === 'string'
            ? parsed.unified_diff
            : ''
    const diff = rawDiff.trim()
    const summary = stdout || stderr || (typeof parsed.output === 'string' ? parsed.output : '') || (!diff ? JSON.stringify(parsed, null, 2) : '')
    return { ok, exitCode, stdout, stderr, diff, text: summary }
  }
  const hasErr = /^\s*(?:error|traceback|failed)[:\s]/i.test(text)
  const isRawDiff = /^(?:diff --git |---\s+\S+\n\+\+\+\s+\S+|@@\s+-\d+)/m.test(text)
  return { ok: !hasErr, exitCode: null, stdout: '', stderr: '', diff: isRawDiff ? text : '', text }
}

const ThinkingAccordion = memo(function ThinkingAccordion({ entry, t, onLayoutSnap }) {
  const userToggledRef = useRef(false)
  const prevStreamRef = useRef(Boolean(entry.streaming))
  const [open, setOpen] = useState(Boolean(entry.streaming))
  const startedTs = rememberStartedAt(entry.key, entry.startedTs)
  useSnapOnExpand(open, onLayoutSnap)

  useEffect(() => {
    const wasStreaming = prevStreamRef.current
    prevStreamRef.current = Boolean(entry.streaming)
    if (!wasStreaming && entry.streaming && !userToggledRef.current) {
      setOpen(true)
    } else if (wasStreaming && !entry.streaming && !userToggledRef.current) {
      setOpen(false)
    }
  }, [entry.streaming])

  const bodyText = String(entry.text || '').trim()
  const preview = bodyText ? bodyText.replace(/\s+/g, ' ').slice(0, 88) : ''

  return jsxs('div', {
    className: cn('hsw-thinking-block', entry.streaming && 'is-streaming', open && 'is-open'),
    children: [
      jsxs(
        'button',
        {
          type: 'button',
          className: 'hsw-thinking-head',
          'aria-expanded': open,
          onClick: () => {
            userToggledRef.current = true
            setOpen(v => !v)
          },
          children: [
            jsx(CaretIcon, { open, className: 'hsw-thinking-caret' }, 'caret'),
            jsx('span', { className: 'hsw-thinking-ico', 'aria-hidden': 'true', children: '✦' }, 'ico'),
            jsx(
              'span',
              {
                className: cn('hsw-thinking-title', entry.streaming && 'hsw-think-shimmer'),
                children: entry.streaming ? t('lane.thinking') : t('lane.thought')
              },
              'title'
            ),
            startedTs > 0 && entry.streaming
              ? jsx(LiveElapsedTimer, { startedTs, active: true, className: 'hsw-thinking-time' }, 'timer')
              : null,
            !open && preview ? jsx('span', { className: 'hsw-thinking-preview', children: preview }, 'prev') : null
          ]
        },
        'head'
      ),
      open && bodyText
        ? jsxs(
            'div',
            {
              className: 'hsw-thinking-body',
              children: [
                jsx('div', { className: 'hsw-thinking-text', children: jsx(LaneProse, { text: bodyText, streaming: Boolean(entry.streaming) }) }, 'txt'),
                jsx('div', { className: 'hsw-thinking-foot', children: jsx(LaneCopyBtn, { text: bodyText, label: t('lane.copy') }) }, 'foot')
              ]
            },
            'body'
          )
        : null
    ]
  })
})

const ToolExecutionCard = memo(function ToolExecutionCard({ entry, t, onLayoutSnap }) {
  const [open, setOpen] = useState(false)
  useSnapOnExpand(open, onLayoutSnap)
  const startedTs = entry.running ? rememberStartedAt(entry.key, entry.startedTs) : Number(entry.startedTs) || 0
  const hasDetail = Boolean(entry.diffText || entry.prettyArgs || entry.resultText || entry.stdout || entry.stderr)
  const heading = entry.emoji ? `${entry.emoji} ${entry.title}` : entry.title

  return jsxs('div', {
    className: cn('hsw-tool-card', entry.running && 'is-running', !entry.running && entry.ok === false && 'is-err', open && 'is-open'),
    children: [
      jsxs(
        'button',
        {
          type: 'button',
          className: 'hsw-tool-card-head',
          'aria-expanded': hasDetail ? open : undefined,
          onClick: hasDetail ? () => setOpen(v => !v) : undefined,
          children: [
            entry.running
              ? jsx(ToolSpinner, { label: heading }, 'sp')
              : jsx(
                  'span',
                  {
                    className: cn('hsw-tool-status', entry.ok === false ? 'is-err' : 'is-ok'),
                    'aria-hidden': 'true',
                    children: entry.ok === false ? '✕' : '✓'
                  },
                  'st'
                ),
            jsx(ActivityIcon, { kind: entry.kind }, 'ico'),
            jsx('span', { className: 'hsw-tool-title', children: heading }, 'tl'),
            entry.preview ? jsx('span', { className: 'hsw-tool-preview hsw-mono', children: entry.preview }, 'pv') : null,
            entry.writeLines > 0
              ? jsx('span', { className: 'hsw-tool-badge is-write hsw-mono', children: t('lane.writeLines', entry.writeLines) }, 'wl')
              : null,
            jsx('span', { className: 'hsw-spacer' }, 'gap'),
            entry.exitCode != null
              ? jsx(
                  'span',
                  {
                    className: cn('hsw-tool-exit hsw-mono', Number(entry.exitCode) === 0 ? 'is-ok' : 'is-err'),
                    children: `exit ${entry.exitCode}`
                  },
                  'ex'
                )
              : null,
            entry.running && startedTs > 0
              ? jsx(LiveElapsedTimer, { startedTs, active: true, className: 'hsw-tool-dur' }, 'tm')
              : Number(entry.durationS) > 0
                ? jsx(LiveElapsedTimer, { durationS: entry.durationS, active: false, className: 'hsw-tool-dur' }, 'tm')
                : null,
            hasDetail ? jsx(CaretIcon, { open, className: 'hsw-tool-caret' }, 'caret') : null
          ]
        },
        'head'
      ),
      open && hasDetail
        ? jsxs(
            'div',
            {
              className: 'hsw-tool-card-body',
              children: [
                entry.diffText
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-tool-sec',
                        children: [
                          jsxs(
                            'div',
                            {
                              className: 'hsw-tool-sec-head',
                              children: [
                                jsx(
                                  'span',
                                  {
                                    className: 'hsw-tool-sec-lbl',
                                    children: entry.kind === 'write' ? t('lane.writtenFile') : t('lane.diff')
                                  },
                                  'lbl'
                                ),
                                jsx(LaneCopyBtn, { text: entry.diffText, label: t('lane.copy') }, 'cp')
                              ]
                            },
                            'sh'
                          ),
                          jsx(InlineDiffBlock, { text: entry.diffText }, 'diff')
                        ]
                      },
                      'diff'
                    )
                  : null,
                entry.prettyArgs
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-tool-sec',
                        children: [
                          jsxs(
                            'div',
                            {
                              className: 'hsw-tool-sec-head',
                              children: [
                                jsx('span', { className: 'hsw-tool-sec-lbl', children: entry.kind === 'run' ? t('lane.commandArgs') : t('lane.arguments') }, 'lbl'),
                                jsx(LaneCopyBtn, { text: entry.prettyArgs, label: t('lane.copy') }, 'cp')
                              ]
                            },
                            'sh'
                          ),
                          jsx('pre', { className: 'hsw-tool-pre', children: entry.prettyArgs }, 'pre')
                        ]
                      },
                      'args'
                    )
                  : null,
                entry.stdout
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-tool-sec',
                        children: [
                          jsxs(
                            'div',
                            {
                              className: 'hsw-tool-sec-head',
                              children: [
                                jsx('span', { className: 'hsw-tool-sec-lbl', children: t('lane.stdout') }, 'lbl'),
                                jsx(LaneCopyBtn, { text: entry.stdout, label: t('lane.copy') }, 'cp')
                              ]
                            },
                            'sh'
                          ),
                          jsx('pre', { className: 'hsw-tool-pre', children: entry.stdout }, 'pre')
                        ]
                      },
                      'stdout'
                    )
                  : null,
                entry.stderr
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-tool-sec',
                        children: [
                          jsxs(
                            'div',
                            {
                              className: 'hsw-tool-sec-head',
                              children: [
                                jsx('span', { className: 'hsw-tool-sec-lbl is-err', children: t('lane.stderr') }, 'lbl'),
                                jsx(LaneCopyBtn, { text: entry.stderr, label: t('lane.copy') }, 'cp')
                              ]
                            },
                            'sh'
                          ),
                          jsx('pre', { className: 'hsw-tool-pre is-err', children: entry.stderr }, 'pre')
                        ]
                      },
                      'stderr'
                    )
                  : null,
                !entry.stdout && !entry.stderr && entry.resultText
                  ? jsxs(
                      'div',
                      {
                        className: 'hsw-tool-sec',
                        children: [
                          jsxs(
                            'div',
                            {
                              className: 'hsw-tool-sec-head',
                              children: [
                                jsx('span', { className: 'hsw-tool-sec-lbl', children: t('lane.result') }, 'lbl'),
                                jsx(LaneCopyBtn, { text: entry.resultText, label: t('lane.copy') }, 'cp')
                              ]
                            },
                            'sh'
                          ),
                          jsx('pre', { className: 'hsw-tool-pre', children: entry.resultText }, 'pre')
                        ]
                      },
                      'res'
                    )
                  : null
              ]
            },
            'body'
          )
        : null
    ]
  })
})

const ToolRunGroup = memo(function ToolRunGroup({ tools, t, onLayoutSnap }) {
  if (!Array.isArray(tools) || !tools.length) return null
  return jsx('div', {
    className: 'hsw-tool-run',
    children: tools.map(entry => jsx(ToolExecutionCard, { entry, t, onLayoutSnap }, entry.key))
  })
})

const TurnSystemCard = memo(function TurnSystemCard({ entry, t, onLayoutSnap }) {
  const [open, setOpen] = useState(false)
  useSnapOnExpand(open, onLayoutSnap)
  const text = String(entry.text || '')
  return jsxs('div', {
    className: 'hsw-turn-sys',
    children: [
      jsxs(
        'button',
        {
          type: 'button',
          className: 'hsw-turn-sys-head',
          'aria-expanded': open,
          onClick: () => setOpen(v => !v),
          children: [
            jsx(CaretIcon, { open }, 'c'),
            jsx('span', { className: 'hsw-chip', children: t('lane.systemNote') }, 'tag'),
            jsx('span', { className: 'hsw-ellipsis hsw-dim', children: text.replace(/\s+/g, ' ').slice(0, 96) }, 'pv')
          ]
        },
        'h'
      ),
      open ? jsx('pre', { className: 'hsw-tool-pre', children: text }, 'b') : null
    ]
  })
})

const TurnUserCard = memo(function TurnUserCard({ entry, t, onLayoutSnap }) {
  const [open, setOpen] = useState(false)
  useSnapOnExpand(open, onLayoutSnap)
  const text = String(entry.text || '').trim()
  const long = text.length > 520 || text.split('\n').length > 8
  const shown = long && !open ? `${text.split('\n').slice(0, 6).join('\n').slice(0, 420)}…` : text
  return jsxs('div', {
    className: 'hsw-turn-user',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-turn-user-meta',
          children: [
            jsx('span', { className: 'hsw-turn-user-tag', children: t('lane.instruction') }, 'tag'),
            entry.ts ? jsx('span', { className: 'hsw-mono hsw-dim', children: clockOf(entry.ts) }, 'tm') : null,
            long
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-link',
                    onClick: () => setOpen(v => !v),
                    children: t(open ? 'lane.collapse' : 'lane.expand')
                  },
                  'more'
                )
              : null
          ]
        },
        'meta'
      ),
      jsx('div', { className: 'hsw-turn-user-body', children: jsx(LaneProse, { text: shown }) }, 'body')
    ]
  })
})

const TurnProseCard = memo(function TurnProseCard({ entry, t }) {
  return jsxs('div', {
    className: cn('hsw-turn-prose', entry.streaming && 'is-streaming'),
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-turn-prose-body',
          children: [
            jsx(LaneProse, { text: entry.text, streaming: Boolean(entry.streaming) }, 'md'),
            entry.streaming ? jsx('span', { className: 'hsw-dither-dot is-inline', 'aria-hidden': 'true' }, 'cur') : null
          ]
        },
        'body'
      ),
      !entry.streaming && (entry.ts || entry.text)
        ? jsxs(
            'div',
            {
              className: 'hsw-turn-prose-meta',
              children: [
                entry.ts ? jsx('span', { className: 'hsw-mono hsw-dim', children: clockOf(entry.ts) }, 'ts') : null,
                jsx(LaneCopyBtn, { text: entry.text, label: t('lane.copy') }, 'cp')
              ]
            },
            'meta'
          )
        : null
    ]
  })
})

const TurnCommentaryCard = memo(function TurnCommentaryCard({ entry, t, onLayoutSnap }) {
  const [open, setOpen] = useState(false)
  useSnapOnExpand(open, onLayoutSnap)
  const text = String(entry.text || '').trim()
  const preview = text ? text.replace(/\s+/g, ' ').slice(0, 110) : ''

  return jsxs('div', {
    className: cn('hsw-commentary', open && 'is-open'),
    children: [
      jsxs(
        'button',
        {
          type: 'button',
          className: 'hsw-commentary-head',
          'aria-expanded': open,
          onClick: () => setOpen(v => !v),
          children: [
            jsx(CaretIcon, { open, className: 'hsw-thinking-caret' }, 'caret'),
            jsx('span', { className: 'hsw-commentary-tag', children: t('lane.commentary') }, 'tag'),
            !open && preview ? jsx('span', { className: 'hsw-commentary-preview', children: preview }, 'pv') : null,
            entry.ts ? jsx('span', { className: 'hsw-mono hsw-dim hsw-commentary-ts', children: clockOf(entry.ts) }, 'ts') : null
          ]
        },
        'head'
      ),
      open && text
        ? jsxs(
            'div',
            {
              className: 'hsw-commentary-body',
              children: [
                jsx('div', { className: 'hsw-commentary-text', children: jsx(LaneProse, { text, streaming: false }) }, 'txt'),
                jsx('div', { className: 'hsw-thinking-foot', children: jsx(LaneCopyBtn, { text, label: t('lane.copy') }) }, 'foot')
              ]
            },
            'body'
          )
        : null
    ]
  })
})

const makeToolEntry = ({
  key,
  id,
  desc,
  parsedOut = null,
  startedTs = 0,
  durationS = 0,
  running = false,
  ok = true,
  overrideTitle = '',
  overrideEmoji = '',
  overridePreview = '',
  includeOut = true
}) => {
  const title = overrideTitle || desc.title
  const preview = overridePreview ? dedupToolPreview(title, overridePreview) : desc.preview
  const diffText = (includeOut && parsedOut && parsedOut.diff) || desc.diffText || ''
  return {
    key,
    id,
    toolName: desc.name,
    title,
    emoji: overrideEmoji || desc.emoji,
    kind: desc.kind,
    preview,
    prettyArgs: desc.prettyArgs || '',
    diffText,
    writeLines: desc.writeLines || 0,
    startedTs,
    durationS,
    running,
    ok: includeOut && parsedOut ? parsedOut.ok : ok,
    exitCode: includeOut && parsedOut ? parsedOut.exitCode : null,
    stdout: includeOut && parsedOut ? parsedOut.stdout : '',
    stderr: includeOut && parsedOut ? parsedOut.stderr : '',
    resultText: includeOut && parsedOut ? parsedOut.text : ''
  }
}

const normToolSig = (toolName, preview) => {
  const n = String(toolName || '').toLowerCase().trim()
  const p = String(preview || '').replace(/\s+/g, ' ').trim().toLowerCase().slice(0, 96)
  return `${n}|${p}`
}

function buildLiveTurnEntries(rawItems, liveStream, member, showTools, showThinking) {
  const sorted = Array.isArray(rawItems)
    ? rawItems.slice().sort((a, b) => (Number(a && a.id) || 0) - (Number(b && b.id) || 0))
    : []

  const toolResultById = new Map()
  const pairedToolRows = new Set()
  for (const row of sorted) {
    if (!row || row.role !== 'tool') continue
    const tcid = String(row.tool_call_id || '').trim()
    if (tcid) toolResultById.set(tcid, row)
  }

  const entries = []
  const persistedToolIds = new Set()
  const persistedTailTools = []
  let latestPersistedToolTs = 0
  let pendingTools = []
  const recordPersistedTool = item => {
    pendingTools.push(item)
    persistedTailTools.push(item)
    if (persistedTailTools.length > 24) persistedTailTools.shift()
    const ts = Number(item.startedTs) || 0
    if (ts > latestPersistedToolTs) latestPersistedToolTs = ts
  }
  const flushToolRun = tag => {
    if (!pendingTools.length) return
    entries.push({ type: 'tool_run', key: `tr-${tag}`, tools: pendingTools })
    pendingTools = []
  }

  for (const row of sorted) {
    if (!row) continue
    const rid = String(row.id || entries.length)
    const role = String(row.role || '').toLowerCase()

    if (role === 'system') {
      flushToolRun(`pre-${rid}`)
      const sysTxt = String(row.content || row.text || '').trim()
      if (sysTxt) entries.push({ type: 'system', key: `sys-${rid}`, text: sysTxt, ts: row.ts })
      continue
    }

    if (role === 'user') {
      flushToolRun(`pre-${rid}`)
      const uTxt = String(row.content || row.text || '').trim()
      if (uTxt) entries.push({ type: 'user', key: `usr-${rid}`, text: uTxt, ts: row.ts })
      continue
    }

    if (role === 'assistant') {
      const thinkTxt = String(row.reasoning || row.reasoning_content || '').trim()
      if (thinkTxt && showThinking) {
        flushToolRun(`pre-th-${rid}`)
        entries.push({
          type: 'thinking',
          key: `th-${rid}`,
          text: thinkTxt,
          startedTs: Number(row.ts) || 0,
          streaming: false
        })
      }

      const rawCalls = Array.isArray(row.tool_calls) ? row.tool_calls : []
      const proseTxt = String(row.content || '').trim()
      const isCommentary = Boolean(row.is_commentary || (rawCalls.length > 0 && row.finish_reason !== 'stop'))
      if (proseTxt && rawCalls.length > 0) {
        flushToolRun(`pre-cm-${rid}`)
        entries.push({ type: 'commentary', key: `cm-${rid}`, text: proseTxt, ts: row.ts, streaming: false })
      }
      if (rawCalls.length && showTools) {
        const labelMap = row.tool_call_labels && typeof row.tool_call_labels === 'object' ? row.tool_call_labels : null
        rawCalls.forEach((tc, idx) => {
          if (!tc || typeof tc !== 'object') return
          const tcid = String(tc.id || '').trim()
          const fn = tc.function && typeof tc.function === 'object' ? tc.function : tc
          const tName = String(fn.name || tc.name || row.tool_name || 'tool')
          const tArgs = fn.arguments !== undefined ? fn.arguments : tc.arguments
          const matchedRes = tcid ? toolResultById.get(tcid) : null
          if (matchedRes) {
            pairedToolRows.add(matchedRes.id)
          }
          if (tcid) persistedToolIds.add(tcid)
          const rawLabelEntry = labelMap ? (Array.isArray(labelMap) ? labelMap[idx] : labelMap[tcid] || labelMap[tName]) : null
          const outParsed = matchedRes ? parseToolOutput(matchedRes.content || matchedRes.text) : null
          const parsedBridge = tName === 'tool_call' ? parseJsonSafe(tArgs) : null
          const innerCalls =
            parsedBridge && Array.isArray(parsedBridge.calls) && parsedBridge.calls.length > 0 ? parsedBridge.calls : null
          if (innerCalls) {
            const labelList = Array.isArray(rawLabelEntry)
              ? rawLabelEntry
              : rawLabelEntry && typeof rawLabelEntry === 'object'
                ? [rawLabelEntry]
                : []
            innerCalls.forEach((inner, cIdx) => {
              const iObj = inner && typeof inner === 'object' ? inner : {}
              const iFn = iObj.function && typeof iObj.function === 'object' ? iObj.function : iObj
              const iName = String(iFn.name || iObj.name || tName)
              const iArgs = iFn.arguments !== undefined ? iFn.arguments : iObj.arguments !== undefined ? iObj.arguments : iObj
              const iLbl = labelList[cIdx] || (cIdx === 0 ? labelList[0] : null)
              const desc = describeToolCall(iName, iArgs, iLbl)
              const isLastInner = cIdx === innerCalls.length - 1
              recordPersistedTool(
                makeToolEntry({
                  key: `tc-${rid}-${tcid || idx}-${cIdx}`,
                  id: cIdx === 0 ? tcid || `${rid}-${idx}` : `${tcid || `${rid}-${idx}`}-${cIdx}`,
                  desc,
                  parsedOut: outParsed,
                  startedTs: Number(row.ts) || 0,
                  includeOut: isLastInner
                })
              )
            })
            return
          }
          const desc = describeToolCall(tName, tArgs, rawLabelEntry)
          recordPersistedTool(
            makeToolEntry({
              key: `tc-${rid}-${tcid || idx}`,
              id: tcid || `${rid}-${idx}`,
              desc,
              parsedOut: outParsed,
              startedTs: Number(row.ts) || 0
            })
          )
        })
      } else if (rawCalls.length) {
        for (const tc of rawCalls) {
          if (tc && tc.id) {
            persistedToolIds.add(String(tc.id))
            const mr = toolResultById.get(String(tc.id))
            if (mr) pairedToolRows.add(mr.id)
          }
        }
      }

      if (proseTxt && rawCalls.length === 0) {
        flushToolRun(`pre-pr-${rid}`)
        entries.push({
          type: isCommentary ? 'commentary' : 'prose',
          key: `${isCommentary ? 'cm' : 'pr'}-${rid}`,
          text: proseTxt,
          ts: row.ts,
          streaming: false
        })
      }
      continue
    }

    if (role === 'tool') {
      if (pairedToolRows.has(row.id) || !showTools) continue
      const tcid = String(row.tool_call_id || '').trim()
      if (tcid) persistedToolIds.add(tcid)
      const desc = describeToolCall(row.tool_name || row.tool || 'tool', null, row.tool_call_labels)
      const outParsed = parseToolOutput(row.content || row.text)
      recordPersistedTool(
        makeToolEntry({
          key: `to-${rid}`,
          id: String(row.tool_call_id || rid),
          desc,
          parsedOut: outParsed,
          startedTs: Number(row.ts) || 0
        })
      )
    }
  }
  flushToolRun('settled-end')

  const persistedToolSigs = new Set()
  for (const pt of persistedTailTools) {
    persistedToolSigs.add(normToolSig(pt.toolName, pt.preview))
    persistedToolSigs.add(normToolSig(pt.title, pt.preview))
  }

  const retired = isRetiredMember(member)
  const working = !retired && isWorkingState(member.display_state || member.state)
  const liveAct = working && member.live_activity && member.live_activity.label ? member.live_activity : null
  const streamPhase = String((liveStream && liveStream.phase) || '').toLowerCase()
  const streamSettled = streamPhase === 'settled'
  const streamAlive = !retired && Boolean(liveStream && (working || (streamPhase && streamPhase !== 'idle')))

  if (streamAlive && liveStream) {
    const turnStart = Number(liveStream.turn_started_ts) || 0
    const isPersistedTailDup = text => {
      const norm = String(text || '').replace(/\s+/g, ' ').trim()
      if (!norm) return false
      for (let i = sorted.length - 1; i >= Math.max(0, sorted.length - 6); i--) {
        const r = sorted[i]
        if (!r || String(r.role || '').toLowerCase() !== 'assistant') continue
        const rowTs = Number(r.ts) || 0
        if (turnStart > 0 && rowTs > 0 && rowTs + 2.0 < turnStart) continue
        const rProse = String(r.content || '').replace(/\s+/g, ' ').trim()
        const rThink = String(r.reasoning || r.reasoning_content || '').replace(/\s+/g, ' ').trim()
        if (
          (rProse && (rProse === norm || rProse.endsWith(norm) || (norm.length >= 24 && rProse.includes(norm)))) ||
          (rThink && (rThink === norm || rThink.endsWith(norm) || (norm.length >= 24 && rThink.includes(norm))))
        ) {
          return true
        }
      }
      return false
    }
    const liveThink = String(liveStream.thinking_text || '').trim()
    const draftTxt = String(liveStream.assistant_draft || '')
    const hasDraft = Boolean(draftTxt.trim()) && !isPersistedTailDup(draftTxt)
    const isThinkingActive = !streamSettled && streamPhase === 'thinking'
    const hasThinkingEntry = Boolean(showThinking && (liveThink || isThinkingActive) && !isPersistedTailDup(liveThink))

    const finishedRecentTools = []
    const activeTools = []
    const activeList = Object.values((liveStream && liveStream.active_tools) || {})
    const activeIdSet = new Set()
    const activeSigSet = new Set()
    if (showTools) {
      for (const at of activeList) {
        if (!at) continue
        const tid = String(at.tool_call_id || '').trim()
        const desc = describeToolCall(at.tool_name || 'tool', at.args || at.arguments || null, at.label)
        const item = makeToolEntry({
          key: `lat-${tid || at.started_ts || activeTools.length}`,
          id: tid,
          desc,
          startedTs: Number(at.started_ts) || (liveAct && liveAct.since_ts) || 0,
          running: true,
          ok: true,
          overrideTitle: at.label || desc.title,
          overrideEmoji: at.emoji || desc.emoji,
          overridePreview: at.args_preview || desc.preview,
          includeOut: false
        })
        if (tid) activeIdSet.add(tid)
        activeSigSet.add(normToolSig(item.toolName, item.preview))
        activeTools.push(item)
      }
      if (!activeList.length && liveAct && String(liveAct.kind || '').toLowerCase() !== 'think') {
        const preview = dedupToolPreview(liveAct.label, liveAct.detail)
        activeTools.push({
          key: `lact-${liveAct.since_ts || liveAct.label}`,
          id: `lact-${liveAct.label}`,
          toolName: liveAct.label,
          title: liveAct.label,
          emoji: '',
          kind: String(liveAct.kind || 'run').toLowerCase(),
          preview,
          prettyArgs: '',
          diffText: '',
          writeLines: 0,
          startedTs: Number(liveAct.since_ts) || 0,
          durationS: 0,
          running: true,
          ok: true,
          exitCode: null,
          stdout: '',
          stderr: '',
          resultText: ''
        })
      }

      const recentList = Array.isArray(liveStream.recent_tools) ? liveStream.recent_tools : []
      const seenRecentKeys = new Set()
      for (const rt of recentList) {
        if (!rt) continue
        const tid = String(rt.tool_call_id || '').trim()
        if (tid && (persistedToolIds.has(tid) || activeIdSet.has(tid))) continue
        const desc = describeToolCall(rt.tool_name || 'tool', rt.args || rt.arguments || null, rt.label)
        const title = rt.label || desc.title
        const preview = dedupToolPreview(title, rt.args_preview || desc.preview)
        const sigA = normToolSig(desc.name, preview)
        const sigB = normToolSig(title, preview)
        const rtTs = Number(rt.started_ts) || 0
        if (activeSigSet.has(sigA)) continue
        if (
          (persistedToolSigs.has(sigA) || persistedToolSigs.has(sigB)) &&
          (!tid || persistedToolIds.size === 0 || (rtTs > 0 && latestPersistedToolTs > 0 && rtTs <= latestPersistedToolTs + 1.5))
        ) {
          continue
        }
        const dedupK = tid || `${sigA}|${Math.round(rtTs)}`
        if (seenRecentKeys.has(dedupK)) continue
        seenRecentKeys.add(dedupK)
        finishedRecentTools.push(
          makeToolEntry({
            key: `lrt-${tid || rt.started_ts || finishedRecentTools.length}`,
            id: tid,
            desc,
            startedTs: rtTs,
            durationS: Number(rt.duration_s) || 0,
            running: false,
            ok: rt.ok !== false,
            overrideTitle: title,
            overrideEmoji: rt.emoji || desc.emoji,
            overridePreview: rt.args_preview || desc.preview,
            includeOut: false
          })
        )
      }
      finishedRecentTools.sort((a, b) => (Number(a.startedTs) || 0) - (Number(b.startedTs) || 0))
    }

    const isToolsActive = !streamSettled && (activeTools.length > 0 || streamPhase === 'tool_running' || streamPhase === 'awaiting_tool')
    const thinkEntry = hasThinkingEntry
      ? {
          type: 'thinking',
          key: `live-th-${liveStream.turn_started_ts || liveStream.thinking_started_ts || 'cur'}`,
          text: liveThink,
          startedTs: Number(liveStream.thinking_started_ts || liveStream.turn_started_ts) || 0,
          streaming: isThinkingActive || (!streamSettled && !hasDraft && !activeTools.length)
        }
      : null

    // Chronological: older completed live-turn tools come FIRST; active Thinking/tool/prose sit at the VERY BOTTOM
    if (showTools && finishedRecentTools.length) {
      entries.push({ type: 'tool_run', key: 'tr-live-recent', tools: finishedRecentTools })
    }
    if (isThinkingActive) {
      if (showTools && activeTools.length) {
        entries.push({ type: 'tool_run', key: 'tr-live-active', tools: activeTools })
      }
      if (thinkEntry) entries.push(thinkEntry)
    } else {
      if (thinkEntry) entries.push(thinkEntry)
      if (hasDraft && isToolsActive) {
        entries.push({
          type: 'commentary',
          key: `live-cm-${liveStream.turn_started_ts || 'cur'}`,
          text: draftTxt,
          ts: 0,
          streaming: false
        })
      }
      if (showTools && activeTools.length) {
        entries.push({ type: 'tool_run', key: 'tr-live-active', tools: activeTools })
      }
      if (hasDraft && !isToolsActive) {
        entries.push({
          type: 'prose',
          key: `live-pr-${liveStream.turn_started_ts || 'cur'}`,
          text: draftTxt,
          ts: 0,
          streaming: !streamSettled
        })
      }
    }
  } else if (working && liveAct && showTools && String(liveAct.kind || '').toLowerCase() !== 'think') {
    entries.push({
      type: 'tool_run',
      key: 'tr-act-only',
      tools: [
        {
          key: `lact-${liveAct.since_ts || liveAct.label}`,
          id: `lact-${liveAct.label}`,
          toolName: liveAct.label,
          title: liveAct.label,
          emoji: '',
          kind: String(liveAct.kind || 'run').toLowerCase(),
          preview: String(liveAct.detail || ''),
          prettyArgs: '',
          diffText: '',
          writeLines: 0,
          startedTs: Number(liveAct.since_ts) || 0,
          durationS: 0,
          running: true,
          ok: true,
          exitCode: null,
          stdout: '',
          stderr: '',
          resultText: ''
        }
      ]
    })
  }

  return entries
}

function LaneSay({ t, ctx, viewer, scopeId, member, closed, onMutate, onTranscriptMutate }) {
  const [text, setText] = useState('')
  const [state, setState] = useState('')
  const name = label(member)
  const retired = isRetiredMember(member)
  const parked = !retired && !closed && (isParkedState(member.state) || String(member.state || '').toLowerCase() === 'error')

  const send = useCallback(async () => {
    const body = text.trim()
    if (!body || !viewer || closed || retired) return
    setState(parked ? 'waking' : 'sending')
    try {
      const out = await ctx.rest('/say', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: scopeId || '',
          to: member.session || name,
          action: parked ? 'wake' : 'say',
          wake: true,
          kind: 'steer',
          body
        })
      })
      if (out && out.ok) {
        setText('')
        setState(out.woke ? 'woke' : 'sent')
        if (onTranscriptMutate) onTranscriptMutate()
        if (onMutate) onMutate()
      } else {
        setState(String((out && out.error) || t('say.failed')))
      }
    } catch (err) {
      setState(String(err && err.message ? err.message : t('say.failed')))
    }
  }, [ctx, viewer, scopeId, member, name, text, parked, closed, retired, onMutate, onTranscriptMutate, t])

  if (closed || retired) {
    return jsx('div', {
      className: 'hsw-say is-archived',
      children: jsx('span', {
        className: 'hsw-say-archived',
        children: retired ? t('say.retiredNote', name) : t('say.closedNote')
      })
    })
  }

  const statusText =
    state === 'waking'
      ? t('say.waking', name)
      : state === 'woke'
        ? t('say.woke')
        : state === 'sent'
          ? t('say.sent')
          : state

  return jsxs('div', {
    className: 'hsw-say',
    children: [
      jsx(
        'input',
        {
          className: 'hsw-say-input',
          value: text,
          placeholder: parked ? t('say.wakePlaceholder', name) : t('say.steerPlaceholder', name),
          'aria-label': parked ? t('say.wakePlaceholder', name) : t('say.steerPlaceholder', name),
          onChange: event => {
            setText(event.target.value)
            if (state && state !== 'sending' && state !== 'waking') setState('')
          },
          onKeyDown: event => {
            if (event.key === 'Enter' && !event.shiftKey) {
              event.preventDefault()
              send()
            }
          }
        },
        'input'
      ),
      jsx(
        'button',
        {
          type: 'button',
          className: cn('hsw-say-send', parked && 'is-wake'),
          onClick: send,
          disabled: state === 'sending' || state === 'waking' || !text.trim(),
          children: parked ? t('say.wakeSend') : t('say.steer')
        },
        'send'
      ),
      statusText ? jsx('span', { className: 'hsw-say-state', children: statusText }, 'state') : null
    ]
  })
}

export function LaneDetail({
  t,
  ctx,
  viewer,
  scopeId,
  member,
  telemetry,
  closed,
  isRootOwner,
  boardMessages = [],
  allMembers = [],
  artifacts = [],
  wsLive = false,
  showBack = true,
  onSelectScope = null,
  onBack,
  onAsk,
  onOpenSession,
  onMutate
}) {
  const [unitBusy, setUnitBusy] = useState('')
  const [unitHint, setUnitHint] = useState('')
  const [tasksExpanded, setTasksExpanded] = useState(false)
  const [artifactsOpen, setArtifactsOpen] = useState(false)
  const [viewMode, setViewMode] = useState('session')
  const [showTools, setShowTools] = useState(true)
  const [showThinking, setShowThinking] = useState(true)
  const [expandedBoardSeqs, setExpandedBoardSeqs] = useState({})
  const [pinnedBottom, setPinnedBottom] = useState(true)
  const [unseenCount, setUnseenCount] = useState(0)

  const laneBodyRef = useRef(null)
  const laneContentRef = useRef(null)
  const laneSentinelRef = useRef(null)
  const nearBottomRef = useRef(true)
  const prevMemberRef = useRef(member.session || '')
  const prevViewModeRef = useRef(viewMode)
  const prevCountRef = useRef(0)
  const prevScrollTopRef = useRef(0)
  const scrollRestoreRef = useRef(null)
  const didMountSnapRef = useRef(false)
  const lastSnapHRef = useRef(0)

  const effectiveScopeId = member.scope_id || (scopeId === 'all' ? '' : scopeId || '')
  const tipSessionId = member.tip_session_id || ''
  const { query: q, loadOlder, loadingOlder } = useLane(ctx, viewer, member.session, effectiveScopeId, tipSessionId, true, wsLive)
  const hasMoreOlder = Boolean(q.data && q.data.has_more_older)
  const name = (q.data || {}).name || label(member)
  const tel = telemetry || member.telemetry || {}
  const avatarRole = normalizeAvatarRole(member.avatar_role, member.role_profile || member.kind, name)
  const retired = isRetiredMember(member)
  const rawStateLower = String(member.display_state || member.state || '').toLowerCase()
  const paused = !retired && (rawStateLower === 'paused' || rawStateLower === 'frozen')
  const liveStream = useMemberLiveStream(member.session, tipSessionId, (q.data || {}).live_stream || member.live_stream)
  const actInfo = useMemberLiveActivity(member, liveStream)
  const working = actInfo.working
  const liveAct = actInfo.liveAct
  const memberBadges = Array.isArray(member.badges) ? member.badges : []
  const claims = member.active_claims || []
  const modelName = shortModel(member.model)
  const taskHistory = Array.isArray(member.task_history) ? member.task_history : []
  const tasksTotal = Number(member.tasks_total ?? taskHistory.length) || 0
  const tasksDone = Number(member.tasks_done ?? taskHistory.filter(x => x.status === 'done').length) || 0
  const apiError = q.data && q.data.ok === false ? String(q.data.error || t('lane.errorHint')) : ''
  const laneCalls = Number(tel.tool_calls || tel.calls) || 0
  const laneTokens = Number(tel.proc || tel.tokens) || 0
  const callsOrigin = useZeroOrigin(laneCalls)
  const tokOrigin = useZeroOrigin(laneTokens)
  const waitClean = cleanHandle(member.waiting_on_label)

  const memberArtifacts = useMemo(() => {
    const list = Array.isArray(artifacts) ? artifacts : []
    const sid = String(member.session || '')
    const nm = String(name || '').toLowerCase()
    return list
      .filter(a => {
        if (!a) return false
        const ps = String(a.producer_session || a.session || '')
        const pl = String(a.producer_label || a.producer || '').toLowerCase()
        if (sid && ps && ps === sid) return true
        if (nm && pl && pl === nm) return true
        return false
      })
      .map(a => ({ ...a, artifact_id: a.artifact_id || a.id, kind: a.kind || a.type }))
  }, [artifacts, member.session, name])

  const sessionEntries = useMemo(
    () => buildLiveTurnEntries((q.data || {}).items || [], liveStream, member, showTools, showThinking),
    [q.data, liveStream, member, showTools, showThinking]
  )

  const memberBySession = useMemo(() => {
    const map = new Map()
    for (const mm of allMembers || []) if (mm && mm.session) map.set(String(mm.session), mm)
    return map
  }, [allMembers])

  const memberBoardPosts = useMemo(() => {
    const list = Array.isArray(boardMessages) ? boardMessages : []
    const sid = String(member.session || '')
    const tip = String(member.tip_session_id || '')
    const handleRe = name ? new RegExp(`@${name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\b`, 'i') : null
    return list
      .filter(m => {
        if (!m) return false
        if (sid && (m.sender_session === sid || m.to_session === sid || m.sender_canonical === sid || m.to_canonical === sid)) return true
        if (tip && (m.sender_session === tip || m.to_session === tip)) return true
        if (name && (String(m.sender || '').toLowerCase() === name.toLowerCase() || String(m.to_label || '').toLowerCase() === name.toLowerCase())) {
          return true
        }
        return Boolean(handleRe && handleRe.test(String(m.body || '')))
      })
      .slice()
      .sort((a, b) => (Number(a.board_seq ?? a.seq ?? a.db_id) || 0) - (Number(b.board_seq ?? b.seq ?? b.db_id) || 0))
  }, [boardMessages, member.session, member.tip_session_id, name])

  const laneCommitSig = `${member.session || ''}:${member.last_seq || 0}:${laneCalls}`
  const laneActSig = `${(member.live_activity && member.live_activity.since_ts) || 0}:${(member.live_activity && member.live_activity.label) || ''}`
  const prevLaneVerRef = useRef({ commit: laneCommitSig, act: laneActSig })
  useEffect(() => {
    const prev = prevLaneVerRef.current
    const commitChanged = prev.commit !== laneCommitSig
    const actChanged = prev.act !== laneActSig
    prevLaneVerRef.current = { commit: laneCommitSig, act: laneActSig }
    if ((commitChanged || (!wsLive && actChanged)) && typeof q.refetch === 'function') {
      q.refetch()
    }
  }, [laneCommitSig, laneActSig, wsLive, q])

  const triggerLoadOlder = useCallback(() => {
    const el = laneBodyRef.current
    if (!el || viewMode !== 'session' || loadingOlder || !hasMoreOlder) return
    scrollRestoreRef.current = { prevH: el.scrollHeight, prevT: el.scrollTop, prevCount: sessionEntries.length, started: false }
    loadOlder()
  }, [viewMode, loadingOlder, hasMoreOlder, sessionEntries.length, loadOlder])

  const txHydrated = viewMode === 'board' ? memberBoardPosts.length > 0 : Boolean(q.data && q.data.ok !== false)

  const handleScroll = useCallback(() => {
    const el = laneBodyRef.current
    if (!el) return
    const curTop = el.scrollTop
    const prevTop = prevScrollTopRef.current
    prevScrollTopRef.current = curTop
    const scrolledUp = prevTop - curTop > 4
    const distFromBottom = el.scrollHeight - curTop - el.clientHeight
    const near = distFromBottom <= 36 && !scrolledUp
    if (near !== nearBottomRef.current) {
      nearBottomRef.current = near
      setPinnedBottom(near)
      if (near) setUnseenCount(0)
    }
    if (
      didMountSnapRef.current &&
      txHydrated &&
      (scrolledUp || prevTop > 4) &&
      viewMode === 'session' &&
      curTop <= 32 &&
      hasMoreOlder &&
      !loadingOlder &&
      !scrollRestoreRef.current
    ) {
      scrollRestoreRef.current = { prevH: el.scrollHeight, prevT: curTop, prevCount: sessionEntries.length, started: false }
      loadOlder()
    }
  }, [txHydrated, viewMode, hasMoreOlder, loadingOlder, sessionEntries.length, loadOlder])

  const snapIfPinned = useCallback(() => {
    const el = laneBodyRef.current
    if (!el || scrollRestoreRef.current) return
    if (nearBottomRef.current) {
      snapContainerBottom(el, prevScrollTopRef, lastSnapHRef)
    }
  }, [])

  const scrollToLatest = useCallback(() => {
    const el = laneBodyRef.current
    if (!el) return
    snapContainerBottom(el, prevScrollTopRef, lastSnapHRef)
    nearBottomRef.current = true
    setPinnedBottom(true)
    setUnseenCount(0)
  }, [])

  const activeCount = viewMode === 'board' ? memberBoardPosts.length : sessionEntries.length
  const tailSig =
    viewMode === 'board'
      ? `b:${memberBoardPosts.length}:${memberBoardPosts.length ? memberBoardPosts[memberBoardPosts.length - 1].db_id || memberBoardPosts[memberBoardPosts.length - 1].seq || 0 : 0}`
      : `s:${sessionEntries.length}:${liveStream ? (liveStream.assistant_draft || '').length + ':' + (liveStream.thinking_text || '').length + ':' + Object.keys(liveStream.active_tools || {}).length : 0}`

  useIsomorphicLayoutEffect(() => {
    const el = laneBodyRef.current
    if (!el) return undefined
    const switchedMember = prevMemberRef.current !== (member.session || '')
    const switchedMode = prevViewModeRef.current !== viewMode
    if (switchedMember || switchedMode) {
      prevMemberRef.current = member.session || ''
      prevViewModeRef.current = viewMode
      scrollRestoreRef.current = null
      didMountSnapRef.current = false
      lastSnapHRef.current = 0
      nearBottomRef.current = true
      prevCountRef.current = activeCount
      setPinnedBottom(true)
      setUnseenCount(0)
    }
    const pending = scrollRestoreRef.current
    if (pending && viewMode === 'session') {
      if (loadingOlder) pending.started = true
      if (sessionEntries.length > pending.prevCount) {
        const dh = el.scrollHeight - pending.prevH
        if (dh > 0) {
          el.scrollTop = pending.prevT + dh
          prevScrollTopRef.current = el.scrollTop
          lastSnapHRef.current = el.scrollHeight
        }
        scrollRestoreRef.current = null
      } else if (pending.started && !loadingOlder) {
        scrollRestoreRef.current = null
      }
      return undefined
    }
    if (!pending && txHydrated && (viewMode === 'session' || viewMode === 'board') && (!didMountSnapRef.current || nearBottomRef.current)) {
      snapContainerBottom(el, prevScrollTopRef, lastSnapHRef)
      didMountSnapRef.current = true
      nearBottomRef.current = true
    }
    return undefined
  }, [member.session, sessionEntries.length, loadingOlder, viewMode, txHydrated, activeCount, tailSig, expandedBoardSeqs])

  useEffect(() => {
    if (viewMode !== 'session' && viewMode !== 'board') return undefined
    const deltaItems = Math.max(0, activeCount - prevCountRef.current)
    prevCountRef.current = activeCount

    const el = laneBodyRef.current
    if (!el || scrollRestoreRef.current) return undefined
    if (!didMountSnapRef.current || nearBottomRef.current) {
      const snap = () => {
        const curEl = laneBodyRef.current
        if (!curEl || scrollRestoreRef.current) return
        snapContainerBottom(curEl, prevScrollTopRef, lastSnapHRef)
        if (txHydrated) didMountSnapRef.current = true
      }
      if (typeof requestAnimationFrame === 'function') {
        const id = requestAnimationFrame(snap)
        return () => typeof cancelAnimationFrame === 'function' && cancelAnimationFrame(id)
      }
      snap()
    } else if (deltaItems > 0) {
      setUnseenCount(c => c + deltaItems)
    }
    return undefined
  }, [member.session, viewMode, tailSig, activeCount, txHydrated])

  useEffect(() => {
    if ((viewMode !== 'session' && viewMode !== 'board') || typeof ResizeObserver === 'undefined') return undefined
    const root = laneBodyRef.current
    const content = laneContentRef.current
    if (!root || !content) return undefined
    const ro = new ResizeObserver(() => {
      if (scrollRestoreRef.current) return
      if (nearBottomRef.current || (!didMountSnapRef.current && txHydrated)) {
        snapContainerBottom(root, prevScrollTopRef, lastSnapHRef)
        if (txHydrated) didMountSnapRef.current = true
      }
    })
    ro.observe(content)
    return () => ro.disconnect()
  }, [viewMode, member.session, txHydrated])

  useEffect(() => {
    if ((viewMode !== 'session' && viewMode !== 'board') || typeof IntersectionObserver === 'undefined') return undefined
    const root = laneBodyRef.current
    const sentinel = laneSentinelRef.current
    if (!root || !sentinel) return undefined
    const io = new IntersectionObserver(
      entries => {
        const hit = entries[0]
        if (!hit || scrollRestoreRef.current || !didMountSnapRef.current) return
        handleStickySentinel(hit, root, nearBottomRef, prevScrollTopRef, lastSnapHRef, setPinnedBottom, setUnseenCount)
      },
      { root, threshold: 0.05 }
    )
    io.observe(sentinel)
    return () => io.disconnect()
  }, [viewMode, member.session, txHydrated, activeCount > 0])

  const handleUnitAction = useCallback(
    async action => {
      if (unitBusy || retired || closed || isRootOwner || !viewer) return
      setUnitBusy(action)
      setUnitHint('')
      try {
        const out = await ctx.rest('/say', {
          method: 'POST',
          body: withStoredSessionBody(viewer, { viewer, scope_id: effectiveScopeId, to: member.session || name, action })
        })
        if (out && out.ok) {
          setUnitHint(
            action === 'pause'
              ? t('lane.pausedAck')
              : action === 'resume'
                ? t('lane.resumedAck')
                : action === 'nudge'
                  ? t('lane.nudgedAck')
                  : action === 'wake'
                    ? t('members.recoveredAck')
                    : ''
          )
          if (typeof q.refetch === 'function') q.refetch()
          if (onMutate) onMutate()
        }
      } finally {
        setUnitBusy('')
      }
    },
    [unitBusy, retired, closed, isRootOwner, viewer, ctx, effectiveScopeId, member, name, q, onMutate, t]
  )

  return jsxs('section', {
    className: 'hsw-drawer',
    'aria-label': name,
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-drawer-head',
          children: [
            showBack
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-back-btn',
                    onClick: onBack,
                    'aria-label': t('lane.back'),
                    title: t('lane.back'),
                    children: `‹ ${t('members.back')}`
                  },
                  'back'
                )
              : null,
            jsx(
              RoleAvatar,
              {
                role: avatarRole,
                memberName: name,
                size: 64,
                retired,
                state: member.display_state || member.state || '',
                phase: actInfo.phase || (liveStream && liveStream.phase) || '',
                activityKind: actInfo.activityKind || (liveAct && liveAct.kind) || '',
                seed: member.session || name,
                animated: true,
                inspectLabel: t('mascot.inspectHint', name),
                inspectData: {
                  session: member.session || '',
                  name,
                  member,
                  tel
                }
              },
              'av'
            ),
            jsxs(
              'div',
              {
                className: 'hsw-drawer-ident',
                children: [
                  jsxs(
                    'div',
                    {
                      className: 'hsw-drawer-title-row',
                      children: [
                        jsx('span', { className: 'hsw-lane-name', children: `@${name}` }, 'nm'),
                        jsx(StateDot, { m: member }, 'dot'),
                        jsx('span', { className: 'hsw-muted', children: stateWord(t, member) }, 'st'),
                        !actInfo.isStandby && !retired && !(actInfo.waitingOnWorkers.length > 0 && !working)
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
                        waitClean
                          ? jsx('span', { className: 'hsw-handoff-chip', children: t('overview.waitingOn', waitClean) }, 'wo')
                          : null
                      ]
                    },
                    'trow'
                  ),
                  memberBadges.length > 0 ? jsx(BadgeRow, { badges: memberBadges, max: 0 }, 'bdg') : null,
                  liveAct
                    ? jsx(LiveActivityPill, { activity: liveAct, working: working || actInfo.animState === 'waiting_tool' }, 'act')
                    : member.objective || (q.data || {}).goal
                      ? jsx('div', { className: 'hsw-drawer-obj', children: member.objective || (q.data || {}).goal }, 'obj')
                      : null
                ]
              },
              'ident'
            ),
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            modelName || laneCalls || laneTokens
              ? jsxs(
                  'div',
                  {
                    className: 'hsw-drawer-meta',
                    children: [
                      modelName ? jsx('span', { className: 'hsw-mono hsw-dim', children: modelName }, 'mdl') : null,
                      laneCalls
                        ? jsx(
                            AbsorbMetric,
                            {
                              rawValue: laneCalls,
                              format: v => t('panel.callsCompact', num(Math.round(v))),
                              deltaFormat: d => num(Math.round(d)),
                              tone: 'muted',
                              gainTone: 'tools',
                              placement: 'below',
                              animateFrom: callsOrigin,
                              metricKey: `lane:${member.session || name}:calls`,
                              title: t('panel.callsTitle'),
                              className: 'hsw-mono hsw-muted'
                            },
                            'calls'
                          )
                        : null,
                      laneTokens
                        ? jsx(
                            AbsorbMetric,
                            {
                              rawValue: laneTokens,
                              format: v => t('panel.tokensCompact', num(Math.round(v))),
                              deltaFormat: d => num(Math.round(d)),
                              tone: 'muted',
                              gainTone: 'tokens',
                              placement: 'below',
                              animateFrom: tokOrigin,
                              metricKey: `lane:${member.session || name}:tok`,
                              title: t('foot.tokensTitle'),
                              className: 'hsw-mono hsw-muted'
                            },
                            'tok'
                          )
                        : null
                    ]
                  },
                  'meta'
                )
              : null,
            jsxs(
              'div',
              {
                className: 'hsw-drawer-actions',
                children: [
                  unitHint ? jsx('span', { className: 'hsw-unit-feedback', children: unitHint }, 'ufb') : null,
                  isOrphanedMember(member) && !closed && !retired && !isRootOwner
                    ? jsxs(
                        'span',
                        {
                          className: 'hsw-orphan-pill',
                          title: t('members.orphanedHint', member.orphan_reason || (member.runtime_liveness && member.runtime_liveness.orphan_reason) || ''),
                          children: [
                            jsx('span', { children: t('members.orphanedBadge') }, 'lbl'),
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-recover-btn',
                                disabled: Boolean(unitBusy),
                                onClick: () => handleUnitAction('wake'),
                                children: t('members.recover')
                              },
                              'rec'
                            )
                          ]
                        },
                        'orphan'
                      )
                    : null,
                  !closed && !retired && !isRootOwner
                    ? jsxs(
                        'div',
                        {
                          className: 'hsw-unit-controls',
                          children: [
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-unit-btn',
                                disabled: Boolean(unitBusy),
                                onClick: () => handleUnitAction('nudge'),
                                title: t('lane.nudgeHint'),
                                children: t('lane.nudge')
                              },
                              'nudge'
                            ),
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: cn('hsw-unit-btn', paused && 'is-resume'),
                                disabled: Boolean(unitBusy),
                                onClick: () => handleUnitAction(paused ? 'resume' : 'pause'),
                                title: paused ? t('lane.resumeHint') : t('lane.pauseHint'),
                                children: paused ? t('lane.resume') : t('lane.pause')
                              },
                              'pause-res'
                            ),
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-retire-btn',
                                disabled: Boolean(unitBusy),
                                onClick: () => handleUnitAction('retire'),
                                title: t('lane.retireHint'),
                                children: t('lane.retire')
                              },
                              'retire'
                            )
                          ]
                        },
                        'u-ctrl'
                      )
                    : null,
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-icon-btn',
                      onClick: () => onAsk(member),
                      title: t('lane.ask'),
                      'aria-label': t('lane.ask'),
                      children: '@'
                    },
                    'ask'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-icon-btn',
                      onClick: () => onOpenSession(member),
                      title: t('lane.open'),
                      'aria-label': t('lane.open'),
                      children: '↗'
                    },
                    'open'
                  )
                ]
              },
              'actions'
            )
          ]
        },
        'head'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-lane-bar',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-seg',
                role: 'tablist',
                'aria-label': t('lane.viewLabel'),
                children: [
                  jsx(
                    'button',
                    {
                      type: 'button',
                      role: 'tab',
                      'aria-selected': viewMode === 'session',
                      className: cn('hsw-seg-btn', viewMode === 'session' && 'is-on'),
                      onClick: () => setViewMode('session'),
                      children: t('lane.liveSession')
                    },
                    'v-session'
                  ),
                  jsxs(
                    'button',
                    {
                      type: 'button',
                      role: 'tab',
                      'aria-selected': viewMode === 'board',
                      className: cn('hsw-seg-btn', viewMode === 'board' && 'is-on'),
                      onClick: () => setViewMode('board'),
                      children: [
                        jsx('span', { children: t('lane.boardPosts') }, 'lbl'),
                        memberBoardPosts.length
                          ? jsx(
                              AbsorbMetric,
                              {
                                rawValue: memberBoardPosts.length,
                                format: v => String(Math.round(v)),
                                deltaFormat: d => Math.round(d),
                                tone: 'muted',
                                gainTone: 'posts',
                                placement: 'compact',
                                metricKey: `lane:${member.session || name}:posts`,
                                className: 'hsw-lane-tab-cnt'
                              },
                              'cnt'
                            )
                          : null
                      ]
                    },
                    'v-board'
                  )
                ]
              },
              'seg'
            ),
            jsx('span', { className: 'hsw-spacer' }, 'sp'),
            viewMode === 'session'
              ? jsxs(
                  'div',
                  {
                    className: 'hsw-lane-toggles',
                    children: [
                      jsx(
                        'button',
                        {
                          type: 'button',
                          className: cn('hsw-filter-pill', showThinking && 'is-on'),
                          'aria-pressed': showThinking,
                          onClick: () => setShowThinking(v => !v),
                          children: t('lane.toggleThinking')
                        },
                        't-think'
                      ),
                      jsx(
                        'button',
                        {
                          type: 'button',
                          className: cn('hsw-filter-pill', showTools && 'is-on'),
                          'aria-pressed': showTools,
                          onClick: () => setShowTools(v => !v),
                          children: t('lane.toggleTools')
                        },
                        't-tools'
                      )
                    ]
                  },
                  'toggles'
                )
              : null
          ]
        },
        'bar'
      ),
      taskHistory.length > 1
        ? jsxs(
            'div',
            {
              className: 'hsw-drawer-tasks',
              children: [
                jsxs(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-drawer-tasks-toggle',
                    'aria-expanded': tasksExpanded,
                    onClick: () => setTasksExpanded(v => !v),
                    children: [
                      jsx(
                        DualAbsorbMetric,
                        {
                          primary: tasksDone,
                          secondary: tasksTotal,
                          format: (d, tot) => t('members.tasksLabel', Math.round(d), Math.round(tot)),
                          tone: 'muted',
                          primaryGainTone: 'activated',
                          secondaryGainTone: 'info',
                          placement: 'compact',
                          metricKey: `lane:${member.session || name}:tasks`,
                          className: 'hsw-section-label-inline'
                        },
                        'lbl'
                      ),
                      jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: tasksExpanded ? '⌄' : '›' }, 'chv')
                    ]
                  },
                  'tgl'
                ),
                tasksExpanded
                  ? jsx(
                      'div',
                      {
                        className: 'hsw-drawer-tasks-list',
                        children: taskHistory.map(th =>
                          jsxs(
                            'span',
                            {
                              className: 'hsw-task-pill',
                              children: [
                                jsx(StateDot, { state: th.status }, 'dot'),
                                jsx('span', { children: th.name || `#${th.step_id}` }, 'nm'),
                                th.attempt > 1 ? jsx('span', { className: 'hsw-mono hsw-dim', children: `×${th.attempt}` }, 'att') : null
                              ]
                            },
                            String(th.step_id)
                          )
                        )
                      },
                      'list'
                    )
                  : null
              ]
            },
            'tasks'
          )
        : null,
      claims.length
        ? jsx(
            'div',
            {
              className: 'hsw-drawer-claims',
              children: claims.map(item => {
                const rawItem = typeof item === 'string' ? item : String((item && (item.item || item.path)) || '')
                const dispItem = (item && typeof item === 'object' && item.display_path) || shortPath(rawItem)
                return jsxs(
                  'span',
                  {
                    className: 'hsw-lock-pill',
                    title: rawItem || dispItem,
                    children: [
                      jsx('span', { 'aria-hidden': 'true', children: '🔒' }, 'ico'),
                      jsx('span', { className: 'hsw-mono', children: dispItem }, 'it')
                    ]
                  },
                  rawItem || dispItem
                )
              })
            },
            'claims'
          )
        : null,
      memberArtifacts.length
        ? jsxs(
            'div',
            {
              className: 'hsw-drawer-artifacts',
              children: [
                jsxs(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-drawer-tasks-toggle',
                    'aria-expanded': artifactsOpen,
                    onClick: () => setArtifactsOpen(v => !v),
                    children: [
                      jsx('span', { className: 'hsw-section-label-inline', children: t('attachments.memberArtifacts') }, 'lbl'),
                      jsx('span', { className: 'hsw-mono hsw-dim', children: String(memberArtifacts.length) }, 'cnt'),
                      jsx('span', { className: 'hsw-spacer' }, 'sp'),
                      jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: artifactsOpen ? '⌄' : '›' }, 'chv')
                    ]
                  },
                  'tgl'
                ),
                artifactsOpen
                  ? jsx(AttachmentStrip, { t, ctx, viewer, scopeId: effectiveScopeId, attachments: memberArtifacts, maxInitial: 8 }, 'strip')
                  : null
              ]
            },
            'artifacts'
          )
        : null,
      jsxs(
        'div',
        {
          className: 'hsw-lane-scroll-wrap',
          children: [
            jsx(
              'div',
              {
                ref: laneBodyRef,
                className: 'hsw-lane-body',
                onScroll: viewMode === 'session' || viewMode === 'board' ? handleScroll : undefined,
                children: jsx(
                  'div',
                  {
                    ref: laneContentRef,
                    className: 'hsw-lane-content',
                    children:
                      viewMode === 'board'
                        ? memberBoardPosts.length
                          ? [
                              ...memberBoardPosts.map(m => {
                                const senderLabel = resolveSenderLabel(m, memberBySession)
                                const toLabel = resolveToLabel(m, memberBySession)
                                const senderMem = m.sender_session ? memberBySession.get(String(m.sender_session)) : null
                                const seqNum = m.board_seq ?? m.seq
                                return jsx(
                                  BoardCard,
                                  {
                                    t,
                                    ctx,
                                    viewer,
                                    scopeId: effectiveScopeId,
                                    m,
                                    senderLabel,
                                    toLabel,
                                    avatarRole: normalizeAvatarRole(
                                      senderMem && senderMem.avatar_role,
                                      senderMem && senderMem.role_profile,
                                      senderLabel
                                    ),
                                    retired: isRetiredMember(senderMem),
                                    isAllView: false,
                                    isHighlighted: false,
                                    isExpanded: Boolean(expandedBoardSeqs[seqNum]),
                                    onSelectScope: onSelectScope || (() => {}),
                                    onToggleExpand: seq => setExpandedBoardSeqs(p => ({ ...p, [seq]: !p[seq] })),
                                    onAsk,
                                    onClearHighlight: null
                                  },
                                  `mb-${m.db_id || seqNum}`
                                )
                              }),
                              jsx('div', { ref: laneSentinelRef, className: 'hsw-lane-sentinel', 'aria-hidden': 'true' }, 'sentinel')
                            ]
                          : jsx(PanelEmpty, { icon: 'comment', title: t('lane.boardEmpty'), description: t('lane.boardEmptyHint') }, 'b-empty')
                        : q.isLoading && !q.data && !liveStream
                          ? jsx('div', { className: 'hsw-lane-loading', children: t('lane.loading') }, 'loading')
                          : q.isError || apiError
                            ? jsx(PanelEmpty, { icon: 'warning', title: t('lane.error'), description: apiError || t('lane.errorHint') }, 'err')
                            : sessionEntries.length
                              ? [
                                  hasMoreOlder
                                    ? jsx(
                                        'div',
                                        {
                                          className: 'hsw-load-older-wrap',
                                          children: jsx(
                                            'button',
                                            {
                                              type: 'button',
                                              className: 'hsw-load-older',
                                              disabled: loadingOlder,
                                              onClick: triggerLoadOlder,
                                              children: loadingOlder ? t('lane.loadingOlder') : t('lane.loadOlder')
                                            },
                                            'btn'
                                          )
                                        },
                                        'older'
                                      )
                                    : null,
                                  ...sessionEntries.map(entry => {
                                    if (entry.type === 'thinking') return jsx(ThinkingAccordion, { entry, t, onLayoutSnap: snapIfPinned }, entry.key)
                                    if (entry.type === 'tool_run') return jsx(ToolRunGroup, { tools: entry.tools, t, onLayoutSnap: snapIfPinned }, entry.key)
                                    if (entry.type === 'user') return jsx(TurnUserCard, { entry, t, onLayoutSnap: snapIfPinned }, entry.key)
                                    if (entry.type === 'system') return jsx(TurnSystemCard, { entry, t, onLayoutSnap: snapIfPinned }, entry.key)
                                    if (entry.type === 'commentary') return jsx(TurnCommentaryCard, { entry, t, onLayoutSnap: snapIfPinned }, entry.key)
                                    return jsx(TurnProseCard, { entry, t }, entry.key)
                                  }),
                                  jsx('div', { ref: laneSentinelRef, className: 'hsw-lane-sentinel', 'aria-hidden': 'true' }, 'sentinel')
                                ]
                              : jsx(PanelEmpty, { icon: 'comment-discussion', title: t('lane.empty'), description: t('lane.emptyHint') }, 'empty')
                  },
                  'content'
                )
              },
              'body'
            ),
            (viewMode === 'session' || viewMode === 'board') && !pinnedBottom
              ? jsx(
                  'div',
                  {
                    className: 'hsw-lane-footer',
                    children: jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-jump-latest',
                        onClick: scrollToLatest,
                        children: unseenCount > 0 ? t('lane.jumpLatestN', unseenCount) : t('lane.jumpLatest')
                      },
                      'jump'
                    )
                  },
                  'footer'
                )
              : null
          ]
        },
        'scroll'
      ),
      jsx(
        LaneSay,
        {
          t,
          ctx,
          viewer,
          scopeId: effectiveScopeId,
          member,
          closed,
          onMutate,
          onTranscriptMutate: () => typeof q.refetch === 'function' && q.refetch()
        },
        'say'
      )
    ]
  })
}

const resolveMemberTriageTier = m => {
  const monitoring = isMonitoringMember(m)
  if (isOrphanedMember(m)) return 'attention'
  const raw = String((m && m.triage_tier) || '').toLowerCase()
  if (raw === 'attention' || raw === 'active') return raw
  if (raw === 'settled') return 'settled'
  if (raw === 'standby' && !monitoring && !isSettledMember(m)) return 'standby'
  const st = String((m && (m.display_state || m.state)) || '').toLowerCase()
  if (
    Boolean(m && m.waiting_on_label) ||
    (Number(m && m.unread) || 0) > 0 ||
    st === 'waiting_escalation' ||
    st === 'blocked' ||
    st === 'failed' ||
    st === 'error'
  ) {
    return 'attention'
  }
  if (monitoring || (m && !isSettledMember(m) && isWorkingState(m.display_state || m.state))) return 'active'
  if (isSettledMember(m)) return 'settled'
  return 'standby'
}

const TRIAGE_ORDER = { attention: 0, active: 1, standby: 2 }

const MemberSparkline = memo(function MemberSparkline({ bins, tone = 'info' }) {
  const pts = useMemo(() => {
    if (!Array.isArray(bins) || bins.length < 2) return ''
    const nums = bins.map(v => Math.max(0, Number(v) || 0))
    const max = Math.max(1, ...nums)
    const w = 36
    const h = 12
    const padY = 1.5
    return nums
      .map((val, idx) => {
        const x = nums.length === 1 ? w : (idx / (nums.length - 1)) * w
        const y = h - padY - (val / max) * (h - padY * 2)
        return `${x.toFixed(1)},${y.toFixed(1)}`
      })
      .join(' ')
  }, [bins])
  if (!pts) return null
  return jsx(
    'span',
    {
      className: cn('hsw-spark-wrap', `is-${tone}`),
      'aria-hidden': 'true',
      children: jsx(
        'svg',
        {
          className: 'hsw-spark-svg',
          width: '36',
          height: '12',
          viewBox: '0 0 36 12',
          children: jsx('polyline', {
            points: pts,
            fill: 'none',
            stroke: 'currentColor',
            strokeWidth: '1.4',
            strokeLinecap: 'round',
            strokeLinejoin: 'round'
          })
        },
        'svg'
      )
    }
  )
})

const resolveAdaptiveDensity = (pref, count) => {
  const p = String(pref || 'auto').toLowerCase()
  if (p === 'cards') return 'cards'
  if (p === 'matrix') return 'matrix'
  if (p === 'tiles') return 'tiles'
  const n = Number(count) || 0
  if (n >= 25) return 'matrix'
  if (n >= 9) return 'tiles'
  return 'cards'
}

const MemberMatrixCell = memo(function MemberMatrixCell({ t, m, tel, active, onSelect }) {
  const name = label(m)
  const actInfo = useMemberLiveActivity(m)
  const retired = actInfo.retired
  const dormant = actInfo.dormant
  const settled = actInfo.settled
  const working = actInfo.working
  const isStandby = actInfo.isStandby
  const stateTone = toneOf(m)
  const avatarRole = normalizeAvatarRole(m.avatar_role, m.role_profile || m.kind, name)
  const mTel = tel || m.telemetry || {}
  const callsCount = Number(mTel.tool_calls || mTel.calls) || 0
  const tokCount = Number(mTel.tokens || mTel.proc) || 0
  const statusTxt = stateWord(t, m)
  const tipParts = [`@${name}`, m.role_profile || avatarRole, statusTxt]
  if (actInfo.activityDetail) tipParts.push(actInfo.activityDetail)
  if (callsCount > 0) tipParts.push(t('panel.callsCompact', num(callsCount)))
  if (tokCount > 0) tipParts.push(t('panel.tokensCompact', num(tokCount)))

  return jsxs('button', {
    type: 'button',
    className: cn(
      'hsw-member-card hsw-matrix-cell is-matrix',
      retired && 'is-retired',
      working && 'is-live',
      isStandby && 'is-standby',
      active && 'is-selected',
      `is-ring-${stateTone}`
    ),
    'data-standby': isStandby ? '1' : '0',
    'data-dormant': dormant ? '1' : '0',
    'data-settled': settled ? '1' : '0',
    title: tipParts.join(' · '),
    'aria-label': `@${name} — ${statusTxt}`,
    onClick: () => onSelect(m),
    children: [
      jsxs(
        'span',
        {
          className: cn('hsw-matrix-av-ring', `is-${stateTone}`, working && 'is-live'),
          children: [
            jsx(
              RoleAvatar,
              {
                role: avatarRole,
                memberName: name,
                size: 32,
                retired,
                state: m.display_state || m.state || '',
                phase: actInfo.phase || (m.live_stream && m.live_stream.phase) || '',
                activityKind: actInfo.activityKind || (m.live_activity && m.live_activity.kind) || '',
                seed: m.session || name,
                animated: true,
                inspectLabel: t('mascot.inspectHint', name),
                inspectData: { session: m.session || '', name, member: m, tel: mTel }
              },
              'av'
            ),
            jsx(StateDot, { m, className: 'hsw-matrix-dot' }, 'dot')
          ]
        },
        'ring'
      ),
      jsx('span', { className: 'hsw-member-name hsw-matrix-name', children: `@${name}` }, 'nm')
    ]
  })
})

const MemberCard = memo(function MemberCard({ t, m, tel, isAllView, active, compact = false, tile = false, onSelect, onSelectScope, onRecover = null }) {
  const name = label(m)
  const actInfo = useMemberLiveActivity(m)
  const retired = actInfo.retired
  const dormant = actInfo.dormant
  const settled = actInfo.settled
  const avatarRole = normalizeAvatarRole(m.avatar_role, m.role_profile || m.kind, name)
  const objective = String(m.objective || m.role_profile || m.kind || '').trim()
  const modelStr = shortModel(m.model)
  const lastSeq = Number(m.last_seq) || 0
  const rawPreview = String(m.last_message_preview || '').trim()
  const activeTaskName = String((m.active_task && m.active_task.name) || '').trim()
  const preview =
    rawPreview ||
    (activeTaskName && activeTaskName.toLowerCase() !== name.toLowerCase() && activeTaskName !== objective
      ? activeTaskName
      : t('members.noPostsYet'))
  const activeClaims = m.active_claims || []
  const stateTone = toneOf(m)
  const working = actInfo.working
  const isStandby = actInfo.isStandby
  const parked = !retired && !settled && !working && isParkedState(m.display_state || m.state)
  const liveAct = actInfo.liveAct
  const wakeCount = Number(m.wake_count) || 0
  const tasksTotal = Number(m.tasks_total) || 0
  const tasksDone = Number(m.tasks_done) || 0
  const mTel = tel || m.telemetry || {}
  const callsCount = Number(mTel.tool_calls || mTel.calls) || 0
  const tokCount = Number(mTel.tokens || mTel.proc) || 0
  const unreadCnt = Number(m.unread) || 0
  const waitClean = cleanHandle(m.waiting_on_label)
  const badges = Array.isArray(m.badges) ? m.badges : []

  const callsOrigin = useZeroOrigin(callsCount)
  const tokOrigin = useZeroOrigin(tokCount)
  const seqOrigin = useZeroOrigin(lastSeq)
  const unreadOrigin = useZeroOrigin(unreadCnt)

  const metaNodes = []
  if (tasksTotal > 1) {
    metaNodes.push(
      jsx(
        DualAbsorbMetric,
        {
          primary: tasksDone,
          secondary: tasksTotal,
          format: (d, tot) => `${Math.round(d)}/${Math.round(tot)} ${t('members.tasksShort')}`,
          tone: 'muted',
          primaryGainTone: 'activated',
          secondaryGainTone: 'info',
          placement: 'compact',
          metricKey: `mb:${m.session || name}:tasks`
        },
        'tasks'
      )
    )
  }
  if (wakeCount > 1) {
    metaNodes.push(
      jsx(
        AbsorbMetric,
        {
          rawValue: wakeCount,
          format: v => t('members.wakeCount', Math.round(v)),
          deltaFormat: d => `${Math.round(d)}×`,
          tone: 'muted',
          gainTone: 'activated',
          placement: 'compact',
          metricKey: `mb:${m.session || name}:wake`
        },
        'wake'
      )
    )
  }
  if (modelStr) metaNodes.push(jsx('span', { children: modelStr }, 'mdl'))
  if (callsCount > 0) {
    metaNodes.push(
      jsx(
        AbsorbMetric,
        {
          rawValue: callsCount,
          format: v => t('panel.callsCompact', num(Math.round(v))),
          deltaFormat: d => num(Math.round(d)),
          tone: 'muted',
          gainTone: 'tools',
          placement: 'compact',
          animateFrom: callsOrigin,
          metricKey: `mb:${m.session || name}:calls`
        },
        'calls'
      )
    )
  }
  if (tokCount > 0) {
    metaNodes.push(
      jsx(
        AbsorbMetric,
        {
          rawValue: tokCount,
          format: v => t('panel.tokensCompact', num(Math.round(v))),
          deltaFormat: d => num(Math.round(d)),
          tone: 'muted',
          gainTone: 'tokens',
          placement: 'compact',
          animateFrom: tokOrigin,
          metricKey: `mb:${m.session || name}:tok`
        },
        'tok'
      )
    )
  }
  if (lastSeq > 0) {
    metaNodes.push(
      jsx(
        AbsorbMetric,
        {
          rawValue: lastSeq,
          format: v => `#${Math.round(v)}`,
          deltaFormat: d => Math.round(d),
          tone: 'muted',
          gainTone: 'posts',
          placement: 'compact',
          animateFrom: seqOrigin,
          metricKey: `mb:${m.session || name}:seq`
        },
        'seq'
      )
    )
  } else if (m.last_seen_s != null) {
    metaNodes.push(jsx('span', { children: ago(m.last_seen_s) }, 'ago'))
  }

  return jsxs('button', {
    type: 'button',
    className: cn(
      'hsw-member-card',
      compact && 'is-compact',
      tile && 'is-tile',
      retired && 'is-retired',
      working && 'is-live',
      isStandby && 'is-standby',
      active && 'is-selected'
    ),
    'data-standby': isStandby ? '1' : '0',
    'data-dormant': dormant ? '1' : '0',
    'data-settled': settled ? '1' : '0',
    onClick: () => onSelect(m),
    children: [
      isStandby ? jsx('span', { className: 'hsw-standby-veil', 'aria-hidden': 'true' }, 'veil') : null,
      jsx(
        RoleAvatar,
        {
          role: avatarRole,
          memberName: name,
          size: tile || compact ? 48 : 64,
          retired,
          state: m.display_state || m.state || '',
          phase: actInfo.phase || (m.live_stream && m.live_stream.phase) || '',
          activityKind: actInfo.activityKind || (m.live_activity && m.live_activity.kind) || '',
          seed: m.session || name,
          animated: true,
          inspectLabel: t('mascot.inspectHint', name),
          inspectData: {
            session: m.session || '',
            name,
            member: m,
            tel: mTel
          }
        },
        'av'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-member-body',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-member-top',
                children: [
                  jsx('span', { className: 'hsw-member-name', children: `@${name}` }, 'nm'),
                  jsxs(
                    'span',
                    {
                      className: cn('hsw-member-state', `is-${stateTone}`),
                      title: actInfo.waitingOnWorkers.length > 0 && !working
                        ? actInfo.activityDetail || t('mascot.state.waiting_tool')
                        : parked
                          ? t('members.parkedHint')
                          : undefined,
                      children: [
                        jsx(StateDot, { m }, 'dot'),
                        jsx(
                          'span',
                          {
                            children: waitClean ? t('overview.waitingOn', waitClean) : stateWord(t, m)
                          },
                          'txt'
                        )
                      ]
                    },
                    'state'
                  ),
                  isOrphanedMember(m)
                    ? jsxs(
                        'span',
                        {
                          className: 'hsw-orphan-pill',
                          title: t('members.orphanedHint', m.orphan_reason || (m.runtime_liveness && m.runtime_liveness.orphan_reason) || ''),
                          children: [
                            jsx('span', { children: t('members.orphanedBadge') }, 'olbl'),
                            typeof onRecover === 'function'
                              ? jsx(
                                  'span',
                                  {
                                    role: 'button',
                                    tabIndex: 0,
                                    className: 'hsw-recover-btn',
                                    onClick: e => {
                                      e.stopPropagation()
                                      onRecover(m)
                                    },
                                    onKeyDown: e => {
                                      if (e.key === 'Enter' || e.key === ' ') {
                                        e.stopPropagation()
                                        e.preventDefault()
                                        onRecover(m)
                                      }
                                    },
                                    children: t('members.recover')
                                  },
                                  'orec'
                                )
                              : null
                          ]
                        },
                        'orphan'
                      )
                    : null,
                  !isStandby && !retired && !settled && !(actInfo.waitingOnWorkers.length > 0 && !working)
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
                  objective ? jsx('span', { className: 'hsw-member-obj', title: objective, children: objective }, 'obj') : null,
                  isAllView && m.scope_label && m.scope_id
                    ? jsx(
                        'span',
                        {
                          role: 'button',
                          tabIndex: 0,
                          className: 'hsw-chip hsw-scope-chip',
                          onClick: e => {
                            e.stopPropagation()
                            onSelectScope(m.scope_id)
                          },
                          onKeyDown: e => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.stopPropagation()
                              e.preventDefault()
                              onSelectScope(m.scope_id)
                            }
                          },
                          children: m.scope_label
                        },
                        'scope'
                      )
                    : null,
                  m.branch_name || m.worktree_branch
                    ? jsx(
                        'span',
                        {
                          className: 'hsw-chip hsw-mono hsw-wt-pill',
                          'data-worktree-branch': String(m.branch_name || m.worktree_branch),
                          title: String(m.branch_name || m.worktree_branch),
                          children: `🌿 ${String(m.branch_name || m.worktree_branch).split('/').slice(-1)[0]}`
                        },
                        'wt'
                      )
                    : null,
                  jsx('span', { className: 'hsw-spacer' }, 'sp'),
                  activeClaims.length
                    ? jsxs(
                        'span',
                        {
                          className: 'hsw-lock-pill',
                          title: activeClaims.map(c => (typeof c === 'string' ? c : (c && (c.item || c.path)) || '')).join(', '),
                          children: [
                            jsx('span', { 'aria-hidden': 'true', children: '🔒' }, 'ico'),
                            jsx(
                              'span',
                              {
                                className: 'hsw-mono',
                                children:
                                  activeClaims.length === 1
                                    ? (typeof activeClaims[0] === 'object' && activeClaims[0].display_path) ||
                                      shortPath(typeof activeClaims[0] === 'string' ? activeClaims[0] : (activeClaims[0] && (activeClaims[0].item || activeClaims[0].path)) || '')
                                    : activeClaims.length
                              },
                              'it'
                            )
                          ]
                        },
                        'claims'
                      )
                    : null,
                  unreadCnt > 0
                    ? jsx(
                        AbsorbMetric,
                        {
                          rawValue: unreadCnt,
                          format: v => String(Math.round(v)),
                          deltaFormat: d => Math.round(d),
                          tone: 'info',
                          gainTone: 'posts',
                          placement: 'compact',
                          animateFrom: unreadOrigin,
                          metricKey: `mb:${m.session || name}:unread`,
                          className: 'hsw-pill'
                        },
                        'unread'
                      )
                    : null,
                  Array.isArray(m.activity_bins) && m.activity_bins.length >= 2
                    ? jsx(MemberSparkline, { bins: m.activity_bins, tone: working ? 'good' : stateTone }, 'spark')
                    : null,
                  metaNodes.length
                    ? jsx(
                        'span',
                        {
                          className: 'hsw-mono hsw-member-meta',
                          children: metaNodes.flatMap((node, idx) =>
                            idx > 0 ? [jsx('span', { className: 'hsw-sep', 'aria-hidden': 'true', children: ' · ' }, `sep-${idx}`), node] : [node]
                          )
                        },
                        'meta'
                      )
                    : null
                ]
              },
              'top'
            ),
            badges.length > 0 ? jsx(BadgeRow, { badges, max: 2 }, 'bdg') : null,
            liveAct ? jsx(LiveActivityPill, { activity: liveAct, working: working || actInfo.animState === 'waiting_tool' }, 'act') : null,
            preview ? jsx('div', { className: 'hsw-member-preview', children: preview }, 'prev') : null
          ]
        },
        'body'
      )
    ]
  })
})

const Members = memo(function Members({
  t,
  ctx,
  viewer,
  scopeId,
  data,
  telemetry,
  wsLive = false,
  selected,
  onSelect,
  onSelectScope,
  onAsk,
  onOpenSession,
  onMutate,
  workstreamFilter = 'all',
  onWorkstreamFilter = null
}) {
  const { uiPrefs } = useContext(PaneContext)
  const collapseThreshold = Math.max(1, Number((uiPrefs && uiPrefs.collapse_completed_threshold) || 8) || 8)
  const defaultDensity = String((uiPrefs && uiPrefs.default_members_density) || 'auto').toLowerCase()
  const [query, setQuery] = useState('')
  const [triageFilter, setTriageFilter] = useState('all')
  const [densityPref, setDensityPref] = useState(null)
  const [collapsedPods, setCollapsedPods] = useState({})
  const [cursorSession, setCursorSession] = useState(null)
  const [retiredOpen, setRetiredOpen] = useState(null)
  const [isWide, setIsWide] = useState(false)
  const membersRootRef = useRef(null)
  const searchWrapRef = useRef(null)
  const membersClosed = Boolean((data.status || {}).closed)
  const prevClosedMemRef = useRef(membersClosed)
  useEffect(() => {
    if (prevClosedMemRef.current && !membersClosed) setRetiredOpen(null)
    prevClosedMemRef.current = membersClosed
  }, [membersClosed])

  useEffect(() => {
    const el = membersRootRef.current
    if (!el || typeof ResizeObserver === 'undefined') return undefined
    const update = w => {
      const width = Number(w) || 0
      setIsWide(prev => (width >= 820 ? true : width > 0 && width < 800 ? false : prev))
    }
    update(el.getBoundingClientRect ? el.getBoundingClientRect().width : 0)
    const ro = new ResizeObserver(entries => {
      for (const entry of entries) {
        update(entry.contentRect ? entry.contentRect.width : 0)
      }
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const members = data.members || []
  const isAllView = (data.scopes_tree || []).length > 1

  const telFor = useMemo(() => {
    const map = {}
    for (const entry of (telemetry || {}).members || []) if (entry.session) map[entry.session] = entry.telemetry || {}
    return map
  }, [telemetry])

  const wsIndex = useMemo(() => buildWorkstreamFilterIndex(data), [data])
  const effWsFilter = workstreamFilter && wsIndex.byId.has(workstreamFilter) ? workstreamFilter : 'all'

  const q = query.trim().toLowerCase()
  const searchMatched = useMemo(() => {
    const byWs =
      effWsFilter === 'all' ? members : members.filter(m => matchesWorkstreamFilter(m, effWsFilter, null, wsIndex))
    if (!q) return byWs
    return byWs.filter(m =>
      [label(m), m.role, m.kind, m.role_profile, m.objective, m.goal, m.last_message_preview, m.model]
        .some(v => String(v || '').toLowerCase().includes(q))
    )
  }, [members, effWsFilter, wsIndex, q])

  const triageCounts = useMemo(() => {
    const counts = { attention: 0, active: 0, standby: 0 }
    for (const m of searchMatched) {
      if (isSettledMember(m)) continue
      const tier = resolveMemberTriageTier(m)
      if (counts[tier] != null) counts[tier]++
    }
    return counts
  }, [searchMatched])

  const teamRows = useMemo(() => {
    const activeList = searchMatched.filter(m => !isSettledMember(m))
    const byTier =
      triageFilter === 'all' ? activeList : activeList.filter(m => resolveMemberTriageTier(m) === triageFilter)
    if (byTier.length <= 8 && searchMatched.length <= 8) return byTier
    return byTier.slice().sort((a, b) => {
      const da = TRIAGE_ORDER[resolveMemberTriageTier(a)] ?? 9
      const db = TRIAGE_ORDER[resolveMemberTriageTier(b)] ?? 9
      if (da !== db) return da - db
      return String(label(a)).localeCompare(String(label(b)))
    })
  }, [searchMatched, triageFilter])

  const retiredRows = useMemo(() => {
    if (triageFilter !== 'all') return []
    return searchMatched.filter(m => isSettledMember(m))
  }, [searchMatched, triageFilter])
  const denseMode = teamRows.length > 8
  const activeDensityPref = densityPref || defaultDensity || 'auto'
  const effectiveDensity = resolveAdaptiveDensity(activeDensityPref, teamRows.length)
  const podGroups = useMemo(() => {
    if (effectiveDensity !== 'matrix') return []
    const byPod = new Map()
    for (const m of teamRows) {
      const podKey = String(m.pod_label || m.workstream_id || m.parent_scope_id || '').trim() || '__default__'
      let entry = byPod.get(podKey)
      if (!entry) {
        const wsLabel = m.workstream_id && wsIndex.byId.has(m.workstream_id) ? wsIndex.byId.get(m.workstream_id).title : ''
        entry = {
          id: podKey,
          label: String(m.pod_label || wsLabel || m.scope_label || t('members.podDefault')),
          lead: '',
          members: []
        }
        byPod.set(podKey, entry)
      }
      if (m.is_lead && !entry.lead) entry.lead = label(m)
      entry.members.push(m)
    }
    return [...byPod.values()]
  }, [effectiveDensity, teamRows, wsIndex, t])
  const filtered = useMemo(() => [...teamRows, ...retiredRows], [teamRows, retiredRows])
  const showRetired =
    retiredOpen !== null ? retiredOpen : teamRows.length === 0 || Boolean(q) || searchMatched.length <= collapseThreshold
  const navRows = useMemo(() => (showRetired ? [...teamRows, ...retiredRows] : teamRows), [teamRows, retiredRows, showRetired])

  useEffect(() => {
    const splitOpen = Boolean(selected && isWide)
    const onKey = event => {
      if (event.defaultPrevented) return
      if (selected && !isWide) return
      const inField = event.target && /INPUT|TEXTAREA|SELECT/.test(event.target.tagName || '')
      if (event.key === '/' && !inField) {
        const input = searchWrapRef.current && searchWrapRef.current.querySelector('input')
        if (input) {
          event.preventDefault()
          input.focus()
        }
        return
      }
      if (inField) return
      if (event.key !== 'j' && event.key !== 'k' && event.key !== 'Enter') return
      if (!navRows.length) return
      if (event.key === 'Enter') {
        const hit = navRows.find(m => m.session === (cursorSession || selected)) || navRows[0]
        if (hit) {
          event.preventDefault()
          onSelect(hit)
        }
        return
      }
      event.preventDefault()
      const idx = navRows.findIndex(m => m.session === (cursorSession || selected))
      const next = idx < 0 ? 0 : event.key === 'j' ? Math.min(navRows.length - 1, idx + 1) : Math.max(0, idx - 1)
      if (navRows[next]) {
        setCursorSession(navRows[next].session)
        if (splitOpen) onSelect(navRows[next])
      }
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('keydown', onKey)
      return () => window.removeEventListener('keydown', onKey)
    }
    return undefined
  }, [navRows, cursorSession, selected, isWide, onSelect])

  const selectedMember = selected
    ? members.find(m => m.session === selected) ||
      (data.overview && Array.isArray(data.overview.team_preview)
        ? data.overview.team_preview.find(tm => tm.session === selected)
        : null) ||
      null
    : null
  const closed = Boolean((data.status || {}).closed)
  const rootOwner = (data.root_swarm || data.swarm || {}).owner || (data.viewer || {}).session || ''
  const handleRecoverMember = useCallback(
    async m => {
      if (!m || !viewer || closed || !ctx || typeof ctx.rest !== 'function') return
      const targetScope = m.scope_id || scopeId || ''
      try {
        const res = await ctx.rest('/say', {
          method: 'POST',
          body: withStoredSessionBody(viewer, {
            viewer,
            scope_id: targetScope,
            to: m.session || m.name,
            action: 'wake',
            body: 'Recover interrupted session and resume.'
          })
        })
        if (res && res.ok && onMutate) onMutate()
      } catch {
        /* non-fatal */
      }
    },
    [ctx, viewer, scopeId, closed, onMutate]
  )
  const detailMember = selectedMember
  const highlightedSession = detailMember ? detailMember.session : cursorSession

  if (!isWide && selectedMember) {
    return jsx(
      'div',
      {
        ref: membersRootRef,
        className: 'hsw-members-root',
        children: jsx(LaneDetail, {
          t,
          ctx,
          viewer,
          scopeId,
          member: selectedMember,
          telemetry: telFor[selectedMember.session],
          closed,
          isRootOwner: Boolean(rootOwner && selectedMember.session === rootOwner),
          boardMessages: data.messages || [],
          allMembers: members,
          artifacts: data.artifacts || [],
          wsLive,
          showBack: true,
          onSelectScope,
          onBack: () => onSelect(null),
          onAsk,
          onOpenSession,
          onMutate
        })
      }
    )
  }

  const listPane = jsxs('div', {
    className: cn('hsw-members-wrap', isWide && detailMember && 'hsw-members-master'),
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-toolbar',
          children: [
            jsx(
              'div',
              {
                ref: searchWrapRef,
                className: 'hsw-search-wrap',
                children: jsx(SearchField, {
                  value: query,
                  onChange: setQuery,
                  variant: 'box',
                  placeholder: t('agents.search'),
                  'aria-label': t('agents.search'),
                  containerClassName: 'hsw-search'
                })
              },
              'search'
            ),
            jsx(
              'div',
              {
                className: 'hsw-triage-bar',
                role: 'group',
                'aria-label': t('members.triageLabel'),
                children: [
                  {
                    id: 'attention',
                    label: t('members.triageAttention'),
                    count: triageCounts.attention,
                    cls: 'is-attn',
                    gainTone: 'attention',
                    dropTone: 'activated'
                  },
                  {
                    id: 'active',
                    label: t('members.triageActive'),
                    count: triageCounts.active,
                    cls: 'is-act',
                    gainTone: 'activated',
                    dropTone: 'standby'
                  },
                  {
                    id: 'standby',
                    label: t('members.triageStandby'),
                    count: triageCounts.standby,
                    cls: 'is-std',
                    gainTone: 'standby',
                    dropTone: 'activated'
                  }
                ].map(tier => {
                  const isEmpty = tier.count === 0 && triageFilter !== tier.id
                  return jsxs(
                    'button',
                    {
                      type: 'button',
                      disabled: isEmpty,
                      'aria-disabled': isEmpty ? 'true' : undefined,
                      className: cn('hsw-triage-pill', tier.cls, triageFilter === tier.id && 'is-on', isEmpty && 'is-disabled'),
                      'aria-pressed': triageFilter === tier.id,
                      onClick: isEmpty ? undefined : () => setTriageFilter(cur => (cur === tier.id ? 'all' : tier.id)),
                      children: [
                        jsx('span', { children: tier.label }, 'lbl'),
                        jsx(
                          AbsorbMetric,
                          {
                            rawValue: tier.count,
                            format: v => String(Math.round(v)),
                            deltaFormat: d => Math.round(d),
                            tone: 'dim',
                            gainTone: tier.gainTone,
                            dropTone: tier.dropTone,
                            bidirectional: true,
                            placement: 'compact',
                            metricKey: scopeMetricKey(data, `triage-${tier.id}`),
                            className: 'hsw-triage-cnt hsw-mono'
                          },
                          'cnt'
                        )
                      ]
                    },
                    tier.id
                  )
                })
              },
              'triage'
            ),
            jsx(
              'div',
              {
                className: 'hsw-density-bar',
                'data-density-toggle': '1',
                role: 'group',
                'aria-label': t('members.densityLabel'),
                children: [
                  { id: 'auto', label: t('members.densityAuto') },
                  { id: 'cards', label: t('members.densityCards') },
                  { id: 'matrix', label: t('members.densityMatrix') }
                ].map(opt =>
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: cn('hsw-density-btn', activeDensityPref === opt.id && 'is-on'),
                      'aria-pressed': activeDensityPref === opt.id,
                      'data-density-opt': opt.id,
                      onClick: () => setDensityPref(opt.id),
                      children: opt.label
                    },
                    opt.id
                  )
                )
              },
              'density'
            )
          ]
        },
        'toolbar'
      ),
      jsx(WorkstreamFilterBar, { t, wsIndex, value: effWsFilter, onChange: onWorkstreamFilter }, 'ws-filter'),
      jsx(
        'div',
        {
          className: 'hsw-rows',
          children: !filtered.length
            ? jsx(PanelEmpty, { icon: 'search', title: t('agents.noMatch'), description: t('agents.noMatchHint') }, 'empty')
            : [
                teamRows.length
                  ? jsxs(
                      'section',
                      {
                        className: cn('hsw-section', denseMode && 'is-dense'),
                        children: [
                          jsxs(
                            'div',
                            {
                              className: 'hsw-group-head',
                              children: [
                                jsx('span', { className: 'hsw-section-label-inline', children: t('members.team') }, 'lbl'),
                                jsx(
                                  AbsorbMetric,
                                  {
                                    rawValue: teamRows.length,
                                    format: v => String(Math.round(v)),
                                    deltaFormat: d => Math.round(d),
                                    tone: 'dim',
                                    gainTone: 'activated',
                                    dropTone: 'retiring',
                                    bidirectional: true,
                                    placement: 'below',
                                    metricKey: scopeMetricKey(data, 'team-cnt'),
                                    className: 'hsw-mono hsw-dim'
                                  },
                                  'cnt'
                                )
                              ]
                            },
                            'head'
                          ),
                          effectiveDensity === 'matrix'
                            ? podGroups.map(pod => {
                                const isPodOpen = collapsedPods[pod.id] !== true
                                return jsxs(
                                  'div',
                                  {
                                    className: 'hsw-pod-sec',
                                    'data-pod-group': pod.id,
                                    children: [
                                      jsxs(
                                        'button',
                                        {
                                          type: 'button',
                                          className: 'hsw-group-toggle hsw-pod-head',
                                          'aria-expanded': isPodOpen,
                                          onClick: () => setCollapsedPods(prev => ({ ...prev, [pod.id]: isPodOpen })),
                                          children: [
                                            jsx('span', { className: 'hsw-section-label-inline', children: pod.label }, 'lbl'),
                                            pod.lead ? jsx('span', { className: 'hsw-chip hsw-mono', children: `${t('members.podLead')} @${pod.lead}` }, 'ld') : null,
                                            jsx('span', { className: 'hsw-mono hsw-dim', children: `(${pod.members.length})` }, 'cnt'),
                                            jsx('span', { className: 'hsw-spacer' }, 'sp'),
                                            jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: isPodOpen ? '⌄' : '›' }, 'chv')
                                          ]
                                        },
                                        'hd'
                                      ),
                                      isPodOpen
                                        ? jsx(
                                            'div',
                                            {
                                              className: 'hsw-mc-grid is-matrix',
                                              'data-mc-mode': 'matrix',
                                              children: pod.members.map(m =>
                                                jsx(
                                                  MemberMatrixCell,
                                                  {
                                                    t,
                                                    m,
                                                    tel: telFor[m.session],
                                                    active: m.session === highlightedSession,
                                                    onSelect
                                                  },
                                                  m.session
                                                )
                                              )
                                            },
                                            'grid'
                                          )
                                        : null
                                    ]
                                  },
                                  pod.id
                                )
                              })
                            : jsx(
                                'div',
                                {
                                  className: cn('hsw-mc-grid', `is-${effectiveDensity}`),
                                  'data-mc-mode': effectiveDensity,
                                  children: teamRows.map(m =>
                                    jsx(
                                      MemberCard,
                                      {
                                        t,
                                        m,
                                        tel: telFor[m.session],
                                        isAllView,
                                        active: m.session === highlightedSession,
                                        compact: denseMode || effectiveDensity === 'tiles',
                                        tile: effectiveDensity === 'tiles',
                                        onSelect,
                                        onSelectScope,
                                        onRecover: closed ? null : handleRecoverMember
                                      },
                                      m.session
                                    )
                                  )
                                },
                                'mc-grid'
                              )
                        ]
                      },
                      'team-sec'
                    )
                  : null,
                retiredRows.length
                  ? jsxs(
                      'section',
                      {
                        className: cn('hsw-section', denseMode && 'is-dense'),
                        children: [
                          jsxs(
                            'button',
                            {
                              type: 'button',
                              className: 'hsw-group-toggle',
                              'data-completed-toggle': '1',
                              'data-completed-count': String(retiredRows.length),
                              'aria-expanded': showRetired,
                              onClick: () => setRetiredOpen(!showRetired),
                              children: [
                                jsx('span', { className: 'hsw-section-label-inline', children: t('members.retired') }, 'lbl'),
                                jsx(
                                  AbsorbMetric,
                                  {
                                    rawValue: retiredRows.length,
                                    format: v => String(Math.round(v)),
                                    deltaFormat: d => Math.round(d),
                                    tone: 'dim',
                                    gainTone: 'retiring',
                                    placement: 'compact',
                                    metricKey: scopeMetricKey(data, 'retired-cnt'),
                                    className: 'hsw-mono hsw-dim'
                                  },
                                  'cnt'
                                ),
                                jsx('span', { className: 'hsw-spacer' }, 'sp'),
                                jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: showRetired ? '⌄' : '›' }, 'chv')
                              ]
                            },
                            'tgl'
                          ),
                          showRetired
                            ? retiredRows.map(m =>
                                jsx(
                                  MemberCard,
                                  {
                                    t,
                                    m,
                                    tel: telFor[m.session],
                                    isAllView,
                                    active: m.session === highlightedSession,
                                    onSelect,
                                    onSelectScope
                                  },
                                  m.session
                                )
                              )
                            : null
                        ]
                      },
                      'retired-sec'
                    )
                  : null
              ]
        },
        'rows'
      )
    ]
  })

  if (isWide && detailMember) {
    return jsxs('div', {
      ref: membersRootRef,
      className: 'hsw-members-root hsw-members-split',
      children: [
        listPane,
        jsx(
          'div',
          {
            className: 'hsw-members-detail',
            children: jsx(LaneDetail, {
              t,
              ctx,
              viewer,
              scopeId,
              member: detailMember,
              telemetry: telFor[detailMember.session],
              closed,
              isRootOwner: Boolean(rootOwner && detailMember.session === rootOwner),
              boardMessages: data.messages || [],
              allMembers: members,
              artifacts: data.artifacts || [],
              wsLive,
              showBack: true,
              onSelectScope,
              onBack: () => onSelect(null),
              onAsk,
              onOpenSession,
              onMutate
            })
          },
          'detail'
        )
      ]
    })
  }

  return jsx('div', {
    ref: membersRootRef,
    className: 'hsw-members-root',
    children: listPane
  })
})


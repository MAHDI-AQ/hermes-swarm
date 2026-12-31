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
                          jsx(InlineDiffBlock, { text: entry.diffText, t }, 'diff')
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

const TOOL_BURST_COLLAPSE_THRESHOLD = 4
const TOOL_BURST_TAIL_KEEP = 3

const ToolRunGroup = memo(function ToolRunGroup({ tools, t, onLayoutSnap }) {
  const [burstExpanded, setBurstExpanded] = useState(false)
  useSnapOnExpand(burstExpanded, onLayoutSnap)
  if (!Array.isArray(tools) || !tools.length) return null
  const shouldCollapse = !burstExpanded && tools.length > TOOL_BURST_COLLAPSE_THRESHOLD
  const headCutoff = shouldCollapse ? Math.max(0, tools.length - TOOL_BURST_TAIL_KEEP) : 0
  const collapsedTools = []
  const visibleTools = []
  tools.forEach((entry, idx) => {
    if (shouldCollapse && idx < headCutoff && !entry.running && entry.ok !== false) {
      collapsedTools.push(entry)
    } else {
      visibleTools.push(entry)
    }
  })
  const showToggle = tools.length > TOOL_BURST_COLLAPSE_THRESHOLD && (collapsedTools.length > 0 || burstExpanded)
  return jsxs('div', {
    className: 'hsw-tool-run',
    children: [
      showToggle
        ? jsx(
            'button',
            {
              type: 'button',
              className: 'hsw-tool-burst-toggle',
              'aria-expanded': burstExpanded,
              'data-hsw-tool-burst': burstExpanded ? 'expanded' : 'collapsed',
              onClick: () => setBurstExpanded(v => !v),
              children: burstExpanded
                ? t('lane.toolBurstHide')
                : t('lane.toolBurstShow', collapsedTools.length)
            },
            'burst-tgl'
          )
        : null,
      ...visibleTools.map(entry => jsx(ToolExecutionCard, { entry, t, onLayoutSnap }, entry.key))
    ]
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

function LaneSay({ t, ctx, viewer, scopeId, member, closed, offline = false, onMutate, onTranscriptMutate }) {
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
            if (isImeComposing(event)) return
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
          disabled: offline || state === 'sending' || state === 'waking' || !text.trim(),
          children: parked ? t('say.wakeSend') : t('say.steer')
        },
        'send'
      ),
      statusText ? jsx('span', { className: 'hsw-say-state', role: 'status', 'aria-live': 'polite', children: statusText }, 'state') : null
    ]
  })
}


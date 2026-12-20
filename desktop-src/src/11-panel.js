// ── files cockpit & command palette ──────────────────────────────────────

// OBS-06: not every artifact is text. A binary payload has no readable diff, and a rename has two
// paths — rendering either as a plain file chip (or as mojibake in the diff viewer) is a lie.
const BINARY_FILE_RE = /\.(pdf|zip|gz|tgz|bz2|xz|7z|tar|rar|mp4|mov|webm|mkv|mp3|wav|ogg|opus|woff2?|ttf|otf|eot|so|dll|dylib|exe|bin|dat|class|jar|wasm|parquet|db|sqlite|onnx|pt|safetensors)$/i
const BINARY_MIME_RE = /^(application\/(zip|x-tar|x-gzip|gzip|pdf|octet-stream|x-7z-compressed|x-rar-compressed|x-bzip2|vnd\.rar))$/

/** True when the entry carries bytes this cockpit must not try to render as text. */
export function isBinaryArtifact(item) {
  if (!item || typeof item !== 'object') return false
  if (item.is_binary === true || item.binary === true) return true
  if (isRasterImageAttachment(item)) return false
  if (isDiffAttachment(item, String(item.text || item.body || ''))) return false
  const mime = String(item.mime || item.mime_type || '').toLowerCase().split(';')[0].trim()
  if (mime && BINARY_MIME_RE.test(mime)) return true
  if (mime.startsWith('audio/') || mime.startsWith('video/') || mime.startsWith('font/')) return true
  return BINARY_FILE_RE.test(String(item.name || item.path || ''))
}

/** `{ from, to }` when the entry is a rename, else null. */
export function artifactRenameInfo(item) {
  if (!item || typeof item !== 'object') return null
  const meta = item.meta && typeof item.meta === 'object' ? item.meta : {}
  const from = String(item.old_path || item.previous_path || item.renamed_from || item.orig_path || meta.old_path || meta.previous_path || '').trim()
  if (!from) return null
  const to = String(item.new_path || item.renamed_to || item.path || item.name || meta.new_path || '').trim()
  if (!to || to === from) return null
  return { from, to }
}

/** Compact detail line for a rename card: `src/a.ts → src/b.ts` with a similarity hint when known. */
function renameDetail(item, info) {
  const meta = item && item.meta && typeof item.meta === 'object' ? item.meta : {}
  const pct = Number(item.similarity ?? meta.similarity ?? 0)
  return pct > 0 && pct <= 100 ? `${Math.round(pct)}%` : ''
}

// ── Wave 28.6B: Cockpit Capability & Recipe Explorer (mirrors commands.HELP_INTENTS) ─────────
// Same six intent ids, titles, command spellings and recipe commands as the Python Master Table
// (`commands.HELP_INTENTS`); the Wave 28.6B test pins this parity.

function panelCopy(dir) {
  return dir === 'rtl' ? AR.explorer : EN.explorer
}

const CAPABILITY_INTENTS = [
  {
    id: 'code_ssh_architecture',
    title: 'Code & SSH/Architecture',
    commands: [
      ['/swarm <goal>', 'hand one goal to a verified team; Primary stays your planning partner'],
      ['/swarm dry-run <goal>', '2-second zero-token preview: cast, mode, rubric, estimated spend'],
      ['/swarm status', 'where things stand and what needs you (--verbose = full board)'],
      ['/swarm harvest', 'land verified lanes now'],
      ['/swarm undo', "revert only this swarm's landed commits"]
    ],
    recipes: [
      ['Add a feature with tests', '/swarm add a settings page with tests'],
      ['Tune a remote GPU kernel', '/swarm tune the attention kernel on the gpu box with a benchmark']
    ]
  },
  {
    id: 'devops_incidents',
    title: 'DevOps & Incidents',
    commands: [
      ['/swarm status --verbose', 'full board: lanes, checks, claims and blockers'],
      ['/swarm pause', 'give me my tools back while the team holds'],
      ['/swarm resume', 'carry on where the team paused'],
      ['/swarm stop', 'end the swarm here and show what changed'],
      ['/swarm retire <@lane> [reason]', 'retire a lane that is stuck or finished'],
      ['/swarm nudge <@lane> [message]', 'nudge a lane back to its task']
    ],
    recipes: [
      ['Fix a red pipeline', '/swarm fix the failing CI job and verify with pytest'],
      ['Recover a crashed service', '/swarm check the service logs on the devbox and fix the crash']
    ]
  },
  {
    id: 'research_synthesis',
    title: 'Research & Synthesis',
    commands: [
      ['/swarm export', 'write a proof capsule of what landed'],
      ['/swarm history', 'past swarms here (--all, --inspect <id>)'],
      ['/swarm pod pause / resume / steer <pod> [message]', 'control a pod of lanes as one group'],
      ['/swarm pin [<swarm-id>]', 'keep this swarm (or an archived one) pinned']
    ],
    recipes: [
      ['Compare options from sources', '/swarm research and compare the top three approaches with citations'],
      ['Brief a long document', '/swarm read the sources and write a one page brief with citations']
    ]
  },
  {
    id: 'decide_debate',
    title: 'Decide & Debate',
    commands: [
      ['/swarm reply <#id or @lane> <answer>', 'answer a question from a lane; it resumes'],
      ['/swarm approve <#id>', 'settle a pending approval'],
      ['/swarm reject <#id> [reason]', 'settle a pending approval with a reason'],
      ['/swarm fork [seq] [goal]', 'branch a new swarm from this one or an earlier point']
    ],
    recipes: [
      ['Weigh two designs', '/swarm debate the two designs and recommend one with tradeoffs'],
      ['Stress-test a plan', '/swarm run a premortem on the launch plan']
    ]
  },
  {
    id: 'write_document_craft',
    title: 'Write & Document Craft',
    commands: [
      ['/swarm why', 'explain why the swarm chose this mode, cast and next step'],
      ['/swarm suggest', 'five commands tailored to this chat and folder'],
      ['/swarm help <topic>', 'focused help: launch · steering · room · spaces · init · suggest · dry-run · why']
    ],
    recipes: [
      ['Draft a client report', '/swarm draft a client report from the notes and verify the numbers'],
      ['Edit for tone', '/swarm edit the launch announcement for a calmer tone']
    ]
  },
  {
    id: 'organize_customize',
    title: 'Organize & Customize',
    commands: [
      ['/swarm init', 'set up .swarm/ for this folder (interactive; --link wires instruction files)'],
      ['/swarm space list / save <name> / attach <name> / detach', 'Topic Spaces, named spaces and chat binding'],
      ['/swarm pack export / import <file.swarm.yaml>', 'portable project blueprint'],
      ['/swarm say @<agent or all> <msg>', 'Room mode only: speak directly to a specialist or the whole room'],
      ['/swarm help', 'this command and capability Master Table']
    ],
    recipes: [
      ['Set up this project', '/swarm init'],
      ['Preview before spending', '/swarm dry-run <goal>']
    ]
  }
]

const COCKPIT_RECIPES = CAPABILITY_INTENTS.reduce((acc, intent) => {
  for (const [label, command] of intent.recipes) {
    acc.push({ id: `${intent.id}:${command}`, intentId: intent.id, intentTitle: intent.title, label, command })
  }
  return acc
}, [])

const FILES_LOCKS_CAP = 6
const FILES_IMAGES_PAGE = 8
const FILES_LIST_PAGE = 15

const FilesTab = memo(function FilesTab({ t, ctx, viewer = '', scopeId, data, onSelectMember, onOpenBoardSeq, onSelectScope }) {
  const [filter, setFilter] = useState('all')
  const [query, setQuery] = useState('')
  const [openKey, setOpenKey] = useState('')
  const [locksExpanded, setLocksExpanded] = useState(false)
  const [imagesCap, setImagesCap] = useState(FILES_IMAGES_PAGE)
  const [listCap, setListCap] = useState(FILES_LIST_PAGE)

  useEffect(() => {
    setImagesCap(FILES_IMAGES_PAGE)
    setListCap(FILES_LIST_PAGE)
  }, [scopeId, filter, query])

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
  const visibleLocks = locksExpanded || files.locks.length <= FILES_LOCKS_CAP ? files.locks : files.locks.slice(0, FILES_LOCKS_CAP)
  const hiddenLocks = files.locks.length - visibleLocks.length
  const visibleImages = filteredImages.length > imagesCap ? filteredImages.slice(0, imagesCap) : filteredImages
  const hiddenImages = filteredImages.length - visibleImages.length
  const visibleList = filteredList.length > listCap ? filteredList.slice(0, listCap) : filteredList
  const hiddenList = filteredList.length - visibleList.length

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
                      ...visibleLocks.map((lk, idx) => {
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
                              jsx('span', { className: 'hsw-mono', children: jsx('bdi', { dir: 'ltr', children: dispLockPath }) }, 'it'),
                              holder
                                ? sid && onSelectMember
                                  ? jsx(
                                      'button',
                                      {
                                        type: 'button',
                                        className: 'hsw-link hsw-mono',
                                        onClick: () => onSelectMember(sid),
                                        children: jsx('bdi', { dir: 'ltr', children: `@${holder}` })
                                      },
                                      'hl'
                                    )
                                  : jsx('span', { className: 'hsw-muted', children: jsx('bdi', { dir: 'ltr', children: `@${holder}` }) }, 'hl')
                                : null
                            ]
                          },
                          `lk-${lk.item || idx}`
                        )
                      }),
                      hiddenLocks > 0
                        ? jsx(
                            'button',
                            {
                              type: 'button',
                              className: 'hsw-btn hsw-more-btn',
                              onClick: () => setLocksExpanded(true),
                              children: `+${hiddenLocks} more`
                            },
                            'lk-more'
                          )
                        : locksExpanded && files.locks.length > FILES_LOCKS_CAP
                          ? jsx(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-btn hsw-more-btn',
                                onClick: () => setLocksExpanded(false),
                                children: 'Show less'
                              },
                              'lk-less'
                            )
                          : null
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
                          'data-files-images-window': String(visibleImages.length),
                          children: visibleImages.map((img, idx) => {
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
                      ),
                      hiddenImages > 0
                        ? jsx(
                            'div',
                            {
                              className: 'hsw-more-bar',
                              children: jsx(
                                'button',
                                {
                                  type: 'button',
                                  className: 'hsw-btn hsw-more-btn',
                                  onClick: () => setImagesCap(c => c + FILES_IMAGES_PAGE),
                                  children: `Show ${Math.min(FILES_IMAGES_PAGE, hiddenImages)} more images (${filteredImages.length} total)`
                                },
                                'im-more'
                              )
                            },
                            'img-more'
                          )
                        : null
                    ]
                  },
                  'img-sec'
                )
              : null,
            filteredList.length > 0
              ? jsxs(
                  'div',
                  {
                    className: 'hsw-files-list',
                    'data-files-list-window': String(visibleList.length),
                    children: [
                      ...visibleList.map((item, idx) => {
                      const key = String(item.sha256 || item.artifact_id || item.id || `${item.name || 'f'}-${idx}`)
                      const artScope = item.scope_id || (scopeId === 'all' ? '' : scopeId || '')
                      const binary = isBinaryArtifact(item)
                      const rename = artifactRenameInfo(item)
                      const bytesTxt = formatBytesShort(item.bytes ?? item.byte_size)
                      const canOpen = !binary && Boolean(item.sha256 || item.artifact_id || item.id || item.text || item.body)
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
                            rename
                              ? jsxs(
                                  'div',
                                  {
                                    className: 'hsw-rename-card',
                                    'data-hsw-rename': rename.from,
                                    children: [
                                      jsx('span', { className: 'hsw-chip', children: t('files.renamed') }, 'tp'),
                                      jsx('span', { className: 'hsw-rename-from hsw-mono', title: rename.from, children: jsx('bdi', { dir: 'ltr', children: shortPath(rename.from) }) }, 'fr'),
                                      jsx('span', { className: 'hsw-rename-arrow', 'aria-hidden': 'true', children: '→' }, 'ar'),
                                      jsx('span', { className: 'hsw-rename-to hsw-mono', title: rename.to, children: jsx('bdi', { dir: 'ltr', children: shortPath(rename.to) }) }, 'to'),
                                      renameDetail(item, rename)
                                        ? jsx('span', { className: 'hsw-mono hsw-dim', children: renameDetail(item, rename) }, 'pct')
                                        : null
                                    ]
                                  },
                                  'ren'
                                )
                              : null,
                            binary
                              ? jsxs(
                                  'div',
                                  {
                                    className: 'hsw-binary-card',
                                    'data-hsw-binary': String(item.name || item.path || 'binary'),
                                    children: [
                                      jsx('span', { className: 'hsw-binary-ico', 'aria-hidden': 'true', children: '◼' }, 'ico'),
                                      jsx('span', { className: 'hsw-binary-title', children: t('files.binaryTitle') }, 'ti'),
                                      bytesTxt ? jsx('span', { className: 'hsw-mono hsw-dim', children: bytesTxt }, 'sz') : null,
                                      jsx('span', { className: 'hsw-binary-hint hsw-dim', children: t('files.binaryHint') }, 'hint')
                                    ]
                                  },
                                  'bin'
                                )
                              : null,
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
                                  SwarmSection,
                                  {
                                    id: 'drawer:file',
                                    label: item.name || item.path || '',
                                    resetKey: `${key}|${openKey}`,
                                    t,
                                    children: jsx(FilePreviewDrawer, {
                                      t,
                                      ctx,
                                      viewer,
                                      scopeId: artScope,
                                      att: item,
                                      onClose: () => setOpenKey('')
                                    })
                                  },
                                  'pv'
                                )
                              : null
                          ]
                        },
                        `fl-${key}`
                      )
                    }),
                      hiddenList > 0
                        ? jsx(
                            'div',
                            {
                              className: 'hsw-more-bar',
                              children: jsx(
                                'button',
                                {
                                  type: 'button',
                                  className: 'hsw-btn hsw-more-btn',
                                  onClick: () => setListCap(c => c + FILES_LIST_PAGE),
                                  children: `Show ${Math.min(FILES_LIST_PAGE, hiddenList)} more files (${filteredList.length} total)`
                                },
                                'fl-more'
                              )
                            },
                            'list-more'
                          )
                        : null
                    ]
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

const _useModalFocusTrap = (open, dialogRef) => {
  const prevFocusRef = useRef(null)
  useEffect(() => {
    if (!open) return undefined
    prevFocusRef.current = typeof document !== 'undefined' ? document.activeElement : null
    return () => {
      const prev = prevFocusRef.current
      prevFocusRef.current = null
      if (prev && typeof prev.focus === 'function' && (!('isConnected' in prev) || prev.isConnected)) {
        try {
          prev.focus()
        } catch {
          /* focus target gone */
        }
      }
    }
  }, [open])
  return useCallback(
    ev => {
      if (typeof trapDialogTabKey === 'function') trapDialogTabKey(ev, dialogRef.current)
    },
    [dialogRef]
  )
}

const CommandPalette = memo(function CommandPalette({
  t,
  open,
  data,
  dir = 'ltr',
  onClose,
  onSelectTab,
  onSelectGraphMode,
  onSelectMember,
  onSelectWorkstream,
  onToggleFx,
  onExportBundle,
  onOpenExplorer = null,
  onInsertCommand = null
}) {
  const copy = panelCopy(dir)
  const [query, setQuery] = useState('')
  const [activeIdx, setActiveIdx] = useState(0)
  const inputRef = useRef(null)
  const dialogRef = useRef(null)
  const onTrapTab = _useModalFocusTrap(open, dialogRef)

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
    out.push({
      id: 'act:explorer',
      section: copy.commandPalette,
      label: copy.explorer,
      meta: '?',
      run: () => {
        if (typeof onOpenExplorer === 'function') onOpenExplorer()
      }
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
    // Wave 28.6B Recipe Palette: every recipe from the six intents, appended after navigation so
    // a tab query (e.g. "Files") still lands on its tab first.
    for (const recipe of COCKPIT_RECIPES) {
      out.push({
        id: `recipe:${recipe.id}`,
        section: `${copy.sectionRecipes} · ${recipe.intentTitle}`,
        label: recipe.label,
        meta: recipe.command,
        run: () => {
          if (typeof onInsertCommand === 'function') onInsertCommand(recipe.command)
        }
      })
    }
    return out
  }, [
    data,
    t,
    copy,
    onSelectTab,
    onSelectGraphMode,
    onSelectMember,
    onSelectWorkstream,
    onToggleFx,
    onExportBundle,
    onOpenExplorer,
    onInsertCommand
  ])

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
      ref: dialogRef,
      className: 'hsw-palette-dialog',
      role: 'dialog',
      'aria-modal': 'true',
      'data-hsw-recipe-palette': '1',
      'aria-label': t('palette.label'),
      dir: dir === 'rtl' ? 'rtl' : 'ltr',
      onKeyDown: ev => {
        if (ev.key === 'Tab') {
          onTrapTab(ev)
          return
        }
        if (isImeComposing(ev)) return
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
        jsx('div', { className: 'hsw-palette-foot hsw-dim', children: `${t('palette.hint')} · ${copy.recipePalette}` }, 'foot')
      ]
    })
  })
})

// Wave 28.6B — Capability & Recipe Explorer modal (? or palette entry): every intent, command and
// recipe in one searchable place; picking a row drops it into the composer.

const CapabilityExplorer = memo(function CapabilityExplorer({
  dir = 'ltr',
  open,
  onClose,
  onInsertCommand = null
}) {
  const copy = panelCopy(dir)
  const [query, setQuery] = useState('')
  const [intentId, setIntentId] = useState('all')
  const inputRef = useRef(null)
  const dialogRef = useRef(null)
  const onTrapTab = _useModalFocusTrap(open, dialogRef)

  useEffect(() => {
    if (!open) return undefined
    setQuery('')
    setIntentId('all')
    const id =
      typeof requestAnimationFrame === 'function'
        ? requestAnimationFrame(() => inputRef.current && inputRef.current.focus())
        : null
    return () => {
      if (id && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(id)
    }
  }, [open])

  if (!open) return null
  const q = query.trim().toLowerCase()
  const visible = CAPABILITY_INTENTS.filter(it => intentId === 'all' || it.id === intentId)
    .map(it => ({
      ...it,
      shownCommands: it.commands.filter(([cmd, desc]) => !q || `${cmd} ${desc}`.toLowerCase().includes(q)),
      shownRecipes: it.recipes.filter(([label, cmd]) => !q || `${label} ${cmd}`.toLowerCase().includes(q))
    }))
    .filter(it => it.shownCommands.length || it.shownRecipes.length)

  const use = command => {
    if (typeof onInsertCommand === 'function') onInsertCommand(command)
    onClose()
  }

  return jsx('div', {
    className: 'hsw-palette-backdrop',
    role: 'presentation',
    'data-hsw-explorer': '1',
    onClick: ev => {
      if (ev.target === ev.currentTarget) onClose()
    },
    children: jsxs('div', {
      ref: dialogRef,
      className: 'hsw-palette-dialog hsw-explorer',
      role: 'dialog',
      'aria-modal': 'true',
      'aria-label': copy.explorerTitle,
      dir: dir === 'rtl' ? 'rtl' : 'ltr',
      onKeyDown: ev => {
        if (ev.key === 'Tab') {
          onTrapTab(ev)
          return
        }
        if (isImeComposing(ev)) return
        if (ev.key === 'Escape') {
          ev.stopPropagation()
          onClose()
        }
      },
      children: [
        jsxs('div', {
          className: 'hsw-palette-input-wrap',
          children: [
            jsx('span', { className: 'hsw-dim hsw-mono', 'aria-hidden': 'true', children: '?' }, 'ico'),
            jsx('input', {
              ref: inputRef,
              type: 'text',
              className: 'hsw-palette-input',
              value: query,
              placeholder: copy.searchPlaceholder,
              'aria-label': copy.searchPlaceholder,
              onChange: ev => setQuery(ev.target.value)
            }, 'inp'),
            jsx('button', {
              type: 'button',
              className: 'hsw-link-btn',
              'data-hsw-explorer-close': '1',
              onClick: onClose,
              children: copy.close
            }, 'close')
          ]
        }, 'top'),
        jsxs('div', {
          className: 'hsw-filter-bar',
          role: 'group',
          'aria-label': copy.explorerTitle,
          children: [
            jsx('span', { className: 'hsw-filter-label', children: copy.explorerTitle }, 'lbl'),
            jsx('span', { className: 'hsw-dim', children: copy.explorerHint }, 'hint')
          ]
        }, 'intro'),
        jsx('div', {
          className: 'hsw-palette-list',
          role: 'listbox',
          'aria-label': copy.explorerTitle,
          children: [
            jsxs('div', { className: 'hsw-filter-group', children: [
              jsx('button', {
                type: 'button',
                className: cn('hsw-filter-pill', intentId === 'all' && 'is-on'),
                onClick: () => setIntentId('all'),
                children: copy.all
              }, 'all'),
              ...CAPABILITY_INTENTS.map(it =>
                jsx('button', {
                  type: 'button',
                  className: cn('hsw-filter-pill', intentId === it.id && 'is-on'),
                  onClick: () => setIntentId(it.id),
                  children: it.title
                }, it.id)
              )
            ] }, 'intents'),
            ...visible.flatMap(it => [
              jsx('div', { className: 'hsw-palette-sec', children: it.title }, `sec:${it.id}`),
              ...it.shownCommands.map(([cmd, desc]) =>
                jsxs('button', {
                  type: 'button',
                  role: 'option',
                  className: 'hsw-palette-item',
                  'data-hsw-explorer-command': cmd,
                  onClick: () => use(cmd),
                  children: [
                    jsx('span', { className: 'hsw-palette-sec', children: copy.sectionCommands }, 'sc'),
                    jsx('span', { className: 'hsw-palette-lbl', children: cmd }, 'lb'),
                    jsx('span', { className: 'hsw-palette-meta hsw-mono', children: desc }, 'mt')
                  ]
                }, `cmd:${it.id}:${cmd}`)
              ),
              ...it.shownRecipes.map(([label, cmd]) =>
                jsxs('button', {
                  type: 'button',
                  role: 'option',
                  className: 'hsw-palette-item',
                  'data-hsw-explorer-recipe': cmd,
                  onClick: () => use(cmd),
                  children: [
                    jsx('span', { className: 'hsw-palette-sec', children: copy.sectionRecipes }, 'sc'),
                    jsx('span', { className: 'hsw-palette-lbl', children: label }, 'lb'),
                    jsx('span', { className: 'hsw-palette-meta hsw-mono', children: cmd }, 'mt')
                  ]
                }, `rec:${it.id}:${cmd}`)
              )
            ]),
            visible.length
              ? null
              : jsx('div', { className: 'hsw-palette-empty hsw-dim', children: copy.empty }, 'empty')
          ]
        }, 'list'),
        jsx('div', {
          className: 'hsw-palette-foot hsw-dim',
          children: `${copy.explorerTitle} · Ctrl+K · ?`
        }, 'foot')
      ]
    })
  })
})

// ── Wave 28.4: compact Project Brain + Tier-3 Lease status row ───────────────

const BrainLeaseRow = memo(function BrainLeaseRow({ data }) {
  const b = data && data.brain && typeof data.brain === 'object' ? data.brain : null
  if (!b) return null
  const projectDir = String(b.project_dir || b.project_brain_dir || '')
  const missionDir = String(b.mission_root || b.mission_dir || '')
  const leases = Array.isArray(b.leases) ? b.leases : []
  const activeLeases = leases.filter(ls => ls && !ls.released && !ls.closed && ls.active !== false).length
  const onDisk = Number(b.leases_on_disk ?? activeLeases) || 0
  const closedScope = Boolean(data && data.status && data.status.closed)
  const displayLeases = closedScope ? 0 : (b.leases_on_disk != null ? onDisk : activeLeases)
  if (!projectDir && !missionDir && !displayLeases) return null
  const ledger = b.ledger && typeof b.ledger === 'object' ? b.ledger : {}
  const ledgerTotal = Number(ledger.total || 0)
  const ledgerPassed = Number(ledger.passed || 0)
  return jsxs('div', {
    className: 'hsw-brain-row hsw-mono',
    'data-hsw-brain': 'row',
    'data-hsw-brain-leases': String(displayLeases),
    'aria-label': 'Project brain and leases',
    style: { display: 'flex', gap: '8px', padding: '4px 10px', alignItems: 'center', flexWrap: 'wrap' },
    children: [
      jsx('span', { className: 'hsw-chip', children: '🧠 Brain' }, 'lbl'),
      projectDir
        ? jsx('span', { className: 'hsw-dim hsw-ellipsis', title: projectDir, children: ['brain: ', jsx('bdi', { dir: 'ltr', children: shortPath(projectDir) }, 'p')] }, 'pd')
        : null,
      displayLeases > 0
        ? jsx(
            'span',
            {
              className: 'hsw-chip is-on',
              title: `${displayLeases} active lease(s) on disk`,
              children: `leases ${displayLeases}`
            },
            'ls'
          )
        : null,
      ledgerTotal > 0 ? jsx('span', { className: 'hsw-dim', children: `ledger ${ledgerPassed}/${ledgerTotal}` }, 'ld') : null,
      missionDir
        ? jsx('span', { className: 'hsw-dim hsw-ellipsis', title: missionDir, children: ['mission: ', jsx('bdi', { dir: 'ltr', children: shortPath(missionDir) }, 'm')] }, 'ms')
        : null
    ]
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
  surface = 'cockpit',
  dir = 'ltr',
  locale = 'en',
  offline = false,
  onToggleLocale = null,
  onRefresh = null
}) {
  const [activeWorkstreamId, setActiveWorkstreamId] = useState(null)
  const [workstreamFilter, setWorkstreamFilter] = useState('all')
  const [highlightSeq, setHighlightSeq] = useState(null)
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [explorerOpen, setExplorerOpen] = useState(false)
  const [pastOpen, setPastOpen] = useState(false)
  const [announcement, setAnnouncement] = useState('')
  const [hydratedCount, setHydratedCount] = useState(() => (typeof hydratedTabCount === 'function' ? hydratedTabCount() : 1))
  const [graphLaunch, setGraphLaunch] = useState({ mode: 'hive', nonce: 0 })
  const [lastSyncMs, setLastSyncMs] = useState(0)
  const { mountId } = useContext(PaneContext)
  const fxMode = useFxMode()
  const interactionMode = resolveInteractionMode(data)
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
    setExplorerOpen(false)
    setPastOpen(false)
    closeMascotInspector(mountId)
    closeLightbox(mountId)
  }, [viewer, mountId])

  useEffect(() => {
    setLastSyncMs(Date.now())
  }, [data, telemetry])

  // Lazy tab hydration ledger: only the active view mounts; first activation is recorded.
  useEffect(() => {
    if (typeof markTabHydrated === 'function') markTabHydrated(tab)
    if (typeof hydratedTabCount === 'function') setHydratedCount(hydratedTabCount())
  }, [tab, scopeId, viewer])

  const announce = useCallback(
    (key, ...args) => {
      let text = ''
      try {
        text = typeof t === 'function' ? String(t(key, ...args)) : String(key)
      } catch {
        text = String(key)
      }
      if (!text) text = String(key)
      setAnnouncement(prev => (prev === text ? `${text} ` : text))
    },
    [t]
  )

  useEffect(() => {
    if (tab !== 'members') onSelectMember(null)
    if (tab !== 'overview') setActiveWorkstreamId(null)
  }, [tab, onSelectMember])

  useEffect(() => {
    const onGlobalKey = event => {
      const rootEl = ref.current
      const activeEl = typeof document !== 'undefined' ? document.activeElement : null
      const isFocusedHere = Boolean(rootEl && activeEl && rootEl.contains(activeEl))
      const isSinglePane = _mountedPanes.size <= 1
      const isLastActive = Boolean(_lastActivePaneId && _lastActivePaneId === mountId)
      const canHandle = isFocusedHere || isSinglePane || isLastActive
      if (isImeComposing(event)) return
      // Wave 28.6B: `?` opens the Recipe Palette (Ctrl+K does the same); never while typing.
      if (event.key === '?' && !event.ctrlKey && !event.metaKey && !event.altKey) {
        if (isEditableTarget(event.target)) return
        if (!canHandle) return
        event.preventDefault()
        event.stopPropagation()
        setPaletteOpen(true)
        return
      }
      if ((event.ctrlKey || event.metaKey) && String(event.key || '').toLowerCase() === 'k') {
        if (!isFocusedHere) return
        event.preventDefault()
        event.stopPropagation()
        setPaletteOpen(v => !v)
        return
      }
      // Wave 28.21B — keyboard a11y: j/k step views (skipped on Members so its own list nav runs),
      // r refresh, a actions, u scope up, 1-6 jump to the six tabs, Esc closes the topmost layer.
      const action =
        typeof resolveCockpitShortcut === 'function'
          ? resolveCockpitShortcut(event, { disabled: !canHandle, skipTabStep: tab === 'members' })
          : null
      if (!action) return
      if (action.type === 'escape') {
        const hasOpenModal = Boolean(
          getMascotInspectorFor(mountId) || getLightboxFor(mountId) || pastOpen || explorerOpen || paletteOpen
        )
        if (!hasOpenModal && !isFocusedHere) return
        event.preventDefault()
        event.stopPropagation()
        // Close topmost z-index layer first (Studio 10010 -> Lightbox 9999 -> Past 9020 -> Explorer/Palette 9010).
        if (getMascotInspectorFor(mountId)) closeMascotInspector(mountId)
        else if (getLightboxFor(mountId)) closeLightbox(mountId)
        else if (pastOpen) setPastOpen(false)
        else if (explorerOpen) setExplorerOpen(false)
        else if (paletteOpen) setPaletteOpen(false)
        else if (selectedMember) onSelectMember(null)
        else if (activeWorkstreamId) setActiveWorkstreamId(null)
        else {
          setPaletteOpen(false)
          setExplorerOpen(false)
          setPastOpen(false)
          announce('a11y.closed')
          onClose()
        }
        return
      }
      event.preventDefault()
      event.stopPropagation()
      if (action.type === 'tab.step') {
        const next = cycleCockpitTab(tab, action.delta)
        onTab(next)
        announce('a11y.tabOpened', t(`tab.${next}`))
        return
      }
      if (action.type === 'tab.select') {
        onTab(action.tab)
        announce('a11y.tabOpened', t(`tab.${action.tab}`))
        return
      }
      if (action.type === 'refresh') {
        if (typeof onRefresh === 'function') onRefresh()
        else if (typeof onMutate === 'function') onMutate()
        announce('a11y.refreshed')
        return
      }
      if (action.type === 'palette') {
        setPaletteOpen(true)
        announce('a11y.paletteOpened')
        return
      }
      if (action.type === 'scope.up') {
        const upper = parentScopeOf(data, scopeId)
        if (upper && upper !== scopeId) {
          onSelectScope(upper)
          announce('a11y.scopeUp', upper === 'all' ? t('scope.all') : upper)
        }
      }
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('keydown', onGlobalKey)
      return () => window.removeEventListener('keydown', onGlobalKey)
    }
    return undefined
  }, [
    paletteOpen,
    explorerOpen,
    pastOpen,
    selectedMember,
    activeWorkstreamId,
    tab,
    scopeId,
    data,
    mountId,
    onTab,
    onRefresh,
    onMutate,
    onSelectScope,
    onSelectMember,
    onClose,
    t,
    announce
  ])

  useEffect(() => {
    const onKey = event => {
      if (event.key !== 'Escape' || isImeComposing(event)) return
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
      if (pastOpen) {
        event.stopPropagation()
        setPastOpen(false)
        return
      }
      if (explorerOpen) {
        event.stopPropagation()
        setExplorerOpen(false)
        return
      }
      if (paletteOpen) {
        event.stopPropagation()
        setPaletteOpen(false)
        return
      }
      if (isEditableTarget(event.target)) {
        event.stopPropagation()
        if (typeof event.target.blur === 'function') event.target.blur()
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
  }, [pastOpen, paletteOpen, explorerOpen, selectedMember, activeWorkstreamId, onClose, onSelectMember, mountId])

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

  // Wave 28.6B: a recipe or explorer row drops its command straight into the chat composer.
  const insertSwarmCommand = useCallback(
    command => {
      const text = String(command || '').trim()
      if (!text || !viewer) return
      try {
        const res = host.composer.insertText(viewer, `${text} `, { mode: 'prefix' })
        if (res && typeof res.catch === 'function') res.catch(() => {})
        host.composer.focus(viewer)
      } catch {
        /* host composer is not available in SSR/stub mode */
      }
    },
    [viewer]
  )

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
            onWorkstreamFilter: setWorkstreamFilter,
            dir,
            interactionMode,
            onMutate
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
              offline,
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
              : jsx(SwarmSection, {
                id: 'canvas:graph',
                label: t('tab.graph'),
                resetKey: `canvas:graph|${scopeId || 'all'}|${graphLaunch.mode}|${graphLaunch.nonce}`,
                onReload: onRefresh,
                t,
                children: jsx(GraphTab, {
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
    'data-hsw-section': 'cockpit',
    'data-hsw-dir': dir,
    'data-hsw-locale': locale,
    'data-hsw-interaction-mode': interactionMode,
    'data-hsw-lazy-budget': String(LAZY_TAB_BOOT_BUDGET_BYTES),
    'data-hsw-hydrated-tabs': String(hydratedCount),
    'data-hsw-a11y': 'shortcuts+aria',
    'data-hsw-offline': offline ? '1' : '0',
    lang: locale,
    dir,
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
          className: 'hsw-sr',
          role: 'status',
          'aria-live': 'polite',
          'aria-atomic': 'true',
          'aria-label': t('a11y.liveRegion'),
          'data-hsw-announcer': '1',
          children: announcement
        },
        'announcer'
      ),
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
          onOpenPast: () => setPastOpen(true),
          dir,
          locale,
          onToggleLocale
        },
        'head'
      ),
      jsx(Breadcrumbs, { t, data, onSelectScope }, 'crumbs'),
      jsx(BrainLeaseRow, { data }, 'brain'),
      jsx(
        'div',
        {
          className: 'hsw-body',
          id: `hsw-tabpanel-${tab}`,
          role: 'tabpanel',
          'aria-labelledby': `hsw-tab-${tab}`,
          'aria-label': t('a11y.tabPanel', t(`tab.${tab}`)),
          tabIndex: 0,
          'data-hsw-tab': tab,
          'data-hsw-lazy-tab': tab,
          'data-hsw-lazy-mode': (LAZY_TAB_HYDRATION && LAZY_TAB_HYDRATION[tab]) || 'on-demand',
          'data-hsw-hydrated': 'true',
          children: jsx(SwarmSection, {
            id: `tab:${tab}`,
            label: t(`tab.${tab}`),
            resetKey: `${tab}|${Number(data.board_head_seq ?? data.head_seq ?? 0) || 0}`,
            onReload: onRefresh,
            t,
            children: body
          })
        },
        'body'
      ),
      jsx(OutboxTray, { t, ctx, viewer, scopeId, data, onMutate }, 'outbox-tray'),
      jsx(Foot, { t, data, telemetry, now: 0, lastSyncMs }, 'foot'),
      jsx(
        SwarmSection,
        { id: 'drawer:lightbox', label: '', resetKey: swarmShort, t, children: jsx(MediaLightbox, { t, ctx, viewer, fxMode }) },
        'lightbox'
      ),
      jsx(
        SwarmSection,
        { id: 'drawer:studio', label: '', resetKey: swarmShort, t, children: jsx(MascotStudioModal, { t, data, telemetry, onSelectMember: openMemberDrawer, fxMode }) },
        'studio'
      ),
      jsx(
        SwarmSection,
        {
          id: 'drawer:palette',
          label: t('palette.label'),
          resetKey: swarmShort,
          t,
          children: jsx(CommandPalette, {
            t,
            open: paletteOpen,
            data,
            dir,
            onClose: () => setPaletteOpen(false),
            onSelectTab: onTab,
            onSelectGraphMode: handleSelectGraphMode,
            onSelectMember: openMemberDrawer,
            onSelectWorkstream: openWorkstream,
            onToggleFx: handleToggleFx,
            onExportBundle: handleExportBundle,
            onOpenExplorer: () => setExplorerOpen(true),
            onInsertCommand: insertSwarmCommand
          })
        },
        'palette'
      ),
      jsx(
        SwarmSection,
        {
          id: 'drawer:explorer',
          label: panelCopy(dir).explorer,
          resetKey: swarmShort,
          t,
          children: jsx(CapabilityExplorer, {
            dir,
            open: explorerOpen,
            onClose: () => setExplorerOpen(false),
            onInsertCommand: insertSwarmCommand
          })
        },
        'explorer'
      ),
      pastOpen
        ? jsx(
            SwarmSection,
            {
              id: 'drawer:past',
              label: t('tab.past'),
              resetKey: `${swarmShort}|past`,
              t,
              children: jsx(PastSwarmsDrawer, {
                t,
                ctx,
                viewer,
                storedSession,
                onMutate,
                onClose: () => setPastOpen(false)
              })
            },
            'past'
          )
        : null
    ]
  })
})

/**
 * UX-07 — the surface is a FEED, not the observer. Snapshots, dedupe and emission live at the plugin
 * root (00-notify.js) and are keyed on `(root_swarm_id, transition, seq)`, so collapsing the panel,
 * switching scope or running two swarms at once can neither lose nor duplicate a notification.
 */
function useRootSwarmNotifications(ctx, data, t) {
  useEffect(() => {
    if (!data || data.ok !== true) return
    observeRootSwarmState(data, makeRootSwarmNotifyHooks(ctx, t))
  }, [ctx, data, t])
}

// ── surface ───────────────────────────────────────────────────────────────

function SwarmSurface({ ctx }) {
  const hostT = usePluginI18n(ID)
  // UX-08 + 28.21B — the cockpit container carries the direction, so Arabic flips the whole
  // surface even when the host shell keeps a LTR document. `localeState.toggleLocale` backs the
  // EN/ع button and persists the choice; the standalone shell can pin a locale via config.
  const localeState = useCockpitLocale(ctx)
  const dir = localeState.dir
  const locale = localeState.locale || 'en'
  const t = makeCockpitTranslator(hostT, locale, localeState.override)
  const standaloneCfg = useMemo(() => (typeof readStandaloneConfig === 'function' ? readStandaloneConfig() : {}), [])
  const composerSession = useComposerSession()
  const sessionId = composerSession.sessionId || standaloneCfg.sessionId || ''
  const storedSessionId = composerSession.storedSessionId || standaloneCfg.storedSessionId || ''
  const viewer = sessionId || ''
  const effStoredSession = storedSessionId || ''
  const uiKey = effStoredSession || viewer
  const ui = useValue($ui)
  const fxMode = useFxMode()
  const expanded = Boolean(uiKey && uiAt(ui, uiKey, 'expanded'))
  const rawTab = uiAt(ui, uiKey, 'tab')
  const tab = TABS.includes(rawTab) ? rawTab : 'overview'
  const rawScopeId = uiKey ? uiAt(ui, uiKey, 'scopeId') : undefined
  const scopeId = rawScopeId !== undefined ? String(rawScopeId || '') : standaloneCfg.scopeId || 'all'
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
      const stateKey = stateQueryKey(viewer, scopeId, effStoredSession)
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
      const stateKey = stateQueryKey(viewer, scopeId, effStoredSession)
      const teleKey = telemetryQueryKey(viewer, scopeId, effStoredSession)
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
      const memberKey = (memMatch && memMatch.session) || sid
      const cacheKey = laneCacheKey(viewer, memberKey, effScope, effStoredSession)
      const cached = txCacheByKey.get(cacheKey)
      const prevHead = Number((cached && cached.head) || 0)

      const mergedOk = tail.length > 0 && Boolean(cached && cached.ok)
      if (mergedOk) {
        const merged = mergeTranscriptData(cached, { ok: true, items: tail, head: newHead }, cacheKey, { isIncremental: true })
        if (SdkQueryClient && typeof SdkQueryClient.setQueryData === 'function') {
          SdkQueryClient.setQueryData(laneQueryKey(viewer, memberKey, effScope, effStoredSession), merged)
        }
      }
      const lastTailId = tail.length ? Number((tail[tail.length - 1] && tail[tail.length - 1].id) || 0) : 0
      const hasHiddenToolRow = newHead > lastTailId && tail.some(it => Array.isArray(it.tool_calls) && it.tool_calls.length > 0)
      const needsToolSync = !mergedOk ? newHead > prevHead : hasHiddenToolRow
      if (needsToolSync) {
        const notify = laneSyncListeners.get(memberKey) || laneSyncListeners.get(sid)
        if (notify) notify()
      }
    },
    [viewer, scopeId, effStoredSession]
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

  // Live settings reload (28.21B): `settings.changed` refetches this surface immediately.
  useEffect(() => {
    if (typeof subscribeSwarmSettingsChanged !== 'function') return undefined
    return subscribeSwarmSettingsChanged(() => {
      if (typeof refetchRef.current === 'function') refetchRef.current()
    })
  }, [])

  useRootSwarmNotifications(ctx, data, t)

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
    const noRoomErr =
      typeof isNoRoomError === 'function'
        ? isNoRoomError(query.error)
        : /no\s+(swarm\s+)?room|not\s+in\s+a\s+swarm|no\s+active\s+swarm|no\s+swarm\s+room\s+in\s+this\s+session/i.test(
            String((query.error && (query.error.message || query.error)) || '')
          )
    if (isNoRoomState(resolved) || noRoomErr) return null
    const failed = Boolean(query.isError) || Boolean(resolved && resolved.ok === false)
    return jsx(SwarmBandStandby, {
      t,
      dir,
      locale,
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
      dir,
      lang: locale,
      'data-hsw-dir': dir,
      'data-hsw-locale': locale,
      'data-swarm-surface': (data.root_swarm || data.swarm || {}).short || '',
      'data-mount-id': mountIdRef.current,
      'data-hsw-fx': fxMode === 'lite' ? 'lite' : 'full',
      'data-hsw-surface': surface,
      'data-hsw-density': expanded ? 'cockpit' : statusSurface ? 'status' : 'full',
      children: [
        expanded
          ? jsx(
              SwarmSection,
              {
                id: 'cockpit',
                label: t('v20.settingsTitle'),
                resetKey: `cockpit|${effStoredSession || viewer}|${scopeId}`,
                onReload: () => {
                  if (typeof refetchRef.current === 'function') refetchRef.current()
                },
                t,
                children: jsx(Panel, {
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
                  surface,
                  dir,
                  locale,
                  offline: Boolean(query.isError),
                  onToggleLocale: localeState.toggleLocale,
                  onRefresh: () => {
                    if (typeof refetchRef.current === 'function') refetchRef.current()
                  }
                })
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
      ? SdkQueryClient.getQueryData(stateQueryKey(viewer, 'all', storedSid)) ||
        SdkQueryClient.getQueryData(stateQueryKey(viewer, '', storedSid))
      : null
  const query = useQuery({
    queryKey: stateQueryKey(viewer, 'all', storedSid),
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


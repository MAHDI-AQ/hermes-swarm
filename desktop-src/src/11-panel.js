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
  const [viewTier, setViewTier] = useState('deliverables')
  const [filter, setFilter] = useState('all')
  const [query, setQuery] = useState('')
  const [openKey, setOpenKey] = useState('')
  const [locksExpanded, setLocksExpanded] = useState(false)
  const [imagesCap, setImagesCap] = useState(FILES_IMAGES_PAGE)
  const [listCap, setListCap] = useState(FILES_LIST_PAGE)

  useEffect(() => {
    setImagesCap(FILES_IMAGES_PAGE)
    setListCap(FILES_LIST_PAGE)
  }, [scopeId, viewTier, filter, query])

  const files = useMemo(() => normalizeFilesData(data), [data])
  const members = data.members || []
  const isAllView = (data.scopes_tree || []).length > 1
  const q = query.trim().toLowerCase()

  const tierPool = useMemo(
    () => (viewTier === 'internal' ? files.internalLogs : [...files.proofGallery, ...files.deliverables]),
    [viewTier, files.internalLogs, files.proofGallery, files.deliverables]
  )
  const tierImages = useMemo(() => tierPool.filter(isRasterImageAttachment), [tierPool])
  const tierNonImg = useMemo(() => tierPool.filter(it => !isRasterImageAttachment(it)), [tierPool])
  const tierChecks = useMemo(() => tierNonImg.filter(isCheckFileEntry), [tierNonImg])
  const tierNotes = useMemo(() => tierNonImg.filter(it => !isCheckFileEntry(it) && isNoteFileEntry(it)), [tierNonImg])
  const tierDiffs = useMemo(() => tierNonImg.filter(it => !isCheckFileEntry(it) && !isNoteFileEntry(it)), [tierNonImg])
  const delivTotal = files.proofGallery.length + files.deliverables.length

  useEffect(() => {
    const counts = {
      all: tierPool.length + (viewTier === 'deliverables' ? files.locks.length : 0),
      images: tierImages.length,
      diffs: tierDiffs.length,
      notes: tierNotes.length,
      checks: tierChecks.length
    }
    if (filter !== 'all' && (counts[filter] || 0) === 0) setFilter('all')
  }, [viewTier, filter, tierPool.length, files.locks.length, tierImages.length, tierDiffs.length, tierNotes.length, tierChecks.length])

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
    return tierImages.filter(matchesQuery)
  }, [tierImages, filter, q])

  const filteredList = useMemo(() => {
    const src =
      filter === 'images'
        ? []
        : filter === 'diffs'
          ? tierDiffs
          : filter === 'notes'
            ? tierNotes
            : filter === 'checks'
              ? tierChecks
              : [...tierDiffs, ...tierNotes, ...tierChecks]
    return src.filter(matchesQuery)
  }, [tierDiffs, tierNotes, tierChecks, filter, q])

  if (!files.all.length && !files.locks.length) {
    return jsx(PanelEmpty, {
      icon: 'file',
      title: t('files.empty'),
      description: t('files.emptyHint')
    })
  }

  const filterOptions = [
    { id: 'all', label: t('files.filterAll'), count: tierPool.length },
    { id: 'images', label: t('files.filterImages'), count: tierImages.length },
    { id: 'diffs', label: t('files.filterDiffs'), count: tierDiffs.length },
    { id: 'notes', label: t('files.filterNotes'), count: tierNotes.length },
    { id: 'checks', label: t('files.filterChecks'), count: tierChecks.length }
  ]

  const shownAny =
    filteredImages.length > 0 ||
    filteredList.length > 0 ||
    (viewTier === 'deliverables' && filter === 'all' && ((files.locks.length > 0 && !q) || (files.verdicts.length > 0 && !q)))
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
          className: 'hsw-files-tier-bar',
          role: 'tablist',
          'aria-label': (() => {
            const v = t('files.tierAria')
            return v && v !== 'files.tierAria' ? v : 'Artifact category'
          })(),
          children: [
            jsxs(
              'button',
              {
                type: 'button',
                role: 'tab',
                'data-files-tier': 'deliverables',
                'aria-selected': viewTier === 'deliverables',
                className: cn('hsw-files-tier-btn', viewTier === 'deliverables' && 'is-on'),
                onClick: () => {
                  setViewTier('deliverables')
                  setFilter('all')
                },
                children: [
                  jsx('span', { children: t('files.viewDeliverables') }, 'l'),
                  jsx('span', { className: 'hsw-mono hsw-dim', children: String(delivTotal) }, 'c')
                ]
              },
              'tier-deliv'
            ),
            files.internalLogs.length > 0
              ? jsxs(
                  'button',
                  {
                    type: 'button',
                    role: 'tab',
                    'data-files-tier': 'internal',
                    'aria-selected': viewTier === 'internal',
                    className: cn('hsw-files-tier-btn', viewTier === 'internal' && 'is-on'),
                    onClick: () => {
                      setViewTier('internal')
                      setFilter('all')
                    },
                    children: [
                      jsx('span', { children: t('files.viewInternal') }, 'l'),
                      jsx('span', { className: 'hsw-mono hsw-dim', children: String(files.internalLogs.length) }, 'c')
                    ]
                  },
                  'tier-int'
                )
              : null
          ]
        },
        'tier-bar'
      ),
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
                'aria-label': (() => {
                  const v = t('files.filterAria')
                  return v && v !== 'files.filterAria' ? v : 'Artifact type filter'
                })(),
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
            viewTier === 'internal'
              ? jsx('div', { className: 'hsw-files-internal-hint', children: t('files.internalLogsHint') }, 'int-hint')
              : null,
            viewTier === 'deliverables' && files.locks.length > 0 && filter === 'all' && !q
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
                              children: t('overview.plusMore', hiddenLocks)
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
                                children: t('overview.rev.showLess')
                              },
                              'lk-less'
                            )
                          : null
                    ]
                  },
                  'locks'
                )
              : null,
            viewTier === 'deliverables' && files.verdicts.length > 0 && filter === 'all' && !q
              ? jsxs(
                  'section',
                  {
                    className: 'hsw-section hsw-files-verdicts',
                    children: [
                      jsx('div', { className: 'hsw-section-label', children: t('files.verdictsTitle') }, 'vlbl'),
                      ...files.verdicts.slice(0, 8).map((vd, idx) => {
                        const isSelf = Boolean((vd.meta && vd.meta.self_verdict) || vd.self_verdict)
                        const exactV = String((vd.meta && vd.meta.verdict) || vd.verdict || vd.outcome || '').trim().toUpperCase()
                        const isPass = !isSelf && exactV === 'PASS'
                        const isFail = exactV === 'FAIL'
                        const vProd = cleanHandle(vd.producer_label || '')
                        return jsxs(
                          'div',
                          {
                            className: 'hsw-files-verdict-row',
                            children: [
                              jsx('span', { className: cn('hsw-chip hsw-mono', isPass && 'hsw-pill-ok', isFail && 'is-kind-fail'), children: isPass ? t('v20.rubricPass') : isFail ? t('v20.rubricFail') : isSelf && exactV === 'PASS' ? `${t('v20.rubricPass')} (self-check)` : vd.friendly_kind || t('files.typeCheck') }, 'st'),
                              vProd ? jsx('span', { className: 'hsw-mono hsw-muted', children: jsx('bdi', { dir: 'ltr', children: `@${vProd}` }) }, 'pr') : null,
                              vd.step_id ? jsx('span', { className: 'hsw-mono hsw-dim', children: jsx('bdi', { dir: 'ltr', children: `#${vd.step_id}` }) }, 'sid') : null,
                              vd.body ? jsx('span', { className: 'hsw-dim hsw-ellipsis', children: cleanUiText(String(vd.body)).slice(0, 140) }, 'bd') : null
                            ]
                          },
                          `vd-${vd.id || idx}`
                        )
                      }),
                      files.verdicts.length > 8
                        ? jsx('div', { className: 'hsw-dim hsw-mono', children: `+${files.verdicts.length - 8}` }, 'v-more')
                        : null
                    ]
                  },
                  'verdicts-sec'
                )
              : null,
            filteredImages.length > 0
              ? jsxs(
                  'section',
                  {
                    className: 'hsw-section',
                    children: [
                      jsx('div', { className: 'hsw-section-label', children: viewTier === 'deliverables' ? t('files.proofGallery') : t('files.filterImages') }, 'lbl'),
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
                                  children: t('overview.showMore', Math.min(FILES_IMAGES_PAGE, hiddenImages))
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
                      viewTier === 'deliverables' && filter === 'all'
                        ? jsx('div', { className: 'hsw-section-label', children: t('files.deliverablesTitle') }, 'dlbl')
                        : null,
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
                                    ? jsx('span', {
                                        className: 'hsw-chip',
                                        title: `${t('files.locksTitle', 1)} · @${cleanHandle(item.lock_holder)}`,
                                        children: `🔒 @${cleanHandle(item.lock_holder)}`
                                      }, 'lk')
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
                  title: q || filter !== 'all' ? t('files.noMatch') : t('files.emptyDeliverables'),
                  description: q || filter !== 'all' ? t('files.emptyHint') : t('files.emptyDeliverablesHint')
                }, 'nomatch')
              : null
          ]
        },
        'scroll'
      )
    ]
  })
})

const _useModalFocusTrap = (open, dialogRef, onClose) => {
  useModalFocusTrap(dialogRef, open, onClose)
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
  const onTrapTab = _useModalFocusTrap(open, dialogRef, onClose)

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
    for (const ws of deriveWorkstreamsFallback(d, t)) {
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
        section: `${copy.sectionRecipes} · ${(copy.intents && copy.intents[recipe.intentId]) || recipe.intentTitle}`,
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
  const onTrapTab = _useModalFocusTrap(open, dialogRef, onClose)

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
                  children: (copy.intents && copy.intents[it.id]) || it.title
                }, it.id)
              )
            ] }, 'intents'),
            ...visible.flatMap(it => [
              jsx('div', { className: 'hsw-palette-sec', children: (copy.intents && copy.intents[it.id]) || it.title }, `sec:${it.id}`),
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
  const [controlBusy, setControlBusy] = useState(false)
  const [controlError, setControlError] = useState('')
  const handleControl = useCallback(async (action, extra = null) => {
    if (!ctx || typeof ctx.rest !== 'function') return
    setControlBusy(true)
    setControlError('')
    try {
      const runId = data && data.run ? String(data.run.id || data.run.run_id || '') : ''
      const res = await controlSwarmRun(ctx, action, { runId, sessionId: storedSession, extra })
      if (!res || res.ok !== true) setControlError((res && res.error) || 'Control action failed')
      if (typeof onRefresh === 'function') onRefresh()
    } finally {
      setControlBusy(false)
    }
  }, [ctx, data, storedSession, onRefresh])
  const [hydratedCount, setHydratedCount] = useState(() => (typeof hydratedTabCount === 'function' ? hydratedTabCount() : 1))
  const [graphLaunch, setGraphLaunch] = useState({ mode: 'hive', nonce: 0 })
  const [lastSyncMs, setLastSyncMs] = useState(0)
  const { mountId } = useContext(PaneContext)
  const fxMode = useFxMode()
  const interactionMode = resolveInteractionMode(data)
  const ref = useRef(null)
  const dragRef = useRef(null)
  const dragCleanupRef = useRef(null)

  useEffect(() => () => {
    if (dragCleanupRef.current) {
      dragCleanupRef.current()
      dragCleanupRef.current = null
    }
  }, [])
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
      if (dragCleanupRef.current) {
        dragCleanupRef.current()
        dragCleanupRef.current = null
      }
      const startY = event.clientY
      const startH = ref.current ? ref.current.getBoundingClientRect().height : Number(height) || DEFAULT_H
      dragRef.current = { startY, startH }
      const move = e => {
        if (!dragRef.current) return
        const delta = dragRef.current.startY - e.clientY
        const next = Math.max(MIN_H, Math.min(window.innerHeight * MAX_FRACTION, dragRef.current.startH + delta))
        if (uiKey) setHeight(uiKey, Math.round(next))
      }
      const cleanup = () => {
        window.removeEventListener('pointermove', move)
        window.removeEventListener('pointerup', up)
        window.removeEventListener('pointercancel', up)
        dragCleanupRef.current = null
        dragRef.current = null
      }
      const up = () => cleanup()
      dragCleanupRef.current = cleanup
      window.addEventListener('pointermove', move)
      window.addEventListener('pointerup', up)
      window.addEventListener('pointercancel', up)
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
                  onSelect: id => setPastSwarm(uiKey, id),
                  onOpenForked: fid => {
                    if (fid && typeof onSelectScope === 'function') onSelectScope(fid)
                    if (typeof onMutate === 'function') onMutate()
                    onTab('overview')
                  }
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
  const gamification = useValue($gamification)
  const gamifyEval = useMemo(() => applySwarmSnapshotToGamification(gamification, data), [gamification, data])
  useEffect(() => {
    if (!gamifyEval.changed) return
    $gamification.set(gamifyEval.nextProfile)
  }, [gamifyEval])
  const displayMode = normalizeDisplayMode(ui && ui.displayMode)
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
          onSetPlacement: next =>
            typeof setPlacementViaController === 'function'
              ? setPlacementViaController(next, ctx, { persist: true, syncGateway: true })
              : setUiPlacement(next, { persist: true, storage: ctx && ctx.storage ? ctx.storage : null }),
          dir,
          locale,
          onToggleLocale
        },
        'head'
      ),
      jsx(Breadcrumbs, { t, data, onSelectScope }, 'crumbs'),
      jsx(
        CircuitBreakerBanner,
        {
          circuitBreaker:
            data && data.circuit_breaker
              ? {
                  tripped: Boolean(data.circuit_breaker.tripped),
                  category: data.circuit_breaker.category || '',
                  reason: data.circuit_breaker.reason || '',
                  retryAfterS: Number(data.circuit_breaker.retry_after_s) || 0
                }
              : null,
          onControl: handleControl,
          busy: controlBusy,
          controlError,
          t
        },
        'breaker-banner'
      ),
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
      jsx(Foot, { t, data, telemetry, now: 0, lastSyncMs }, 'foot'),
      jsx(
        GamificationHud,
        { state: data, profile: gamifyEval.nextProfile, displayMode, recentDeltas: gamifyEval.deltas, t },
        'gamification'
      ),
      jsx(ScalingTopologyBadge, { scaling: data.scaling, t }, 'scaling-badge'),
      jsx(WorkspaceModeBadge, { workspace: data.workspace, t }, 'workspace-badge'),
      jsx(CacheEfficiencyIndicator, { telemetry: telemetry || data.telemetry, t }, 'cache-badge'),
      jsx(WaveGanttChart, { workers: data.members || [], displayMode }, 'wave-gantt'),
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
                onClose: () => setPastOpen(false),
                onOpenForked: fid => {
                  setPastOpen(false)
                  if (fid && typeof onSelectScope === 'function') onSelectScope(fid)
                  if (typeof onMutate === 'function') onMutate()
                  onTab('overview')
                }
              })
            },
            'past'
          )
        : null,
      jsx(
        SwarmSection,
        {
          id: 'drawer:history',
          label: t('panel.historyShow'),
          resetKey: `${swarmShort}|history`,
          t,
          children: jsx(HistoryAndArtifactDrawer, {
            t,
            dir,
            ctx,
            sessionKey: storedSession,
            state: data,
            onControl: handleControl,
            busy: controlBusy
          })
        },
        'history-drawer'
      )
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
  // The cockpit container carries the direction so Arabic flips the whole surface
  // even when the host shell keeps an LTR document.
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

  const s = useCockpitSessionData({ ctx, viewer, storedSessionId: effStoredSession, uiKey, expanded })
  const { scopeId, height, events, query, data, tele, paneCtxValue, mountIdRef, refetchRef } = s

  const onToggle = useCallback(() => {
    if (!uiKey) return
    setExpanded(uiKey, !expanded)
  }, [uiKey, expanded])

  const onClose = useCallback(() => {
    if (!uiKey) return
    setExpanded(uiKey, false)
  }, [uiKey])

  useEffect(() => retainFxLayer(), [])

  // Live settings reload: `settings.changed` refetches this surface immediately.
  useEffect(() => {
    if (typeof subscribeSwarmSettingsChanged !== 'function') return undefined
    return subscribeSwarmSettingsChanged(() => {
      if (typeof refetchRef.current === 'function') refetchRef.current()
    })
  }, [refetchRef])

  useRootSwarmNotifications(ctx, data, t)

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
                children: jsx(
                  Panel,
                  buildPanelProps(s, {
                    t,
                    ctx,
                    viewer,
                    storedSessionId: effStoredSession,
                    uiKey,
                    height,
                    surface,
                    dir,
                    locale,
                    localeState,
                    onClose
                  })
                )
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
  if (entry.epoch > 0) parts.push(`R${entry.epoch}`)
  if (entry.cachePct > 0) {
    const cLbl = t('statusBar.cachePct', entry.cachePct)
    parts.push(cLbl && cLbl !== 'statusBar.cachePct' ? cLbl : `${entry.cachePct}% cache`)
  }
  const entryRunStatus = String(entry.runStatus || '').toLowerCase()
  const isEntryPaused = Boolean(
    entry.paused ||
      entryRunStatus === 'paused' ||
      entryRunStatus === 'stopped' ||
      entryRunStatus === 'cancelled' ||
      entryRunStatus === 'closed'
  )
  const titleLabel = t('band.title')
  const swarmLabel = titleLabel && titleLabel !== 'band.title' ? titleLabel : 'Swarm'

  return jsxs('button', {
    type: 'button',
    className: 'hsw-sb-pill hsw-mono',
    'data-hsw-state': isEntryPaused ? 'paused' : 'live',
    title: t('cmd.toggle'),
    onClick: () => key && setExpanded(key, !$ui.get().expanded[key]),
    children: [
      jsx('span', { className: cn(isEntryPaused ? 'hsw-live-dot is-paused' : 'hsw-dot-pulse'), 'aria-hidden': 'true' }, 'd'),
      jsx('span', { children: `${swarmLabel} · ${parts.join(' · ')}` }, 'txt')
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
    staleTime: 3000,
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


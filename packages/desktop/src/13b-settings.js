// ── Settings ▸ Plugins page (UX-10) ───────────────────────────────────────

/**
 * The five engine keys that actually change how a swarm launches, in launch order. Everything else
 * the manifest declares lands in the collapsed Advanced section, generated from the live schema.
 */
export const SWARM_QUICK_SETTING_KEYS = ['activation_mode', 'profile', 'max_concurrent_children', 'max_cost_usd_default', 'notify_on_complete']

/**
 * Offline mirror of `packages/plugin/plugin.yaml` for exactly the five quick keys, so the page still
 * renders a truthful control (with its real choices + default) before the gateway answers.
 * `packages/desktop/tests/wave4c.test.mjs` compares every entry against plugin.yaml, so this can
 * never silently drift from the manifest.
 */
export const SWARM_QUICK_SETTING_FALLBACK = {
  activation_mode: {
    choices: ['dynamic', 'explicit', 'slash_only', 'off'],
    default: 'dynamic',
    description: 'How swarm mode arms for a session (dynamic matches explicit launch requests, explicit requires tool/command, slash_only requires /swarm, off disables swarm activation).',
    label: 'Activation Mode',
    type: 'enum'
  },
  max_concurrent_children: {
    default: 16,
    description: 'Leaf-only concurrent worker semaphore (0 = unlimited); coordinator and @lead wakes never wait for leaf slots.',
    label: 'Max Concurrent Workers',
    min: 0,
    type: 'number'
  },
  max_cost_usd_default: {
    default: 0,
    description: 'Default USD spend cap for autonomous campaigns (0 = unlimited).',
    label: 'Default Campaign Cost Cap (USD)',
    min: 0,
    type: 'number'
  },
  notify_on_complete: {
    default: true,
    description: 'Send OS notifications when a swarm or campaign completes, converges, or pauses.',
    label: 'Notify on Completion',
    type: 'boolean'
  },
  profile: {
    choices: ['auto', 'P3', 'P5', 'P7', 'P9', 'P12', 'P16', 'P24', 'P32', 'P48', 'P64', 'P128'],
    default: 'P5',
    description:
      'Default team shape and governance preset (auto sizes the team from the goal at launch; P3 Pocket, P5 Squad, P7 Team, P9 Program, P12 Studio, P16 Crew, P24 Division, P32 Enterprise, P48 Federation, P64 Corporation, P128 Portfolio). A preset, not a role cap.',
    label: 'Team Profile',
    type: 'enum'
  }
}

const SWARM_SETTINGS_CACHE_KEY = 'settings.schema.v2'

const SWARM_SETTING_TYPES = new Set(['boolean', 'enum', 'json', 'number', 'secret', 'string'])

/** One raw `config_schema` entry (or bundled fallback) in the shape the page renders. */
export function normalizeSwarmSettingField(raw, key) {
  const src = raw && typeof raw === 'object' ? raw : {}
  const name = String(src.key || key || '').trim()
  if (!name) return null
  const declared = String(src.type || '').toLowerCase()
  const choices = Array.isArray(src.choices) ? src.choices.map(c => String(c)) : []
  const type = src.secret === true || declared === 'secret' ? 'secret' : SWARM_SETTING_TYPES.has(declared) ? declared : choices.length ? 'enum' : 'string'
  const field = {
    choices: choices.length ? choices : type === 'boolean' ? ['true', 'false'] : [],
    description: String(src.description || '').trim(),
    key: name,
    label: String(src.label || src.title || name).trim(),
    type,
    value: src.value !== undefined ? src.value : src.default
  }
  if (Number.isFinite(Number(src.min)) && src.min !== undefined && src.min !== null && src.min !== '') field.min = Number(src.min)
  if (Number.isFinite(Number(src.max)) && src.max !== undefined && src.max !== null && src.max !== '') field.max = Number(src.max)
  return field
}

function normalizeSwarmSettingsSchema(rawFields) {
  if (!Array.isArray(rawFields)) return []
  const out = []
  const seen = new Set()
  for (const raw of rawFields) {
    const field = normalizeSwarmSettingField(raw, raw && raw.key)
    if (!field || seen.has(field.key)) continue
    seen.add(field.key)
    out.push(field)
  }
  return out
}

/** Quick fields first (manifest order preserved), each falling back to the bundled mirror. */
export function resolveSwarmSettingsFields(rawFields) {
  const live = normalizeSwarmSettingsSchema(rawFields)
  const byKey = new Map(live.map(f => [f.key, f]))
  const quick = SWARM_QUICK_SETTING_KEYS.map(key => {
    const hit = byKey.get(key)
    if (hit) return hit
    const fallback = normalizeSwarmSettingField(SWARM_QUICK_SETTING_FALLBACK[key], key)
    return fallback || null
  }).filter(Boolean)
  const quickKeys = new Set(quick.map(f => f.key))
  const advanced = live.filter(f => !quickKeys.has(f.key))
  return { advanced, quick }
}

/** Text → wire value; `error` is the field's validation message. */
export function coerceSwarmSettingValue(field, raw) {
  if (!field) return { error: 'unknown field', ok: false }
  const text = raw === undefined || raw === null ? '' : String(raw)
  if (field.type === 'boolean') {
    const on = text === true || text === 'true' || text === 'on' || text === '1'
    return { ok: true, value: on }
  }
  if (field.type === 'number') {
    if (!text.trim()) return { error: 'expected a number', ok: false }
    const n = Number(text)
    if (!Number.isFinite(n)) return { error: 'expected a number', ok: false }
    if (field.min !== undefined && n < field.min) return { error: `must be ≥ ${field.min}`, ok: false }
    if (field.max !== undefined && n > field.max) return { error: `must be ≤ ${field.max}`, ok: false }
    return { ok: true, value: n }
  }
  if (field.type === 'enum') {
    if (field.choices.length && !field.choices.includes(text)) return { error: `not one of ${field.choices.join(', ')}`, ok: false }
    return { ok: true, value: text }
  }
  if (field.type === 'json') {
    try {
      const parsed = JSON.parse(text || 'null')
      if (parsed === null || typeof parsed !== 'object') return { error: 'expected a JSON object or list', ok: false }
      return { ok: true, value: parsed }
    } catch (err) {
      return { error: String((err && err.message) || 'invalid JSON'), ok: false }
    }
  }
  return { ok: true, value: text }
}

/** Draft text for one field (a half-typed number must not fight the input). */
function swarmSettingDraftValue(field) {
  const v = field ? field.value : undefined
  if (v === undefined || v === null) return ''
  if (field.type === 'json') return JSON.stringify(v, null, 2)
  if (field.type === 'boolean') return v === true || v === 'true' ? 'true' : 'false'
  return String(v)
}

/** Parse a whole draft into `{ values, errors }` (only fields present in the draft are sent). */
function swarmSettingsValuesFromDraft(fields, draft) {
  const values = {}
  const errors = []
  for (const field of Array.isArray(fields) ? fields : []) {
    if (!draft || draft[field.key] === undefined) continue
    const out = coerceSwarmSettingValue(field, draft[field.key])
    if (out.ok) values[field.key] = out.value
    else errors.push({ error: out.error, key: field.key, label: field.label })
  }
  return { errors, values }
}

/** `plugins.manage` is the backend door Desktop's own schema form uses. */
async function requestSwarmPluginSettings(params) {
  if (!host || typeof host.request !== 'function') return { error: 'gateway_unavailable', ok: false }
  try {
    const res = await host.request('plugins.manage', params)
    return { ok: true, res }
  } catch (err) {
    return { error: String((err && err.message) || err || 'request failed'), ok: false }
  }
}

const swarmPluginRowOf = res => {
  const rows = Array.isArray(res) ? res : res && Array.isArray(res.plugins) ? res.plugins : res && Array.isArray(res.items) ? res.items : []
  return rows.find(row => row && (row.key === ID || row.name === ID || row.package === ID)) || null
}

async function fetchSwarmSettingsFields() {
  const out = await requestSwarmPluginSettings({ action: 'list' })
  if (!out.ok) return out
  const row = swarmPluginRowOf(out.res)
  return { fields: normalizeSwarmSettingsSchema(row && row.settings_schema), ok: true }
}

async function saveSwarmSettingsValues(values) {
  return requestSwarmPluginSettings({ action: 'settings', key: ID, values })
}

/** One control per schema type. Never a native <select> (the bundle gate forbids it). */
function SwarmSettingControl({ t, field, raw, onChange, idPrefix }) {
  const id = `${idPrefix}-${field.key}`
  const label = field.label || field.key
  if (field.type === 'enum' && field.choices.length) {
    return jsx('div', {
      className: 'hsw-settings-choices',
      role: 'group',
      'aria-label': label,
      'data-hsw-setting': field.key,
      children: field.choices.map(choice =>
        jsx(
          'button',
          {
            type: 'button',
            id: `${id}-${choice}`,
            className: cn('hsw-settings-pill', String(raw) === choice && 'is-on'),
            'aria-pressed': String(raw) === choice,
            onClick: () => onChange(choice),
            children: choice
          },
          choice
        )
      )
    })
  }
  if (field.type === 'boolean') {
    const on = raw === true || raw === 'true' || raw === 'on'
    return jsx('button', {
      type: 'button',
      id,
      className: cn('hsw-settings-toggle', on && 'is-on'),
      'aria-pressed': on,
      'data-hsw-setting': field.key,
      onClick: () => onChange(on ? 'false' : 'true'),
      children: on ? (typeof t === 'function' ? t('settings.on') : 'On') : typeof t === 'function' ? t('settings.off') : 'Off'
    })
  }
  if (field.type === 'json') {
    return jsx('textarea', {
      id,
      className: 'hsw-settings-input hsw-settings-textarea hsw-mono',
      'aria-label': label,
      'data-hsw-setting': field.key,
      rows: 3,
      value: String(raw ?? ''),
      onChange: ev => onChange(ev.target.value)
    })
  }
  if (field.type === 'secret') {
    return jsx('input', {
      id,
      className: 'hsw-settings-input',
      'aria-label': label,
      'data-hsw-setting': field.key,
      disabled: true,
      placeholder: typeof t === 'function' ? t('settings.secretHint') : 'Stored as a credential — edit it in Capabilities',
      value: ''
    })
  }
  return jsx('input', {
    id,
    className: 'hsw-settings-input hsw-mono',
    'aria-label': label,
    'data-hsw-setting': field.key,
    inputMode: field.type === 'number' ? 'decimal' : undefined,
    min: field.type === 'number' && field.min !== undefined ? field.min : undefined,
    max: field.type === 'number' && field.max !== undefined ? field.max : undefined,
    step: field.type === 'number' ? 'any' : undefined,
    type: 'text',
    value: String(raw ?? ''),
    onChange: ev => onChange(ev.target.value)
  })
}

function SwarmSettingRow({ t, field, raw, onChange, idPrefix }) {
  // Enum choices render one button each; the label points at its first choice so screen readers
  // land on a real element instead of a dangling id.
  const labelFor = field.type === 'enum' && field.choices.length ? `${idPrefix}-${field.key}-${field.choices[0]}` : `${idPrefix}-${field.key}`
  return jsxs('div', {
    className: 'hsw-settings-row',
    'data-hsw-setting-row': field.key,
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-settings-row-label',
          children: [
            jsx('label', { htmlFor: labelFor, className: 'hsw-settings-label', children: field.label || field.key }, 'lb'),
            field.description ? jsx('div', { className: 'hsw-settings-desc hsw-dim', children: field.description }, 'ds') : null
          ]
        },
        'lbl'
      ),
      jsx('div', { className: 'hsw-settings-row-control', children: jsx(SwarmSettingControl, { idPrefix, field, raw, onChange, t }) }, 'ctl')
    ]
  })
}

/** Settings ▸ Plugins ▸ Hermes Swarm. */
export function SwarmSettingsPage({ ctx }) {
  const t = usePluginI18n(ID)
  const cached = useMemo(() => {
    try {
      const raw = ctx && ctx.storage && typeof ctx.storage.get === 'function' ? ctx.storage.get(SWARM_SETTINGS_CACHE_KEY, null) : null
      return normalizeSwarmSettingsSchema(raw)
    } catch {
      return []
    }
  }, [ctx])
  const [fields, setFields] = useState(cached)
  const [schemaStatus, setSchemaStatus] = useState(cached.length ? 'live' : 'pending')
  const [draft, setDraft] = useState({})
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const [status, setStatus] = useState({ kind: 'idle', text: '' })

  const groups = useMemo(() => resolveSwarmSettingsFields(fields.length ? fields : null), [fields])
  const allFields = useMemo(() => [...groups.quick, ...groups.advanced], [groups])

  useEffect(() => {
    let live = true
    const current = fields.length ? fields : null
    if (!current) {
      setDraft(prev => {
        if (Object.keys(prev).length) return prev
        const next = {}
        for (const field of resolveSwarmSettingsFields(null).quick) next[field.key] = swarmSettingDraftValue(field)
        return next
      })
    }
    ;(async () => {
      const res = await fetchSwarmSettingsFields()
      if (!live) return
      if (!res.ok) {
        setSchemaStatus('offline')
        return
      }
      if (Array.isArray(res.fields) && res.fields.length) {
        setFields(res.fields)
        setSchemaStatus('live')
        try {
          if (ctx && ctx.storage && typeof ctx.storage.set === 'function') ctx.storage.set(SWARM_SETTINGS_CACHE_KEY, res.fields)
        } catch {
          /* cache is an optimisation only */
        }
        return
      }
      setSchemaStatus('empty')
    })()
    return () => {
      live = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ctx])

  const draftFor = field => (draft[field.key] !== undefined ? draft[field.key] : swarmSettingDraftValue(field))
  const dirtyKeys = allFields.filter(field => draft[field.key] !== undefined && draft[field.key] !== swarmSettingDraftValue(field)).map(f => f.key)

  const onSave = useCallback(async () => {
    const { values, errors } = swarmSettingsValuesFromDraft(allFields, draft)
    if (errors.length) {
      const first = errors[0]
      setStatus({ kind: 'error', text: `${first.label}: ${first.error}` })
      return
    }
    if (!Object.keys(values).length) {
      setStatus({ kind: 'idle', text: '' })
      return
    }
    setStatus({ kind: 'saving', text: t('settings.saving') })
    const out = await saveSwarmSettingsValues(values)
    if (!out.ok) {
      setStatus({ kind: 'error', text: t('settings.saveFailed', out.error || 'gateway_unavailable') })
      return
    }
    setFields(prev => prev.map(field => (values[field.key] !== undefined ? { ...field, value: values[field.key] } : field)))
    setDraft({})
    setStatus({ kind: 'saved', text: t('settings.saved') })
  }, [allFields, draft, t])

  const onReset = useCallback(() => {
    setDraft({})
    setStatus({ kind: 'idle', text: '' })
  }, [])

  const advancedCount = groups.advanced.length
  const notice = schemaStatus === 'offline' ? t('settings.offline') : schemaStatus === 'pending' ? t('settings.loading') : ''

  return jsxs('div', {
    className: 'hsw-section hsw-settings',
    'data-hsw-settings': 'root',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-settings-head',
          children: [
            jsx('div', { className: 'hsw-settings-title', children: t('v20.settingsTitle') }, 'ti'),
            jsx('div', { className: 'hsw-dim hsw-settings-version', children: t('v20.settingsDesc', resolvePluginVersion()) }, 'vd')
          ]
        },
        'head'
      ),
      notice
        ? jsx('div', { className: 'hsw-settings-notice', role: 'status', 'data-hsw-settings-notice': schemaStatus, children: notice }, 'notice')
        : null,
      jsxs(
        'section',
        {
          className: 'hsw-settings-group',
          'aria-labelledby': 'hsw-settings-quick',
          children: [
            jsx('h3', { id: 'hsw-settings-quick', className: 'hsw-section-label', children: t('settings.quickTitle') }, 'h'),
            jsx('div', { className: 'hsw-dim hsw-settings-hint', children: t('settings.quickHint') }, 'hint'),
            ...groups.quick.map(field =>
              jsx(
                SwarmSettingRow,
                {
                  field,
                  idPrefix: 'hsw-quick',
                  onChange: value => setDraft(prev => ({ ...prev, [field.key]: value })),
                  raw: draftFor(field),
                  t
                },
                field.key
              )
            )
          ]
        },
        'quick'
      ),
      jsxs(
        'section',
        {
          className: 'hsw-settings-group',
          'aria-labelledby': 'hsw-settings-advanced',
          children: [
            jsxs(
              'button',
              {
                type: 'button',
                id: 'hsw-settings-advanced',
                className: 'hsw-settings-advanced-toggle',
                'aria-expanded': advancedOpen,
                'data-hsw-settings-advanced-toggle': advancedOpen ? 'open' : 'closed',
                onClick: () => setAdvancedOpen(v => !v),
                children: [
                  jsx('span', { 'aria-hidden': 'true', className: 'hsw-settings-caret', children: advancedOpen ? '▾' : '▸' }, 'c'),
                  jsx('span', { children: t('settings.advancedTitle') }, 'lbl'),
                  jsx('span', { className: 'hsw-mono hsw-dim', children: t('settings.advancedCount', advancedCount) }, 'n')
                ]
              },
              'toggle'
            ),
            advancedOpen
              ? jsxs(
                  'div',
                  { className: 'hsw-settings-advanced', children: [
                    jsx('div', { className: 'hsw-dim hsw-settings-hint', children: t('settings.advancedHint') }, 'hint'),
                    advancedCount
                      ? jsx('div', {
                          className: 'hsw-settings-advanced-list',
                          children: groups.advanced.map(field =>
                            jsx(
                              SwarmSettingRow,
                              {
                                field,
                                idPrefix: 'hsw-adv',
                                onChange: value => setDraft(prev => ({ ...prev, [field.key]: value })),
                                raw: draftFor(field),
                                t
                              },
                              field.key
                            )
                          )
                        }, 'list')
                      : jsx('div', { className: 'hsw-dim hsw-settings-hint', children: t('settings.noAdvanced') }, 'none')
                  ] },
                  'body'
                )
              : null
          ]
        },
        'advanced'
      ),
      jsxs(
        'div',
        {
          className: 'hsw-settings-foot',
          children: [
            status.text
              ? jsx('span', {
                  className: cn('hsw-settings-status', status.kind === 'error' && 'is-error', status.kind === 'saved' && 'is-saved'),
                  role: status.kind === 'error' ? 'alert' : 'status',
                  'data-hsw-settings-status': status.kind,
                  children: status.text
                }, 'st')
              : jsx('span', { className: 'hsw-spacer' }, 'sp'),
            jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-settings-btn',
                disabled: !dirtyKeys.length || status.kind === 'saving',
                onClick: onReset,
                children: t('settings.reset')
              },
              'reset'
            ),
            jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-settings-btn is-primary',
                'data-hsw-settings-save': dirtyKeys.length ? 'dirty' : 'clean',
                disabled: !dirtyKeys.length || status.kind === 'saving',
                onClick: onSave,
                children: status.kind === 'saving' ? t('settings.saving') : t('settings.save')
              },
              'save'
            )
          ]
        },
        'foot'
      )
    ]
  })
}

// ── Settings ▸ Plugins page (UX-10) ───────────────────────────────────────

/**
 * The five engine keys that actually change how a swarm launches, in launch order. Everything else
 * the manifest declares lands in the collapsed Advanced section, generated from the live schema.
 */
export const SWARM_QUICK_SETTING_KEYS = ['activation_mode', 'profile', 'max_concurrent_children', 'max_cost_usd_default', 'notify_on_complete']

/**
 * Offline mirror of root `plugin.yaml` for exactly the five quick keys, so the page still
 * renders a truthful control (with its real choices + default) before the gateway answers.
 * `desktop-src/tests/wave4c.test.mjs` compares every entry against plugin.yaml, so this can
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

export const DELEGATION_CONFIG_COMMAND = 'hermes delegation config'

const SWARM_DELEGATION_VIEW_EMPTY = () => ({
  activeBackend: 'default',
  defaultProfile: '',
  defaultRoute: '',
  profiles: [],
  routes: [],
  source: 'unavailable'
})

function delegationBackendBlocksOf(raw) {
  if (!raw || typeof raw !== 'object') return { backend: '', blocks: {} }
  const section = raw.delegation && typeof raw.delegation === 'object' ? raw.delegation : raw
  if (section.backends && typeof section.backends === 'object') {
    return { backend: String(section.backend || raw.active_backend || ''), blocks: section.backends }
  }
  if (raw.model_map || raw.profile_routes || raw.active_backend) {
    return { backend: String(raw.active_backend || raw.backend || ''), blocks: raw }
  }
  return { backend: String(section.backend || ''), blocks: section }
}

/**
 * Read-only projection of `delegation.backends.{model_map,profile_routes}`. Secret values
 * (`api_key`, tokens) are never copied into the UI model; only a `hasKey` boolean survives.
 */
export function normalizeDelegationRoutes(raw) {
  const { backend, blocks } = delegationBackendBlocksOf(raw)
  const modelMap = blocks && blocks.model_map && typeof blocks.model_map === 'object' ? blocks.model_map : {}
  const profileRoutes = blocks && blocks.profile_routes && typeof blocks.profile_routes === 'object' ? blocks.profile_routes : {}
  const rawOptions = Array.isArray(modelMap.options) ? modelMap.options : []
  const routes = rawOptions
    .filter(entry => entry && typeof entry === 'object' && String(entry.name || '').trim())
    .map(entry => ({
      description: String(entry.description || ''),
      hasKey: Boolean(entry.api_key || entry.has_api_key),
      model: String(entry.model || ''),
      name: String(entry.name).trim(),
      provider: String(entry.provider || ''),
      reasoningEffort: String(entry.reasoning_effort || ''),
      serviceTier: String(entry.service_tier || '')
    }))
  const rawProfiles = Array.isArray(profileRoutes.profiles) ? profileRoutes.profiles : []
  const profiles = rawProfiles
    .filter(entry => entry && typeof entry === 'object' && String(entry.name || entry.profile || '').trim())
    .map(entry => ({
      description: String(entry.description || ''),
      name: String(entry.name || entry.profile).trim()
    }))
  return {
    activeBackend: String(backend || 'default').trim() || 'default',
    defaultProfile: String(profileRoutes.default || '').trim(),
    defaultRoute: String(modelMap.default || '').trim(),
    profiles,
    routes
  }
}

async function fetchDelegationRoutes() {
  if (!host || typeof host.request !== 'function') return { ...SWARM_DELEGATION_VIEW_EMPTY(), ok: false }
  try {
    const res = await host.request('plugin.hermes-swarm.delegation_routes', {})
    const raw = res && (res.snapshot || res)
    const parsed = normalizeDelegationRoutes(raw)
    if (parsed.routes.length || parsed.profiles.length) {
      return { ...parsed, ok: true, source: 'plugin.rpc' }
    }
  } catch {
    /* older host or stopped backend: try the settings/list door below */
  }
  try {
    const res = await host.request('plugins.manage', { action: 'list' })
    const row = swarmPluginRowOf(res)
    const raw = row && (row.delegation_routes || row.advanced_delegation || (row.settings && row.settings.delegation) || null)
    if (raw) return { ...normalizeDelegationRoutes(raw), ok: true, source: 'plugins.manage' }
  } catch {
    /* fall through to config.get */
  }
  try {
    const res = await host.request('config.get', { key: 'full' })
    const raw = res && (res.config || res)
    const parsed = normalizeDelegationRoutes(raw)
    if (parsed.routes.length || parsed.profiles.length) {
      return { ...parsed, ok: true, source: 'config.get' }
    }
  } catch {
    /* the gateway may not expose delegation config through config.get */
  }
  return { ...SWARM_DELEGATION_VIEW_EMPTY(), ok: false, source: 'unavailable' }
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

function localizeSettingField(t, field) {
  if (!field || typeof t !== 'function') return field
  const lk = `settings.fields.${field.key}.label`
  const dk = `settings.fields.${field.key}.desc`
  const lVal = t(lk)
  const dVal = t(dk)
  return {
    ...field,
    label: lVal && lVal !== lk ? lVal : field.label,
    description: dVal && dVal !== dk ? dVal : field.description
  }
}

/** Text → wire value; `error` is the field's validation message. */
export function coerceSwarmSettingValue(field, raw, t = null) {
  const msg = (k, fb, ...args) => {
    if (typeof t === 'function') {
      const v = t(k, ...args)
      if (v && v !== k) return v
    }
    return fb
  }
  if (!field) return { error: msg('settings.validationUnknown', 'unknown field'), ok: false }
  const text = raw === undefined || raw === null ? '' : String(raw)
  if (field.type === 'boolean') {
    const on = text === true || text === 'true' || text === 'on' || text === '1'
    return { ok: true, value: on }
  }
  if (field.type === 'number') {
    if (!text.trim()) return { error: msg('settings.validationNumber', 'expected a number'), ok: false }
    const n = Number(text)
    if (!Number.isFinite(n)) return { error: msg('settings.validationNumber', 'expected a number'), ok: false }
    if (field.min !== undefined && n < field.min) return { error: msg('settings.validationMin', `must be ≥ ${field.min}`, field.min), ok: false }
    if (field.max !== undefined && n > field.max) return { error: msg('settings.validationMax', `must be ≤ ${field.max}`, field.max), ok: false }
    return { ok: true, value: n }
  }
  if (field.type === 'enum') {
    if (field.choices.length && !field.choices.includes(text)) {
      const joined = field.choices.join(', ')
      return { error: msg('settings.validationChoice', `not one of ${joined}`, joined), ok: false }
    }
    return { ok: true, value: text }
  }
  if (field.type === 'json') {
    try {
      const parsed = JSON.parse(text || 'null')
      if (parsed === null || typeof parsed !== 'object') {
        return { error: msg('settings.validationJsonObject', 'expected a JSON object or list'), ok: false }
      }
      return { ok: true, value: parsed }
    } catch (err) {
      return { error: String((err && err.message) || msg('settings.validationJsonInvalid', 'invalid JSON')), ok: false }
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
function swarmSettingsValuesFromDraft(fields, draft, t = null) {
  const values = {}
  const errors = []
  for (const field of Array.isArray(fields) ? fields : []) {
    if (!draft || draft[field.key] === undefined) continue
    const out = coerceSwarmSettingValue(field, draft[field.key], t)
    if (out.ok) values[field.key] = out.value
    else errors.push({ error: out.error, key: field.key, label: field.label })
  }
  return { errors, values }
}

export const SWARM_CONTROL_LIMIT_FALLBACK = [
  {
    key: 'max_scope_tokens_default',
    label: 'Max Scope Tokens',
    description: 'Default whole-scope total token ceiling (0 = unlimited).',
    type: 'number',
    min: 0,
    default: 0
  },
  {
    key: 'scope_max_uncached_tokens_default',
    label: 'Max Uncached Tokens',
    description: 'Default whole-scope fresh/uncached token ceiling (0 = unlimited).',
    type: 'number',
    min: 0,
    default: 0
  },
  {
    key: 'launch_tokens_per_seat',
    label: 'Launch Tokens Per Seat',
    description: 'Automatic per-seat launch envelope (0 = unlimited / disabled).',
    type: 'number',
    min: 0,
    default: 0
  },
  {
    key: 'budget_freeze_action',
    label: 'Budget Freeze Action',
    description: 'Action when an explicit budget cap is hit (Primary tools stay unlocked under pause_workers/warn).',
    type: 'enum',
    choices: ['warn', 'pause_workers', 'pause_all'],
    default: 'pause_workers'
  },
  {
    key: 'proactive_suggestions',
    label: 'Proactive Suggestions',
    description: 'Concierge hints in chat (off by default to prevent noise).',
    type: 'enum',
    choices: ['off', 'smart', 'frequent'],
    default: 'off'
  },
  {
    key: 'preflight_cap_ms',
    label: 'Preflight Timeout (ms)',
    description: 'Wall-clock budget for launch preflight probes (0 = no cap).',
    type: 'number',
    min: 0,
    default: 2000
  },
  {
    key: 'max_step_turns',
    label: 'Max Step Turns',
    description: 'Maximum model turns per delegated step (0 = unlimited).',
    type: 'number',
    min: 0,
    default: 0
  },
  {
    key: 'verifier_green_max_tool_calls',
    label: 'Verifier Green Tool Cap',
    description: 'Max probe calls for a verifier pass check (0 = unlimited).',
    type: 'number',
    min: 0,
    default: 0
  },
  {
    key: 'verifier_red_max_tool_calls',
    label: 'Verifier Red Tool Cap',
    description: 'Max probe calls for a verifier failure investigation (0 = unlimited).',
    type: 'number',
    min: 0,
    default: 0
  },
  {
    key: 'maker_hard_max_tool_calls',
    label: 'Maker Hard Tool Cap',
    description: 'Hard tool-call ceiling per maker turn (0 = unlimited).',
    type: 'number',
    min: 0,
    default: 0
  }
]

function resolveSettingsViewer(explicitViewer = '', explicitStored = '') {
  let viewer = String(explicitViewer || '').trim()
  let stored = String(explicitStored || '').trim()
  if (!viewer) {
    try {
      const atom = host && host.state ? host.state.focusedSessionId : null
      if (atom && typeof atom.get === 'function') viewer = String(atom.get() || '').trim()
    } catch {
      viewer = ''
    }
  }
  if (!viewer && typeof resolveFallbackViewer === 'function') {
    viewer = resolveFallbackViewer('')
  }
  if (!stored) {
    try {
      const atom = host && host.state ? host.state.focusedStoredSessionId : null
      if (atom && typeof atom.get === 'function') stored = String(atom.get() || '').trim()
    } catch {
      stored = ''
    }
  }
  if (!stored && viewer && typeof resolveStoredSessionForViewer === 'function') {
    stored = resolveStoredSessionForViewer(viewer)
  }
  return { viewer, stored }
}

async function fetchPluginConfigSnapshot(ctx, explicitViewer = '', explicitStored = '') {
  if (!ctx || typeof ctx.rest !== 'function') return { ok: false, error: 'gateway_unavailable' }
  try {
    const { viewer, stored } = resolveSettingsViewer(explicitViewer, explicitStored)
    const qs = new URLSearchParams()
    if (viewer) qs.set('viewer', viewer)
    if (stored && stored !== viewer) qs.set('stored_session', stored)
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    const res = await ctx.rest(`/plugin-config${suffix}`)
    if (!res || res.ok === false) return { ok: false, error: String((res && res.error) || 'plugin_config_unavailable') }
    return {
      ok: true,
      values: res.values && typeof res.values === 'object' ? res.values : {},
      sources: res.sources && typeof res.sources === 'object' ? res.sources : {}
    }
  } catch (err) {
    return { ok: false, error: String((err && err.message) || err || 'request failed') }
  }
}

async function savePluginConfigOverride(ctx, key, value, { reset = false, viewer: explicitViewer = '', storedSession: explicitStored = '' } = {}) {
  if (ctx && typeof ctx.rest === 'function') {
    try {
      const { viewer, stored } = resolveSettingsViewer(explicitViewer, explicitStored)
      const baseBody = reset ? { op: 'reset', key } : { op: 'set', key, value }
      if (viewer) baseBody.viewer = viewer
      if (stored && stored !== viewer) baseBody.stored_session = stored
      const body = viewer && typeof withStoredSessionBody === 'function' ? withStoredSessionBody(viewer, baseBody) : baseBody
      const res = await ctx.rest('/plugin-config', {
        method: 'POST',
        body
      })
      if (res && res.ok !== false) {
        return {
          ok: true,
          values: res.values && typeof res.values === 'object' ? res.values : {},
          sources: res.sources && typeof res.sources === 'object' ? res.sources : {}
        }
      }
      return { ok: false, error: String((res && res.error) || 'save_failed') }
    } catch (err) {
      return { ok: false, error: String((err && err.message) || err || 'request failed') }
    }
  }
  if (!reset) return saveSwarmSettingsValues({ [key]: value })
  return { ok: false, error: 'gateway_unavailable' }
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

// ── live settings reload (28.21B) ─────────────────────────────────────────
// `ctx.onEvent('plugin.hermes-swarm.settings.changed', ...)` (registered in 14-index) fans out to
// the Settings page and any live surface through this registry, so edits saved by one tab/CLI/
// gateway process appear everywhere without reloading Hermes.
const swarmSettingsChangedListeners = new Set()
let swarmSettingsRevision = 0

export function currentSwarmSettingsRevision() {
  return swarmSettingsRevision
}

export function subscribeSwarmSettingsChanged(fn) {
  if (typeof fn !== 'function') return () => {}
  swarmSettingsChangedListeners.add(fn)
  return () => swarmSettingsChangedListeners.delete(fn)
}

export function applySwarmSettingsChanged(payload) {
  swarmSettingsRevision += 1
  const detail = payload && typeof payload === 'object' ? payload : {}
  const values =
    detail.values && typeof detail.values === 'object'
      ? detail.values
      : detail.settings && typeof detail.settings === 'object'
        ? detail.settings
        : detail.changed && typeof detail.changed === 'object'
          ? detail.changed
          : {}
  const motion = String(values.mascot_motion || values.ui_motion || values.motion || '').toLowerCase()
  if (typeof setFxMode === 'function') {
    if (motion === 'off' || motion === 'minimal' || motion === 'lite') setFxMode('lite')
    else if (motion === 'smooth' || motion === 'full' || motion === 'on') setFxMode('full')
  }
  if (values.ui_placement !== undefined && typeof setUiPlacement === 'function') {
    setUiPlacement(values.ui_placement, { persist: true })
  }
  for (const fn of swarmSettingsChangedListeners) {
    try {
      fn(detail, swarmSettingsRevision)
    } catch {
      /* isolate listeners */
    }
  }
  try {
    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
      window.dispatchEvent(new CustomEvent('hermes-swarm:settings-changed', { detail: { ...detail, revision: swarmSettingsRevision } }))
    }
  } catch {
    /* CustomEvent is absent in SSR/test stubs */
  }
  return swarmSettingsRevision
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
  const [reloadTick, setReloadTick] = useState(0)
  const [delegation, setDelegation] = useState(() => ({ ...SWARM_DELEGATION_VIEW_EMPTY(), loaded: false }))
  const [limitValues, setLimitValues] = useState({})
  const [limitSources, setLimitSources] = useState({})
  const [limitDraft, setLimitDraft] = useState({})
  const [limitStatus, setLimitStatus] = useState({ kind: 'idle', text: '' })
  const activePlacement = typeof useUiPlacement === 'function' ? useUiPlacement() : 'sidecar'

  const onSelectPlacement = useCallback(
    choice => {
      const next = typeof setUiPlacement === 'function'
        ? setUiPlacement(choice, { persist: true, storage: ctx && ctx.storage ? ctx.storage : null })
        : choice
      // Best-effort gateway sync; surface real errors honestly (UIS-05) instead of swallowing.
      saveSwarmSettingsValues({ ui_placement: next })
        .then(res => {
          if (res && res.ok === false) {
            setStatus({ kind: 'error', text: t('settings.placementSaveFailed', res.error || 'gateway_unavailable') })
          }
        })
        .catch(err => {
          setStatus({ kind: 'error', text: t('settings.placementSaveFailed', String((err && err.message) || err || 'gateway_unavailable')) })
        })
    },
    [ctx, t]
  )

  const focusedSid = typeof useSafeAtomValue === 'function' ? useSafeAtomValue(host && host.state ? host.state.focusedSessionId : null) : ''
  const focusedStored = typeof useSafeAtomValue === 'function' ? useSafeAtomValue(host && host.state ? host.state.focusedStoredSessionId : null) : ''

  useEffect(() => {
    let live = true
    ;(async () => {
      const res = await fetchPluginConfigSnapshot(ctx, focusedSid, focusedStored)
      if (!live) return
      if (!res.ok) {
        setLimitStatus({ kind: 'error', text: t('settings.limitsLoadFailed', res.error || 'gateway_unavailable') })
        return
      }
      setLimitValues(res.values || {})
      setLimitSources(res.sources || {})
    })()
    return () => {
      live = false
    }
  }, [ctx, reloadTick, focusedSid, focusedStored, t])

  const controlFields = useMemo(
    () =>
      SWARM_CONTROL_LIMIT_FALLBACK.map(base => {
        const localized = localizeSettingField(t, base)
        const curVal = limitValues[base.key] !== undefined ? limitValues[base.key] : base.default
        const src = limitSources[base.key] || 'default'
        return {
          ...localized,
          value: curVal,
          source: src,
          description: `${localized.description} (${t('settings.limitsSource', src)})`
        }
      }),
    [limitValues, limitSources, t]
  )
  const limitDraftFor = field => (limitDraft[field.key] !== undefined ? limitDraft[field.key] : swarmSettingDraftValue(field))
  const dirtyLimitKeys = controlFields.filter(f => limitDraft[f.key] !== undefined && limitDraft[f.key] !== swarmSettingDraftValue(f)).map(f => f.key)

  const onSaveLimits = useCallback(async () => {
    const { values, errors } = swarmSettingsValuesFromDraft(controlFields, limitDraft, t)
    if (errors.length) {
      setLimitStatus({ kind: 'error', text: `${errors[0].label}: ${errors[0].error}` })
      return
    }
    const keys = Object.keys(values)
    if (!keys.length) {
      setLimitStatus({ kind: 'idle', text: '' })
      return
    }
    setLimitStatus({ kind: 'saving', text: t('settings.limitsSaving') })
    let latestValues = { ...limitValues }
    let latestSources = { ...limitSources }
    for (const k of keys) {
      const out = await savePluginConfigOverride(ctx, k, values[k], { viewer: focusedSid, storedSession: focusedStored })
      if (!out.ok) {
        setLimitStatus({ kind: 'error', text: t('settings.saveFailed', out.error || 'gateway_unavailable') })
        return
      }
      latestValues = { ...latestValues, ...(out.values || {}), [k]: values[k] }
      latestSources = { ...latestSources, ...(out.sources || {}) }
    }
    setLimitValues(latestValues)
    setLimitSources(latestSources)
    setLimitDraft({})
    setLimitStatus({ kind: 'saved', text: t('settings.limitsSaved') })
  }, [controlFields, ctx, limitDraft, limitSources, limitValues, t])

  const onResetLimits = useCallback(async () => {
    setLimitStatus({ kind: 'saving', text: t('settings.limitsSaving') })
    const out = await savePluginConfigOverride(ctx, null, null, { reset: true, viewer: focusedSid, storedSession: focusedStored })
    if (!out.ok) {
      setLimitStatus({ kind: 'error', text: t('settings.saveFailed', out.error || 'gateway_unavailable') })
      return
    }
    setLimitValues(out.values || {})
    setLimitSources(out.sources || {})
    setLimitDraft({})
    setLimitStatus({ kind: 'saved', text: t('settings.limitsSaved') })
  }, [ctx, t])

  const groups = useMemo(() => {
    const raw = resolveSwarmSettingsFields(fields.length ? fields : null)
    return {
      quick: raw.quick.map(f => localizeSettingField(t, f)),
      advanced: raw.advanced.map(f => localizeSettingField(t, f))
    }
  }, [fields, t])
  const allFields = useMemo(() => [...groups.quick, ...groups.advanced], [groups])

  useEffect(() => {
    let live = true
    ;(async () => {
      const res = await fetchDelegationRoutes()
      if (!live) return
      setDelegation({ ...res, loaded: true })
    })()
    return () => {
      live = false
    }
  }, [ctx])

  useEffect(() => {
    return subscribeSwarmSettingsChanged(detail => {
      const values =
        detail && detail.values && typeof detail.values === 'object'
          ? detail.values
          : detail && detail.settings && typeof detail.settings === 'object'
            ? detail.settings
            : detail && detail.changed && typeof detail.changed === 'object'
              ? detail.changed
              : {}
      if (Object.keys(values).length) {
        setFields(prev => prev.map(field => (values[field.key] !== undefined ? { ...field, value: values[field.key] } : field)))
        setDraft(prev => {
          const next = { ...prev }
          for (const key of Object.keys(values)) delete next[key]
          return next
        })
      }
      setStatus({ kind: 'saved', text: t('settings.reloaded') })
      setReloadTick(v => v + 1)
    })
  }, [t])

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
  }, [ctx, reloadTick])

  const draftFor = field => (draft[field.key] !== undefined ? draft[field.key] : swarmSettingDraftValue(field))
  const dirtyKeys = allFields.filter(field => draft[field.key] !== undefined && draft[field.key] !== swarmSettingDraftValue(field)).map(f => f.key)

  const onSave = useCallback(async () => {
    const { values, errors } = swarmSettingsValuesFromDraft(allFields, draft, t)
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
          'aria-labelledby': 'hsw-settings-placement',
          'data-hsw-setting-row': 'ui_placement',
          children: [
            jsx('h3', { id: 'hsw-settings-placement', className: 'hsw-section-label', children: t('placement.label') }, 'h'),
            jsx('div', { className: 'hsw-dim hsw-settings-hint', children: t('placement.hint') }, 'hint'),
            jsx(
              'div',
              {
                className: 'hsw-settings-choices',
                role: 'radiogroup',
                'aria-label': t('placement.label'),
                'data-hsw-setting': 'ui_placement',
                children: (typeof UI_PLACEMENTS !== 'undefined' && Array.isArray(UI_PLACEMENTS) ? UI_PLACEMENTS : ['sidecar', 'composer', 'chat']).map(choice => {
                  const selected = activePlacement === choice
                  const labelText = t(`placement.${choice}`)
                  const descText = t(`placement.${choice}Desc`)
                  return jsxs(
                    'button',
                    {
                      type: 'button',
                      id: `hsw-placement-${choice}`,
                      role: 'radio',
                      'aria-checked': selected,
                      title: descText,
                      className: cn('hsw-settings-pill', selected && 'is-on'),
                      'data-hsw-placement-option': choice,
                      onClick: () => onSelectPlacement(choice),
                      children: [
                        jsx('span', { children: labelText }, 'lbl'),
                        selected ? jsx('span', { className: 'hsw-dim', 'aria-hidden': 'true', children: ' ✓' }, 'chk') : null
                      ]
                    },
                    choice
                  )
                })
              },
              'choices'
            ),
            jsx('div', { className: 'hsw-settings-desc hsw-dim', children: t(`placement.${activePlacement}Desc`) }, 'desc')
          ]
        },
        'placement'
      ),
      jsxs(
        'section',
        {
          className: 'hsw-settings-group',
          'aria-labelledby': 'hsw-settings-limits',
          'data-hsw-settings-limits': 'root',
          children: [
            jsx('h3', { id: 'hsw-settings-limits', className: 'hsw-section-label', children: t('settings.limitsTitle') }, 'h'),
            jsx('div', { className: 'hsw-dim hsw-settings-hint', children: t('settings.limitsHint') }, 'hint'),
            ...controlFields.map(field =>
              jsx(
                SwarmSettingRow,
                {
                  field,
                  idPrefix: 'hsw-limit',
                  onChange: value => setLimitDraft(prev => ({ ...prev, [field.key]: value })),
                  raw: limitDraftFor(field),
                  t
                },
                field.key
              )
            ),
            jsxs(
              'div',
              {
                className: 'hsw-settings-foot',
                children: [
                  limitStatus.text
                    ? jsx(
                        'span',
                        {
                          className: cn('hsw-settings-status', limitStatus.kind === 'error' && 'is-error', limitStatus.kind === 'saved' && 'is-saved'),
                          role: limitStatus.kind === 'error' ? 'alert' : 'status',
                          'data-hsw-limits-status': limitStatus.kind,
                          children: limitStatus.text
                        },
                        'st'
                      )
                    : jsx('span', { className: 'hsw-spacer' }, 'sp'),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-settings-btn',
                      disabled: limitStatus.kind === 'saving',
                      'data-hsw-limits-reset': '1',
                      onClick: onResetLimits,
                      children: t('settings.limitsReset')
                    },
                    'rst'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-settings-btn is-primary',
                      disabled: !dirtyLimitKeys.length || limitStatus.kind === 'saving',
                      'data-hsw-limits-save': dirtyLimitKeys.length ? 'dirty' : 'clean',
                      onClick: onSaveLimits,
                      children: limitStatus.kind === 'saving' ? t('settings.limitsSaving') : t('settings.limitsSave')
                    },
                    'sv'
                  )
                ]
              },
              'lfoot'
            )
          ]
        },
        'limits'
      ),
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
        'section',
        {
          className: 'hsw-settings-group hsw-settings-delegation',
          'aria-labelledby': 'hsw-settings-delegation',
          'data-hsw-delegation-routes': 'readonly',
          children: [
            jsx(
              'h3',
              { id: 'hsw-settings-delegation', className: 'hsw-section-label', children: t('settings.delegationTitle') },
              'h'
            ),
            jsx(
              'div',
              {
                className: 'hsw-dim hsw-settings-hint',
                children: t('settings.delegationHint')
              },
              'hint'
            ),
            delegation.routes.length
              ? jsx(
                  'div',
                  {
                    className: 'hsw-settings-delegation-list',
                    'data-hsw-delegation-list': 'routes',
                    children: delegation.routes.map(route =>
                      jsx(
                        'div',
                        {
                          className: 'hsw-settings-row',
                          'data-hsw-delegation-route': route.name,
                          children: [
                            jsx(
                              'div',
                              {
                                className: 'hsw-settings-row-label',
                                children: [
                                  jsx(
                                    'div',
                                    {
                                      className: 'hsw-settings-label',
                                      children: `${route.name}${route.name === delegation.defaultRoute ? t('settings.delegationDefault') : ''}`
                                    },
                                    'name'
                                  ),
                                  jsx(
                                    'div',
                                    {
                                      className: 'hsw-settings-desc hsw-dim',
                                      children: [
                                        route.description,
                                        route.model ? `${route.provider ? route.provider + '/' : ''}${route.model}` : '',
                                        route.reasoningEffort ? t('settings.delegationReasoning', route.reasoningEffort) : '',
                                        route.serviceTier ? t('settings.delegationTier', route.serviceTier) : ''
                                      ]
                                        .filter(Boolean)
                                        .join(' · ')
                                    },
                                    'desc'
                                  )
                                ]
                              },
                              'lbl'
                            )
                          ]
                        },
                        route.name
                      )
                    )
                  },
                  'routes'
                )
              : jsx(
                  'div',
                  {
                    className: 'hsw-dim hsw-settings-hint',
                    'data-hsw-delegation-empty': 'true',
                    children:
                      delegation.loaded && delegation.source === 'unavailable'
                        ? t('settings.delegationEmptyOffline')
                        : t('settings.delegationEmptyNone')
                  },
                  'noroutes'
                ),
            delegation.profiles.length
              ? jsx(
                  'div',
                  {
                    className: 'hsw-settings-delegation-list',
                    'data-hsw-delegation-list': 'profiles',
                    children: delegation.profiles.map(profile =>
                      jsx(
                        'div',
                        {
                          className: 'hsw-settings-row',
                          'data-hsw-delegation-profile': profile.name,
                          children: [
                            jsx(
                              'div',
                              {
                                className: 'hsw-settings-row-label',
                                children: [
                                  jsx(
                                    'div',
                                    {
                                      className: 'hsw-settings-label',
                                      children: `${profile.name}${profile.name === delegation.defaultProfile ? t('settings.delegationDefault') : ''}`
                                    },
                                    'name'
                                  ),
                                  profile.description
                                    ? jsx('div', { className: 'hsw-settings-desc hsw-dim', children: profile.description }, 'desc')
                                    : null
                                ]
                              },
                              'lbl'
                            )
                          ]
                        },
                        profile.name
                      )
                    )
                  },
                  'profiles'
                )
              : null,
            jsxs(
              'div',
              {
                className: 'hsw-settings-delegation-command',
                children: [
                  jsx('span', { className: 'hsw-dim', children: t('settings.delegationConfigureCmd') }, 'lbl'),
                  jsx('code', { className: 'hsw-mono', 'data-hsw-delegation-command': DELEGATION_CONFIG_COMMAND, children: DELEGATION_CONFIG_COMMAND }, 'cmd')
                ]
              },
              'cmd'
            )
          ]
        },
        'delegation'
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

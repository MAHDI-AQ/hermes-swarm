// ── Settings ▸ Plugins page (Progressive 3-Tier IA) ───────────────────────

/**
 * The four engine keys that actually change how a swarm launches, in launch order.
 * USD cost-cap keys stay `default: 0` in `plugin.yaml` for compatibility and are hidden from the UI.
 */
export const SWARM_QUICK_SETTING_KEYS = ['activation_mode', 'profile', 'max_concurrent_children', 'notify_on_complete']

/** Deprecated/hidden USD cap keys (default 0 = off; omitted from Settings UI to avoid clutter). */
export const SWARM_HIDDEN_SETTING_KEYS = new Set(['max_cost_usd_default', 'confirm_above_usd'])

/**
 * Tier 2 — Team & Quality keys (collapsed `<details>` by default).
 * `budget_freeze_action` and `proactive_suggestions` are live runtime-override keys sourced from
 * `SWARM_CONTROL_LIMIT_FALLBACK` so every control has a single home and backing store.
 */
export const SWARM_TIER2_SETTING_KEYS = [
  'interaction_mode',
  'default_topology',
  'qa_gate_mode',
  'require_visual_qa',
  'isolation_mode',
  'claims_enforce',
  'oracle_anti_tamper',
  'tier3_overnight_policy',
  'budget_freeze_action',
  'proactive_suggestions',
  'retention_days',
  'auto_janitor_on_close',
  'mascot_motion',
  'default_members_density',
  'collapse_completed_threshold',
  'enable_flamegraph_spans'
]

/** Reserved manifest keys kept for compatibility but not wired to active runtime behavior. */
export const SWARM_RESERVED_SETTING_KEYS = new Set(['auto_model_routing', 'sandbox_backend'])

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
    default: 36,
    description: 'Leaf-only concurrent worker semaphore (0 = unlimited; default 23 of 24 slots, reserving slot 24 for Primary/auxiliary); coordinator and @lead wakes never wait for leaf slots.',
    label: 'Max Concurrent Workers',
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
    choices: ['auto', 'P3', 'P5', 'P7', 'P9', 'P12', 'P16', 'P24', 'P32', 'P36', 'P48', 'P64', 'P128'],
    default: 'auto',
    description:
      'Default team shape and governance preset (auto sizes the team from the goal at launch; P3 Pocket, P5 Squad, P7 Team, P9 Program, P12 Studio, P16 Crew, P24 Division, P32 Enterprise, P36 Command Pyramid, P48 Federation, P64 Corporation, P128 Portfolio). A preset, not a role cap.',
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

function inferNumericStep(name, declared) {
  if (declared === 'integer') return '1'
  if (name === 'rsi_max_budget_share' || name.endsWith('_usd') || name.includes('cost_usd')) return '0.01'
  return 'any'
}

/** One raw `config_schema` entry (or bundled fallback) in the shape the page renders. */
export function normalizeSwarmSettingField(raw, key) {
  const src = raw && typeof raw === 'object' ? raw : {}
  const name = String(src.key || key || '').trim()
  if (!name) return null
  const declared = String(src.type || '').toLowerCase()
  const choices = Array.isArray(src.choices) ? src.choices.map(c => String(c)) : []
  const normalizedType = declared === 'integer' ? 'number' : declared === 'object' ? 'json' : declared
  const type =
    src.secret === true || normalizedType === 'secret'
      ? 'secret'
      : SWARM_SETTING_TYPES.has(normalizedType)
        ? normalizedType
        : choices.length
          ? 'enum'
          : 'string'
  const field = {
    choices: choices.length ? choices : type === 'boolean' ? ['true', 'false'] : [],
    description: String(src.description || '').trim(),
    key: name,
    label: String(src.label || src.title || name).trim(),
    reserved: src.reserved === true || SWARM_RESERVED_SETTING_KEYS.has(name),
    type,
    value: src.value !== undefined ? src.value : src.default
  }
  if (type === 'number') {
    field.step = src.step !== undefined ? String(src.step) : inferNumericStep(name, declared)
    field.integer = declared === 'integer' || field.step === '1'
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
  const advanced = live.filter(f => !quickKeys.has(f.key) && !SWARM_HIDDEN_SETTING_KEYS.has(f.key))
  return { advanced, quick }
}

/** Safe translator wrapper that returns `fallback` when a key has no host or bundle entry yet. */
function tfFrom(t) {
  return (key, fallback) => {
    if (typeof t === 'function') {
      const out = t(key, fallback)
      if (typeof out === 'string' && out && out !== key) return out
    }
    return fallback
  }
}

function localizeSettingField(t, field) {
  if (!field || typeof t !== 'function') return field
  const lk = `settings.fields.${field.key}.label`
  const dk = `settings.fields.${field.key}.desc`
  const lVal = t(lk)
  const dVal = t(dk)
  const rawLabel = lVal && lVal !== lk ? lVal : field.label
  const rawDesc = dVal && dVal !== dk ? dVal : field.description
  const cleanLabel = field.reserved ? String(rawLabel || '').replace(/\s*\(Reserved[^)]*\)\s*$/i, '').trim() : rawLabel
  const cleanDesc = String(rawDesc || '')
    .replace(/\bplugin\.yaml\b/gi, 'plugin configuration')
    .replace(/\/plugin-config\b/gi, 'live runtime settings')
  return {
    ...field,
    label: cleanLabel || field.key,
    description: cleanDesc
  }
}

const ENUM_CHOICE_COPY = {
  activation_mode: {
    dynamic: ['Auto-detect', 'Automatically arms when you ask to launch a swarm.'],
    explicit: ['Explicit', 'Requires calling the swarm tool or /swarm command.'],
    slash_only: ['Slash only', 'Only activates when you type /swarm.'],
    off: ['Off', 'Disables swarm activation.']
  },
  profile: {
    auto: ['Auto', 'Sizes the team from your goal at launch.'],
    P3: ['P3 · Pocket', 'Small pocket team preset.'],
    P5: ['P5 · Squad', 'Default squad preset.'],
    P7: ['P7 · Team', 'Balanced team preset.'],
    P9: ['P9 · Program', 'Multi-track program preset.'],
    P12: ['P12 · Studio', 'Studio preset for parallel deliverables.'],
    P16: ['P16 · Crew', 'Large crew preset.'],
    P24: ['P24 · Division', 'Division-scale preset.'],
    P32: ['P32 · Enterprise', 'Enterprise-scale preset.'],
    P36: ['P36 · Command Pyramid', '4-tier 36-agent command pyramid preset.'],
    P48: ['P48 · Federation', 'Federation-scale preset.'],
    P64: ['P64 · Corporation', 'Corporation-scale preset.'],
    P128: ['P128 · Portfolio', 'Portfolio-scale preset.']
  },
  interaction_mode: {
    pyramid: ['Guided', 'You talk with Primary; teammates coordinate internally.'],
    room: ['Direct room', 'Allows messaging individual teammates directly.']
  },
  proactive_suggestions: {
    off: ['Off', 'No unsolicited suggestions in chat.'],
    smart: ['Smart', 'Suggests swarm options only for open-ended requests.'],
    frequent: ['Frequent', 'Suggests next steps on most turns.']
  },
  default_topology: {
    auto: ['Auto', 'Picks the best coordination pattern automatically.'],
    hub_spoke: ['Hub & Spoke', 'Coordinator directs parallel specialists.'],
    workstream_pods: ['Pods', 'Independent pods own separate tracks.'],
    pipeline: ['Pipeline', 'Sequential stages pass work forward.'],
    adversarial: ['Adversarial', 'Builders paired with independent reviewers.'],
    research_council: ['Research Council', 'Parallel analysts synthesize findings.'],
    minimal: ['Minimal', 'Lightest coordination overhead.'],
    managed: ['Managed', 'Coordinator closely tracks each milestone.'],
    triad: ['Triad', 'Compact builder, reviewer, and lead trio.']
  },
  qa_gate_mode: {
    strict: ['Strict', 'Independent verification required before closing.'],
    adaptive: ['Adaptive', 'Scales verification depth to task risk.'],
    advisory: ['Advisory', 'Reports checks without blocking close.']
  },
  mascot_motion: {
    smooth: ['Smooth', 'Balanced animations.'],
    minimal: ['Minimal', 'Subtle motion only.'],
    reduced: ['Reduced', 'Honors low-motion preferences.'],
    full: ['Full', 'All live animations enabled.'],
    off: ['Off', 'Static display with no animation.']
  },
  default_members_density: {
    auto: ['Auto', 'Switches layout based on team size.'],
    cards: ['Cards', 'Rich member cards.'],
    matrix: ['Matrix', 'Compact grid for large teams.'],
    compact: ['Compact', 'Dense single-line rows.'],
    expanded: ['Expanded', 'Full details shown by default.']
  },
  budget_freeze_action: {
    warn: ['Warn only', 'Shows a warning without pausing.'],
    pause_workers: ['Pause workers', 'Pauses teammates while your tools stay unlocked.'],
    pause_all: ['Pause all', 'Holds non-settlement tools until resumed.']
  },
  claims_enforce: {
    auto: ['Auto', 'Detects overlapping edits automatically.'],
    off: ['Off', 'Disables file claim checks.'],
    warn: ['Warn', 'Flags overlaps without blocking.'],
    refuse: ['Block', 'Blocks conflicting concurrent edits.']
  },
  isolation_mode: {
    auto: ['Auto', 'Uses isolated git worktrees when available.'],
    worktree: ['Worktrees', 'Always isolates parallel writers in git worktrees.'],
    shared_claims: ['Shared claims', 'Coordinates edits in one workspace using file claims.']
  },
  tier3_overnight_policy: {
    queue: ['Queue', 'Holds irreversible actions for your review.'],
    block: ['Block', 'Refuses irreversible actions automatically.']
  },
  rsi_mode: {
    off: ['Off', 'No post-run analysis.'],
    shadow: ['Observe', 'Records lessons without changing live behavior.'],
    active: ['Active', 'Runs guarded improvement proposals with checks.']
  },
  sandbox_backend: {
    auto: ['Auto', 'Selects available backend when activated.'],
    local: ['Local', 'Local execution.'],
    docker: ['Docker', 'Docker container backend.'],
    ssh: ['SSH', 'Remote SSH backend.'],
    modal: ['Modal', 'Modal backend.'],
    daytona: ['Daytona', 'Daytona backend.'],
    vercel: ['Vercel', 'Vercel backend.']
  },
  ui_placement: {
    sidecar: ['Sidecar', 'Dock on the side of the chat.'],
    composer: ['Composer', 'Compact band above the message box.'],
    chat: ['Chat', 'Floating overlay inside the conversation.']
  }
}

function titleizeToken(raw) {
  const s = String(raw || '').trim()
  if (!s) return ''
  return s
    .replace(/[_-]+/g, ' ')
    .replace(/\b[a-z]/g, ch => ch.toUpperCase())
}

function humanizeSettingChoice(tf, fieldKey, choice) {
  const table = ENUM_CHOICE_COPY[fieldKey]
  const entry = table && table[choice]
  const fallbackLabel = entry ? entry[0] : titleizeToken(choice)
  const fallbackTip = entry ? entry[1] : `${titleizeToken(fieldKey)}: ${fallbackLabel}`
  return {
    label: tf(`settings.choices.${fieldKey}.${choice}.label`, fallbackLabel),
    tip: tf(`settings.choices.${fieldKey}.${choice}.tip`, fallbackTip)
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
    if (!text.trim()) {
      return { error: msg('settings.validationNumber', 'expected a number'), ok: false }
    }
    const n = Number(text)
    if (!Number.isFinite(n)) return { error: msg('settings.validationNumber', 'expected a number'), ok: false }
    if (field.integer && !Number.isInteger(n)) return { error: msg('settings.validationInteger', 'expected a whole number'), ok: false }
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
    if (field.reserved) continue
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
    step: '1',
    default: 0
  },
  {
    key: 'scope_max_uncached_tokens_default',
    label: 'Max Uncached Tokens',
    description: 'Default whole-scope fresh/uncached token ceiling (0 = unlimited).',
    type: 'number',
    min: 0,
    step: '1',
    default: 0
  },
  {
    key: 'launch_tokens_per_seat',
    label: 'Tokens per Teammate',
    description: 'Automatic per-teammate starting token envelope (0 = unlimited).',
    type: 'number',
    min: 0,
    step: '1',
    default: 0
  },
  {
    key: 'budget_freeze_action',
    label: 'Budget Freeze Action',
    description: 'Action when an explicit budget cap is hit. Your own tools stay unlocked unless you pause all.',
    type: 'enum',
    choices: ['warn', 'pause_workers', 'pause_all'],
    default: 'pause_workers'
  },
  {
    key: 'proactive_suggestions',
    label: 'Proactive Suggestions',
    description: 'Optional hints in chat suggesting useful swarm commands (off by default).',
    type: 'enum',
    choices: ['off', 'smart', 'frequent'],
    default: 'off'
  },
  {
    key: 'preflight_cap_ms',
    label: 'Preflight Timeout (ms)',
    description: 'Time budget for launch startup checks in milliseconds (0 = no cap).',
    type: 'number',
    min: 0,
    step: '1',
    default: 2000
  },
  {
    key: 'max_step_turns',
    label: 'Max Step Turns',
    description: 'Maximum model turns per delegated step (0 = unlimited).',
    type: 'number',
    min: 0,
    step: '1',
    default: 0
  },
  {
    key: 'verifier_green_max_tool_calls',
    label: 'Reviewer Quick-Check Limit',
    description: 'Maximum probe calls for a passing review check (0 = unlimited).',
    type: 'number',
    min: 0,
    step: '1',
    default: 0
  },
  {
    key: 'verifier_red_max_tool_calls',
    label: 'Reviewer Investigation Limit',
    description: 'Maximum probe calls when investigating a failure (0 = unlimited).',
    type: 'number',
    min: 0,
    step: '1',
    default: 0
  },
  {
    key: 'maker_hard_max_tool_calls',
    label: 'Builder Tool Call Limit',
    description: 'Hard tool-call ceiling per builder turn (0 = unlimited).',
    type: 'number',
    min: 0,
    step: '1',
    default: 0
  }
]

const SWARM_CONTROL_LIMIT_KEYS = new Set(SWARM_CONTROL_LIMIT_FALLBACK.map(f => f.key))
const SWARM_TIER2_KEY_SET = new Set(SWARM_TIER2_SETTING_KEYS)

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
    if (motion === 'off' || motion === 'minimal' || motion === 'reduced' || motion === 'lite') setFxMode('lite')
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
function SwarmSettingControl({ t, tf, field, raw, onChange, idPrefix, errorText }) {
  const id = `${idPrefix}-${field.key}`
  const label = field.label || field.key
  const disabled = Boolean(field.reserved)
  const errId = errorText ? `${id}-err` : undefined
  if (field.type === 'enum' && field.choices.length) {
    return jsx('div', {
      className: 'hsw-settings-choices',
      role: 'group',
      'aria-label': label,
      'aria-invalid': errorText ? true : undefined,
      'aria-describedby': errId,
      'data-hsw-setting': field.key,
      children: field.choices.map(choice => {
        const display = humanizeSettingChoice(tf, field.key, choice)
        return jsx(
          'button',
          {
            type: 'button',
            id: `${id}-${choice}`,
            className: cn('hsw-settings-pill', String(raw) === choice && 'is-on'),
            'aria-pressed': String(raw) === choice,
            disabled,
            title: display.tip,
            onClick: () => {
              if (!disabled) onChange(choice)
            },
            children: display.label
          },
          choice
        )
      })
    })
  }
  if (field.type === 'boolean') {
    const on = raw === true || raw === 'true' || raw === 'on'
    return jsx('button', {
      type: 'button',
      id,
      className: cn('hsw-settings-toggle', on && 'is-on'),
      'aria-pressed': on,
      'aria-describedby': errId,
      disabled,
      'data-hsw-setting': field.key,
      onClick: () => {
        if (!disabled) onChange(on ? 'false' : 'true')
      },
      children: on ? tf('settings.on', 'On') : tf('settings.off', 'Off')
    })
  }
  if (field.type === 'json') {
    return jsx('textarea', {
      id,
      className: 'hsw-settings-input hsw-settings-textarea hsw-mono',
      'aria-label': label,
      'aria-invalid': errorText ? true : undefined,
      'aria-describedby': errId,
      disabled,
      'data-hsw-setting': field.key,
      rows: 3,
      value: String(raw ?? ''),
      onChange: ev => {
        if (!disabled) onChange(ev.target.value)
      }
    })
  }
  if (field.type === 'secret') {
    return jsx('input', {
      id,
      className: 'hsw-settings-input',
      'aria-label': label,
      'data-hsw-setting': field.key,
      disabled: true,
      placeholder: tf('settings.secretHint', 'Stored as a credential — edit it in Capabilities'),
      value: ''
    })
  }
  const isNumber = field.type === 'number'
  return jsx('input', {
    id,
    className: 'hsw-settings-input hsw-mono',
    'aria-label': label,
    'aria-invalid': errorText ? true : undefined,
    'aria-describedby': errId,
    disabled,
    'data-hsw-setting': field.key,
    inputMode: isNumber ? (field.step === '1' ? 'numeric' : 'decimal') : undefined,
    min: isNumber && field.min !== undefined ? field.min : undefined,
    max: isNumber && field.max !== undefined ? field.max : undefined,
    step: isNumber ? field.step || 'any' : undefined,
    placeholder: isNumber && field.min === 0 ? tf('settings.unlimitedPlaceholder', '0 = unlimited') : undefined,
    type: isNumber ? 'number' : 'text',
    value: String(raw ?? ''),
    onChange: ev => {
      if (!disabled) onChange(ev.target.value)
    }
  })
}

function SwarmSettingRow({ t, tf, field, raw, onChange, idPrefix, errorText }) {
  // Enum choices render one button each; the label points at its first choice so screen readers
  // land on a real element instead of a dangling id.
  const labelFor = field.type === 'enum' && field.choices.length ? `${idPrefix}-${field.key}-${field.choices[0]}` : `${idPrefix}-${field.key}`
  const isReserved = Boolean(field.reserved)
  const errId = `${idPrefix}-${field.key}-err`
  return jsxs('div', {
    className: 'hsw-settings-row',
    'data-hsw-setting-row': field.key,
    'data-hsw-settings-reserved': isReserved ? 'true' : undefined,
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-settings-row-label',
          children: [
            jsxs(
              'label',
              {
                htmlFor: labelFor,
                className: 'hsw-settings-label',
                children: [
                  jsx('span', { children: field.label || field.key }, 'txt'),
                  isReserved
                    ? jsx(
                        'span',
                        {
                          className: 'hsw-settings-reserved-badge',
                          children: tf('settings.reservedBadge', 'Reserved')
                        },
                        'rsv'
                      )
                    : null
                ]
              },
              'lb'
            ),
            field.description ? jsx('div', { className: 'hsw-settings-desc hsw-dim', children: field.description }, 'ds') : null,
            isReserved
              ? jsx(
                  'div',
                  {
                    className: 'hsw-settings-desc hsw-dim',
                    children: tf('settings.reservedHint', 'Not active yet — preserved for compatibility.')
                  },
                  'rsv-hint'
                )
              : null,
            errorText
              ? jsx(
                  'div',
                  {
                    id: errId,
                    className: 'hsw-inline-error',
                    role: 'alert',
                    children: errorText
                  },
                  'err'
                )
              : null
          ]
        },
        'lbl'
      ),
      jsx(
        'div',
        {
          className: 'hsw-settings-row-control',
          children: jsx(SwarmSettingControl, { idPrefix, field, raw, onChange, t, tf, errorText })
        },
        'ctl'
      )
    ]
  })
}

/** Partition live schema + live limit fields into 3 progressive tiers with zero duplicates. */
function buildSettingTiers(groups, controlFields) {
  const limitByKey = new Map(controlFields.map(f => [f.key, f]))
  const advByKey = new Map(groups.advanced.map(f => [f.key, f]))
  const placed = new Set(['ui_placement', ...SWARM_QUICK_SETTING_KEYS, ...SWARM_HIDDEN_SETTING_KEYS])

  const tier2 = []
  for (const key of SWARM_TIER2_SETTING_KEYS) {
    if (placed.has(key)) continue
    if (limitByKey.has(key)) {
      tier2.push({ field: limitByKey.get(key), store: 'limit' })
      placed.add(key)
    } else if (advByKey.has(key)) {
      tier2.push({ field: advByKey.get(key), store: 'schema' })
      placed.add(key)
    }
  }

  const tier3Limits = []
  for (const field of controlFields) {
    if (placed.has(field.key)) continue
    tier3Limits.push({ field, store: 'limit' })
    placed.add(field.key)
  }

  const tier3Schema = []
  for (const field of groups.advanced) {
    if (placed.has(field.key)) continue
    if (SWARM_CONTROL_LIMIT_KEYS.has(field.key)) continue
    tier3Schema.push({ field, store: 'schema' })
    placed.add(field.key)
  }

  return { tier2, tier3Limits, tier3Schema }
}

/** Settings ▸ Plugins ▸ Hermes Swarm. */
export function SwarmSettingsPage({ ctx }) {
  const hostT = usePluginI18n(ID)
  const localeState = typeof useCockpitLocale === 'function' ? useCockpitLocale(ctx) : { dir: 'ltr', locale: 'en', override: false, rtl: false }
  const dir = localeState.dir || 'ltr'
  const locale = localeState.locale || 'en'
  const t = useMemo(
    () => (typeof makeCockpitTranslator === 'function' ? makeCockpitTranslator(hostT, locale, localeState.override) : hostT),
    [hostT, locale, localeState.override]
  )
  const tf = useMemo(() => tfFrom(t), [t])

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
  const [status, setStatus] = useState({ kind: 'idle', text: '' })
  const [placementError, setPlacementError] = useState('')
  const [fieldErrors, setFieldErrors] = useState({})
  const [reloadTick, setReloadTick] = useState(0)
  const [delegation, setDelegation] = useState(() => ({ ...SWARM_DELEGATION_VIEW_EMPTY(), loaded: false }))
  const [limitValues, setLimitValues] = useState({})
  const [limitSources, setLimitSources] = useState({})
  const [limitDraft, setLimitDraft] = useState({})
  const [limitLoadError, setLimitLoadError] = useState('')
  const [resetBusy, setResetBusy] = useState(false)
  const [confirmResetLimits, setConfirmResetLimits] = useState(false)
  const [limitNotice, setLimitNotice] = useState({ kind: 'idle', text: '' })
  const [tier2Open, setTier2Open] = useState(false)
  const [tier3Open, setTier3Open] = useState(false)

  const activePlacement = typeof useUiPlacement === 'function' ? useUiPlacement() : 'sidecar'
  const focusedSid = typeof useSafeAtomValue === 'function' ? useSafeAtomValue(host && host.state ? host.state.focusedSessionId : null) : ''
  const focusedStored = typeof useSafeAtomValue === 'function' ? useSafeAtomValue(host && host.state ? host.state.focusedStoredSessionId : null) : ''

  const placementReqRef = useRef(0)
  const onSelectPlacement = useCallback(
    choice => {
      const reqId = (placementReqRef.current += 1)
      setPlacementError('')
      const prevPlacement = activePlacement
      const storage = ctx && ctx.storage ? ctx.storage : null
      const next =
        typeof setUiPlacement === 'function'
          ? setUiPlacement(choice, { persist: true, storage })
          : choice
      // Best-effort gateway sync; roll back & surface real errors inline beside Placement (UIS-05).
      saveSwarmSettingsValues({ ui_placement: next })
        .then(res => {
          if (placementReqRef.current !== reqId) return
          if (res && res.ok === false) {
            if (typeof setUiPlacement === 'function') setUiPlacement(prevPlacement, { persist: true, storage })
            setPlacementError(t('settings.placementSaveFailed', res.error || 'gateway_unavailable'))
          }
        })
        .catch(err => {
          if (placementReqRef.current !== reqId) return
          if (typeof setUiPlacement === 'function') setUiPlacement(prevPlacement, { persist: true, storage })
          setPlacementError(t('settings.placementSaveFailed', String((err && err.message) || err || 'gateway_unavailable')))
        })
    },
    [activePlacement, ctx, t]
  )

  useEffect(() => {
    let live = true
    ;(async () => {
      const res = await fetchPluginConfigSnapshot(ctx, focusedSid, focusedStored)
      if (!live) return
      if (!res.ok) {
        setLimitLoadError(t('settings.limitsLoadFailed', res.error || 'gateway_unavailable'))
        return
      }
      setLimitLoadError('')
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
          step: base.step || (base.type === 'number' ? '1' : undefined),
          value: curVal,
          source: src,
          description: `${localized.description} (${t('settings.limitsSource', src)})`
        }
      }),
    [limitValues, limitSources, t]
  )

  const groups = useMemo(() => {
    const raw = resolveSwarmSettingsFields(fields.length ? fields : null)
    return {
      quick: raw.quick.map(f => localizeSettingField(t, f)),
      advanced: raw.advanced.map(f => localizeSettingField(t, f))
    }
  }, [fields, t])

  const schemaEditableFields = useMemo(
    () => [...groups.quick, ...groups.advanced].filter(f => f.key !== 'ui_placement' && !SWARM_CONTROL_LIMIT_KEYS.has(f.key) && !f.reserved),
    [groups]
  )

  const tiers = useMemo(() => buildSettingTiers(groups, controlFields), [groups, controlFields])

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
      setStatus({ kind: 'saved', text: tf('settings.reloaded', 'Settings reloaded live from the gateway.') })
      setReloadTick(v => v + 1)
    })
  }, [tf])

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
  const limitDraftFor = field => (limitDraft[field.key] !== undefined ? limitDraft[field.key] : swarmSettingDraftValue(field))

  const dirtySchemaFields = schemaEditableFields.filter(field => draft[field.key] !== undefined && draft[field.key] !== swarmSettingDraftValue(field))
  const dirtyLimitFields = controlFields.filter(field => limitDraft[field.key] !== undefined && limitDraft[field.key] !== swarmSettingDraftValue(field))
  const dirtySchemaKeys = dirtySchemaFields.map(f => f.key)
  const dirtyLimitKeys = dirtyLimitFields.map(f => f.key)
  const totalDirtyCount = dirtySchemaKeys.length + dirtyLimitKeys.length
  const isSaving = status.kind === 'saving' || resetBusy

  const onSave = useCallback(async () => {
    const schemaDraft = {}
    for (const key of dirtySchemaKeys) schemaDraft[key] = draft[key]
    const limDraft = {}
    for (const key of dirtyLimitKeys) limDraft[key] = limitDraft[key]

    const schemaParsed = swarmSettingsValuesFromDraft(dirtySchemaFields, schemaDraft, t)
    const limitParsed = swarmSettingsValuesFromDraft(dirtyLimitFields, limDraft, t)
    const allErrors = [...schemaParsed.errors, ...limitParsed.errors]
    if (allErrors.length) {
      const nextErrMap = {}
      for (const err of allErrors) nextErrMap[err.key] = err.error
      setFieldErrors(nextErrMap)
      const errKeys = new Set(allErrors.map(e => e.key))
      if (tiers.tier2.some(item => errKeys.has(item.field.key))) setTier2Open(true)
      if (tiers.tier3Limits.some(item => errKeys.has(item.field.key)) || tiers.tier3Schema.some(item => errKeys.has(item.field.key))) {
        setTier3Open(true)
      }
      setStatus({ kind: 'error', text: `${allErrors[0].label}: ${allErrors[0].error}` })
      return
    }

    const schemaKeysToSave = Object.keys(schemaParsed.values)
    const limitKeysToSave = Object.keys(limitParsed.values)
    if (!schemaKeysToSave.length && !limitKeysToSave.length) {
      setFieldErrors({})
      setStatus({ kind: 'idle', text: '' })
      return
    }

    setFieldErrors({})
    setLimitNotice({ kind: 'idle', text: '' })
    setStatus({ kind: 'saving', text: tf('settings.saving', 'Saving…') })

    let schemaOk = true
    let schemaErrText = ''
    if (schemaKeysToSave.length) {
      const out = await saveSwarmSettingsValues(schemaParsed.values)
      if (!out.ok) {
        schemaOk = false
        schemaErrText = t('settings.saveFailed', out.error || 'gateway_unavailable')
      } else {
        setFields(prev => prev.map(field => (schemaParsed.values[field.key] !== undefined ? { ...field, value: schemaParsed.values[field.key] } : field)))
        setDraft(prev => {
          const next = { ...prev }
          for (const k of schemaKeysToSave) delete next[k]
          return next
        })
      }
    }

    let limitOk = true
    let limitErrText = ''
    if (limitKeysToSave.length) {
      let latestValues = { ...limitValues }
      let latestSources = { ...limitSources }
      const savedLimitKeys = []
      for (const k of limitKeysToSave) {
        const out = await savePluginConfigOverride(ctx, k, limitParsed.values[k], { viewer: focusedSid, storedSession: focusedStored })
        if (!out.ok) {
          limitOk = false
          limitErrText = t('settings.saveFailed', out.error || 'gateway_unavailable')
          break
        }
        savedLimitKeys.push(k)
        latestValues = { ...latestValues, ...(out.values || {}), [k]: limitParsed.values[k] }
        latestSources = { ...latestSources, ...(out.sources || {}) }
      }
      if (savedLimitKeys.length) {
        setLimitValues(latestValues)
        setLimitSources(latestSources)
        setLimitDraft(prev => {
          const next = { ...prev }
          for (const k of savedLimitKeys) delete next[k]
          return next
        })
      }
    }

    if (!schemaOk || !limitOk) {
      setStatus({ kind: 'error', text: schemaErrText || limitErrText })
      return
    }
    setStatus({ kind: 'saved', text: tf('settings.saved', 'Saved — new swarms pick this up immediately.') })
  }, [ctx, dirtyLimitFields, dirtyLimitKeys, dirtySchemaFields, dirtySchemaKeys, draft, focusedSid, focusedStored, limitDraft, limitSources, limitValues, t, tf, tiers])

  const onResetDraft = useCallback(() => {
    setDraft({})
    setLimitDraft({})
    setFieldErrors({})
    setConfirmResetLimits(false)
    setLimitNotice({ kind: 'idle', text: '' })
    setStatus({ kind: 'idle', text: '' })
  }, [])

  const onResetLimits = useCallback(async () => {
    setResetBusy(true)
    setLimitNotice({ kind: 'saving', text: tf('settings.limitsSaving', 'Saving limits…') })
    const out = await savePluginConfigOverride(ctx, null, null, { reset: true, viewer: focusedSid, storedSession: focusedStored })
    setResetBusy(false)
    setConfirmResetLimits(false)
    if (!out.ok) {
      setLimitNotice({ kind: 'error', text: t('settings.saveFailed', out.error || 'gateway_unavailable') })
      return
    }
    setLimitLoadError('')
    setLimitValues(out.values || {})
    setLimitSources(out.sources || {})
    setLimitDraft({})
    setLimitNotice({ kind: 'saved', text: tf('settings.limitsSaved', 'Limits reset to defaults.') })
  }, [ctx, focusedSid, focusedStored, t, tf])

  const updateSchemaDraft = useCallback((key, value) => {
    setDraft(prev => ({ ...prev, [key]: value }))
    setFieldErrors(prev => {
      if (!prev[key]) return prev
      const next = { ...prev }
      delete next[key]
      return next
    })
  }, [])

  const updateLimitDraft = useCallback((key, value) => {
    setLimitDraft(prev => ({ ...prev, [key]: value }))
    setFieldErrors(prev => {
      if (!prev[key]) return prev
      const next = { ...prev }
      delete next[key]
      return next
    })
  }, [])

  const renderTierEntry = item => {
    const isLimit = item.store === 'limit'
    return jsx(
      SwarmSettingRow,
      {
        field: item.field,
        idPrefix: isLimit ? 'hsw-limit' : 'hsw-adv',
        errorText: fieldErrors[item.field.key] || '',
        onChange: value => (isLimit ? updateLimitDraft(item.field.key, value) : updateSchemaDraft(item.field.key, value)),
        raw: isLimit ? limitDraftFor(item.field) : draftFor(item.field),
        t,
        tf
      },
      item.field.key
    )
  }

  const notice = schemaStatus === 'offline' ? tf('settings.offline', 'The desktop gateway did not answer, so only the bundled defaults are shown here.') : schemaStatus === 'pending' ? tf('settings.loading', 'Loading settings from the gateway…') : ''
  const tier2Count = tiers.tier2.length
  const tier3Count = tiers.tier3Limits.length + tiers.tier3Schema.length
  const saveLabel = isSaving
    ? tf('settings.saving', 'Saving…')
    : totalDirtyCount > 0
      ? `${tf('settings.save', 'Save')} (${totalDirtyCount})`
      : tf('settings.save', 'Save')

  return jsxs('div', {
    className: 'hsw-section hsw-settings',
    dir,
    'data-hsw-settings': 'root',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-settings-head',
          children: [
            jsx('div', { className: 'hsw-settings-title', children: tf('v20.settingsTitle', 'Hermes Swarm') }, 'ti'),
            jsx('div', { className: 'hsw-dim hsw-settings-version', children: t('v20.settingsDesc', resolvePluginVersion()) }, 'vd')
          ]
        },
        'head'
      ),
      notice
        ? jsx('div', { className: 'hsw-settings-notice', role: 'status', 'data-hsw-settings-notice': schemaStatus, children: notice }, 'notice')
        : null,
      // ── Tier 1 — Essentials (open by default) ─────────────────────────────
      jsxs(
        'section',
        {
          className: 'hsw-settings-group',
          'aria-labelledby': 'hsw-settings-tier1',
          'data-hsw-settings-tier': 'essentials',
          children: [
            jsx('h3', { id: 'hsw-settings-tier1', className: 'hsw-section-label', children: tf('settings.tier1Title', 'Essentials') }, 'h'),
            jsx('div', { className: 'hsw-dim hsw-settings-hint', children: tf('settings.tier1Hint', 'Core controls for where Swarm appears and how new runs launch.') }, 'hint'),
            jsxs(
              'div',
              {
                className: 'hsw-settings-row',
                'data-hsw-setting-row': 'ui_placement',
                children: [
                  jsxs(
                    'div',
                    {
                      className: 'hsw-settings-row-label',
                      children: [
                        jsx('label', { htmlFor: 'hsw-placement-sidecar', className: 'hsw-settings-label', children: tf('placement.label', 'Cockpit Placement') }, 'pl-lbl'),
                        jsx('div', { className: 'hsw-settings-desc hsw-dim', children: tf('placement.hint', 'Choose where the Swarm cockpit appears in Hermes Desktop.') }, 'pl-hint'),
                        placementError
                          ? jsx(
                              'div',
                              {
                                className: 'hsw-inline-error',
                                role: 'alert',
                                'data-hsw-placement-error': 'true',
                                children: placementError
                              },
                              'pl-err'
                            )
                          : null
                      ]
                    },
                    'pl-left'
                  ),
                  jsx(
                    'div',
                    {
                      className: 'hsw-settings-row-control',
                      children: jsx(
                        'div',
                        {
                          className: 'hsw-settings-choices',
                          role: 'radiogroup',
                          'aria-label': tf('placement.label', 'Cockpit Placement'),
                          'data-hsw-setting': 'ui_placement',
                          children: (typeof UI_PLACEMENTS !== 'undefined' && Array.isArray(UI_PLACEMENTS) ? UI_PLACEMENTS : ['sidecar', 'composer', 'chat']).map(choice => {
                            const selected = activePlacement === choice
                            const humanized = humanizeSettingChoice(tf, 'ui_placement', choice)
                            const labelText = tf(`placement.${choice}`, humanized.label)
                            const descText = tf(`placement.${choice}Desc`, humanized.tip)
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
                      )
                    },
                    'pl-right'
                  )
                ]
              },
              'placement'
            ),
            ...groups.quick.map(field =>
              jsx(
                SwarmSettingRow,
                {
                  field,
                  idPrefix: 'hsw-quick',
                  errorText: fieldErrors[field.key] || '',
                  onChange: value => updateSchemaDraft(field.key, value),
                  raw: draftFor(field),
                  t,
                  tf
                },
                field.key
              )
            )
          ]
        },
        'tier1'
      ),
      // ── Tier 2 — Team & Quality (collapsed by default) ────────────────────
      jsxs(
        'details',
        {
          className: 'hsw-settings-tier',
          'data-hsw-settings-tier': 'team-quality',
          open: tier2Open,
          onToggle: ev => setTier2Open(Boolean(ev && ev.currentTarget && ev.currentTarget.open)),
          children: [
            jsxs(
              'summary',
              {
                className: 'hsw-settings-tier-summary',
                children: [
                  jsx('span', { children: tf('settings.tier2Title', 'Team & Quality') }, 'lbl'),
                  jsx('span', { className: 'hsw-mono hsw-dim', children: tier2Count ? String(tier2Count) : '' }, 'cnt')
                ]
              },
              'sum'
            ),
            jsxs(
              'div',
              {
                className: 'hsw-settings-group',
                children: [
                  jsx('div', { className: 'hsw-dim hsw-settings-hint', children: tf('settings.tier2Hint', 'Team shape, verification gates, safety policies, and desktop display preferences.') }, 'hint'),
                  tier2Count
                    ? jsx(
                        'div',
                        {
                          className: 'hsw-settings-advanced-list',
                          children: tiers.tier2.map(renderTierEntry)
                        },
                        'list'
                      )
                    : jsx('div', { className: 'hsw-dim hsw-settings-hint', children: tf('settings.tier2Empty', 'Connect to the gateway to edit team and quality settings.') }, 'empty')
                ]
              },
              'body'
            )
          ]
        },
        'tier2'
      ),
      // ── Tier 3 — Expert Budgets, Limits & Opt-Ins (collapsed by default) ──
      jsxs(
        'details',
        {
          className: 'hsw-settings-tier',
          'data-hsw-settings-tier': 'expert',
          open: tier3Open,
          onToggle: ev => setTier3Open(Boolean(ev && ev.currentTarget && ev.currentTarget.open)),
          children: [
            jsxs(
              'summary',
              {
                className: 'hsw-settings-tier-summary',
                children: [
                  jsx('span', { children: tf('settings.tier3Title', 'Expert Budgets, Limits & Opt-Ins') }, 'lbl'),
                  jsx('span', { className: 'hsw-mono hsw-dim', children: tier3Count ? String(tier3Count) : '' }, 'cnt')
                ]
              },
              'sum'
            ),
            jsxs(
              'div',
              {
                className: 'hsw-settings-group',
                children: [
                  jsx('div', { className: 'hsw-dim hsw-settings-hint', children: tf('settings.tier3Hint', 'Advanced ceilings, live runtime limits, experimental opt-ins, and active delegation routes.') }, 'hint'),
                  jsxs(
                    'section',
                    {
                      className: 'hsw-settings-group',
                      'aria-labelledby': 'hsw-settings-limits',
                      'data-hsw-settings-limits': 'root',
                      children: [
                        jsx('h3', { id: 'hsw-settings-limits', className: 'hsw-section-label', children: tf('settings.limitsTitle', 'Live Budgets & Limits') }, 'lh'),
                        jsx('div', { className: 'hsw-dim hsw-settings-hint', children: tf('settings.liveLimitsHint', '0 = unlimited. Changes apply live without editing files.') }, 'lhint'),
                        limitLoadError
                          ? jsx(
                              'div',
                              {
                                className: 'hsw-inline-error',
                                role: 'alert',
                                'data-hsw-limits-load-error': 'true',
                                children: limitLoadError
                              },
                              'lerr'
                            )
                          : null,
                        jsx(
                          'div',
                          {
                            className: 'hsw-settings-advanced-list',
                            children: tiers.tier3Limits.map(renderTierEntry)
                          },
                          'llist'
                        ),
                        confirmResetLimits
                          ? jsxs(
                              'div',
                              {
                                className: 'hsw-settings-confirm-bar',
                                role: 'alertdialog',
                                'aria-label': tf('settings.limitsResetConfirmTitle', 'Reset all live limits to defaults?'),
                                'data-hsw-limits-confirm': 'open',
                                onKeyDown: ev => {
                                  if (ev && ev.key === 'Escape') setConfirmResetLimits(false)
                                },
                                children: [
                                  jsx('span', { children: tf('settings.limitsResetConfirm', 'This clears all saved live limit overrides and restores defaults.') }, 'msg'),
                                  jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: 'hsw-settings-btn',
                                      disabled: resetBusy,
                                      'data-hsw-limits-confirm-cancel': '1',
                                      onClick: () => setConfirmResetLimits(false),
                                      children: tf('settings.cancel', 'Cancel')
                                    },
                                    'no'
                                  ),
                                  jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: 'hsw-settings-btn is-primary',
                                      disabled: resetBusy,
                                      'data-hsw-limits-confirm-yes': '1',
                                      onClick: onResetLimits,
                                      children: resetBusy ? tf('settings.limitsSaving', 'Resetting…') : tf('settings.confirmReset', 'Confirm Reset')
                                    },
                                    'yes'
                                  )
                                ]
                              },
                              'lconfirm'
                            )
                          : jsxs(
                              'div',
                              {
                                className: 'hsw-settings-foot',
                                children: [
                                  limitNotice.text
                                    ? jsx(
                                        'span',
                                        {
                                          className: cn('hsw-settings-status', limitNotice.kind === 'error' && 'is-error', limitNotice.kind === 'saved' && 'is-saved'),
                                          role: limitNotice.kind === 'error' ? 'alert' : 'status',
                                          'data-hsw-limits-status': limitNotice.kind,
                                          children: limitNotice.text
                                        },
                                        'lst'
                                      )
                                    : jsx('span', { className: 'hsw-spacer' }, 'lsp'),
                                  jsx(
                                    'button',
                                    {
                                      type: 'button',
                                      className: 'hsw-settings-btn',
                                      disabled: isSaving,
                                      'data-hsw-limits-reset': '1',
                                      onClick: () => setConfirmResetLimits(true),
                                      children: tf('settings.limitsReset', 'Reset Limits to Defaults')
                                    },
                                    'lrst'
                                  )
                                ]
                              },
                              'lfoot'
                            )
                      ]
                    },
                    'limits-sub'
                  ),
                  tiers.tier3Schema.length
                    ? jsxs(
                        'section',
                        {
                          className: 'hsw-settings-group',
                          'aria-labelledby': 'hsw-settings-expert-schema',
                          children: [
                            jsx('h3', { id: 'hsw-settings-expert-schema', className: 'hsw-section-label', children: tf('settings.expertSchemaTitle', 'Advanced Engine & Opt-Ins') }, 'eh'),
                            jsx('div', { className: 'hsw-dim hsw-settings-hint', children: tf('settings.expertSchemaHint', 'Fine-grained ceilings, opt-in experiments, and compatibility keys.') }, 'ehint'),
                            jsx(
                              'div',
                              {
                                className: 'hsw-settings-advanced-list',
                                children: tiers.tier3Schema.map(renderTierEntry)
                              },
                              'elist'
                            )
                          ]
                        },
                        'expert-sub'
                      )
                    : null,
                  jsxs(
                    'section',
                    {
                      className: 'hsw-settings-group hsw-settings-delegation',
                      'aria-labelledby': 'hsw-settings-delegation',
                      'data-hsw-delegation-routes': 'readonly',
                      children: [
                        jsx('h3', { id: 'hsw-settings-delegation', className: 'hsw-section-label', children: tf('settings.delegationTitle', 'Advanced Delegation Routes (read-only)') }, 'dh'),
                        jsx('div', { className: 'hsw-dim hsw-settings-hint', children: tf('settings.delegationHint', 'Active model routes are managed by Hermes. They are shown here for reference only.') }, 'dhint'),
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
                                      children: jsxs(
                                        'div',
                                        {
                                          className: 'hsw-settings-row-label',
                                          children: [
                                            jsxs(
                                              'div',
                                              {
                                                className: 'hsw-settings-label',
                                                children: [
                                                  jsx('bdi', { children: route.name }, 'rn'),
                                                  route.name === delegation.defaultRoute ? tf('settings.delegationDefault', ' · default') : ''
                                                ]
                                              },
                                              'name'
                                            ),
                                            jsxs(
                                              'div',
                                              {
                                                className: 'hsw-settings-desc hsw-dim',
                                                children: [
                                                  route.description || null,
                                                  route.model
                                                    ? jsx('bdi', { children: `${route.description ? ' · ' : ''}${route.provider ? route.provider + '/' : ''}${route.model}` }, 'rm')
                                                    : null,
                                                  route.reasoningEffort ? `${route.description || route.model ? ' · ' : ''}${t('settings.delegationReasoning', route.reasoningEffort)}` : null,
                                                  route.serviceTier ? `${route.description || route.model || route.reasoningEffort ? ' · ' : ''}${t('settings.delegationTier', route.serviceTier)}` : null
                                                ]
                                              },
                                              'desc'
                                            )
                                          ]
                                        },
                                        'lbl'
                                      )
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
                                    ? tf('settings.delegationEmptyOffline', 'No active routes were returned by this gateway. Configure them in Hermes.')
                                    : tf('settings.delegationEmptyNone', 'No active model routes configured.')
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
                                      children: jsxs(
                                        'div',
                                        {
                                          className: 'hsw-settings-row-label',
                                          children: [
                                            jsxs(
                                              'div',
                                              {
                                                className: 'hsw-settings-label',
                                                children: [
                                                  jsx('bdi', { children: profile.name }, 'pn'),
                                                  profile.name === delegation.defaultProfile ? tf('settings.delegationDefault', ' · default') : ''
                                                ]
                                              },
                                              'name'
                                            ),
                                            profile.description ? jsx('div', { className: 'hsw-settings-desc hsw-dim', children: profile.description }, 'desc') : null
                                          ]
                                        },
                                        'lbl'
                                      )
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
                              jsx('span', { className: 'hsw-dim', children: tf('settings.delegationConfigureCmd', 'Configure in Hermes: ') }, 'lbl'),
                              jsx('code', { className: 'hsw-mono', 'data-hsw-delegation-command': DELEGATION_CONFIG_COMMAND, children: jsx('bdi', { children: DELEGATION_CONFIG_COMMAND }, 'cmd-bdi') }, 'cmd')
                            ]
                          },
                          'cmd'
                        )
                      ]
                    },
                    'delegation'
                  )
                ]
              },
              'body'
            )
          ]
        },
        'tier3'
      ),
      // ── Unified Save Bar (single coherent Save + inline status) ───────────
      jsxs(
        'div',
        {
          className: 'hsw-settings-foot',
          children: [
            status.text
              ? jsx(
                  'span',
                  {
                    className: cn('hsw-settings-status', status.kind === 'error' && 'is-error', status.kind === 'saved' && 'is-saved'),
                    role: status.kind === 'error' ? 'alert' : 'status',
                    'data-hsw-settings-status': status.kind,
                    children: status.text
                  },
                  'st'
                )
              : jsx('span', { className: 'hsw-spacer' }, 'sp'),
            jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-settings-btn',
                disabled: !totalDirtyCount || isSaving,
                onClick: onResetDraft,
                children: tf('settings.reset', 'Reset')
              },
              'reset'
            ),
            jsx(
              'button',
              {
                type: 'button',
                className: 'hsw-settings-btn is-primary',
                'data-hsw-settings-save': totalDirtyCount ? 'dirty' : 'clean',
                disabled: !totalDirtyCount || isSaving,
                onClick: onSave,
                children: saveLabel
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

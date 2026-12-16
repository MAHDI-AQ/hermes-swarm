// ── standalone GET /ui shell mount compatibility (28.21B) ──────────────────
//
// The gateway's authenticated `GET /api/plugins/hermes-swarm/ui` shell serves an HTML page that
// imports this bundle. Desktop already calls `plugin.register(ctx)` and lets the host render the
// `composer.top` surface; the standalone shell has no host, so this module supplies:
//   * `readStandaloneConfig()` — config from `window.__HERMES_SWARM_STANDALONE__` and/or the mount
//     element's `data-*` attributes;
//   * `createStandaloneContext()` — a ctx-compatible REST/WS/i18n/storage/event bridge;
//   * `executeStandaloneMount()` — registers the plugin, captures `composer.top`, and renders it
//     with a supplied (or global) ReactDOM `createRoot`;
//   * automatic boot when the shell sets the global config or renders `#hermes-swarm-standalone`.

export const STANDALONE_MOUNT_ID = 'hermes-swarm-standalone'
export const STANDALONE_GLOBAL = '__HERMES_SWARM_STANDALONE__'
export const STANDALONE_CONFIG_ALIASES = ['__HSW_STANDALONE_CONFIG__', '__HSW_UI_CONFIG__']
export const STANDALONE_API_BASE = '/api/plugins/hermes-swarm'
export const STANDALONE_MOUNT_BUDGET_BYTES = 400 * 1024

function standaloneRoot() {
  return typeof globalThis !== 'undefined' ? globalThis : typeof window !== 'undefined' ? window : {}
}

function queryParam(doc, name) {
  try {
    if (doc && doc.defaultView && doc.defaultView.location && typeof URLSearchParams === 'function') {
      return String(new URLSearchParams(doc.defaultView.location.search || '').get(name) || '')
    }
  } catch {
    /* ignore malformed locations */
  }
  return ''
}

/**
 * Merge shell-injected config (globals win) with mount-element dataset and URL fallbacks.
 * Never touches DOM APIs beyond reads, so it is safe in SSR/tests.
 */
export function readStandaloneConfig(docArg = null) {
  const doc = docArg || (typeof document !== 'undefined' ? document : null)
  const root = standaloneRoot()
  const cfg = {}
  const globals = [STANDALONE_GLOBAL, ...STANDALONE_CONFIG_ALIASES]
  for (const name of globals) {
    const raw = root && root[name]
    if (raw && typeof raw === 'object' && !Array.isArray(raw)) Object.assign(cfg, raw)
    else if (typeof raw === 'string' && raw) cfg.viewer = raw
  }
  let el = null
  if (doc && typeof doc.querySelector === 'function') {
    try {
      el = doc.getElementById(STANDALONE_MOUNT_ID) || doc.querySelector('[data-hsw-standalone]') || doc.querySelector('#hermes-swarm-ui')
    } catch {
      el = null
    }
  }
  if (el && typeof el.getAttribute === 'function') {
    const attr = (datasetKey, attrName) => {
      const ds = el.dataset && el.dataset[datasetKey] !== undefined ? el.dataset[datasetKey] : el.getAttribute(attrName)
      return ds === undefined || ds === null ? '' : String(ds)
    }
    const pick = (key, dsKey, attrName) => {
      if (cfg[key] !== undefined && cfg[key] !== null && String(cfg[key]).trim() !== '') return
      const val = attr(dsKey, attrName)
      if (val) cfg[key] = val
    }
    pick('viewer', 'viewer', 'data-viewer')
    pick('sessionId', 'session', 'data-session')
    pick('storedSessionId', 'storedSession', 'data-stored-session')
    pick('scopeId', 'scope', 'data-scope')
    pick('locale', 'locale', 'data-locale')
    pick('dir', 'dir', 'data-dir')
    pick('apiBase', 'apiBase', 'data-api-base')
    pick('title', 'title', 'data-title')
    if (!cfg.mounted && el.getAttribute('data-hsw-mounted') === '1') cfg.mounted = true
    if (!cfg.standalone) cfg.standalone = true
  }
  const viewer = String(cfg.viewer || cfg.sessionId || queryParam(doc, 'viewer') || queryParam(doc, 'session') || '').trim()
  const sessionId = String(cfg.sessionId || viewer || '').trim()
  const storedSessionId = String(cfg.storedSessionId || cfg.stored_session || queryParam(doc, 'stored_session') || '').trim()
  const scopeId = String(cfg.scopeId || cfg.scope_id || queryParam(doc, 'scope_id') || 'all').trim() || 'all'
  const locale = String(cfg.locale || cfg.lang || queryParam(doc, 'locale') || '').trim()
  const dir = String(cfg.dir || '').trim().toLowerCase()
  return {
    apiBase: String(cfg.apiBase || cfg.api_base || STANDALONE_API_BASE).replace(/\/+$/, ''),
    dir: dir === 'rtl' || dir === 'ltr' ? dir : '',
    locale,
    mounted: Boolean(cfg.mounted),
    scopeId,
    sessionId,
    storedSessionId,
    title: String(cfg.title || 'Hermes Swarm'),
    viewer
  }
}

function standaloneStorage() {
  const memory = new Map()
  return {
    get(key, fallback) {
      try {
        if (typeof window !== 'undefined' && window.localStorage) {
          const raw = window.localStorage.getItem(`hermes-swarm.${key}`)
          return raw === null || raw === undefined ? fallback : JSON.parse(raw)
        }
      } catch {
        /* fall through to memory */
      }
      return memory.has(key) ? memory.get(key) : fallback
    },
    set(key, value) {
      try {
        if (typeof window !== 'undefined' && window.localStorage) {
          window.localStorage.setItem(`hermes-swarm.${key}`, JSON.stringify(value))
          return
        }
      } catch {
        /* fall through to memory */
      }
      memory.set(key, value)
    },
    remove(key) {
      try {
        if (typeof window !== 'undefined' && window.localStorage) window.localStorage.removeItem(`hermes-swarm.${key}`)
      } catch {
        /* ignore */
      }
      memory.delete(key)
    }
  }
}

function absoluteize(apiBase, path, protocol) {
  const base = String(apiBase || STANDALONE_API_BASE).replace(/\/+$/, '')
  const suffix = String(path || '').startsWith('/') ? String(path) : `/${path || ''}`
  if (/^https?:\/\//i.test(base) || /^wss?:\/\//i.test(base)) {
    const swapped = protocol === 'ws' ? base.replace(/^http/i, 'ws') : base
    return `${swapped}${suffix}`
  }
  if (typeof window !== 'undefined' && window.location && window.location.origin && protocol) {
    const origin = String(window.location.origin).replace(/^http/i, protocol === 'ws' ? 'ws' : 'http')
    return `${origin}${base}${suffix}`
  }
  return `${base}${suffix}`
}

/**
 * ctx-compatible bridge for the standalone shell. `ctx.rest`/`ctx.socket` speak the same gateway
 * routes the Desktop host proxies, `ctx.i18n` carries EN/AR bundles and locale events, and
 * `ctx.onEvent` receives server-pushed plugin events (including `settings.changed`).
 */
export function createStandaloneContext(options = {}) {
  const cfg = { ...readStandaloneConfig(options.document || null), ...(options.config || {}) }
  const fetchImpl = options.fetch || (typeof fetch === 'function' ? fetch.bind(standaloneRoot()) : null)
  const storage = options.storage || standaloneStorage()
  const bundles = {}
  const localeListeners = new Set()
  const eventHandlers = new Set()
  const disposers = []
  const registrations = []
  let locale = cfg.locale || 'en'
  const readLocale = () => locale
  const applyDocumentLocale = (next, dir) => {
    try {
      if (typeof document !== 'undefined' && document.documentElement) {
        document.documentElement.setAttribute('lang', next)
        document.documentElement.setAttribute('dir', dir || (/^ar\b/i.test(next) ? 'rtl' : 'ltr'))
      }
    } catch {
      /* ignore read-only documents */
    }
  }
  const translate = (key, ...args) => {
    const table = bundles[locale] || bundles.en || null
    if (table) {
      const value = String(key || '')
        .split('.')
        .reduce((cur, part) => (cur && typeof cur === 'object' ? cur[part] : undefined), table)
      if (typeof value === 'function') return String(value(...args))
      if (typeof value === 'string') return value
    }
    try {
      const own = typeof lookupSwarmCopy === 'function' ? lookupSwarmCopy(locale, key, ...args) : undefined
      if (own !== undefined) return own
    } catch {
      /* ignore */
    }
    return String(key)
  }
  const i18n = {
    get locale() {
      return readLocale()
    },
    getLocale() {
      return readLocale()
    },
    register(bundle) {
      if (bundle && typeof bundle === 'object') Object.assign(bundles, bundle)
    },
    t: translate,
    onLocaleChange(fn) {
      if (typeof fn !== 'function') return () => {}
      localeListeners.add(fn)
      return () => localeListeners.delete(fn)
    },
    setLocale(next, dir) {
      const val = String(next || '').trim()
      if (!val) return
      locale = val
      applyDocumentLocale(val, dir)
      for (const fn of localeListeners) {
        try {
          fn(val)
        } catch {
          /* isolate listeners */
        }
      }
    }
  }
  applyDocumentLocale(locale, cfg.dir)
  const ctx = {
    apiBase: cfg.apiBase,
    config: cfg,
    i18n,
    standalone: true,
    storage,
    rest: async (path, init) => {
      if (!fetchImpl) return { ok: false, error: 'standalone_fetch_unavailable' }
      const url = /^https?:\/\//i.test(String(path)) ? String(path) : absoluteize(cfg.apiBase, path)
      const res = await fetchImpl(url, { credentials: 'same-origin', headers: { accept: 'application/json' }, ...(init || {}) })
      if (!res || !res.ok) {
        const err = new Error(`standalone rest ${res ? res.status : 'error'}`)
        err.status = res ? res.status : 0
        throw err
      }
      const ct = res.headers && typeof res.headers.get === 'function' ? String(res.headers.get('content-type') || '') : ''
      if (ct.includes('application/json')) return await res.json()
      return await res.json()
    },
    socket: (path, onMessage) => {
      const WS = options.WebSocket || (typeof WebSocket !== 'undefined' ? WebSocket : null)
      if (!WS) return () => {}
      let socket = null
      try {
        socket = new WS(absoluteize(cfg.apiBase, path, 'ws'))
      } catch {
        return () => {}
      }
      if (typeof onMessage === 'function') {
        socket.onmessage = ev => {
          try {
            const data = typeof ev.data === 'string' ? JSON.parse(ev.data) : ev.data
            onMessage(data)
          } catch {
            /* ignore malformed frames */
          }
        }
      }
      return () => {
        try {
          socket.close()
        } catch {
          /* ignore */
        }
      }
    },
    onDispose(fn) {
      if (typeof fn === 'function') disposers.push(fn)
      return () => {
        const idx = disposers.indexOf(fn)
        if (idx >= 0) disposers.splice(idx, 1)
      }
    },
    onEvent(pattern, handler) {
      if (typeof handler !== 'function') return () => {}
      const entry = { handler, pattern: String(pattern || '*') }
      eventHandlers.add(entry)
      return () => eventHandlers.delete(entry)
    },
    emit(type, payload) {
      const ev = { payload, type: String(type || '') }
      for (const entry of eventHandlers) {
        const pat = entry.pattern
        let match = pat === '*' || pat === ev.type
        if (!match && pat.endsWith('*')) match = ev.type.startsWith(pat.slice(0, -1))
        if (!match) continue
        try {
          entry.handler(ev)
        } catch {
          /* isolate listeners */
        }
      }
    },
    register(contribution) {
      if (contribution && typeof contribution === 'object') registrations.push(contribution)
      return () => {
        const idx = registrations.indexOf(contribution)
        if (idx >= 0) registrations.splice(idx, 1)
      }
    },
    registerMany(list) {
      const offs = (Array.isArray(list) ? list : []).map(c => ctx.register(c))
      return () => offs.forEach(off => off())
    },
    dispose() {
      while (disposers.length) {
        const fn = disposers.pop()
        try {
          fn()
        } catch {
          /* isolate disposers */
        }
      }
      eventHandlers.clear()
      localeListeners.clear()
    }
  }
  return ctx
}

function resolveCreateRoot(options = {}) {
  if (typeof options.createRoot === 'function') return options.createRoot
  const root = standaloneRoot()
  for (const candidate of [root.__HERMES_SWARM_CREATE_ROOT__, root.__HSW_CREATE_ROOT__]) {
    if (typeof candidate === 'function') return candidate
  }
  for (const namespace of [root.__HERMES_SWARM_REACT_DOM__, root.ReactDOM]) {
    if (namespace && typeof namespace.createRoot === 'function') return namespace.createRoot.bind(namespace)
  }
  return null
}

function resolveMountTarget(target, doc) {
  if (target && typeof target === 'object') return target
  const documentObj = doc || (typeof document !== 'undefined' ? document : null)
  if (!documentObj || typeof documentObj.querySelector !== 'function') return null
  if (typeof target === 'string' && target) {
    try {
      return documentObj.querySelector(target)
    } catch {
      return null
    }
  }
  return documentObj.getElementById(STANDALONE_MOUNT_ID) || documentObj.querySelector('[data-hsw-standalone]') || documentObj.querySelector('#hermes-swarm-ui')
}

/**
 * Mount the plugin into a standalone shell element. Returns a handle
 * `{ ctx, root, config, element, render, unmount }`.
 */
export function executeStandaloneMount(plugin, target, options = {}) {
  const doc = options.document || (typeof document !== 'undefined' ? document : null)
  const element = resolveMountTarget(target, doc)
  if (!element) {
    const err = new Error('standalone_mount_target_not_found')
    err.code = 'standalone_mount_target_not_found'
    throw err
  }
  const cfg = { ...readStandaloneConfig(doc), ...(options.config || {}) }
  const ctx = options.ctx || createStandaloneContext({ ...options, config: cfg, document: doc })
  const captured = []
  const baseRegister = typeof ctx.register === 'function' ? ctx.register.bind(ctx) : null
  const captureCtx = Object.create(ctx)
  captureCtx.register = contribution => {
    captured.push(contribution)
    return baseRegister ? baseRegister(contribution) : () => {}
  }
  const pluginObj = plugin || options.plugin
  if (!pluginObj || typeof pluginObj.register !== 'function') {
    const err = new Error('standalone_plugin_register_missing')
    err.code = 'standalone_plugin_register_missing'
    throw err
  }
  pluginObj.register(captureCtx)
  const createRoot = resolveCreateRoot(options)
  if (!createRoot) {
    const err = new Error('standalone_react_dom_unavailable')
    err.code = 'standalone_react_dom_unavailable'
    throw err
  }
  const surface = captured.find(c => c && c.area === 'composer.top' && typeof c.render === 'function')
  if (!surface) {
    const err = new Error('standalone_surface_missing')
    err.code = 'standalone_surface_missing'
    throw err
  }
  const buildTree = () => {
    const node = surface.render()
    const provider = SdkNs && SdkNs.QueryClientProvider
    const client = SdkNs && SdkNs.queryClient
    if (typeof provider === 'function' && client) return createElement(provider, { client }, node)
    return node
  }
  const root = createRoot(element)
  root.render(buildTree())
  try {
    element.setAttribute('data-hsw-mounted', '1')
    if (cfg.locale) element.setAttribute('lang', cfg.locale)
    if (cfg.dir) element.setAttribute('dir', cfg.dir)
  } catch {
    /* ignore */
  }
  const handle = {
    config: cfg,
    ctx,
    element,
    render: () => root.render(buildTree()),
    root,
    unmount: () => {
      try {
        root.unmount()
      } catch {
        /* ignore */
      }
      try {
        element.removeAttribute('data-hsw-mounted')
      } catch {
        /* ignore */
      }
      if (typeof ctx.dispose === 'function') ctx.dispose()
    }
  }
  if (typeof window !== 'undefined') {
    try {
      window.__HSW_STANDALONE_MOUNTED__ = {
        config: cfg,
        elementId: element.id || '',
        mounted: true,
        version: typeof PLUGIN_VERSION_FALLBACK === 'string' ? PLUGIN_VERSION_FALLBACK : ''
      }
    } catch {
      /* ignore */
    }
  }
  return handle
}

/** True when the page looks like the standalone `GET /ui` shell. */
export function hasStandaloneBootSignal(docArg = null) {
  const doc = docArg || (typeof document !== 'undefined' ? document : null)
  const root = standaloneRoot()
  for (const name of [STANDALONE_GLOBAL, ...STANDALONE_CONFIG_ALIASES]) {
    if (root && root[name]) return true
  }
  if (doc && typeof doc.querySelector === 'function') {
    try {
      if (doc.getElementById(STANDALONE_MOUNT_ID) || doc.querySelector('[data-hsw-standalone]')) return true
    } catch {
      /* ignore */
    }
  }
  return false
}

/**
 * Auto-mount when the shell injected config or rendered the mount element. If the shell's ReactDOM
 * bundle loads later, the shell can call `window.__HSW_STANDALONE_MOUNT__(target, options)`.
 */
export function scheduleStandaloneMount(plugin) {
  if (typeof window === 'undefined' || typeof document === 'undefined') return null
  if (!hasStandaloneBootSignal(document)) return null
  const run = () => {
    try {
      const cfg = readStandaloneConfig(document)
      const target = resolveMountTarget('', document)
      if (!target || cfg.mounted || target.getAttribute('data-hsw-mounted') === '1') return null
      if (cfg.title && document.title !== cfg.title) document.title = cfg.title
      return executeStandaloneMount(plugin, target, { config: cfg, document })
    } catch (err) {
      try {
        window.__HSW_STANDALONE_ERROR__ = String((err && (err.code || err.message)) || err)
      } catch {
        /* ignore */
      }
      return null
    }
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', run, { once: true })
    return null
  }
  return Promise.resolve().then(run)
}

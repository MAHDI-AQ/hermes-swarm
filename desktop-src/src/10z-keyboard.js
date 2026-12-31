// ── keyboard a11y, shortcuts & lazy tab hydration (28.21B) ────────────────
//
// Two contracts live here so the panel, the standalone shell and the verifier can share one set
// of rules:
//   1. Cockpit shortcuts `j / k / r / a / u / 1-6 / Esc` never fire while typing in an input,
//      never steal modified chords (Ctrl/Meta/Alt) and are pure functions of the key event.
//   2. Tabs hydrate lazily: only the active view mounts, first activation is recorded in the
//      hydration ledger, and the initial standalone boot budget stays below 400 KB compressed.

export const COCKPIT_SHORTCUT_KEYS = ['j', 'k', 'r', 'a', 'u', '1', '2', '3', '4', '5', '6', 'Escape']

export const TAB_NUMBER_KEYS = Object.freeze({
  1: 'overview',
  2: 'board',
  3: 'members',
  4: 'files',
  5: 'graph',
  6: 'past'
})

export const LAZY_TAB_BOOT_BUDGET_BYTES = 400 * 1024
export const LAZY_TAB_KEYS = ['overview', 'board', 'members', 'files', 'graph', 'past']
export const LAZY_TAB_HYDRATION = Object.freeze({
  overview: 'eager',
  board: 'on-demand',
  members: 'on-demand',
  files: 'on-demand',
  graph: 'on-demand',
  past: 'on-demand'
})

const hydratedTabs = new Set(['overview'])
const hydrationListeners = new Set()

export function isEditableTarget(target) {
  if (!target || typeof target !== 'object') return false
  const tag = String(target.tagName || '').toUpperCase()
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true
  if (target.isContentEditable) return true
  if (typeof target.getAttribute === 'function') {
    const role = String(target.getAttribute('role') || '').toLowerCase()
    if (role === 'textbox' || role === 'combobox') return true
  }
  if (typeof target.closest === 'function') {
    try {
      if (target.closest('input, textarea, select, [contenteditable="true"], [contenteditable=""], [role="textbox"]')) return true
    } catch {
      /* ignore selector failures on stub targets */
    }
  }
  return false
}

/**
 * Pure cockpit shortcut resolver. Returns `{ type, ... }` or `null`.
 * `j`/`k` step views, `r` refreshes, `a` opens the actions palette, `u` moves the scope up,
 * `1-6` jump to the six primary tabs (including Past), `Esc` closes the topmost layer.
 */
export function resolveCockpitShortcut(event, options = {}) {
  if (!event || event.defaultPrevented) return null
  if (event.isComposing || event.keyCode === 229) return null
  if (options.disabled) return null
  if (event.ctrlKey || event.metaKey || event.altKey) return null
  if (isEditableTarget(event.target)) return null
  const key = String(event.key || '')
  if (key === 'Escape') return { key, type: 'escape' }
  const lower = key.toLowerCase()
  if (lower === 'j') return options.skipTabStep ? null : { delta: 1, key, type: 'tab.step' }
  if (lower === 'k') return options.skipTabStep ? null : { delta: -1, key, type: 'tab.step' }
  if (lower === 'r') return { key, type: 'refresh' }
  if (lower === 'a') return { key, type: 'palette' }
  if (lower === 'u') return { key, type: 'scope.up' }
  if (/^[1-6]$/.test(key)) return { key, tab: TAB_NUMBER_KEYS[key], type: 'tab.select' }
  return null
}

export function isImeComposing(event) {
  return Boolean(event && (event.isComposing || (event.nativeEvent && event.nativeEvent.isComposing) || event.keyCode === 229))
}

const FOCUSABLE_SEL = 'a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'

export function trapDialogTabKey(event, container) {
  if (!event || event.key !== 'Tab' || !container || typeof container.querySelectorAll !== 'function') return false
  const items = [...container.querySelectorAll(FOCUSABLE_SEL)].filter(
    el => el && typeof el.focus === 'function' && (el.offsetParent !== null || el.getClientRects?.().length > 0)
  )
  if (!items.length) return false
  const first = items[0]
  const last = items[items.length - 1]
  const active = typeof document !== 'undefined' ? document.activeElement : null
  if (event.shiftKey) {
    if (!active || active === first || !container.contains(active)) {
      event.preventDefault()
      last.focus()
      return true
    }
  } else if (!active || active === last || !container.contains(active)) {
    event.preventDefault()
    first.focus()
    return true
  }
  return false
}

/** Move through the tab order, wrapping at both ends. Unknown tabs clamp to overview. */
export function cycleCockpitTab(current, delta) {
  const keys = LAZY_TAB_KEYS
  const found = keys.indexOf(String(current || ''))
  const base = found < 0 ? 0 : found
  const step = Number(delta) >= 0 ? 1 : -1
  return keys[(((base + step) % keys.length) + keys.length) % keys.length]
}

/** Arrow, Home, and End navigation inside the roving-tabindex tablist (RTL-aware). */
export function resolveTablistNavigation(event, currentTab, rtl = false) {
  if (!event) return null
  const key = String(event.key || '')
  if (key !== 'ArrowRight' && key !== 'ArrowLeft' && key !== 'Home' && key !== 'End') return null
  const idx = Math.max(0, LAZY_TAB_KEYS.indexOf(String(currentTab || 'overview')))
  const forward = rtl ? -1 : 1
  if (key === 'Home') return LAZY_TAB_KEYS[0]
  if (key === 'End') return LAZY_TAB_KEYS[LAZY_TAB_KEYS.length - 1]
  if (key === 'ArrowRight') return cycleCockpitTab(currentTab, forward)
  return cycleCockpitTab(currentTab, -forward)
}

/** Nearest parent scope in `scopes_tree`, else `'all'` (root). */
export function parentScopeOf(data, scopeId) {
  const current = String(scopeId || '').trim()
  if (!current || current === 'all') return ''
  const tree = data && Array.isArray(data.scopes_tree) ? data.scopes_tree : []
  const idx = tree.findIndex(entry => entry && String(entry.scope_id || '') === current)
  if (idx >= 0) {
    const depth = Number(tree[idx].depth) || 0
    if (depth <= 0) return 'all'
    for (let i = idx - 1; i >= 0; i--) {
      const candidate = tree[i]
      if (candidate && (Number(candidate.depth) || 0) < depth) return String(candidate.scope_id || 'all')
    }
  }
  const active = data && data.active_scope ? String(data.active_scope.scope_id || '') : ''
  if (active && active !== current && active !== 'all') return active
  return 'all'
}

export function markTabHydrated(tab) {
  const key = String(tab || '')
  if (!LAZY_TAB_KEYS.includes(key) || hydratedTabs.has(key)) return false
  hydratedTabs.add(key)
  for (const fn of hydrationListeners) {
    try {
      fn(hydratedTabs.size)
    } catch {
      /* isolate listeners */
    }
  }
  return true
}

export function isTabHydrated(tab) {
  return hydratedTabs.has(String(tab || ''))
}

export function hydratedTabCount() {
  return hydratedTabs.size
}

export function hydratedTabKeys() {
  return [...hydratedTabs]
}

export function subscribeTabHydration(fn) {
  if (typeof fn !== 'function') return () => {}
  hydrationListeners.add(fn)
  return () => hydrationListeners.delete(fn)
}

export function resetTabHydration() {
  hydratedTabs.clear()
  hydratedTabs.add('overview')
  hydrationListeners.clear()
}

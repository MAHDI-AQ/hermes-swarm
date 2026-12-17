// ── locale direction (UX-08) + EN/AR RTL UI state (28.21B) ────────────────

/**
 * Right-to-left locales this cockpit lays out for. Arabic is the shipping target; the rest of the
 * list costs nothing and keeps the direction rule honest when the app locale is Persian, Hebrew,
 * Urdu, Pashto, Kurdish or Sindhi.
 */
const RTL_LOCALE_RE = /^(ar|fa|he|ur|yi|dv|ps|ku|sd|ug)([-_]|$)/i

export const isRtlLocale = locale => RTL_LOCALE_RE.test(String(locale || '').trim())

/** `'rtl'` / `'ltr'` for any locale string; an explicit `dir` value passes through. */
export const resolveTextDir = locale => {
  const raw = String(locale || '').trim().toLowerCase()
  if (raw === 'rtl' || raw === 'ltr') return raw
  return isRtlLocale(raw) ? 'rtl' : 'ltr'
}

/**
 * The app-level i18n context is the only reactive locale source the plugin SDK exposes
 * (`useI18n().locale`). It is absent on older hosts and in the SSR/browser stubs, so the hook is
 * resolved once at module load and every other source is a fallback read.
 */
const useAppI18nHook = typeof SdkNs.useI18n === 'function' ? SdkNs.useI18n : null

/** Locale from `ctx.i18n` (host builds differ), else the app context, else the document. */
function readCockpitLocale(ctx, appLocale) {
  const door = ctx && ctx.i18n ? ctx.i18n : null
  const direct = door ? door.locale || (typeof door.getLocale === 'function' ? door.getLocale() : '') : ''
  if (direct) return String(direct)
  if (appLocale) return String(appLocale)
  if (typeof document !== 'undefined' && document.documentElement) {
    const el = document.documentElement
    const attrDir = String(el.getAttribute('dir') || '').toLowerCase()
    if (attrDir === 'rtl' || attrDir === 'ltr') return attrDir
    const lang = String(el.getAttribute('lang') || '')
    if (lang) return lang
  }
  if (typeof navigator !== 'undefined' && navigator && navigator.language) return String(navigator.language)
  return ''
}

/** Standalone `GET /ui` config locale/dir, when the shell injected one. */
function readStandaloneLocale() {
  try {
    if (typeof readStandaloneConfig === 'function') {
      const cfg = readStandaloneConfig()
      return { locale: String(cfg.locale || ''), dir: String(cfg.dir || '') }
    }
  } catch {
    /* standalone config is optional */
  }
  return { locale: '', dir: '' }
}

/**
 * Reactive locale/direction for the cockpit container. Re-reads on `ctx.i18n.onLocaleChange` (the
 * documented plugin seam), when the app locale context changes, and when the user toggles
 * EN/ع (the persisted override store) or the standalone shell supplies a locale.
 */
function useCockpitLocale(ctx) {
  const appI18n = useAppI18nHook ? useAppI18nHook() : null
  const appLocale = appI18n && appI18n.locale ? String(appI18n.locale) : ''
  const override = typeof useLocaleOverride === 'function' ? useLocaleOverride() : ''
  const [tick, setTick] = useState(0)
  useEffect(() => {
    const door = ctx && ctx.i18n ? ctx.i18n : null
    if (!door || typeof door.onLocaleChange !== 'function') return undefined
    const off = door.onLocaleChange(() => setTick(v => v + 1))
    return typeof off === 'function' ? off : undefined
  }, [ctx])
  const standalone = readStandaloneLocale()
  const effectiveOverride = override || standalone.locale || ''
  const locale = effectiveOverride || readCockpitLocale(ctx, appLocale)
  const dir = standalone.dir && !override ? resolveTextDir(standalone.dir) : resolveTextDir(locale)
  useEffect(() => {
    if (!override || typeof document === 'undefined' || !document.documentElement) return
    const el = document.documentElement
    try {
      el.setAttribute('lang', override)
      el.setAttribute('dir', resolveTextDir(override))
    } catch {
      /* ignore read-only document stubs */
    }
  }, [override])
  const toggleLocale = useCallback(() => {
    const next = isRtlLocale(locale) ? 'en' : 'ar'
    if (typeof setLocaleOverride === 'function') setLocaleOverride(next)
    const door = ctx && ctx.i18n ? ctx.i18n : null
    if (door && typeof door.setLocale === 'function') {
      try {
        door.setLocale(next, resolveTextDir(next))
      } catch {
        /* host locale setter is optional */
      }
    }
    setTick(v => v + 1)
  }, [ctx, locale])
  return { dir, locale, override: Boolean(effectiveOverride), rtl: dir === 'rtl', tick, toggleLocale }
}

/** Reactive text direction for the cockpit container. */
function useCockpitDir(ctx) {
  return useCockpitLocale(ctx).dir
}

/**
 * Translator that keeps the host's copy first, falls back to the plugin's own EN/AR bundles
 * (standalone shells may expose a key-only `usePluginI18n`), and switches bundles immediately
 * when the explicit EN/ع override is active.
 */
function makeCockpitTranslator(hostT, locale, override) {
  const base = typeof hostT === 'function' ? hostT : key => key
  return (key, ...args) => {
    if (override) {
      try {
        const own = typeof lookupSwarmCopy === 'function' ? lookupSwarmCopy(locale, key, ...args) : undefined
        if (own !== undefined) return own
      } catch {
        /* fall through to host */
      }
    }
    let out
    try {
      out = base(key, ...args)
    } catch {
      out = key
    }
    if (typeof out === 'string' && out && out !== key) return out
    if (typeof out === 'number' || typeof out === 'boolean') return String(out)
    try {
      const own = typeof lookupSwarmCopy === 'function' ? lookupSwarmCopy(locale, key, ...args) : undefined
      if (own !== undefined) return own
    } catch {
      /* keep the key */
    }
    return typeof out === 'string' ? out : String(key)
  }
}

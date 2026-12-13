// ── locale direction (UX-08) ──────────────────────────────────────────────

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

/**
 * Reactive text direction for the cockpit container. Re-reads on `ctx.i18n.onLocaleChange` (the
 * documented plugin seam) and when the app locale context changes, so switching to Arabic flips the
 * whole surface without a reload.
 */
function useCockpitDir(ctx) {
  const appI18n = useAppI18nHook ? useAppI18nHook() : null
  const appLocale = appI18n && appI18n.locale ? String(appI18n.locale) : ''
  const [locale, setLocale] = useState(() => readCockpitLocale(ctx, appLocale))
  useEffect(() => {
    setLocale(readCockpitLocale(ctx, appLocale))
    const door = ctx && ctx.i18n ? ctx.i18n : null
    if (!door || typeof door.onLocaleChange !== 'function') return undefined
    const off = door.onLocaleChange(() => setLocale(readCockpitLocale(ctx, appLocale)))
    return typeof off === 'function' ? off : undefined
  }, [ctx, appLocale])
  return resolveTextDir(locale)
}

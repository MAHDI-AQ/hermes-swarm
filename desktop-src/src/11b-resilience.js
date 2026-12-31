// ── React error boundaries (OBS-10) ───────────────────────────────────────
//
// A malformed gateway payload (a member that is a string, a `null` workstream, a diff that is
// actually an object) used to white-screen the whole composer surface because one child threw
// during render. Every cockpit region — the surface, each of the five tabs, the drawers and the
// three canvas graphs — is now mounted inside `SwarmSectionBoundary`, so a bad subtree degrades to
// a "Reload Section" card while the rest of the cockpit keeps streaming.

const SWARM_SECTION_FALLBACK_MSG = 'This section could not render.'

/** The recovery card. Plain DOM only: it must never throw while reporting a throw. */
export function SwarmSectionFallback({ id = '', label = '', t, error, onReload }) {
  const title = label || (typeof t === 'function' ? t('resilience.sectionFailed') : SWARM_SECTION_FALLBACK_MSG)
  const raw = String(
    (error && (error.message || (typeof error.toString === 'function' ? error.toString() : ''))) ||
      error ||
      ''
  )
  const detail = raw.replace(/\s+/g, ' ').trim().slice(0, 180)
  const reloadLabel = typeof t === 'function' ? t('resilience.reloadSection') : 'Reload Section'
  return jsxs('div', {
    className: 'hsw-error-card',
    role: 'alert',
    'data-hsw-section-error': id || 'section',
    children: [
      jsxs('div', { className: 'hsw-error-card-head', children: [jsx('span', { 'aria-hidden': 'true', children: '⚠' }, 'ico'), jsx('span', { className: 'hsw-error-card-title', children: title }, 'ti')] }, 'hd'),
      detail ? jsx('div', { className: 'hsw-error-card-detail hsw-mono', children: detail }, 'dt') : null,
      jsx(
        'button',
        {
          type: 'button',
          className: 'hsw-error-card-btn',
          'data-hsw-reload-section': id || 'section',
          onClick: typeof onReload === 'function' ? onReload : undefined,
          children: reloadLabel
        },
        'btn'
      )
    ]
  })
}

export class SwarmSectionBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { error: null }
    this.handleReload = this.handleReload.bind(this)
  }

  static getDerivedStateFromError(error) {
    return { error: error || new Error('unknown section error') }
  }

  componentDidCatch(error, info) {
    try {
      console.warn(`[hermes-swarm] section "${this.props.id || 'section'}" failed to render:`, (error && error.message) || error, (info && info.componentStack) || '')
    } catch {
      /* logging must never re-throw inside the boundary */
    }
    if (typeof this.props.onError === 'function') {
      try {
        this.props.onError(error, info)
      } catch {
        /* isolate host callbacks */
      }
    }
  }

  componentDidUpdate(prevProps) {
    // A new tab / swarm / payload revision is a fresh section: drop a stale error card so recovery
    // does not require a manual click after the data that broke it is gone.
    if (this.state.error && prevProps.resetKey !== this.props.resetKey) this.setState({ error: null })
  }

  handleReload() {
    this.setState({ error: null })
    if (typeof this.props.onReload === 'function') {
      try {
        this.props.onReload()
      } catch {
        /* isolate host callbacks */
      }
    }
  }

  render() {
    if (this.state.error) {
      return jsx(SwarmSectionFallback, {
        error: this.state.error,
        id: this.props.id || '',
        label: this.props.label || '',
        onReload: this.handleReload,
        t: this.props.t
      })
    }
    return this.props.children === undefined ? null : this.props.children
  }
}

/**
 * Wrap one cockpit region. Transparent on the happy path (renders its children with no extra DOM),
 * so layout, container queries and the SSR/browser contracts are untouched.
 */
export function SwarmSection({ id, label, t, resetKey, onReload, onError, children }) {
  return jsx(SwarmSectionBoundary, { id, label, t, resetKey, onReload, onError, children })
}

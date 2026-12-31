// ── capacity strip (host-reported capacity, plan V25.8) ────────────────────
//
// The board payload carries a `capacity` object owned by the host: profile
// label, admission ceiling, decode width, context limit, latency class and
// queue wait. The cockpit only displays it, never invents host values, and
// renders nothing at all while capacity is unconfigured.

const capacityCount = value => {
  const n = Number(value)
  return Number.isFinite(n) && n > 0 ? Math.round(n) : 0
}

const capacityTokens = value => {
  const n = capacityCount(value)
  if (!n) return ''
  if (n >= 1000000) return `${Math.round(n / 100000) / 10}M`
  if (n >= 1000) return `${Math.round(n / 100) / 10}k`
  return String(n)
}

const capacityDuration = value => {
  if (value === null || value === undefined || value === '') return ''
  const n = Number(value)
  if (!Number.isFinite(n) || n < 0) return ''
  if (n < 1) return `${Math.round(n * 1000)}ms`
  return `${Math.round(n * 10) / 10}s`
}

function capacityModel(data) {
  const cap = data && typeof data === 'object' ? data.capacity : null
  if (!cap || typeof cap !== 'object') return null
  if (cap.configured === false || cap.configured === null || cap.configured === undefined) return null
  const latency = String(cap.latency_class || '').trim().toLowerCase()
  return {
    configured: true,
    profile: String(cap.profile || '').trim(),
    active: capacityCount(cap.active),
    activeSessions: capacityCount(cap.active_sessions),
    queued: capacityCount(cap.queued),
    parked: capacityCount(cap.parked),
    decodeSlots: capacityCount(cap.decode_slots),
    contextLimit: capacityCount(cap.context_limit),
    tpsClass: String(cap.tps_class || '').trim(),
    latency,
    degraded: latency === 'degraded',
    waitP95: Number(cap.wait_p95) > 0 ? Number(cap.wait_p95) : 0
  }
}

function CapacityProfileBadge({ t, capacity }) {
  if (!capacity || !capacity.profile) return null
  return jsxs(
    'span',
    {
      className: 'hsw-cap-profile',
      'data-cap-profile': capacity.profile,
      title: t('capacity.profileTitle', capacity.profile),
      children: [
        jsx('span', { className: 'hsw-cap-profile-k', children: t('capacity.profile') }, 'k'),
        jsx('span', { className: 'hsw-cap-profile-v', children: capacity.profile }, 'v')
      ]
    },
    'cap-profile'
  )
}

function CapacityStrip({ t, capacity }) {
  if (!capacity) return null
  const item = (field, label, value, title, tone) =>
    jsxs(
      'span',
      {
        className: cn('hsw-cap-item', tone === 'warn' && 'is-degraded'),
        'data-cap-field': field,
        title: title || '',
        children: [
          jsx('span', { className: 'hsw-cap-k', children: label }, 'k'),
          jsx('span', { className: cn('hsw-cap-v', !value && 'is-missing'), children: value || '—' }, 'v')
        ]
      },
      field
    )
  const activeValue = capacity.activeSessions > 0 ? `${capacity.active}/${capacity.activeSessions}` : String(capacity.active)
  return jsxs(
    'div',
    {
      className: 'hsw-cap-strip',
      'data-capacity-state': 'configured',
      'aria-label': t('capacity.label'),
      children: [
        jsxs(
          'span',
          {
            className: 'hsw-cap-item hsw-cap-state',
            'data-cap-field': 'state',
            children: [
              jsx('span', { className: 'hsw-cap-dot', 'aria-hidden': 'true' }, 'dot'),
              jsx('span', { className: 'hsw-cap-v', children: t('capacity.configured') }, 'v')
            ]
          },
          'state'
        ),
        item('active', t('capacity.active'), activeValue, t('capacity.activeTitle')),
        item('queued', t('capacity.queued'), String(capacity.queued), t('capacity.queuedTitle')),
        item('parked', t('capacity.parked'), String(capacity.parked), t('capacity.parkedTitle')),
        item(
          'decode_slots',
          t('capacity.decode'),
          capacity.decodeSlots > 0 ? String(capacity.decodeSlots) : '',
          t('capacity.decodeTitle')
        ),
        item('context_limit', t('capacity.context'), capacityTokens(capacity.contextLimit), t('capacity.contextTitle')),
        item(
          'latency_class',
          t('capacity.latency'),
          (() => {
            if (!capacity.latency) return ''
            const key = capacity.latency === 'degraded'
              ? 'capacity.latencyDegraded'
              : capacity.latency === 'normal' || capacity.latency === 'ok' || capacity.latency === 'healthy'
                ? 'capacity.latencyNormal'
                : ''
            if (key) {
              const v = t(key)
              if (v && v !== key) return v
              return capacity.latency === 'degraded' ? 'Degraded' : 'Normal'
            }
            const clean = capacity.latency.replace(/[_-]+/g, ' ').trim()
            return clean ? clean.charAt(0).toUpperCase() + clean.slice(1) : ''
          })(),
          t('capacity.latencyTitle'),
          capacity.degraded ? 'warn' : ''
        ),
        item('wait_p95', t('capacity.waitP95'), capacityDuration(capacity.waitP95), t('capacity.waitP95Title'))
      ]
    },
    'capacity'
  )
}

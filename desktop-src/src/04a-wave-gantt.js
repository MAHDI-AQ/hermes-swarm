// ── Lightweight inline SVG Wave Gantt timeline (pure REST timestamps) ──────

const WaveGanttChart = memo(function WaveGanttChart({ workers, displayMode }) {
  if (displayMode === 'Minimal' || !Array.isArray(workers) || !workers.length) return null
  const maxWave = workers.reduce((m, w) => Math.max(m, Number(w.wave || 0)), 0)
  const hasTiming = workers.some(
    w => w.startedAt > 0 || w.finishedAt > 0 || w.durationMs > 0
  )
  if (maxWave === 0 && !hasTiming) return null

  const sorted = [...workers].sort((a, b) => a.wave - b.wave || a.id.localeCompare(b.id)).slice(0, 40)
  const nowSec = Date.now() / 1000
  const minStart = sorted.reduce(
    (m, w) => (w.startedAt > 0 && w.startedAt < m ? w.startedAt : m),
    Infinity
  )
  const maxEnd = sorted.reduce((m, w) => {
    const end =
      w.finishedAt > 0
        ? w.finishedAt
        : w.startedAt > 0
          ? Math.max(w.startedAt + Math.max(0.05, w.durationMs / 1000), w.status === 'running' ? nowSec : w.startedAt)
          : 0
    return end > m ? end : m
  }, 0)
  const hasWallClock = Number.isFinite(minStart) && maxEnd > minStart
  const span = hasWallClock ? maxEnd - minStart : 1
  const rowH = 18
  const labelW = 104
  const barAreaW = 240
  const svgW = labelW + barAreaW + 16
  const svgH = sorted.length * rowH + 10

  const barColorVar = status => {
    if (status === 'completed' || status === 'integrated') return 'var(--hsw-good-fg)'
    if (status === 'failed' || status === 'blocked' || status === 'refused') return 'var(--hsw-bad-fg)'
    if (status === 'running' || status === 'dispatched') return 'var(--hsw-accent)'
    return 'var(--hsw-border)'
  }

  return jsx(
    'div',
    { className: 'hsw-gantt-wrap', 'data-hsw-wave-gantt': '1' },
    jsx(
      'div',
      { className: 'hsw-section-head' },
      jsx('span', { className: 'hsw-section-label' }, `Wave Timeline (${maxWave + 1} wave${maxWave > 0 ? 's' : ''})`)
    ),
    jsx(
      'div',
      { className: 'hsw-gantt-scroll' },
      jsx(
        'svg',
        {
          width: '100%',
          height: svgH,
          viewBox: `0 0 ${svgW} ${svgH}`,
          preserveAspectRatio: 'xMinYMin meet',
          role: 'img',
          'aria-label': 'Swarm wave execution timeline'
        },
        sorted.map((w, idx) => {
          const y = idx * rowH + 4
          let xPct = 0.8 + (w.wave / Math.max(1, maxWave + 1)) * 0.16
          let wPct = 0.16 / Math.max(1, maxWave + 1)
          if (hasWallClock && w.startedAt > 0) {
            const end =
              w.finishedAt > 0
                ? w.finishedAt
                : w.status === 'running'
                  ? Math.max(w.startedAt + 0.05, nowSec)
                  : w.startedAt + Math.max(0.05, w.durationMs / 1000)
            xPct = Math.max(0, Math.min(0.74, ((w.startedAt - minStart) / span) * 0.78))
            wPct = Math.max(0.04, Math.min(0.78 - xPct, ((end - w.startedAt) / span) * 0.78))
          } else if (!hasWallClock) {
            xPct = (w.wave / Math.max(1, maxWave + 1)) * 0.9
            wPct = 0.9 / Math.max(1, maxWave + 1)
          }
          return jsx(
            'g',
            { key: w.id },
            jsx(
              'text',
              { x: 2, y: y + 11, fontSize: 10, fill: 'var(--hsw-fg-muted)' },
              `W${w.wave} ${clipText(w.id, 12)}`
            ),
            jsx('rect', {
              x: labelW + xPct * barAreaW,
              y: y + 2,
              width: Math.max(6, wPct * barAreaW),
              height: 11,
              rx: 3,
              fill: barColorVar(w.status)
            })
          )
        })
      )
    )
  )
})

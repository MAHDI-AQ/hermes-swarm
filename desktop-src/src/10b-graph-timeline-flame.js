function ScrubberTrack({ events, cursor, onScrub, t = null }) {
  const trackRef = useRef(null)
  const count = events.length

  const seekFromClientX = useCallback(
    clientX => {
      const node = trackRef.current
      if (!node || count <= 1) return
      const rect = node.getBoundingClientRect()
      if (!rect.width) return
      const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width))
      onScrub(Math.round(ratio * (count - 1)))
    },
    [count, onScrub]
  )

  const onPointerDown = useCallback(
    e => {
      if (count <= 1) return
      e.preventDefault()
      seekFromClientX(e.clientX)
      const onMove = ev => seekFromClientX(ev.clientX)
      const onUp = () => {
        window.removeEventListener('pointermove', onMove)
        window.removeEventListener('pointerup', onUp)
      }
      window.addEventListener('pointermove', onMove)
      window.addEventListener('pointerup', onUp)
    },
    [count, seekFromClientX]
  )

  const ratio = count > 1 ? Math.max(0, Math.min(1, cursor / (count - 1))) : 1
  const pct = ratio * 100

  const posLbl = typeof t === 'function' ? t('timeline.position') : ''
  return jsxs('div', {
    ref: trackRef,
    role: 'slider',
    tabIndex: count > 1 ? 0 : -1,
    className: cn('hsw-scrubber-track', count <= 1 && 'is-disabled'),
    dir: 'ltr',
    'aria-label': posLbl && posLbl !== 'timeline.position' ? posLbl : 'Timeline position',
    'aria-valuemin': 0,
    'aria-valuemax': Math.max(0, count - 1),
    'aria-valuenow': Math.max(0, cursor),
    onPointerDown,
    onKeyDown: e => {
      if (count <= 1) return
      if (e.key === 'ArrowLeft') {
        e.preventDefault()
        onScrub(Math.max(0, cursor - 1))
      } else if (e.key === 'ArrowRight') {
        e.preventDefault()
        onScrub(Math.min(count - 1, cursor + 1))
      } else if (e.key === 'Home') {
        e.preventDefault()
        onScrub(0)
      } else if (e.key === 'End') {
        e.preventDefault()
        onScrub(count - 1)
      }
    },
    children: [
      jsx('div', { className: 'hsw-scrubber-rail' }, 'rail'),
      jsx('div', { className: 'hsw-scrubber-fill', style: { transform: `scaleX(${ratio.toFixed(4)})` } }, 'fill'),
      ...events.map((ev, idx) => {
        if (count <= 1) return null
        if (ev.kind !== 'need_decision' && ev.kind !== 'verdict_fail') return null
        const tickPct = (idx / (count - 1)) * 100
        const insetInlineStart = `clamp(3px, ${tickPct.toFixed(3)}%, calc(100% - 3px))`
        return jsx('span', { className: 'hsw-scrubber-tick', style: { insetInlineStart } }, `tk-${ev.seq}`)
      }),
      jsx(
        'div',
        {
          className: 'hsw-scrubber-thumb-pos',
          style: { insetInlineStart: `clamp(5px, ${pct.toFixed(3)}%, calc(100% - 5px))`, transform: 'translate3d(0, 0, 0)' },
          children: jsx('span', { className: 'hsw-scrubber-thumb' })
        },
        'thumb'
      )
    ]
  })
}

function buildTimelineModel(graph, state, replay, criticalOnly, t) {
  const d = state || {}
  const g = graph || {}
  const tl = (g && g.timeline) || {}
  const atLiveHead = Boolean(!replay || replay.activeEvent == null || (Array.isArray(tl.events) && tl.events.length && replay.activeEvent === tl.events[tl.events.length - 1]))
  const cutoffTs = !atLiveHead && replay && replay.activeEvent && Number(replay.activeEvent.ts) > 0 ? Number(replay.activeEvent.ts) : Infinity

  const criticalSteps = new Set(Array.isArray(tl.critical_path_steps) ? tl.critical_path_steps.map(s => String(s)) : [])
  const rawLanes = Array.isArray(tl.lanes) && tl.lanes.length ? tl.lanes : null
  const nodeById = new Map()
  for (const n of (replay && replay.nodes) || g.nodes || []) {
    if (n && n.id) nodeById.set(String(n.id), n)
  }

  let lanes = []
  if (rawLanes) {
    lanes = rawLanes.map((ln, idx) => {
      const spans = Array.isArray(ln.spans) ? ln.spans : []
      const handoffs = Array.isArray(ln.handoffs) ? ln.handoffs : []
      const nodeMatch = nodeById.get(String(ln.id || ln.session || ln.label)) || null
      const normSpans = spans
        .map((sp, sIdx) => ({
          id: String(sp.id || `${sp.step_id || idx}-${sIdx}`),
          step_id: sp.step_id != null ? String(sp.step_id) : '',
          start_ts: Number(sp.start_ts ?? sp.started_ts ?? 0),
          end_ts: Number(sp.end_ts ?? sp.ended_ts ?? sp.finished_ts ?? sp.start_ts ?? 0),
          state: String(sp.state || sp.status || sp.kind || ln.display_state || ln.state || 'done').toLowerCase(),
          label: String(sp.label || sp.title || ln.role_profile || ''),
          handoff_seq: Number(sp.handoff_seq || 0),
          critical: Boolean(sp.critical || (sp.step_id != null && criticalSteps.has(String(sp.step_id))))
        }))
        .filter(sp => sp.start_ts <= cutoffTs)
      const mergedHandoffs = []
      const seenHandoffSeq = new Set()
      for (const hf of handoffs) {
        const seq = Number(hf.seq || hf.board_seq || 0)
        const ts = Number(hf.ts || 0)
        if (!seq || ts > cutoffTs || seenHandoffSeq.has(seq)) continue
        seenHandoffSeq.add(seq)
        mergedHandoffs.push({
          seq,
          ts,
          to_label: cleanHandle(hf.to_label || hf.to_id || ''),
          summary: cleanUiText(hf.summary || '')
        })
      }
      for (const sp of normSpans) {
        if (!sp.handoff_seq || sp.end_ts > cutoffTs || seenHandoffSeq.has(sp.handoff_seq)) continue
        seenHandoffSeq.add(sp.handoff_seq)
        mergedHandoffs.push({
          seq: sp.handoff_seq,
          ts: sp.end_ts,
          to_label: '',
          summary: cleanUiText(sp.label || '')
        })
      }
      return {
        id: String(ln.id || ln.session || ln.label || `lane-${idx}`),
        label: cleanHandle(ln.label || ln.name || (nodeMatch && nodeMatch.label) || `agent-${idx + 1}`),
        avatar_role: ln.avatar_role || (nodeMatch && nodeMatch.avatar_role) || normalizeAvatarRole('', ln.role_profile || '', ln.label),
        role_profile: friendlyRoleLabel(ln.role_profile || (nodeMatch && nodeMatch.role_profile) || ''),
        session: ln.session || (nodeMatch && nodeMatch.session) || '',
        state: ln.display_state || ln.state || (nodeMatch && (nodeMatch.replayState || nodeMatch.state)) || 'idle',
        spans: normSpans,
        handoffs: mergedHandoffs
      }
    })
  } else {
    const events = Array.isArray(tl.events) ? tl.events.filter(ev => (Number(ev.ts) || 0) <= cutoffTs) : []
    const actorIds = []
    const actorMeta = new Map()
    const pushActor = (id, meta) => {
      if (!id) return
      const key = String(id)
      if (!actorMeta.has(key)) {
        actorIds.push(key)
        actorMeta.set(key, meta)
      }
    }
    if (g.center && g.center.id) {
      pushActor(g.center.id, {
        id: g.center.id,
        label: g.center.label || 'primary',
        avatar_role: g.center.avatar_role || 'primary',
        role_profile: friendlyRoleLabel(g.center.avatar_role || g.center.label || 'primary'),
        session: g.center.session || '',
        state: (replay && replay.centerState) || g.center.state || 'active',
        started_ts: g.center.started_ts || 0
      })
    }
    for (const n of (replay && replay.nodes) || g.nodes || []) {
      pushActor(n.id, {
        id: n.id,
        label: n.label,
        avatar_role: n.avatar_role || 'coder',
        role_profile: friendlyRoleLabel(n.role_profile || ''),
        session: n.session || '',
        state: n.replayState || n.state || 'idle',
        started_ts: n.started_ts || 0
      })
    }
    const baseMaxTs = events.reduce((mx, ev) => Math.max(mx, Number(ev.ts) || 0), 0) || Math.round(Date.now() / 1000)
    const baseMinTs = events.reduce((mn, ev) => (Number(ev.ts) > 0 ? Math.min(mn, Number(ev.ts)) : mn), Infinity)
    const fallbackStart = Number.isFinite(baseMinTs) ? baseMinTs : baseMaxTs - 60

    lanes = actorIds.map((id, idx) => {
      const m = actorMeta.get(id)
      const myEvents = events.filter(ev => String(ev.from_id || '') === id || (Array.isArray(ev.targets) && ev.targets.map(String).includes(id)))
      const firstTs = Number(m.started_ts) > 0 ? Number(m.started_ts) : myEvents.length ? Number(myEvents[0].ts) || fallbackStart : fallbackStart + idx * 4
      const lastTs = myEvents.length ? Number(myEvents[myEvents.length - 1].ts) || baseMaxTs : firstTs + (isWorkingState(m.state) ? 18 : 8)
      const stLower = String(m.state || '').toLowerCase()
      const crit = criticalSteps.has(id) || isWorkingState(stLower) || stLower === 'blocked' || stLower === 'error'
      return {
        id,
        label: cleanHandle(m.label || id),
        avatar_role: m.avatar_role || 'coder',
        role_profile: m.role_profile || '',
        session: m.session || '',
        state: stLower,
        spans: [
          {
            id: `${id}-span`,
            step_id: '',
            start_ts: firstTs,
            end_ts: Math.max(firstTs + 2, lastTs),
            state: stLower,
            label: m.role_profile || stateWord(typeof t === 'function' ? t : k => k, { state: stLower }),
            critical: crit
          }
        ],
        handoffs: myEvents
          .filter(ev => String(ev.from_id || '') === id)
          .map(ev => ({
            seq: Number(ev.seq || 0),
            ts: Number(ev.ts) || firstTs,
            to_label: cleanHandle((Array.isArray(ev.to_labels) && ev.to_labels[0]) || ev.to_label || (ev.targets && ev.targets[0]) || ''),
            summary: cleanUiText(ev.summary || '')
          }))
      }
    })
  }

  let minTs = Infinity
  let maxTs = -Infinity
  for (const ln of lanes) {
    for (const sp of ln.spans) {
      if (sp.start_ts > 0) minTs = Math.min(minTs, sp.start_ts)
      if (sp.end_ts > 0) maxTs = Math.max(maxTs, sp.end_ts)
      if (sp.end_ts > 0) minTs = Math.min(minTs, sp.end_ts)
    }
    for (const hf of ln.handoffs) {
      if (hf.ts > 0) {
        minTs = Math.min(minTs, hf.ts)
        maxTs = Math.max(maxTs, hf.ts)
      }
    }
  }
  if (!Number.isFinite(minTs) || !Number.isFinite(maxTs)) {
    minTs = 0
    maxTs = Math.max(10, lanes.length * 10)
    lanes.forEach((ln, idx) => {
      if (!ln.spans.length) {
        ln.spans.push({
          id: `${ln.id}-default`,
          step_id: '',
          start_ts: idx * 6,
          end_ts: idx * 6 + 8,
          state: ln.state || 'idle',
          label: ln.role_profile || '',
          critical: criticalOnly ? false : true
        })
      }
    })
  }
  const totalSpan = Math.max(1, maxTs - minTs)
  const hasAnyCritical = lanes.some(ln => ln.spans.some(sp => sp.critical))
  return { lanes, minTs, maxTs, totalSpan, hasAnyCritical }
}

const TIMELINE_LANE_PAGE = 15

const timelineLanePriority = ln => {
  const st = String((ln && ln.state) || 'idle').toLowerCase()
  if (st === 'blocked' || st === 'error' || st === 'failed' || st === 'waiting_escalation') return 0
  if (isWorkingState(st) || st === 'active') return 1
  if (st === 'waiting' || st === 'queued' || st === 'pending' || st === 'standby') return 2
  if (isCancelledState(st)) return 3
  return 4
}

const TimelineCanvas = memo(function TimelineCanvas({
  graph,
  state,
  replay,
  criticalOnly = false,
  onSelectMember,
  onOpenBoardSeq,
  onHoverNode,
  t
}) {
  const [laneCap, setLaneCap] = useState(TIMELINE_LANE_PAGE)
  const model = useMemo(() => buildTimelineModel(graph, state, replay, criticalOnly, t), [graph, state, replay, criticalOnly, t])
  const { lanes, minTs, totalSpan, hasAnyCritical } = model
  const sortedLanes = useMemo(() => {
    if (lanes.length <= TIMELINE_LANE_PAGE) return lanes
    return lanes.slice().sort((a, b) => timelineLanePriority(a) - timelineLanePriority(b))
  }, [lanes])
  const visibleLanes = useMemo(
    () => (sortedLanes.length > laneCap ? sortedLanes.slice(0, laneCap) : sortedLanes),
    [sortedLanes, laneCap]
  )
  const hiddenLanes = sortedLanes.length - visibleLanes.length

  if (!lanes.length) {
    return jsx(
      'div',
      {
        className: 'hsw-graph-stage hsw-timeline-stage',
        children: jsx(PanelEmpty, { icon: 'graph', title: t('graph.timeline'), description: t('timeline.empty') }, 'empty')
      },
      'tl-empty'
    )
  }

  return jsxs('div', {
    className: 'hsw-graph-stage hsw-timeline-stage',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-tl-axis hsw-mono',
          children: [
            jsx('span', { children: '0s' }, 's'),
            jsx('span', { children: t('timeline.duration', Math.max(1, Math.round(totalSpan))) }, 'e')
          ]
        },
        'axis'
      ),
      jsx(
        'div',
        {
          className: 'hsw-tl-list',
          'data-tl-window': String(visibleLanes.length),
          'data-tl-total': String(sortedLanes.length),
          children: visibleLanes.map(ln => {
            const st = String(ln.state || 'idle').toLowerCase()
            const stCls = isWorkingState(st)
              ? 'is-working'
              : isCancelledState(st)
                ? 'is-cancelled'
                : st === 'blocked' || st === 'error' || st === 'failed'
                  ? 'is-blocked'
                  : st === 'done' || st === 'retired'
                    ? 'is-done'
                    : 'is-waiting'
            const laneCrit = ln.spans.some(sp => sp.critical)
            const laneDimmed = Boolean(criticalOnly && hasAnyCritical && !laneCrit)
            return jsxs(
              'div',
              {
                className: cn('hsw-tl-row', laneDimmed && 'is-dimmed'),
                children: [
                  jsxs(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-tl-actor',
                      disabled: !ln.session,
                      title: ln.session ? t('graph.openMember', ln.label) : ln.label,
                      onMouseEnter: () => onHoverNode && onHoverNode(ln.id),
                      onMouseLeave: () => onHoverNode && onHoverNode(null),
                      onClick: () => ln.session && onSelectMember && onSelectMember(ln.session),
                      children: [
                        jsx(
                          RoleAvatar,
                          {
                            role: ln.avatar_role || 'coder',
                            memberName: ln.label || '',
                            size: 32,
                            retired: st === 'retired',
                            state: ln.state || '',
                            seed: ln.session || ln.id || ln.label
                          },
                          'av'
                        ),
                        jsxs(
                          'span',
                          {
                            className: 'hsw-tl-actor-meta',
                            children: [
                              jsx('span', { className: 'hsw-tl-name', children: jsx('bdi', { dir: 'ltr', children: `@${ln.label}` }) }, 'nm'),
                              ln.role_profile ? jsx('span', { className: 'hsw-tl-role', children: ln.role_profile }, 'rl') : null
                            ]
                          },
                          'meta'
                        )
                      ]
                    },
                    'actor'
                  ),
                  jsxs(
                    'div',
                    {
                      className: 'hsw-tl-track',
                      children: [
                        ...(ln.spans.length
                          ? ln.spans.map((sp, i) => {
                              const leftPct = Math.max(0, Math.min(96, ((sp.start_ts - minTs) / totalSpan) * 100))
                              const endTs = Math.max(sp.start_ts, sp.end_ts)
                              const rawW = ((endTs - sp.start_ts) / totalSpan) * 100
                              const widthPct = Math.max(3.5, Math.min(100 - leftPct, rawW))
                              const spState = String(sp.state || st).toLowerCase()
                              const spCls = isWorkingState(spState)
                                ? 'is-working'
                                : isCancelledState(spState)
                                  ? 'is-cancelled'
                                  : spState === 'blocked' || spState === 'error' || spState === 'failed'
                                    ? 'is-blocked'
                                    : spState === 'done' || spState === 'retired'
                                      ? 'is-done'
                                      : stCls
                              const dimBar = Boolean(criticalOnly && hasAnyCritical && !sp.critical)
                              const durSec = Math.max(1, Math.round(endTs - sp.start_ts))
                              return jsx(
                                'span',
                                {
                                  className: cn('hsw-tl-bar', spCls, sp.critical && 'is-critical', dimBar && 'is-dimmed'),
                                  style: { left: `${leftPct.toFixed(2)}%`, width: `${widthPct.toFixed(2)}%` },
                                  title: `${sp.label || ln.label} · ${t('timeline.duration', durSec)}`,
                                  children: widthPct >= 14 && sp.label ? jsx('span', { className: 'hsw-tl-bar-lbl', children: sp.label }, 'l') : null
                                },
                                sp.id || `sp-${i}`
                              )
                            })
                          : [
                              jsx(
                                'span',
                                {
                                  className: cn('hsw-tl-bar', stCls),
                                  style: { left: '0%', width: '12%' }
                                },
                                'empty-bar'
                              )
                            ]),
                        ...ln.handoffs.map((hf, hi) => {
                          if (!hf.seq) return null
                          const dotPct = Math.max(1.5, Math.min(97.5, ((hf.ts - minTs) / totalSpan) * 100))
                          return jsx(
                            'button',
                            {
                              type: 'button',
                              className: 'hsw-tl-dot hsw-mono',
                              style: { left: `${dotPct.toFixed(2)}%` },
                              title: `${t('graph.openPost', hf.seq)}${hf.summary ? ` — ${hf.summary}` : ''}`,
                              onClick: () => onOpenBoardSeq && onOpenBoardSeq(hf.seq),
                              children: t('timeline.handoff', hf.seq)
                            },
                            `hf-${hf.seq}-${hi}`
                          )
                        })
                      ]
                    },
                    'track'
                  )
                ]
              },
              ln.id
            )
          })
        },
        'list'
      ),
      sortedLanes.length > TIMELINE_LANE_PAGE
        ? jsxs(
            'div',
            {
              className: 'hsw-more-bar',
              'data-tl-more': '1',
              children: [
                jsx('span', { className: 'hsw-dim hsw-mono', children: t('timeline.lanesCount', visibleLanes.length, sortedLanes.length) }, 'cnt'),
                hiddenLanes > 0
                  ? jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-btn hsw-more-btn',
                        onClick: () => setLaneCap(c => c + TIMELINE_LANE_PAGE),
                        children: t('timeline.showMoreLanes', Math.min(TIMELINE_LANE_PAGE, hiddenLanes))
                      },
                      'more'
                    )
                  : jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-btn hsw-more-btn',
                        onClick: () => setLaneCap(TIMELINE_LANE_PAGE),
                        children: t('overview.rev.showLess')
                      },
                      'less'
                    )
              ]
            },
            'tl-more'
          )
        : null
    ]
  })
})

const FLAME_ROW_PAGE = 80

const FlamegraphCanvas = memo(function FlamegraphCanvas({
  flameData,
  flameError = null,
  onRetryFlame = null,
  state,
  criticalOnly = false,
  onSelectMember,
  t
}) {
  const [metric, setMetric] = useState('time')
  const [flameLimit, setFlameLimit] = useState(FLAME_ROW_PAGE)
  const flameScopeKey = (state && (state.scope_id || state.root_swarm_id)) || ''
  useEffect(() => {
    setFlameLimit(FLAME_ROW_PAGE)
  }, [flameData, flameScopeKey])

  const memberNameBySession = useMemo(() => {
    const map = new Map()
    const list = state && Array.isArray(state.members) ? state.members : []
    for (const m of list) {
      if (!m) continue
      const nm = label(m)
      if (m.session) map.set(String(m.session), nm)
      if (m.tip_session_id) map.set(String(m.tip_session_id), nm)
    }
    return map
  }, [state && state.members])

  const rawRows = useMemo(() => {
    const rawSpans = flameData && Array.isArray(flameData.spans) ? flameData.spans : null
    if (rawSpans && rawSpans.length) {
      return rawSpans.map((sp, idx) => {
        const spanId = String(sp.span_id || sp.id || `span:${idx}`)
        const rawParent = sp.parent_id != null && String(sp.parent_id).trim() ? String(sp.parent_id).trim() : null
        const rawMember = String(sp.session || sp.member_session || sp.member || '').trim()
        const session = rawMember && rawMember !== 'unassigned' && rawMember !== 'system' ? rawMember : ''
        const memberHandle = session && memberNameBySession.has(session) ? memberNameBySession.get(session) : rawMember
        const title = String(sp.title || sp.label || memberHandle || sp.name || sp.role || `span-${idx + 1}`)
        return {
          key: spanId,
          spanId,
          parentId: rawParent && rawParent !== spanId ? rawParent : null,
          session,
          memberHandle: memberHandle && memberHandle !== 'unassigned' ? memberHandle : '',
          title,
          kind: String(sp.kind || 'step'),
          status: String(sp.status || '').toLowerCase(),
          startMs: Math.max(0, Number(sp.start_ms ?? sp.offset_ms ?? 0) || 0),
          durMs: Math.max(0, Number(sp.dur_ms ?? sp.latency_ms ?? sp.duration_ms ?? 0) || 0),
          tokens: Math.max(0, Number(sp.tokens ?? sp.total_tokens ?? 0) || 0),
          costUsd: Math.max(0, Number(sp.cost_usd || 0) || 0),
          critical: Boolean(sp.is_critical_path || sp.critical || sp.on_critical_path)
        }
      })
    }
    const members = (state && Array.isArray(state.members) ? state.members : []).filter(Boolean)
    const maxTok = Math.max(1, ...members.map(m => Number((m.telemetry && (m.telemetry.tokens || m.telemetry.proc)) || 0) || 0))
    return members.map((m, idx) => {
      const tok = Math.max(0, Number((m.telemetry && (m.telemetry.tokens || m.telemetry.proc)) || 0) || 0)
      const dur = Math.max(0, Number((m.telemetry && (m.telemetry.dur_ms || m.telemetry.duration_ms)) || 0) || 0)
      const sid = String(m.session || `member:${idx}`)
      const nm = label(m)
      return {
        key: sid,
        spanId: sid,
        parentId: null,
        session: String(m.session || ''),
        memberHandle: nm,
        title: String(m.objective || nm || m.role || `agent-${idx + 1}`),
        kind: String(m.role_profile || m.kind || 'member'),
        status: String(m.display_state || m.state || '').toLowerCase(),
        startMs: 0,
        durMs: dur,
        tokens: tok,
        costUsd: Math.max(0, Number((m.telemetry && m.telemetry.cost_usd) || 0) || 0),
        critical: tok >= maxTok * 0.55 || Boolean(m.is_coordinator)
      }
    })
  }, [flameData, state, memberNameBySession])

  const { ordered, totalDurMs, maxTokens } = useMemo(() => {
    const byId = new Map()
    for (const r of rawRows) byId.set(r.spanId, r)

    // Keep ancestors of critical spans visible so the hierarchy remains intact under Critical Only.
    let keptIds = null
    if (criticalOnly) {
      keptIds = new Set()
      for (const r of rawRows) {
        if (!r.critical) continue
        let cur = r
        const guard = new Set()
        while (cur && !guard.has(cur.spanId)) {
          guard.add(cur.spanId)
          keptIds.add(cur.spanId)
          cur = cur.parentId ? byId.get(cur.parentId) || null : null
        }
      }
    }

    const activeRows = keptIds ? rawRows.filter(r => keptIds.has(r.spanId)) : rawRows
    const activeById = new Map()
    for (const r of activeRows) activeById.set(r.spanId, r)

    const childrenMap = new Map()
    const roots = []
    for (const r of activeRows) {
      const hasParent = r.parentId && activeById.has(r.parentId)
      if (hasParent) {
        let list = childrenMap.get(r.parentId)
        if (!list) {
          list = []
          childrenMap.set(r.parentId, list)
        }
        list.push(r)
      } else {
        roots.push(r)
      }
    }

    const cmp = (a, b) => {
      if (metric === 'tokens') {
        const diff = b.tokens - a.tokens
        if (diff !== 0) return diff
      }
      const startDiff = a.startMs - b.startMs
      if (startDiff !== 0) return startDiff
      return b.durMs - a.durMs
    }

    roots.sort(cmp)
    for (const list of childrenMap.values()) list.sort(cmp)

    const flat = []
    const visited = new Set()
    const visit = (startNode, startDepth) => {
      if (!startNode || visited.has(startNode.spanId)) return
      const stack = [{ node: startNode, depth: startDepth }]
      while (stack.length > 0) {
        const { node, depth } = stack.pop()
        if (!node || visited.has(node.spanId)) continue
        visited.add(node.spanId)
        const kids = childrenMap.get(node.spanId) || []
        flat.push({
          ...node,
          depth,
          hasChildren: kids.length > 0,
          isAncestorOnly: Boolean(criticalOnly && !node.critical)
        })
        const nextDepth = Math.min(8, depth + 1)
        for (let i = kids.length - 1; i >= 0; i -= 1) {
          const k = kids[i]
          if (k && !visited.has(k.spanId)) stack.push({ node: k, depth: nextDepth })
        }
      }
    }

    for (const root of roots) visit(root, 0)
    // Cycle fallback: ensure no span is silently dropped if parent pointers form a cycle.
    for (const r of activeRows) {
      if (!visited.has(r.spanId)) visit(r, 0)
    }

    const reportedTotalDur = Number(flameData && flameData.total_dur_ms) || 0
    const computedEnd = Math.max(0, ...activeRows.map(r => r.startMs + r.durMs))
    const totDur = Math.max(1, reportedTotalDur, computedEnd)
    const maxTok = Math.max(1, ...activeRows.map(r => r.tokens))

    return { ordered: flat, totalDurMs: totDur, maxTokens: maxTok }
  }, [rawRows, criticalOnly, metric, flameData])

  if (!ordered.length) {
    return jsxs('div', {
      className: 'hsw-flame-empty hsw-dim',
      children: [
        flameError
          ? jsxs('div', {
              className: 'hsw-flame-error',
              role: 'alert',
              children: [
                jsx('span', { children: flameError.message || t('timeline.flameLoadFailed') }, 'msg'),
                flameError.retryable && typeof onRetryFlame === 'function'
                  ? jsx('button', { type: 'button', className: 'hsw-link', onClick: onRetryFlame, children: t('band.retry') }, 'ret')
                  : null
              ]
            }, 'err')
          : null,
        jsx('div', { children: t('v20.flameEmpty') }, 'emp')
      ]
    })
  }

  const retrySpansCount = Array.isArray(flameData && flameData.retry_spans)
    ? flameData.retry_spans.length
    : Number((flameData && flameData.edge_counts && flameData.edge_counts.retry) || 0)
  const totalEdgesCount = flameData && flameData.edge_counts && typeof flameData.edge_counts === 'object'
    ? Object.values(flameData.edge_counts).reduce((s, n) => s + (Number(n) || 0), 0)
    : Array.isArray(flameData && flameData.edges) ? flameData.edges.length : 0

  const visibleRows = ordered.slice(0, flameLimit)
  const hiddenRows = Math.max(0, ordered.length - visibleRows.length)

  return jsxs('div', {
    className: 'hsw-flame-wrap',
    'data-flame-metric': metric,
    children: [
      flameError
        ? jsxs('div', {
            className: 'hsw-flame-error',
            role: 'alert',
            children: [
              jsx('span', { children: flameError.message || t('timeline.flameLoadFailed') }, 'msg'),
              flameError.retryable && typeof onRetryFlame === 'function'
                ? jsx('button', { type: 'button', className: 'hsw-link', onClick: onRetryFlame, children: t('band.retry') }, 'ret')
                : null
            ]
          }, 'err')
        : null,
      jsxs(
        'div',
        {
          className: 'hsw-flame-toolbar',
          role: 'group',
          'aria-label': t('v20.flamegraph'),
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-seg hsw-flame-mode-toggle',
                children: [
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: cn('hsw-seg-btn', metric === 'time' && 'is-on'),
                      'aria-pressed': metric === 'time',
                      'data-flame-mode': 'time',
                      onClick: () => setMetric('time'),
                      children: t('timeline.flameTime')
                    },
                    'time'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: cn('hsw-seg-btn', metric === 'tokens' && 'is-on'),
                      'aria-pressed': metric === 'tokens',
                      'data-flame-mode': 'tokens',
                      onClick: () => setMetric('tokens'),
                      children: t('timeline.flameTokens')
                    },
                    'tokens'
                  )
                ]
              },
              'toggle'
            ),
            retrySpansCount > 0 || totalEdgesCount > 0
              ? jsxs('span', {
                  className: 'hsw-flame-badge hsw-chip hsw-mono',
                  'data-flame-retries': String(retrySpansCount),
                  'data-flame-edges': String(totalEdgesCount),
                  children: [
                    retrySpansCount > 0 ? t('timeline.retrySpans', retrySpansCount) : null,
                    retrySpansCount > 0 && totalEdgesCount > 0 ? ' · ' : null,
                    totalEdgesCount > 0 ? t('timeline.edgesCount', totalEdgesCount) : null
                  ]
                }, 'obs07')
              : null,
            jsx(
              'span',
              {
                className: 'hsw-dim hsw-mono hsw-tabular hsw-flame-summary',
                children:
                  metric === 'time'
                    ? `${totalDurMs >= 1000 ? `${(totalDurMs / 1000).toFixed(1)}s` : `${Math.round(totalDurMs)}ms`} · ${t('timeline.flameSpans', ordered.length)}`
                    : `${num(Number(flameData && flameData.total_tokens) || ordered.reduce((s, r) => s + r.tokens, 0))} tok · ${t('timeline.flameSpans', ordered.length)}`
              },
              'sum'
            )
          ]
        },
        'tb'
      ),
      jsx(
        'div',
        {
          className: 'hsw-flame-list',
          role: 'list',
          'aria-label': t('v20.flamegraph'),
          children: visibleRows.map(row => {
            const leftPct =
              metric === 'time'
                ? Math.max(0, Math.min(98, (row.startMs / totalDurMs) * 100))
                : 0
            const rawWidthPct =
              metric === 'time'
                ? (row.durMs / totalDurMs) * 100
                : row.tokens > 0
                  ? (row.tokens / maxTokens) * 100
                  : 0
            const widthPct =
              metric === 'time'
                ? Math.max(2, Math.min(100 - leftPct, rawWidthPct))
                : row.tokens > 0
                  ? Math.max(2, Math.min(100, rawWidthPct))
                  : 0
            const latLabel = row.durMs >= 1000 ? `${(row.durMs / 1000).toFixed(1)}s` : `${Math.round(row.durMs)}ms`
            const numLabel =
              metric === 'time'
                ? `${latLabel}${row.tokens > 0 ? ` · ${t('panel.tokensCompact', num(row.tokens))}` : ''}`
                : `${t('panel.tokensCompact', num(row.tokens))} · ${latLabel}`
            const costLabel = row.costUsd > 0 ? ` · $${row.costUsd < 0.01 ? row.costUsd.toFixed(4) : row.costUsd.toFixed(2)}` : ''
            const indentPx = Math.min(8, row.depth) * 14
            const isErr = row.status === 'error' || row.status === 'failed'
            return jsxs(
              'button',
              {
                type: 'button',
                role: 'listitem',
                'data-span-id': row.spanId,
                'data-span-depth': String(row.depth),
                className: cn(
                  'hsw-flame-row',
                  row.critical && 'is-critical',
                  row.isAncestorOnly && 'is-ancestor',
                  isErr && 'is-error',
                  row.depth > 0 && 'is-child'
                ),
                style: indentPx > 0 ? { paddingInlineStart: `${8 + indentPx}px` } : undefined,
                onClick: () => row.session && typeof onSelectMember === 'function' && onSelectMember(row.session),
                children: [
                  jsxs(
                    'div',
                    {
                      className: 'hsw-flame-meta',
                      children: [
                        row.depth > 0
                          ? jsx('span', { className: 'hsw-dim hsw-mono', 'aria-hidden': 'true', children: '└' }, 'br')
                          : null,
                        jsx('span', { className: 'hsw-flame-name hsw-ellipsis', title: row.title, children: jsx('bdi', { dir: 'ltr', children: row.title }) }, 'nm'),
                        row.memberHandle && row.memberHandle !== row.title
                          ? jsx('span', { className: 'hsw-dim hsw-mono hsw-ellipsis', children: jsx('bdi', { dir: 'ltr', children: `@${row.memberHandle}` }) }, 'mh')
                          : null,
                        row.critical ? jsx('span', { className: 'hsw-flame-crit-tag', children: t('v20.criticalTag') }, 'cr') : null,
                        jsx(
                          'span',
                          {
                            className: 'hsw-flame-nums hsw-mono hsw-tabular',
                            children: `${numLabel}${costLabel}`
                          },
                          'nu'
                        )
                      ]
                    },
                    'meta'
                  ),
                  jsx(
                    'div',
                    {
                      className: 'hsw-flame-track',
                      children: jsx(
                        'div',
                        {
                          className: 'hsw-flame-fill',
                          style: {
                            marginInlineStart: metric === 'time' ? `${leftPct}%` : '0%',
                            width: `${widthPct}%`
                          }
                        },
                        'fill'
                      )
                    },
                    'trk'
                  )
                ]
              },
              row.key
            )
          })
        },
        'list'
      ),
      ordered.length > FLAME_ROW_PAGE
        ? jsxs(
            'div',
            {
              className: 'hsw-more-bar',
              'data-flame-more': '1',
              children: [
                jsx(
                  'span',
                  {
                    className: 'hsw-dim hsw-mono',
                    children: `${visibleRows.length} / ${ordered.length}`
                  },
                  'cnt'
                ),
                hiddenRows > 0
                  ? jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-btn hsw-more-btn',
                        onClick: () => setFlameLimit(c => c + FLAME_ROW_PAGE),
                        children: t('overview.showMorePlus', hiddenRows)
                      },
                      'more'
                    )
                  : jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-btn hsw-more-btn',
                        onClick: () => setFlameLimit(FLAME_ROW_PAGE),
                        children: t('overview.rev.showLess')
                      },
                      'less'
                    )
              ]
            },
            'flame-more'
          )
        : null
    ]
  })
})

export const GraphTab = memo(function GraphTab({
  state,
  onSelectMember,
  onOpenBoardSeq,
  onSelectWorkstream,
  t,
  initialMode = 'hive',
  modeNonce = 0,
  initialWidth = 0,
  ctx = null,
  viewer = '',
  scopeId = '',
  onMutate = null
}) {
  const hasGraphSliceRev = Boolean(state && state.slice_revs && state.slice_revs.graph)
  const graphRev = hasGraphSliceRev ? state.slice_revs.graph : ''
  const graphClosed = Boolean(state && state.status && state.status.closed)
  const graphReopened = Boolean(state && state.status && state.status.reopened)
  const graphRunStatus = String((state && state.status && state.status.run_status) || '')
  const graph = useMemo(
    () => normalizeGraphData(state),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [hasGraphSliceRev ? graphRev : state, state && state.graph, graphClosed, graphReopened, graphRunStatus]
  )
  const events = (graph && graph.timeline && graph.timeline.events) || []

  const memberLiveMap = useMemo(() => {
    const map = new Map()
    const list = (state && Array.isArray(state.members) ? state.members : [])
    for (const m of list) {
      if (m && m.session) map.set(m.session, m)
    }
    return map
  }, [state && state.members])

  const graphRef = useRef(null)
  const stageWidth = useGraphStageWidth(graphRef, initialWidth)
  const isNarrow = stageWidth > 0 && stageWidth < 460

  const [mode, setMode] = useState(initialMode)
  const [criticalPath, setCriticalPath] = useState(false)
  const [isLive, setIsLive] = useState(true)
  const [cursorSeq, setCursorSeq] = useState(null)
  const [playing, setPlaying] = useState(false)
  const [speed, setSpeed] = useState(1)
  const [pacing, setPacing] = useState('even')
  const [selectedClusterId, setSelectedClusterId] = useState(null)
  const [hoverId, setHoverId] = useState(null)
  const [zoom, setZoom] = useState(1)
  const [replaySnap, setReplaySnap] = useState(null)
  const [replayError, setReplayError] = useState('')
  const [forkOpen, setForkOpen] = useState(false)
  const [forkNote, setForkNote] = useState('')
  const [forkBusy, setForkBusy] = useState(false)
  const [forkStatus, setForkStatus] = useState('')
  const [forkError, setForkError] = useState(false)
  const [flameData, setFlameData] = useState(null)
  const [flameError, setFlameError] = useState(null)
  const [flameTick, setFlameTick] = useState(0)
  const prevGraphClosedRef = useRef(graphClosed)

  useEffect(() => {
    if (prevGraphClosedRef.current && !graphClosed) {
      setPlaying(false)
      setIsLive(true)
    }
    prevGraphClosedRef.current = graphClosed
  }, [graphClosed])

  useEffect(() => {
    if (modeNonce > 0 && initialMode) setMode(initialMode)
  }, [modeNonce, initialMode])

  useEffect(() => {
    if (isNarrow && zoom !== 1) setZoom(1)
  }, [isNarrow, zoom])

  const effCursor = useMemo(() => {
    if (isLive || events.length === 0) return Math.max(0, events.length - 1)
    if (cursorSeq != null) {
      const exact = events.findIndex(e => Number(e.seq) === Number(cursorSeq))
      if (exact >= 0) return exact
      const after = events.findIndex(e => Number(e.seq) >= Number(cursorSeq))
      if (after >= 0) return after
    }
    return Math.max(0, events.length - 1)
  }, [isLive, events, cursorSeq])

  const activeReplaySeq = !isLive && events[effCursor] ? Number(events[effCursor].seq) || 0 : 0

  useEffect(() => {
    if (isLive || !activeReplaySeq || !ctx || typeof ctx.rest !== 'function') {
      setReplaySnap(null)
      setReplayError('')
      return undefined
    }
    let alive = true
    setReplayError('')
    const qs = new URLSearchParams()
    if (viewer) qs.set('viewer', viewer)
    if (scopeId) qs.set('scope_id', scopeId)
    const storedSid = resolveStoredSessionForViewer(viewer)
    if (storedSid && storedSid !== String(viewer || '').trim()) qs.set('stored_session', storedSid)
    qs.set('seq', String(activeReplaySeq))
    ctx
      .rest(`/replay?${qs.toString()}`)
      .then(res => {
        if (!alive) return
        if (res && typeof res === 'object' && res.ok !== false) {
          setReplaySnap(res)
          setReplayError('')
        } else {
          setReplaySnap(null)
          setReplayError(String((res && res.error) || t('timeline.replayLoadFailed')))
        }
      })
      .catch(err => {
        if (!alive) return
        setReplaySnap(null)
        setReplayError(String((err && err.message) || t('timeline.replayLoadFailed')))
      })
    return () => {
      alive = false
    }
  }, [isLive, activeReplaySeq, ctx, viewer, scopeId, t])

  useEffect(() => {
    if (mode !== 'flamegraph' || !ctx || typeof ctx.rest !== 'function') return undefined
    let alive = true
    setFlameError(null)
    const qs = new URLSearchParams()
    if (viewer) qs.set('viewer', viewer)
    if (scopeId) qs.set('scope_id', scopeId)
    const storedSid = resolveStoredSessionForViewer(viewer)
    if (storedSid && storedSid !== String(viewer || '').trim()) qs.set('stored_session', storedSid)
    ctx
      .rest(`/flamegraph?${qs.toString()}`)
      .then(res => {
        if (!alive) return
        if (res && typeof res === 'object' && res.ok !== false) {
          setFlameData(res)
          setFlameError(null)
        } else {
          const code = String((res && (res.error_code || res.status || res.http_status)) || '')
          const retryable = code !== 'forbidden' && code !== '403' && Number(res && res.http_status) !== 403
          setFlameError({ message: String((res && res.error) || t('timeline.flameLoadFailed')), retryable })
        }
      })
      .catch(err => {
        if (!alive) return
        const status = Number((err && (err.status || err.http_status)) || 0)
        setFlameError({ message: String((err && err.message) || t('timeline.flameLoadFailed')), retryable: status !== 403 })
      })
    return () => {
      alive = false
    }
  }, [mode, ctx, viewer, scopeId, flameTick, t])

  const handleForkFromSeq = async e => {
    if (e) e.preventDefault()
    if (!activeReplaySeq || !ctx || typeof ctx.rest !== 'function' || forkBusy) return
    setForkBusy(true)
    setForkStatus('')
    setForkError(false)
    try {
      const res = await ctx.rest('/fork', {
        method: 'POST',
        body: withStoredSessionBody(viewer, {
          viewer,
          scope_id: scopeId,
          at_seq: activeReplaySeq,
          steer_note: forkNote.trim()
        })
      })
      if (!res || res.ok === false) {
        setForkError(true)
        setForkStatus(String((res && (res.error || res.message)) || t('v20.actionFailed')))
        return
      }
      const forkedId = String(res.forked_scope_id || res.fork_scope_id || res.scope_id || '').trim()
      setForkOpen(false)
      setForkNote('')
      setForkError(false)
      setForkStatus(
        forkedId
          ? t('v20.forkCreated', forkedId)
          : t('v20.forkSuccess', activeReplaySeq)
      )
      if (typeof onMutate === 'function') onMutate()
    } catch (err) {
      setForkError(true)
      setForkStatus(String((err && err.message) || t('v20.actionFailed')))
    } finally {
      setForkBusy(false)
    }
  }

  useEffect(() => {
    if (!playing || events.length <= 1) return undefined
    const nextIdx = effCursor + 1
    if (nextIdx >= events.length) {
      setPlaying(false)
      setIsLive(true)
      setCursorSeq(events[events.length - 1]?.seq ?? null)
      return undefined
    }
    let delay = Math.round(900 / speed)
    if (pacing === 'realtime') {
      const dtMs = Math.max(0, ((events[nextIdx].ts || 0) - (events[effCursor].ts || 0)) * 1000)
      delay = Math.max(180, Math.min(2200, Math.round(dtMs / speed)))
    }
    const timer = setTimeout(() => {
      if (nextIdx >= events.length - 1) {
        setCursorSeq(events[events.length - 1]?.seq ?? null)
        setPlaying(false)
        setIsLive(true)
      } else {
        setIsLive(false)
        setCursorSeq(events[nextIdx]?.seq ?? null)
      }
    }, delay)
    return () => clearTimeout(timer)
  }, [playing, effCursor, events, speed, pacing])

  const replay = useMemo(() => {
    if (!graph) {
      return {
        nodes: [],
        clusterMap: new Map(),
        edges: [],
        activeEvent: null,
        centerDone: 0,
        centerCancelled: 0,
        centerTotal: 0,
        centerState: 'idle'
      }
    }
    const atLiveHead = isLive || events.length === 0 || effCursor >= events.length - 1
    const activeEvent = events.length ? events[effCursor] : null

    if (atLiveHead) {
      const clusterMap = new Map(graph.clusters.map(c => [c.id, c]))
      const centerCancelled = Number(graph.center.cancelled) || 0
      const centerDone = Number(graph.center.done) || 0
      const centerTotal = Number(graph.center.total) || 0
      const rawCenterState = String(graph.center.state || 'idle').toLowerCase()
      const centerState =
        (centerCancelled > 0 && centerDone < centerTotal && (rawCenterState === 'done' || rawCenterState === 'idle')) ||
        (graph.scope_cancelled && rawCenterState === 'done')
          ? 'cancelled'
          : graph.center.state || 'idle'
      return {
        nodes: graph.nodes.map(n => ({
          ...n,
          replayState: n.state,
          replayRetired: Boolean(n.retired),
          replayQueued: false
        })),
        clusterMap,
        edges: graph.edges,
        activeEvent,
        centerDone,
        centerCancelled,
        centerTotal,
        centerState
      }
    }

    const slice = events.slice(0, effCursor + 1)
    const cutTs = activeEvent ? Number(activeEvent.ts) || 0 : 0
    const lastByNode = new Map()
    const edgeAgg = new Map()

    for (const ev of slice) {
      const targets = eventTargets(ev)
      if (ev.from_id) lastByNode.set(ev.from_id, { role: 'from', ev })
      for (const tid of targets) {
        lastByNode.set(tid, { role: 'to', ev })
        if (ev.from_id && ev.from_id !== tid) {
          const key = `${ev.from_id}->${tid}:${ev.kind}`
          const prev = edgeAgg.get(key)
          if (prev) {
            prev.count += 1
            prev.last_seq = ev.seq
          } else {
            edgeAgg.set(key, {
              from_id: ev.from_id,
              to_id: tid,
              kind: ev.kind,
              count: 1,
              last_seq: ev.seq
            })
          }
        }
      }
    }

    const replaySteps = !atLiveHead && replaySnap && replaySnap.ok && Array.isArray(replaySnap.steps) ? replaySnap.steps : null
    const replayStepById = replaySteps ? new Map(replaySteps.map(s => [Number(s.step_id ?? s.id), s])) : null
    const replayStepByChild = new Map()
    if (replaySteps) {
      for (const rs of replaySteps) {
        const cs = String(rs.child_session || '').trim()
        if (cs) replayStepByChild.set(cs, rs)
      }
    }

    const nodes = graph.nodes.map(n => {
      const rsNode = replayStepByChild.get(n.id) || replayStepByChild.get(n.session)
      if (rsNode) {
        const rst = String(rsNode.status || '').toLowerCase()
        if (rst === 'done') return { ...n, replayState: 'waiting', replayRetired: true, replayQueued: false }
        if (rst === 'failed' || rst === 'blocked') return { ...n, replayState: 'waiting_escalation', replayRetired: false, replayQueued: false }
        if (rst === 'active' || rst === 'running') return { ...n, replayState: 'working', replayRetired: false, replayQueued: false }
        if (rst === 'waiting') return { ...n, replayState: 'waiting', replayRetired: false, replayQueued: false }
        if (rst === 'pending') return { ...n, replayState: 'queued', replayRetired: false, replayQueued: true }
      }
      const started = Number(n.started_ts) || 0
      const retiredAt = n.retired_ts ? Number(n.retired_ts) : (n.retired ? Number(n.ended_ts) || 0 : 0)
      if (started && cutTs && started > cutTs) {
        return { ...n, replayState: 'queued', replayRetired: false, replayQueued: true }
      }
      if (retiredAt && cutTs && retiredAt <= cutTs) {
        return {
          ...n,
          replayState: n.final_step_state === 'failed' ? 'failed' : 'retired',
          replayRetired: Boolean(n.retired),
          replayQueued: false
        }
      }
      const touch = lastByNode.get(n.id)
      let st = 'working'
      if (touch) {
        const k = touch.ev.kind
        if ((touch.role === 'from' && k === 'need_decision') || (touch.role === 'to' && k === 'verdict_fail')) {
          st = 'waiting_escalation'
        } else if (touch.role === 'to') {
          st = k === 'verdict_pass' ? 'waiting' : 'working'
        } else if (touch.role === 'from') {
          st = 'waiting'
        }
      }
      return { ...n, replayState: st, replayRetired: false, replayQueued: false }
    })

    const nodeLookup = new Map(nodes.map(n => [n.id, n]))
    const clusterMap = new Map()
    let totalDone = 0
    let totalSteps = 0

    for (const c of graph.clusters) {
      const cNodes = (c.member_ids || []).map(id => nodeLookup.get(id)).filter(Boolean)
      let cTotal = Number(c.total) || cNodes.length
      let cDone = 0
      let hasWait = cNodes.some(n => n.replayState === 'waiting_escalation' || n.replayState === 'failed')
      let hasActive = cNodes.some(n => n.replayState === 'working' || n.replayState === 'active')

      if (replaySteps) {
        const cStepIds = Array.isArray(c.step_ids) ? c.step_ids.map(x => Number(x)).filter(Boolean) : []
        const cMemSet = new Set(c.member_ids || [])
        let matchedSteps = cStepIds.length
          ? cStepIds.map(sid => replayStepById.get(sid)).filter(Boolean)
          : replaySteps.filter(
              s =>
                (c.scope_id && String(s.scope_id || '') === String(c.scope_id)) ||
                (s.child_session && cMemSet.has(String(s.child_session)))
            )
        matchedSteps = matchedSteps.filter(s => String(s.status || '').toLowerCase() !== 'skipped')
        if (matchedSteps.length > 0) {
          cTotal = matchedSteps.length
          cDone = matchedSteps.filter(s => String(s.status || '').toLowerCase() === 'done').length
          hasWait = matchedSteps.some(s => ['blocked', 'failed'].includes(String(s.status || '').toLowerCase()))
          hasActive = matchedSteps.some(s => ['active', 'running'].includes(String(s.status || '').toLowerCase()))
        } else {
          const doneMembers = cNodes.filter(n => n.replayState === 'done' || n.replayState === 'waiting' || n.replayRetired).length
          cDone = Math.min(cTotal, cNodes.length ? Math.round((doneMembers / cNodes.length) * cTotal) : 0)
        }
      } else {
        const doneMembers = cNodes.filter(n => n.replayState === 'done' || n.replayState === 'waiting' || n.replayRetired).length
        const ratioDone = cNodes.length ? Math.round((doneMembers / cNodes.length) * cTotal) : 0
        cDone = Math.min(cTotal, ratioDone)
      }

      const cState =
        cTotal > 0 && cDone >= cTotal && !hasActive && !hasWait
          ? 'done'
          : hasWait
            ? 'blocked'
            : hasActive
              ? 'active'
              : 'waiting'
      clusterMap.set(c.id, { ...c, done: cDone, total: cTotal, state: cState })
      totalDone += cDone
      totalSteps += cTotal
    }

    let effCenterDone = totalDone
    let effCenterTotal = graph.center.total || totalSteps
    if (replaySteps && replaySteps.length > 0) {
      const nonSkipped = replaySteps.filter(s => String(s.status || '').toLowerCase() !== 'skipped')
      const workerReplaySteps = nonSkipped.filter(s => !['coordinator', 'lead'].includes(String(s.role_profile || s.kind || '').toLowerCase()))
      const basis = workerReplaySteps.length ? workerReplaySteps : nonSkipped
      if (basis.length > 0) {
        effCenterDone = basis.filter(s => String(s.status || '').toLowerCase() === 'done').length
        effCenterTotal = basis.length
      }
    }

    const centerState =
      effCenterTotal > 0 && effCenterDone >= effCenterTotal
        ? 'done'
        : activeEvent && activeEvent.kind === 'need_decision'
          ? 'waiting'
          : 'active'

    return {
      nodes,
      clusterMap,
      edges: [...edgeAgg.values()],
      activeEvent,
      centerDone: effCenterDone,
      centerCancelled: 0,
      centerTotal: effCenterTotal,
      centerState
    }
  }, [graph, events, isLive, effCursor, replaySnap])

  const scrubTo = useCallback(
    idx => {
      const max = Math.max(0, events.length - 1)
      const clamped = Math.max(0, Math.min(max, idx))
      setPlaying(false)
      setCursorSeq(events[clamped]?.seq ?? null)
      setIsLive(clamped >= max)
    },
    [events]
  )

  const togglePlay = useCallback(() => {
    if (events.length <= 1) return
    if (playing) {
      setPlaying(false)
      return
    }
    if (isLive || effCursor >= events.length - 1) {
      setIsLive(false)
      setCursorSeq(events[0]?.seq ?? null)
    }
    setPlaying(true)
  }, [events, playing, isLive, effCursor])

  const jumpLive = useCallback(() => {
    setPlaying(false)
    setIsLive(true)
    setCursorSeq(events[events.length - 1]?.seq ?? null)
  }, [events])

  const handleSelectCluster = useCallback(cluster => {
    setSelectedClusterId(prev => (prev === cluster.id ? null : cluster.id))
  }, [])

  const selectedCluster = useMemo(() => {
    if (!graph || !selectedClusterId) return null
    return replay.clusterMap.get(selectedClusterId) || (graph.clusters || []).find(c => c.id === selectedClusterId) || null
  }, [graph, replay.clusterMap, selectedClusterId])

  const selectedClusterNodes = useMemo(() => {
    if (!selectedCluster) return []
    const byId = new Map(replay.nodes.map(n => [n.id, n]))
    return (selectedCluster.member_ids || []).map(id => byId.get(id)).filter(Boolean)
  }, [selectedCluster, replay.nodes])

  const hoveredNode = useMemo(() => {
    if (!hoverId || !graph) return null
    if (graph.center && graph.center.id === hoverId) {
      return {
        ...graph.center,
        replayState: replay.centerState,
        replayRetired: false,
        waiting_on: ''
      }
    }
    return replay.nodes.find(n => n.id === hoverId) || null
  }, [hoverId, graph, replay])

  const hoveredLiveMeta = hoveredNode ? memberLiveMap.get(hoveredNode.session || hoveredNode.id) || null : null

  if (!graph) {
    return jsx('div', {
      ref: graphRef,
      className: 'hsw-graph',
      children: jsx(PanelEmpty, { icon: 'graph', title: t('tab.graph'), description: t('graph.empty') }, 'empty')
    })
  }

  const totalPosts = Number(graph.timeline?.total_posts ?? events.length) || 0
  const spanStr = formatSpan(graph.timeline?.span_seconds)
  const canStep = events.length > 1

  return jsxs('div', {
    ref: graphRef,
    className: cn('hsw-graph', isNarrow && 'is-narrow'),
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-graph-scrubber',
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-scrub-btns',
                children: [
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-scrub-btn',
                      disabled: !canStep || effCursor === 0,
                      title: t('graph.first'),
                      'aria-label': t('graph.first'),
                      onClick: () => scrubTo(0),
                      children: '|<'
                    },
                    'first'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-scrub-btn',
                      disabled: !canStep || effCursor === 0,
                      title: t('graph.prev'),
                      'aria-label': t('graph.prev'),
                      onClick: () => scrubTo(effCursor - 1),
                      children: '<'
                    },
                    'prev'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: cn('hsw-scrub-btn is-play', playing && 'is-on'),
                      disabled: !canStep,
                      title: t(playing ? 'graph.pause' : 'graph.play'),
                      'aria-label': t(playing ? 'graph.pause' : 'graph.play'),
                      onClick: togglePlay,
                      children: playing ? '||' : '▶'
                    },
                    'play'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-scrub-btn',
                      disabled: !canStep || effCursor >= events.length - 1,
                      title: t('graph.next'),
                      'aria-label': t('graph.next'),
                      onClick: () => scrubTo(effCursor + 1),
                      children: '>'
                    },
                    'next'
                  )
                ]
              },
              'btns'
            ),
            jsx(ScrubberTrack, { events, cursor: effCursor, onScrub: scrubTo, t }, 'track'),
            jsxs(
              'button',
              {
                type: 'button',
                className: cn('hsw-live-btn', isLive && 'is-live'),
                title: isLive ? t('graph.goLive') : `${t('graph.postOf', effCursor + 1, Math.max(1, events.length))} — ${t('graph.goLive')}`,
                onClick: jumpLive,
                children: [
                  jsx('span', { className: 'hsw-live-dot', 'aria-hidden': 'true' }, 'dot'),
                  jsx(
                    'span',
                    {
                      children: isLive
                        ? t('graph.live')
                        : activeReplaySeq > 0
                          ? t('v20.replaySeq', activeReplaySeq)
                          : t('graph.postOf', effCursor + 1, Math.max(1, events.length))
                    },
                    'lbl'
                  )
                ]
              },
              'live'
            ),
            !isLive && activeReplaySeq > 0 && ctx && typeof ctx.rest === 'function'
              ? jsx(
                  'button',
                  {
                    type: 'button',
                    className: cn('hsw-graph-pill hsw-fork-btn', forkOpen && 'is-on'),
                    onClick: () => {
                      setForkOpen(v => !v)
                      setForkStatus('')
                      setForkError(false)
                    },
                    children: t('v20.forkFromSeq', activeReplaySeq)
                  },
                  'fork'
                )
              : null
          ]
        },
        'scrubber'
      ),
      !isLive && (forkOpen || forkStatus || replaySnap || replayError)
        ? jsxs(
            'div',
            {
              className: 'hsw-replay-strip',
              children: [
                replayError
                  ? jsx('span', { className: 'hsw-inline-err hsw-mono', role: 'alert', children: replayError }, 'rerr')
                  : null,
                replaySnap
                  ? jsx(
                      'span',
                      {
                        className: 'hsw-dim hsw-mono hsw-tabular',
                        children: t(
                          'v20.replaySnapMeta',
                          activeReplaySeq,
                          Array.isArray(replaySnap.members) ? replaySnap.members.length : 0
                        )
                      },
                      'rs'
                    )
                  : null,
                forkOpen
                  ? jsxs(
                      'form',
                      {
                        className: 'hsw-fork-form',
                        onSubmit: handleForkFromSeq,
                        children: [
                          jsx(
                            'input',
                            {
                              type: 'text',
                              className: 'hsw-pod-whisper-in',
                              value: forkNote,
                              placeholder: t('v20.forkPlaceholder'),
                              onChange: e => setForkNote(e.target.value)
                            },
                            'fn'
                          ),
                          jsx(
                            'button',
                            {
                              type: 'submit',
                              className: 'hsw-ws-steer-btn is-on',
                              disabled: forkBusy,
                              children: t('v20.forkConfirm')
                            },
                            'fg'
                          )
                        ]
                      },
                      'ff'
                    )
                  : null,
                forkStatus
                  ? jsx(
                      'span',
                      {
                        role: forkError ? 'alert' : 'status',
                        className: cn('hsw-fork-status', forkError ? 'is-err' : 'hsw-dim'),
                        children: forkStatus
                      },
                      'fs'
                    )
                  : null
              ]
            },
            'replay-strip'
          )
        : null,

      jsxs(
        'div',
        {
          className: 'hsw-graph-bar',
          children: [
            jsx(
              AbsorbMetric,
              {
                rawValue: totalPosts,
                format: v => t('graph.postsOver', Math.round(v), spanStr),
                deltaFormat: d => Math.round(d),
                tone: 'muted',
                gainTone: 'posts',
                placement: 'compact',
                animate: isLive,
                metricKey: `graph:${((state && (state.root_swarm || state.swarm)) || {}).scope_id || 'room'}:posts`,
                className: 'hsw-graph-stats'
              },
              'stats'
            ),
            jsxs(
              'div',
              {
                className: 'hsw-graph-controls',
                children: [
                  jsxs(
                    'div',
                    {
                      className: 'hsw-seg',
                      role: 'group',
                      'aria-label': t('graph.viewMode'),
                      children: [
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: cn('hsw-seg-btn', mode === 'hive' && 'is-on'),
                            'aria-pressed': mode === 'hive',
                            onClick: () => setMode('hive'),
                            children: t('graph.hive')
                          },
                          'hive'
                        ),
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: cn('hsw-seg-btn', mode === 'mentions' && 'is-on'),
                            'aria-pressed': mode === 'mentions',
                            onClick: () => setMode('mentions'),
                            children: t('graph.mentions')
                          },
                          'mentions'
                        ),
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: cn('hsw-seg-btn', mode === 'timeline' && 'is-on'),
                            'aria-pressed': mode === 'timeline',
                            onClick: () => setMode('timeline'),
                            children: t('graph.timeline')
                          },
                          'timeline'
                        ),
                        jsx(
                          'button',
                          {
                            type: 'button',
                            className: cn('hsw-seg-btn', mode === 'flamegraph' && 'is-on'),
                            'aria-pressed': mode === 'flamegraph',
                            onClick: () => setMode('flamegraph'),
                            children: t('v20.flamegraph')
                          },
                          'flamegraph'
                        )
                      ]
                    },
                    'seg'
                  ),
                  mode === 'timeline' || mode === 'flamegraph'
                    ? jsx(
                        'button',
                        {
                          type: 'button',
                          className: cn('hsw-graph-pill', criticalPath && 'is-on'),
                          'aria-pressed': criticalPath,
                          onClick: () => setCriticalPath(v => !v),
                          children: t('timeline.criticalPath')
                        },
                        'crit'
                      )
                    : !isNarrow
                      ? jsxs(
                          'div',
                          {
                            className: 'hsw-zoom-group',
                          role: 'group',
                          'aria-label': t('graph.zoomLabel'),
                          children: [
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-graph-pill hsw-zoom-btn',
                                disabled: zoom <= 1.01,
                                title: t('graph.zoomOut'),
                                'aria-label': t('graph.zoomOut'),
                                onClick: () => setZoom(z => Math.max(1, Number((z - 0.25).toFixed(2)))),
                                children: '−'
                              },
                              'zout'
                            ),
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: cn('hsw-graph-pill hsw-zoom-fit', zoom <= 1.01 && 'is-on'),
                                title: t('graph.zoomFit'),
                                onClick: () => setZoom(1),
                                children: t('graph.zoomFit')
                              },
                              'zfit'
                            ),
                            jsx(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-graph-pill hsw-zoom-btn',
                                disabled: zoom >= 1.75,
                                title: t('graph.zoomIn'),
                                'aria-label': t('graph.zoomIn'),
                                onClick: () => setZoom(z => Math.min(1.75, Number((z + 0.25).toFixed(2)))),
                                children: '+'
                              },
                              'zin'
                            )
                          ]
                        },
                        'zoom'
                      )
                    : null,
                  mode !== 'flamegraph'
                    ? jsx(
                        'button',
                        {
                          type: 'button',
                          className: 'hsw-graph-pill',
                          onClick: () => setPacing(p => (p === 'even' ? 'realtime' : 'even')),
                          children: t(pacing === 'even' ? 'graph.evenPacing' : 'graph.realTime')
                        },
                        'pace'
                      )
                    : null,
                  mode !== 'flamegraph'
                    ? jsx(
                        'button',
                        {
                          type: 'button',
                          className: 'hsw-graph-pill hsw-mono',
                          onClick: () => setSpeed(s => (s === 1 ? 2 : s === 2 ? 4 : 1)),
                          children: `${speed}x`
                        },
                        'spd'
                      )
                    : null
                ]
              },
              'ctrls'
            )
          ]
        },
        'bar'
      ),

      selectedCluster
        ? jsxs(
            'div',
            {
              className: 'hsw-graph-cluster-bar',
              children: [
                jsx('span', { className: 'hsw-cluster-bar-title', children: selectedCluster.title }, 'ttl'),
                jsx(
                  DualAbsorbMetric,
                  {
                    primary: selectedCluster.done,
                    secondary: selectedCluster.total,
                    format: (d, tot) => `${Math.round(d)}/${Math.round(tot)}`,
                    tone: 'dim',
                    primaryGainTone: 'good',
                    secondaryGainTone: 'info',
                    placement: 'compact',
                    animate: isLive,
                    className: 'hsw-mono hsw-dim'
                  },
                  'cnt'
                ),
                Number(selectedCluster.cancelled) > 0
                  ? jsx('span', { className: 'hsw-stopped-pill hsw-mono', children: t('overview.stoppedTag', Number(selectedCluster.cancelled)) }, 'stp')
                  : isCancelledState(selectedCluster.state)
                    ? jsx('span', { className: 'hsw-ws-state is-cancelled', children: t('state.cancelled') }, 'canc')
                    : null,
                selectedClusterNodes.length
                  ? jsx(
                      'div',
                      {
                        className: 'hsw-cluster-bar-members',
                        children: selectedClusterNodes.slice(0, 6).map(n =>
                          jsx(
                            'button',
                            {
                              type: 'button',
                              className: cn('hsw-ws-chip', `is-${wsChipTone(n)}`),
                              onClick: () => n.session && onSelectMember && onSelectMember(n.session),
                              children: `@${n.label}`
                            },
                            n.id
                          )
                        )
                      },
                      'mems'
                    )
                  : null,
                !isNarrow && mode === 'hive'
                  ? jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-cluster-bar-btn hsw-cluster-zoom-btn',
                        onClick: () => setZoom(z => (z > 1.05 ? 1 : 1.5)),
                        children: zoom > 1.05 ? t('graph.zoomFit') : t('graph.zoomCluster')
                      },
                      'zoom'
                    )
                  : null,
                onSelectWorkstream
                  ? jsx(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-cluster-bar-btn',
                        onClick: () => onSelectWorkstream(selectedCluster.id),
                        children: t('graph.openOverview')
                      },
                      'open'
                    )
                  : null,
                jsx(
                  'button',
                  {
                    type: 'button',
                    className: 'hsw-cluster-bar-close',
                    'aria-label': t('feed.collapse'),
                    onClick: () => setSelectedClusterId(null),
                    children: '✕'
                  },
                  'x'
                )
              ]
            },
            'cluster-bar'
          )
        : null,

      jsxs(
        'div',
        {
          className: 'hsw-graph-stage-wrap',
          children: [
            mode === 'flamegraph'
              ? jsx(
                  FlamegraphCanvas,
                  {
                    flameData,
                    flameError,
                    onRetryFlame: () => setFlameTick(x => x + 1),
                    state,
                    criticalOnly: criticalPath,
                    onSelectMember,
                    t
                  },
                  'flame-canvas'
                )
              : mode === 'hive'
              ? jsx(
                  HiveCanvas,
                  {
                    graph,
                    replay,
                    selectedClusterId,
                    onSelectCluster: handleSelectCluster,
                    onSelectMember,
                    onHoverNode: setHoverId,
                    zoom,
                    isNarrow,
                    t,
                    isLive
                  },
                  'hive-canvas'
                )
              : mode === 'timeline'
                ? jsx(
                    TimelineCanvas,
                    {
                      graph,
                      state,
                      replay,
                      criticalOnly: criticalPath,
                      onSelectMember,
                      onOpenBoardSeq,
                      onHoverNode: setHoverId,
                      t
                    },
                    'timeline-canvas'
                  )
                : jsx(
                    MentionsCanvas,
                    {
                      graph,
                      replay,
                      selectedClusterId,
                      onSelectCluster: handleSelectCluster,
                      onSelectMember,
                      onOpenBoardSeq,
                      hoverId,
                      onHoverNode: setHoverId,
                      zoom,
                      isNarrow,
                      t
                    },
                    'mentions-canvas'
                  ),
            hoveredNode
              ? jsx(
                  GraphHoverInspector,
                  {
                    node: hoveredNode,
                    liveMeta: hoveredLiveMeta,
                    offsetBottom: mode === 'mentions',
                    t
                  },
                  'inspector'
                )
              : null
          ]
        },
        'stage-wrap'
      ),

      jsxs(
        'div',
        {
          className: 'hsw-graph-legend',
          children: [
            jsxs(
              'span',
              {
                className: 'hsw-leg-item',
                children: [jsx('span', { className: 'hsw-leg-line is-done' }, 'l'), jsx('span', { children: t('graph.tasksDone') }, 't')]
              },
              'done'
            ),
            jsxs(
              'span',
              {
                className: 'hsw-leg-item',
                children: [jsx('span', { className: 'hsw-leg-line is-sent' }, 'l'), jsx('span', { children: t('graph.msgSent') }, 't')]
              },
              'sent'
            ),
            jsxs(
              'span',
              {
                className: 'hsw-leg-item',
                children: [jsx('span', { className: 'hsw-leg-dash' }, 'l'), jsx('span', { children: `▸ ${t('graph.waitingOn')}` }, 't')]
              },
              'wait'
            )
          ]
        },
        'legend'
      )
    ]
  })
})
// ── GRAPH_TAB_END ─────────────────────────────────────────────────────────


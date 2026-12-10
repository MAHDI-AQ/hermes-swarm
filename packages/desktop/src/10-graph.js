// ── GRAPH_TAB_START ───────────────────────────────────────────────────────
const HEX_ANGLES = [0, 60, 120, 180, 240, 300]

function hexPath(cx, cy, r, corner = 6) {
  const pts = HEX_ANGLES.map(deg => {
    const rad = (deg * Math.PI) / 180
    return [cx + r * Math.cos(rad), cy + r * Math.sin(rad)]
  })
  if (corner <= 0) {
    return pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ') + ' Z'
  }
  const cmds = []
  for (let i = 0; i < pts.length; i++) {
    const prev = pts[(i + pts.length - 1) % pts.length]
    const curr = pts[i]
    const next = pts[(i + 1) % pts.length]
    const v1x = prev[0] - curr[0]
    const v1y = prev[1] - curr[1]
    const v2x = next[0] - curr[0]
    const v2y = next[1] - curr[1]
    const l1 = Math.hypot(v1x, v1y) || 1
    const l2 = Math.hypot(v2x, v2y) || 1
    const c = Math.min(corner, l1 * 0.28, l2 * 0.28)
    const p1x = curr[0] + (v1x / l1) * c
    const p1y = curr[1] + (v1y / l1) * c
    const p2x = curr[0] + (v2x / l2) * c
    const p2y = curr[1] + (v2y / l2) * c
    cmds.push(`${i === 0 ? 'M' : 'L'}${p1x.toFixed(1)},${p1y.toFixed(1)}`)
    cmds.push(`Q${curr[0].toFixed(1)},${curr[1].toFixed(1)} ${p2x.toFixed(1)},${p2y.toFixed(1)}`)
  }
  return cmds.join(' ') + ' Z'
}

function formatSpan(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0))
  if (!s) return ''
  if (s < 60) return `${s}s`
  const m = Math.round(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  const rem = m % 60
  return rem ? `${h}h ${rem}m` : `${h}h`
}

function inferGraphAvatarRole(profile, name) {
  return normalizeAvatarRole('', profile, name)
}

function normalizeGraphData(state) {
  if (!state || typeof state !== 'object') return null
  const scopeCancelled = isSwarmCancelled(state)
  const rawSteps = Array.isArray(state.steps) ? state.steps : []
  const fallbackCancelled =
    Number(state.overview && state.overview.summary_progress && (state.overview.summary_progress.cancelled ?? state.overview.summary_progress.skipped)) ||
    rawSteps.filter(s => isCancelledState(s && (s.status || s.state))).length
  if (state.graph && typeof state.graph === 'object') {
    const g = state.graph
    const gCenter = g.center || { id: 'primary', label: 'Primary', avatar_role: 'primary', done: 0, total: 0, state: 'idle' }
    const gClusters = (Array.isArray(g.clusters) ? g.clusters : []).map(c => ({
      ...c,
      cancelled: Number(c && (c.cancelled ?? c.skipped)) || 0
    }))
    const clusterCancelledSum = gClusters.reduce((acc, c) => acc + (Number(c.cancelled) || 0), 0)
    const centerCancelled = Number(gCenter.cancelled ?? gCenter.skipped) || clusterCancelledSum || fallbackCancelled || 0
    const centerDone = Number(gCenter.done) || 0
    const centerTotal = centerCancelled > 0 ? Math.max(Number(gCenter.total) || 0, centerDone + centerCancelled) : Number(gCenter.total) || 0
    const rawCenterState = String(gCenter.state || 'idle').toLowerCase()
    const centerState =
      (centerCancelled > 0 && centerDone < centerTotal && (rawCenterState === 'done' || rawCenterState === 'idle' || rawCenterState === 'queued')) ||
      (scopeCancelled && rawCenterState === 'done')
        ? 'cancelled'
        : gCenter.state || 'idle'
    return {
      center: { ...gCenter, done: centerDone, total: centerTotal, cancelled: centerCancelled, state: centerState },
      clusters: gClusters,
      nodes: Array.isArray(g.nodes) ? g.nodes : [],
      edges: Array.isArray(g.edges) ? g.edges : [],
      dep_edges: Array.isArray(g.dep_edges) ? g.dep_edges : [],
      scope_cancelled: Boolean(g.scope_cancelled || scopeCancelled),
      timeline: g.timeline || { total_posts: 0, start_ts: 0, end_ts: 0, span_seconds: 0, events: [] }
    }
  }

  // Graceful fallback when viewing legacy/fixture state without precomputed `state.graph`
  const members = Array.isArray(state.members) ? state.members : []
  const steps = rawSteps
  const messages = Array.isArray(state.messages) ? state.messages : []
  if (!members.length && !steps.length && !messages.length) return null

  const doneCount = steps.filter(s => String(s.status || '').toLowerCase() === 'done').length
  const cancelledCount = steps.filter(s => isCancelledState(s.status || s.state)).length
  const centerNode = members.find(m => (m.role_profile || m.kind || m.role) === 'coordinator')
  const centerId = centerNode ? centerNode.session : 'primary'
  const nodes = members
    .filter(m => m.session !== centerId)
    .map(m => ({
      id: m.session,
      session: m.session,
      label: m.name || m.role || m.child || 'agent',
      role_profile: m.role_profile || m.kind || 'coder',
      avatar_role: m.avatar_role || inferGraphAvatarRole(m.role_profile || m.kind, m.name || m.role),
      cluster_id: m.scope_id || 'other',
      state: m.state || m.status || 'active',
      final_step_state: m.status || 'done',
      retired: m.state === 'retired' || m.status === 'departed',
      started_ts: m.started_ts || 0,
      ended_ts: m.stopped_ts || 0,
      last_seq: m.last_seq || null
    }))

  const byScope = new Map()
  for (const n of nodes) {
    const cid = n.cluster_id || 'other'
    if (!byScope.has(cid)) byScope.set(cid, [])
    byScope.get(cid).push(n)
  }
  const clusters = [...byScope.entries()].slice(0, 8).map(([cid, list]) => {
    const scopeSteps = steps.filter(s => (s.scope_id || 'other') === cid)
    const cDone = scopeSteps.length
      ? scopeSteps.filter(s => String(s.status || '').toLowerCase() === 'done').length
      : list.filter(x => x.retired || x.state === 'done').length
    const cCancelled = scopeSteps.length
      ? scopeSteps.filter(s => isCancelledState(s.status || s.state)).length
      : 0
    const cTotal = scopeSteps.length || list.length
    const hasWait = scopeSteps.some(s => s.status === 'waiting' || s.status === 'failed')
    const hasActive = scopeSteps.some(s => s.status === 'active') || list.some(x => x.state === 'active')
    const cAllStopped = !hasActive && !hasWait && cCancelled > 0 && cDone + cCancelled >= cTotal
    return {
      id: cid,
      title: (members.find(m => (m.scope_id || 'other') === cid) || {}).scope_label || 'Workstream',
      state: hasActive ? 'active' : hasWait ? 'waiting' : cAllStopped ? 'cancelled' : cTotal && cDone >= cTotal ? 'done' : 'queued',
      done: cDone,
      cancelled: cCancelled,
      total: cTotal,
      scope_id: cid,
      member_ids: list.map(x => x.id),
      step_ids: scopeSteps.map(s => s.id)
    }
  })

  const stepOwnerById = new Map()
  for (const s of steps) {
    const sid = Number(s.id || s.step_id)
    const owner = s.owner_session || s.assigned_to || ''
    if (sid && owner) stepOwnerById.set(sid, owner)
  }
  const dep_edges = []
  for (const s of steps) {
    const toId = s.owner_session || s.assigned_to || ''
    const deps = Array.isArray(s.depends_on) ? s.depends_on : []
    if (!toId || !deps.length) continue
    for (const depStepId of deps) {
      const fromId = stepOwnerById.get(Number(depStepId))
      if (fromId && fromId !== toId) {
        dep_edges.push({ from_id: fromId, to_id: toId, step_id: s.id || s.step_id, status: s.status || 'pending' })
      }
    }
  }

  const events = messages.map(m => ({
    seq: m.seq,
    ts: m.ts || 0,
    from_id: m.sender_session || centerId,
    from_label: m.sender_label || m.sender_name || m.sender_role || 'agent',
    to_id: m.to_session || centerId,
    to_label: m.to_label || 'coordinator',
    kind: m.kind === 'verdict' ? (/^fail/i.test(m.body || '') ? 'verdict_fail' : 'verdict_pass') : (m.kind || 'info'),
    step_id: m.verdict_of_step || 0,
    summary: String(m.body || '').replace(/\s+/g, ' ').slice(0, 120)
  }))
  const tsList = events.map(e => e.ts).filter(Boolean)
  const startTs = tsList.length ? Math.min(...tsList) : 0
  const endTs = tsList.length ? Math.max(...tsList) : 0

  return {
    center: {
      id: centerId,
      session: centerNode ? centerNode.session : '',
      label: centerNode ? (centerNode.name || 'Coordinator') : 'Primary',
      avatar_role: centerNode ? 'coordinator' : 'primary',
      done: doneCount,
      cancelled: cancelledCount,
      total: steps.length,
      state:
        cancelledCount > 0 && doneCount + cancelledCount >= steps.length
          ? 'cancelled'
          : steps.length && doneCount >= steps.length
            ? (scopeCancelled ? 'cancelled' : 'done')
            : scopeCancelled
              ? 'cancelled'
              : 'active'
    },
    clusters,
    nodes,
    edges: [],
    dep_edges,
    scope_cancelled: scopeCancelled,
    timeline: {
      total_posts: events.length,
      start_ts: startTs,
      end_ts: endTs,
      span_seconds: Math.max(0, endTs - startTs),
      events
    }
  }
}

function clusterTone(state) {
  const s = String(state || '').toLowerCase()
  if (s === 'done') return 'done'
  if (isCancelledState(s)) return 'cancelled'
  if (s === 'waiting' || s === 'failed' || s === 'blocked' || s === 'review') return 'wait'
  if (s === 'active') return 'active'
  return 'muted'
}

function nodeDotKind(state, retired, waitingOn) {
  const s = String(state || '').toLowerCase()
  if (retired || s === 'retired' || s === 'departed') return 'retired'
  if (s === 'active' || s === 'working') return 'working'
  if (waitingOn || s === 'waiting_escalation' || s === 'failed' || s === 'blocked' || s === 'error') return 'wait'
  if (s === 'waiting' || s === 'idle' || s === 'sleeping' || s === 'done') return 'parked'
  return 'retired'
}

function eventTargets(ev) {
  if (!ev) return []
  if (Array.isArray(ev.to_ids) && ev.to_ids.length) return ev.to_ids.filter(Boolean)
  return ev.to_id ? [ev.to_id] : []
}

function formatEventTargetsLabel(ev) {
  if (!ev) return ''
  if (Array.isArray(ev.to_labels) && ev.to_labels.length > 1) {
    return ev.to_labels.filter(Boolean).map(l => `@${l}`).join(', ')
  }
  return `@${ev.to_label || 'coordinator'}`
}

function edgeTone(kind) {
  if (kind === 'verdict_pass') return 'pass'
  if (kind === 'need_decision' || kind === 'verdict_fail') return 'wait'
  return 'info'
}

function useGraphStageWidth(ref, initialWidth = 0) {
  const [width, setWidth] = useState(() => (initialWidth > 0 ? initialWidth : 620))

  useEffect(() => {
    if (initialWidth > 0) {
      setWidth(initialWidth)
      return undefined
    }
    const el = ref.current
    if (!el || typeof ResizeObserver === 'undefined') return undefined
    let rafId = 0
    const commit = nextW => {
      const w = Math.round(Number(nextW) || 0)
      if (!w) return
      setWidth(prev => {
        if (prev >= 460 && w < 456) return w
        if (prev < 460 && w >= 468) return w
        return Math.abs(prev - w) >= 24 ? w : prev
      })
    }
    if (el.getBoundingClientRect) commit(el.getBoundingClientRect().width)
    const ro = new ResizeObserver(entries => {
      const rectW = entries[0] && entries[0].contentRect ? entries[0].contentRect.width : 0
      if (!rectW) return
      if (typeof requestAnimationFrame === 'function') {
        if (rafId) cancelAnimationFrame(rafId)
        rafId = requestAnimationFrame(() => {
          rafId = 0
          commit(rectW)
        })
      } else {
        commit(rectW)
      }
    })
    ro.observe(el)
    return () => {
      ro.disconnect()
      if (rafId && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(rafId)
    }
  }, [ref, initialWidth])

  return width
}

function computeHiveLayout(clusterCount) {
  const R = 112
  const H = R * Math.sqrt(3)
  const gap = 14
  const dxDiag = 1.5 * R + gap * 0.866
  const dyDiag = H / 2 + gap * 0.5
  const dyVert = H + gap

  if (clusterCount <= 4) {
    const cx = 360
    const cy = 230
    const slots = [
      [cx - dxDiag, cy - dyDiag],
      [cx + dxDiag, cy - dyDiag],
      [cx - dxDiag, cy + dyDiag],
      [cx + dxDiag, cy + dyDiag]
    ]
    return { viewW: 720, viewH: 460, cx, cy, R, slots }
  }
  if (clusterCount <= 6) {
    const cx = 360
    const cy = 330
    const slots = [
      [cx, cy - dyVert],
      [cx + dxDiag, cy - dyDiag],
      [cx + dxDiag, cy + dyDiag],
      [cx, cy + dyVert],
      [cx - dxDiag, cy + dyDiag],
      [cx - dxDiag, cy - dyDiag]
    ]
    return { viewW: 720, viewH: 660, cx, cy, R, slots }
  }
  const smallR = 100
  const cx = 400
  const cy = 390
  const orbit = 276
  const slots = []
  for (let i = 0; i < 8; i++) {
    const theta = -Math.PI / 2 + (i * Math.PI) / 4
    slots.push([cx + orbit * Math.cos(theta), cy + orbit * Math.sin(theta)])
  }
  return { viewW: 800, viewH: 780, cx, cy, R: smallR, slots }
}

function computeZoomedViewBox(viewW, viewH, zoom, focusX, focusY) {
  const z = Number(zoom) || 1
  if (z <= 1.01) return `0 0 ${viewW} ${viewH}`
  const zw = viewW / z
  const zh = viewH / z
  const fx = Number.isFinite(focusX) ? focusX : viewW / 2
  const fy = Number.isFinite(focusY) ? focusY : viewH / 2
  const vx = Math.max(0, Math.min(viewW - zw, fx - zw / 2))
  const vy = Math.max(0, Math.min(viewH - zh, fy - zh / 2))
  return `${vx.toFixed(1)} ${vy.toFixed(1)} ${zw.toFixed(1)} ${zh.toFixed(1)}`
}

const GraphHoverInspector = memo(function GraphHoverInspector({ node, liveMeta, offsetBottom = false, t }) {
  if (!node) return null
  const dotKind = nodeDotKind(node.replayState, node.replayRetired, node.waiting_on)
  const working = dotKind === 'working'
  const parked = dotKind === 'parked'
  const liveAct = working && liveMeta && liveMeta.live_activity && liveMeta.live_activity.label ? liveMeta.live_activity : null
  const tel = (liveMeta && liveMeta.telemetry) || {}
  const tools = Number(tel.tool_calls || tel.calls) || 0
  const statusTxt = node.waiting_on
    ? t('overview.waitingOn', cleanHandle(node.waiting_on))
    : stateWord(t, { state: node.replayState, display_state: node.replayState })

  return jsxs('div', {
    className: cn('hsw-graph-inspector', offsetBottom && 'is-above-callout'),
    role: 'status',
    'aria-live': 'polite',
    children: [
      jsxs(
        'div',
        {
          className: 'hsw-inspector-head',
          children: [
            jsx(
              RoleAvatar,
              {
                role: node.avatar_role || 'coder',
                memberName: node.label || '',
                size: 32,
                retired: Boolean(node.replayRetired),
                state: node.replayState || (liveMeta && (liveMeta.display_state || liveMeta.state)) || node.state || '',
                phase: (liveMeta && liveMeta.live_stream && liveMeta.live_stream.phase) || '',
                activityKind: (liveMeta && liveMeta.live_activity && liveMeta.live_activity.kind) || '',
                seed: node.session || node.id || node.label
              },
              'av'
            ),
            jsx('span', { className: 'hsw-inspector-name', children: `@${node.label}` }, 'nm'),
            jsx('span', { className: cn('hsw-inspector-state', `is-${dotKind}`), children: statusTxt }, 'st'),
            tools > 0
              ? jsx(
                  AbsorbMetric,
                  {
                    rawValue: tools,
                    format: v => t('panel.callsCompact', num(Math.round(v))),
                    deltaFormat: d => num(Math.round(d)),
                    tone: 'muted',
                    gainTone: 'tools',
                    placement: 'compact',
                    metricKey: `inspector:${node.session || node.id || node.label}:tools`,
                    className: 'hsw-mono hsw-inspector-meta'
                  },
                  'tl'
                )
              : null,
            node.last_seq
              ? jsx(
                  AbsorbMetric,
                  {
                    rawValue: Number(node.last_seq) || 0,
                    format: v => `#${Math.round(v)}`,
                    deltaFormat: d => String(Math.round(d)),
                    tone: 'muted',
                    gainTone: 'posts',
                    placement: 'compact',
                    metricKey: `inspector:${node.session || node.id || node.label}:seq`,
                    className: 'hsw-mono hsw-inspector-meta'
                  },
                  'ps'
                )
              : null
          ]
        },
        'head'
      ),
      liveAct
        ? jsx(LiveActivityPill, { activity: liveAct, working: true }, 'act')
        : parked
          ? jsx('span', { className: 'hsw-parked-chip', children: t('members.parkedBadge') }, 'pk')
          : null
    ]
  })
})

const HiveCanvas = memo(function HiveCanvas({
  graph,
  replay,
  selectedClusterId,
  onSelectCluster,
  onSelectMember,
  onHoverNode,
  zoom = 1,
  isNarrow = false,
  t,
  isLive = true
}) {
  const nonEmptyClusters = useMemo(() => {
    const centerId = graph.center && graph.center.id
    const base = (graph.clusters || []).filter(c => {
      const ids = Array.isArray(c.member_ids) ? c.member_ids : []
      return ids.some(id => id !== centerId)
    })
    const assigned = new Set()
    for (const c of base) {
      for (const id of c.member_ids || []) assigned.add(id)
    }
    const orphanGroups = new Map()
    for (const n of replay.nodes || []) {
      if (!n || !n.id || n.id === centerId || n.is_authority || n.cluster_id === '__authority__' || assigned.has(n.id)) continue
      const cid = String(n.cluster_id || '__other__')
      if (!orphanGroups.has(cid)) orphanGroups.set(cid, [])
      orphanGroups.get(cid).push(n)
    }
    if (!orphanGroups.size) return base
    const out = base.slice()
    const fallbackTitle = (typeof t === 'function' && t('graph.otherLane')) || 'Team'
    for (const [cid, list] of orphanGroups.entries()) {
      const done = list.filter(n => n.replayRetired || n.replayState === 'done' || n.replayState === 'waiting').length
      const hasWait = list.some(n => n.replayState === 'waiting_escalation' || n.replayState === 'failed')
      const hasActive = list.some(n => n.replayState === 'working' || n.replayState === 'active')
      out.push({
        id: cid,
        title: cid === '__other__' || cid === 'other' ? fallbackTitle : cid,
        state: list.length && done >= list.length && !hasActive && !hasWait ? 'done' : hasWait ? 'waiting' : hasActive ? 'active' : 'queued',
        done,
        total: list.length,
        member_ids: list.map(n => n.id),
        step_ids: []
      })
    }
    return out
  }, [graph.clusters, graph.center, replay.nodes, t])
  const clusters = useMemo(() => nonEmptyClusters.slice(0, 8), [nonEmptyClusters])

  const clusterDepLinks = useMemo(() => {
    const deps = Array.isArray(graph.dep_edges) ? graph.dep_edges : []
    if (!deps.length) return []
    const nodeCluster = new Map()
    for (const c of clusters) {
      for (const mid of c.member_ids || []) nodeCluster.set(mid, c.id)
    }
    const seen = new Set()
    const links = []
    for (const de of deps) {
      const c1 = nodeCluster.get(de.from_id)
      const c2 = nodeCluster.get(de.to_id)
      if (!c1 || !c2 || c1 === c2) continue
      const key = `${c1}->${c2}`
      if (seen.has(key)) continue
      seen.add(key)
      links.push({ key, fromCluster: c1, toCluster: c2 })
    }
    return links
  }, [graph.dep_edges, clusters])

  const staticGeo = useMemo(() => {
    const layout = computeHiveLayout(clusters.length)
    const { viewW, viewH, cx, cy, R, slots } = layout
    const boxW = Math.round(R * 1.58)
    const boxH = Math.round(R * 1.50)
    const cBoxW = Math.round(R * 1.50)
    const cBoxH = Math.round(R * 1.40)
    const centerPath = hexPath(cx, cy, R, 7)
    const clusterGeos = clusters.map((c, idx) => {
      const pos = slots[idx]
      if (!pos) return null
      return {
        id: c.id,
        hx: pos[0],
        hy: pos[1],
        path: hexPath(pos[0], pos[1], R, 7),
        boxW,
        boxH
      }
    })
    return { viewW, viewH, cx, cy, R, centerPath, cBoxW, cBoxH, clusterGeos }
  }, [clusters])

  const { viewW, viewH, cx, cy, R, centerPath, cBoxW, cBoxH, clusterGeos } = staticGeo

  const nodeById = useMemo(() => {
    const map = new Map()
    for (const n of replay.nodes) map.set(n.id, n)
    return map
  }, [replay.nodes])

  const activeEvent = replay.activeEvent
  const activeTargets = useMemo(() => new Set(eventTargets(activeEvent)), [activeEvent])
  const pulseCenter =
    activeEvent && (activeEvent.from_id === graph.center.id || activeTargets.has(graph.center.id))
  const centerTone = clusterTone(replay.centerState)

  const focusGeo = useMemo(() => {
    if (!selectedClusterId) return null
    return clusterGeos.find(g => g && g.id === selectedClusterId) || null
  }, [clusterGeos, selectedClusterId])

  const svgViewBox = useMemo(
    () => computeZoomedViewBox(viewW, viewH, zoom, focusGeo ? focusGeo.hx : cx, focusGeo ? focusGeo.hy : cy),
    [viewW, viewH, zoom, focusGeo, cx, cy]
  )

  if (isNarrow) {
    return jsxs('div', {
      className: 'hsw-graph-stage hsw-hive-compact',
      children: [
        jsxs(
          'button',
          {
            type: 'button',
            className: cn('hsw-hive-hero', `is-${centerTone}`, pulseCenter && 'is-sent'),
            disabled: !graph.center.session,
            title: graph.center.session ? t('graph.openMember', graph.center.label) : graph.center.label,
            onMouseEnter: () => onHoverNode && onHoverNode(graph.center.id),
            onMouseLeave: () => onHoverNode && onHoverNode(null),
            onClick: () => graph.center.session && onSelectMember && onSelectMember(graph.center.session),
            children: [
              jsx(
                RoleAvatar,
                {
                  role: graph.center.avatar_role || 'coordinator',
                  memberName: graph.center.label || '',
                  size: 48,
                  retired: replay.centerState === 'retired' || graph.center.state === 'retired',
                  state: replay.centerState || graph.center.state || '',
                  seed: graph.center.session || graph.center.id || 'coordinator'
                },
                'av'
              ),
              jsxs(
                'div',
                {
                  className: 'hsw-hive-hero-info',
                  children: [
                    jsx('span', { className: 'hsw-hive-hero-name', children: graph.center.label || t('graph.primary') }, 'nm'),
                    jsx(
                      DualAbsorbMetric,
                      {
                        primary: replay.centerDone,
                        secondary: replay.centerTotal,
                        format: (d, tot) =>
                          replay.centerCancelled > 0
                            ? t('graph.doneStopped', Math.round(d), Math.round(tot), replay.centerCancelled)
                            : t('graph.doneOf', Math.round(d), Math.round(tot)),
                        tone: 'muted',
                        primaryGainTone: 'good',
                        secondaryGainTone: 'info',
                        placement: 'compact',
                        animate: isLive,
                        className: 'hsw-hive-hero-sub'
                      },
                      'sub'
                    )
                  ]
                },
                'info'
              )
            ]
          },
          'hero'
        ),
        jsx(
          'div',
          {
            className: 'hsw-hive-compact-grid',
            children: clusters.map(c => {
              const cInfo = replay.clusterMap.get(c.id) || c
              const cNodes = (c.member_ids || []).map(id => nodeById.get(id)).filter(Boolean)
              const hasEsc = cNodes.some(n => nodeDotKind(n.replayState, n.replayRetired, n.waiting_on) === 'wait')
              const hasWorking = cNodes.some(n => nodeDotKind(n.replayState, n.replayRetired, n.waiting_on) === 'working')
              const cCancelled = Number(cInfo.cancelled ?? c.cancelled) || 0
              const rawTone = clusterTone(cInfo.state)
              const tone = rawTone === 'done' ? 'done' : rawTone === 'cancelled' ? 'cancelled' : hasEsc ? 'wait' : hasWorking ? 'active' : rawTone
              const cNodeIds = new Set(c.member_ids || [])
              const isSentPulse =
                activeEvent &&
                (cNodeIds.has(activeEvent.from_id) || [...activeTargets].some(tid => cNodeIds.has(tid)))
              const isSelected = selectedClusterId === c.id
              const isDimmed = Boolean(selectedClusterId && !isSelected)
              const visibleNodes = isSelected ? cNodes : cNodes.slice(0, 12)
              const overflow = Math.max(0, cNodes.length - visibleNodes.length)

              return jsxs(
                'div',
                {
                  className: cn('hsw-hive-cell', `is-${tone}`, isSentPulse && 'is-sent', isSelected && 'is-selected', isDimmed && 'is-dimmed'),
                  children: [
                    jsxs(
                      'button',
                      {
                        type: 'button',
                        className: 'hsw-hive-cell-head',
                        onClick: () => onSelectCluster && onSelectCluster(c),
                        title: `${c.title} · ${cCancelled > 0 ? t('graph.doneStopped', cInfo.done, cInfo.total, cCancelled) : t('graph.doneOf', cInfo.done, cInfo.total)}`,
                        children: [
                          jsx('span', { className: 'hsw-hive-cell-title', children: c.title }, 'ttl'),
                          jsx(
                            DualAbsorbMetric,
                            {
                              primary: cInfo.done,
                              secondary: cInfo.total,
                              format: (d, tot) => `${Math.round(d)}/${Math.round(tot)}`,
                              tone: 'muted',
                              primaryGainTone: 'good',
                              secondaryGainTone: 'info',
                              placement: 'compact',
                              animate: isLive,
                              className: 'hsw-hive-cell-count'
                            },
                            'cnt'
                          )
                        ]
                      },
                      'head'
                    ),
                    jsxs(
                      'div',
                      {
                        className: 'hsw-hive-cell-members',
                        children: [
                          ...visibleNodes.map(n => {
                            const isHot = activeEvent && (activeEvent.from_id === n.id || activeTargets.has(n.id))
                            const dotKind = nodeDotKind(n.replayState, n.replayRetired, n.waiting_on)
                            const wakeCount = Number(n.wake_count) || 0
                            const clickable = Boolean(n.session)
                            const statusTxt = n.waiting_on
                              ? t('overview.waitingOn', n.waiting_on)
                              : stateWord(t, { state: n.replayState, display_state: n.replayState })
                            const wakeTxt = wakeCount > 1 ? ` · ${t('members.wakeCount', wakeCount)}` : ''
                            return jsxs(
                              'button',
                              {
                                type: 'button',
                                className: cn(
                                  'hsw-hive-cell-member',
                                  n.replayRetired && 'is-retired',
                                  n.replayQueued && 'is-queued',
                                  dotKind === 'working' && 'is-working',
                                  isHot && 'is-hot'
                                ),
                                disabled: !clickable,
                                title: `@${n.label} · ${n.role_profile || n.avatar_role} · ${statusTxt}${wakeTxt}`,
                                'aria-label': t('graph.openMember', n.label),
                                onMouseEnter: () => onHoverNode && onHoverNode(n.id),
                                onMouseLeave: () => onHoverNode && onHoverNode(null),
                                onClick: e => {
                                  e.stopPropagation()
                                  if (clickable && onSelectMember) onSelectMember(n.session)
                                },
                                children: [
                                  jsxs(
                                    'span',
                                    {
                                      className: 'hsw-hex-av-wrap',
                                      children: [
                                        jsx(
                                          RoleAvatar,
                                          {
                                            role: n.avatar_role,
                                            memberName: n.label || '',
                                            size: 32,
                                            retired: n.replayRetired,
                                            state: n.replayState || n.state || '',
                                            seed: n.session || n.id || n.label
                                          },
                                          'av'
                                        ),
                                        jsx('span', { className: cn('hsw-hex-dot', `is-${dotKind}`) }, 'dot')
                                      ]
                                    },
                                    'avw'
                                  ),
                                  jsx('span', { className: 'hsw-hive-cell-mname', children: n.label }, 'nm'),
                                  wakeCount > 1
                                    ? jsx('span', { className: 'hsw-mono hsw-dim', children: `×${wakeCount}` }, 'wk')
                                    : null
                                ]
                              },
                              n.id
                            )
                          }),
                          overflow > 0
                            ? jsx('span', { className: 'hsw-hex-more', children: `+${overflow}` }, 'more')
                            : null
                        ]
                      },
                      'members'
                    )
                  ]
                },
                c.id
              )
            })
          },
          'grid'
        )
      ]
    })
  }

  return jsxs('div', {
    className: 'hsw-graph-stage',
    children: [
      jsxs(
        'svg',
        {
          className: 'hsw-hive-svg',
          viewBox: svgViewBox,
          preserveAspectRatio: 'xMidYMid meet',
          role: 'img',
          'aria-label': t('graph.hive'),
          children: [
            ...clusterDepLinks.map(dl => {
              const g1 = clusterGeos.find(g => g && g.id === dl.fromCluster)
              const g2 = clusterGeos.find(g => g && g.id === dl.toCluster)
              if (!g1 || !g2) return null
              return jsx(
                'line',
                {
                  x1: g1.hx,
                  y1: g1.hy,
                  x2: g2.hx,
                  y2: g2.hy,
                  className: 'hsw-hex-dep-link'
                },
                `cdep-${dl.key}`
              )
            }),
            ...clusters.map((c, idx) => {
              const geo = clusterGeos[idx]
              if (!geo) return null
              const cNodeIds = new Set(c.member_ids || [])
              const isSentPulse =
                activeEvent &&
                (cNodeIds.has(activeEvent.from_id) || [...activeTargets].some(tid => cNodeIds.has(tid)))
              const cNodes = (c.member_ids || []).map(id => nodeById.get(id)).filter(Boolean)
              const cState = replay.clusterMap.get(c.id)?.state
              const isWaitingEsc =
                cState === 'blocked' ||
                cNodes.some(n => nodeDotKind(n.replayState, n.replayRetired, n.waiting_on) === 'wait')
              return jsx(
                'line',
                {
                  x1: cx,
                  y1: cy,
                  x2: geo.hx,
                  y2: geo.hy,
                  className: cn(
                    'hsw-hex-link',
                    isSentPulse && 'is-pulse',
                    isWaitingEsc && 'is-wait'
                  )
                },
                `link-${c.id}`
              )
            }),

            ...clusters.map((c, idx) => {
              const geo = clusterGeos[idx]
              if (!geo) return null
              const { hx, hy, path, boxW, boxH } = geo
              const cInfo = replay.clusterMap.get(c.id) || c
              const cNodes = (c.member_ids || []).map(id => nodeById.get(id)).filter(Boolean)
              const hasEsc = cNodes.some(n => nodeDotKind(n.replayState, n.replayRetired, n.waiting_on) === 'wait')
              const hasWorking = cNodes.some(n => nodeDotKind(n.replayState, n.replayRetired, n.waiting_on) === 'working')
              const cCancelled = Number(cInfo.cancelled ?? c.cancelled) || 0
              const rawTone = clusterTone(cInfo.state)
              const tone = rawTone === 'done' ? 'done' : rawTone === 'cancelled' ? 'cancelled' : hasEsc ? 'wait' : hasWorking ? 'active' : rawTone
              const cNodeIds = new Set(c.member_ids || [])
              const isSentPulse =
                activeEvent &&
                (cNodeIds.has(activeEvent.from_id) || [...activeTargets].some(tid => cNodeIds.has(tid)))
              const isSelected = selectedClusterId === c.id
              const isDimmed = Boolean(selectedClusterId && !isSelected)
              const visibleNodes = cNodes.slice(0, isSelected ? 12 : 8)
              const overflow = Math.max(0, cNodes.length - visibleNodes.length)

              return jsxs(
                'g',
                {
                  className: cn('hsw-hex-group', isSelected && 'is-selected', isDimmed && 'is-dimmed'),
                  children: [
                    jsx(
                      'path',
                      {
                        d: path,
                        className: cn('hsw-hex', `is-${tone}`, isSentPulse && 'is-sent', isSelected && 'is-selected'),
                        onClick: () => onSelectCluster && onSelectCluster(c)
                      },
                      'path'
                    ),
                    isSentPulse && isLive && activeEvent
                      ? jsx(
                          'path',
                          {
                            d: path,
                            className: 'hsw-hex-pulse-ring'
                          },
                          `pulse-${activeEvent.seq}`
                        )
                      : null,
                    jsx(
                      'foreignObject',
                      {
                        x: hx - boxW / 2,
                        y: hy - boxH / 2,
                        width: boxW,
                        height: boxH,
                        className: 'hsw-hex-fo',
                        children: jsxs('div', {
                          className: 'hsw-hex-inner',
                          children: [
                            jsxs(
                              'button',
                              {
                                type: 'button',
                                className: 'hsw-hex-head',
                                onClick: () => onSelectCluster && onSelectCluster(c),
                                title: `${c.title} · ${cCancelled > 0 ? t('graph.doneStopped', cInfo.done, cInfo.total, cCancelled) : t('graph.doneOf', cInfo.done, cInfo.total)}`,
                                children: [
                                  jsx('span', { className: 'hsw-hex-title', children: c.title }, 'ttl'),
                                  jsx(
                                    DualAbsorbMetric,
                                    {
                                      primary: cInfo.done,
                                      secondary: cInfo.total,
                                      format: (d, tot) => `${Math.round(d)}/${Math.round(tot)}`,
                                      tone: 'muted',
                                      primaryGainTone: 'good',
                                      secondaryGainTone: 'info',
                                      placement: 'compact',
                                      animate: isLive,
                                      className: 'hsw-hex-count'
                                    },
                                    'cnt'
                                  )
                                ]
                              },
                              'head'
                            ),
                            jsxs(
                              'div',
                              {
                                className: cn('hsw-hex-members', visibleNodes.length <= 2 && 'is-few', visibleNodes.length > 4 && 'is-dense'),
                                children: [
                                  ...visibleNodes.map(n => {
                                    const isHot =
                                      activeEvent && (activeEvent.from_id === n.id || activeTargets.has(n.id))
                                    const dotKind = nodeDotKind(n.replayState, n.replayRetired, n.waiting_on)
                                    const wakeCount = Number(n.wake_count) || 0
                                    const clickable = Boolean(n.session)
                                    const waitLabel = n.waiting_on ? ` · ${t('overview.waitingOn', n.waiting_on)}` : ''
                                    const wakeLabel = wakeCount > 1 ? ` · ${t('members.wakeCount', wakeCount)}` : ''
                                    const statusTxt = stateWord(t, { state: n.replayState, display_state: n.replayState })
                                    return jsxs(
                                      'button',
                                      {
                                        type: 'button',
                                        className: cn(
                                          'hsw-hex-member',
                                          n.replayRetired && 'is-retired',
                                          n.replayQueued && 'is-queued',
                                          dotKind === 'working' && 'is-working',
                                          isHot && 'is-hot'
                                        ),
                                        disabled: !clickable,
                                        title: `@${n.label} · ${n.role_profile || n.avatar_role} · ${statusTxt}${waitLabel}${wakeLabel}`,
                                        'aria-label': t('graph.openMember', n.label),
                                        onMouseEnter: () => onHoverNode && onHoverNode(n.id),
                                        onMouseLeave: () => onHoverNode && onHoverNode(null),
                                        onClick: e => {
                                          e.stopPropagation()
                                          if (clickable && onSelectMember) onSelectMember(n.session)
                                        },
                                        children: [
                                          jsxs(
                                            'span',
                                            {
                                              className: 'hsw-hex-av-wrap',
                                              children: [
                                                jsx(
                                                  RoleAvatar,
                                                  {
                                                    role: n.avatar_role,
                                                    memberName: n.label || '',
                                                    size: 32,
                                                    retired: n.replayRetired,
                                                    state: n.replayState || n.state || '',
                                                    seed: n.session || n.id || n.label
                                                  },
                                                  'av'
                                                ),
                                                jsx('span', { className: cn('hsw-hex-dot', `is-${dotKind}`) }, 'dot'),
                                                wakeCount > 1
                                                  ? jsx(
                                                      AbsorbMetric,
                                                      {
                                                        rawValue: wakeCount,
                                                        format: v => `×${Math.round(v)}`,
                                                        deltaFormat: d => `${Math.round(d)}×`,
                                                        tone: 'muted',
                                                        gainTone: 'activated',
                                                        placement: 'compact',
                                                        animate: isLive,
                                                        className: 'hsw-hex-wake'
                                                      },
                                                      'wake'
                                                    )
                                                  : null
                                              ]
                                            },
                                            'avw'
                                          ),
                                          jsx('span', { className: 'hsw-hex-mname', children: n.label }, 'nm')
                                        ]
                                      },
                                      n.id
                                    )
                                  }),
                                  overflow > 0
                                    ? jsx('span', { className: 'hsw-hex-more', children: `+${overflow}` }, 'more')
                                    : null
                                ]
                              },
                              'members'
                            )
                          ]
                        })
                      },
                      'fo'
                    )
                  ]
                },
                c.id
              )
            }),

            jsxs(
              'g',
              {
                className: 'hsw-hex-group is-center',
                children: [
                  jsx(
                    'path',
                    {
                      d: centerPath,
                      className: cn('hsw-hex is-center-hex', `is-${centerTone}`, pulseCenter && 'is-sent')
                    },
                    'path'
                  ),
                  pulseCenter && isLive && activeEvent
                    ? jsx(
                        'path',
                        {
                          d: centerPath,
                          className: 'hsw-hex-pulse-ring'
                        },
                        `cpulse-${activeEvent.seq}`
                      )
                    : null,
                  jsx(
                    'foreignObject',
                    {
                      x: cx - cBoxW / 2,
                      y: cy - cBoxH / 2,
                      width: cBoxW,
                      height: cBoxH,
                      className: 'hsw-hex-fo',
                      children: jsxs('button', {
                        type: 'button',
                        className: 'hsw-hex-center-btn',
                        disabled: !graph.center.session,
                        title: graph.center.session ? t('graph.openMember', graph.center.label) : graph.center.label,
                        onMouseEnter: () => onHoverNode && onHoverNode(graph.center.id),
                        onMouseLeave: () => onHoverNode && onHoverNode(null),
                        onClick: () => graph.center.session && onSelectMember && onSelectMember(graph.center.session),
                        children: [
                          jsx(
                            RoleAvatar,
                            {
                              role: graph.center.avatar_role || 'coordinator',
                              memberName: graph.center.label || '',
                              size: 48,
                              retired: replay.centerState === 'retired' || graph.center.state === 'retired',
                              state: replay.centerState || graph.center.state || '',
                              seed: graph.center.session || graph.center.id || 'coordinator'
                            },
                            'av'
                          ),
                          jsx('span', { className: 'hsw-hex-center-name', children: graph.center.label || t('graph.primary') }, 'nm'),
                          jsx(
                            DualAbsorbMetric,
                            {
                              primary: replay.centerDone,
                              secondary: replay.centerTotal,
                              format: (d, tot) =>
                                replay.centerCancelled > 0
                                  ? t('graph.doneStopped', Math.round(d), Math.round(tot), replay.centerCancelled)
                                  : t('graph.doneOf', Math.round(d), Math.round(tot)),
                              tone: 'muted',
                              primaryGainTone: 'good',
                              secondaryGainTone: 'info',
                              placement: 'compact',
                              animate: isLive,
                              className: 'hsw-hex-center-sub'
                            },
                            'sub'
                          )
                        ]
                      })
                    },
                    'fo'
                  )
                ]
              },
              'center-hex'
            )
          ]
        },
        'svg'
      )
    ]
  })
})

const MentionsSvgDefs = memo(function MentionsSvgDefs() {
  return jsxs('defs', {
    children: [
      jsx(
        'marker',
        {
          id: 'hsw-arr-info',
          viewBox: '0 0 10 10',
          refX: '8',
          refY: '5',
          markerWidth: '5',
          markerHeight: '5',
          orient: 'auto-start-reverse',
          children: jsx('path', { d: 'M0,1 L9,5 L0,9 z', className: 'hsw-arr is-info' })
        },
        'info'
      ),
      jsx(
        'marker',
        {
          id: 'hsw-arr-pass',
          viewBox: '0 0 10 10',
          refX: '8',
          refY: '5',
          markerWidth: '5.5',
          markerHeight: '5.5',
          orient: 'auto-start-reverse',
          children: jsx('path', { d: 'M0,1 L9,5 L0,9 z', className: 'hsw-arr is-pass' })
        },
        'pass'
      ),
      jsx(
        'marker',
        {
          id: 'hsw-arr-wait',
          viewBox: '0 0 10 10',
          refX: '8',
          refY: '5',
          markerWidth: '5.5',
          markerHeight: '5.5',
          orient: 'auto-start-reverse',
          children: jsx('path', { d: 'M0,1 L9,5 L0,9 z', className: 'hsw-arr is-wait' })
        },
        'wait'
      ),
      jsx(
        'marker',
        {
          id: 'hsw-arr-hot',
          viewBox: '0 0 10 10',
          refX: '8',
          refY: '5',
          markerWidth: '6',
          markerHeight: '6',
          orient: 'auto-start-reverse',
          children: jsx('path', { d: 'M0,1 L9,5 L0,9 z', className: 'hsw-arr is-hot' })
        },
        'hot'
      ),
      jsx(
        'marker',
        {
          id: 'hsw-arr-dep',
          viewBox: '0 0 10 10',
          refX: '8',
          refY: '5',
          markerWidth: '5',
          markerHeight: '5',
          orient: 'auto-start-reverse',
          children: jsx('path', { d: 'M0,1 L9,5 L0,9 z', className: 'hsw-arr is-dep' })
        },
        'dep'
      )
    ]
  })
})

function computeEdgeCurve(p1, p2, maxBend = 34) {
  const mx = (p1.x + p2.x) / 2
  const my = (p1.y + p2.y) / 2
  const dx = p2.x - p1.x
  const dy = p2.y - p1.y
  const len = Math.hypot(dx, dy) || 1
  const padStart = p1.isCenter ? 28 : 20
  const padEnd = p2.isCenter ? 32 : 23
  const sx = p1.x + (dx / len) * padStart
  const sy = p1.y + (dy / len) * padStart
  const ex = p2.x - (dx / len) * padEnd
  const ey = p2.y - (dy / len) * padEnd
  const curve = Math.min(maxBend, len * 0.16)
  const qx = mx - (dy / len) * curve
  const qy = my + (dx / len) * curve
  return {
    d: `M${sx.toFixed(1)},${sy.toFixed(1)} Q${qx.toFixed(1)},${qy.toFixed(1)} ${ex.toFixed(1)},${ey.toFixed(1)}`,
    midX: 0.25 * sx + 0.5 * qx + 0.25 * ex,
    midY: 0.25 * sy + 0.5 * qy + 0.25 * ey
  }
}

const MentionsCanvas = memo(function MentionsCanvas({
  graph,
  replay,
  selectedClusterId,
  onSelectCluster,
  onSelectMember,
  onOpenBoardSeq,
  hoverId = null,
  onHoverNode,
  zoom = 1,
  isNarrow = false,
  t
}) {
  const selectedMemberSet = useMemo(() => {
    if (!selectedClusterId) return null
    const cl = (graph.clusters || []).find(c => c.id === selectedClusterId)
    return cl ? new Set(cl.member_ids || []) : null
  }, [graph.clusters, selectedClusterId])

  const { nodePos, placedNodes, authorityNodes, ringGuides, stageW, stageH, stageCx, ringCy, isDenseRing } = useMemo(() => {
    const pos = new Map()
    const auth = replay.nodes.filter(
      n => n.id !== graph.center.id && (n.is_authority || n.cluster_id === '__authority__')
    )
    const hasAuth = auth.length > 0
    const clusterOrder = new Map(graph.clusters.map((c, idx) => [c.id, idx]))
    const ringNodes = replay.nodes
      .filter(n => n.id !== graph.center.id && !n.is_authority && n.cluster_id !== '__authority__')
      .slice()
      .sort((a, b) => {
        const ca = clusterOrder.get(a.cluster_id) ?? 99
        const cb = clusterOrder.get(b.cluster_id) ?? 99
        if (ca !== cb) return ca - cb
        return (a.started_ts || 0) - (b.started_ts || 0)
      })
      .slice(0, 36)

    const dense = ringNodes.length > 16
    const vW = dense ? 740 : 680
    const vH = dense ? (hasAuth ? 496 : 464) : 420
    const cx = vW / 2
    const rCy = dense ? (hasAuth ? 280 : 238) : hasAuth ? 236 : vH / 2 - 4

    pos.set(graph.center.id, { x: cx, y: rCy, isCenter: true, isAuthority: false, data: graph.center })

    if (hasAuth) {
      const span = Math.min(240, (auth.length - 1) * 124)
      auth.forEach((an, idx) => {
        const ax = auth.length === 1 ? cx : cx - span / 2 + (idx * span) / (auth.length - 1)
        pos.set(an.id, { x: ax, y: 44, isCenter: false, isAuthority: true, data: an })
      })
    }

    const guides = []
    if (dense) {
      const innerCount = Math.min(14, ringNodes.length)
      const innerNodes = ringNodes.slice(0, innerCount)
      const outerNodes = ringNodes.slice(innerCount)
      const rx1 = 168
      const ry1 = hasAuth ? 96 : 108
      const rx2 = 304
      const ry2 = hasAuth ? 168 : 186
      guides.push({ rx: rx1, ry: ry1 }, { rx: rx2, ry: ry2 })
      innerNodes.forEach((n, idx) => {
        const theta = -Math.PI / 2 + (idx * 2 * Math.PI) / Math.max(1, innerNodes.length)
        pos.set(n.id, {
          x: cx + rx1 * Math.cos(theta),
          y: rCy + ry1 * Math.sin(theta),
          isCenter: false,
          isAuthority: false,
          data: n
        })
      })
      const outerTotal = Math.max(1, outerNodes.length)
      outerNodes.forEach((n, idx) => {
        const theta = -Math.PI / 2 + Math.PI / outerTotal + (idx * 2 * Math.PI) / outerTotal
        pos.set(n.id, {
          x: cx + rx2 * Math.cos(theta),
          y: rCy + ry2 * Math.sin(theta),
          isCenter: false,
          isAuthority: false,
          data: n
        })
      })
    } else {
      const rRx = 250
      const rRy = hasAuth ? 130 : 154
      guides.push({ rx: rRx, ry: rRy })
      const count = Math.max(1, ringNodes.length)
      ringNodes.forEach((n, idx) => {
        const theta = (hasAuth ? -Math.PI * 0.36 : -Math.PI / 2) + (idx * 2 * Math.PI) / count
        pos.set(n.id, {
          x: cx + rRx * Math.cos(theta),
          y: rCy + rRy * Math.sin(theta),
          isCenter: false,
          isAuthority: false,
          data: n
        })
      })
    }

    return {
      nodePos: pos,
      placedNodes: ringNodes,
      authorityNodes: auth,
      ringGuides: guides,
      stageW: vW,
      stageH: vH,
      stageCx: cx,
      ringCy: rCy,
      isDenseRing: dense
    }
  }, [graph.center, graph.clusters, replay.nodes])

  const activeEvent = replay.activeEvent
  const activeTargets = useMemo(() => new Set(eventTargets(activeEvent)), [activeEvent])

  const edgePaths = useMemo(() => {
    const out = []
    for (const e of replay.edges) {
      const p1 = nodePos.get(e.from_id)
      const p2 = nodePos.get(e.to_id)
      if (!p1 || !p2 || e.from_id === e.to_id) continue
      const geo = computeEdgeCurve(p1, p2, 34)
      const isHot =
        activeEvent &&
        activeEvent.from_id === e.from_id &&
        activeTargets.has(e.to_id) &&
        activeEvent.kind === e.kind
      const isHoverRelated = !hoverId || e.from_id === hoverId || e.to_id === hoverId
      const isClusterRelated = !selectedMemberSet || selectedMemberSet.has(e.from_id) || selectedMemberSet.has(e.to_id)
      out.push({
        key: `${e.from_id}->${e.to_id}:${e.kind}`,
        d: geo.d,
        midX: geo.midX,
        midY: geo.midY,
        tone: edgeTone(e.kind),
        isHot,
        dimmed: Boolean((hoverId && !isHoverRelated && !isHot) || (!hoverId && selectedMemberSet && !isClusterRelated && !isHot)),
        count: Number(e.count) || 1
      })
    }
    return out
  }, [replay.edges, nodePos, activeEvent, activeTargets, hoverId, selectedMemberSet])

  const depEdgePaths = useMemo(() => {
    const out = []
    const deps = Array.isArray(graph.dep_edges) ? graph.dep_edges : []
    for (let idx = 0; idx < deps.length; idx++) {
      const de = deps[idx]
      const p1 = nodePos.get(de.from_id)
      const p2 = nodePos.get(de.to_id)
      if (!p1 || !p2 || de.from_id === de.to_id) continue
      const geo = computeEdgeCurve(p1, p2, -22)
      const isHoverRelated = !hoverId || de.from_id === hoverId || de.to_id === hoverId
      out.push({
        key: `dep-${de.from_id}->${de.to_id}-${de.step_id || idx}`,
        d: geo.d,
        dimmed: Boolean(hoverId && !isHoverRelated)
      })
    }
    return out
  }, [graph.dep_edges, nodePos, hoverId])

  const allRenderNodes = useMemo(() => [...authorityNodes, ...placedNodes], [authorityNodes, placedNodes])

  const svgViewBox = useMemo(
    () => computeZoomedViewBox(stageW, stageH, zoom, stageCx, ringCy),
    [stageW, stageH, zoom, stageCx, ringCy]
  )

  const clusterGroups = useMemo(() => {
    const byId = new Map(replay.nodes.map(n => [n.id, n]))
    const used = new Set()
    const out = []
    for (const c of graph.clusters || []) {
      const list = (c.member_ids || [])
        .map(id => byId.get(id))
        .filter(n => n && n.id !== graph.center.id && !n.is_authority && n.cluster_id !== '__authority__')
      if (!list.length) continue
      list.forEach(n => used.add(n.id))
      out.push({ id: c.id, title: c.title, cluster: c, members: list })
    }
    const rest = placedNodes.filter(n => !used.has(n.id))
    if (rest.length) out.push({ id: 'other', title: t('graph.otherLane'), cluster: null, members: rest })
    return out
  }, [graph.clusters, graph.center.id, replay.nodes, placedNodes, t])

  const edgeStatsFor = useMemo(() => {
    const map = new Map()
    for (const e of replay.edges) {
      if (e.from_id === e.to_id) continue
      const cur = map.get(e.from_id) || { sent: 0, recv: 0, wait: false, pass: false }
      cur.sent += Number(e.count) || 1
      if (e.kind === 'need_decision' || e.kind === 'verdict_fail') cur.wait = true
      if (e.kind === 'verdict_pass') cur.pass = true
      map.set(e.from_id, cur)
      const curTo = map.get(e.to_id) || { sent: 0, recv: 0, wait: false, pass: false }
      curTo.recv += Number(e.count) || 1
      map.set(e.to_id, curTo)
    }
    return map
  }, [replay.edges])

  const calloutNode = activeEvent
    ? jsxs(
        'button',
        {
          type: 'button',
          className: 'hsw-event-callout',
          title: t('graph.openPost', activeEvent.seq),
          onClick: () => onOpenBoardSeq && onOpenBoardSeq(activeEvent.seq),
          children: [
            jsx('span', { className: 'hsw-mono hsw-callout-seq', children: t('feed.postTag', activeEvent.seq) }, 'seq'),
            jsx(
              'span',
              {
                className: 'hsw-callout-route',
                children: `@${activeEvent.from_label} → ${formatEventTargetsLabel(activeEvent)}`
              },
              'route'
            ),
            jsx(
              'span',
              {
                className: cn('hsw-callout-kind', `is-${edgeTone(activeEvent.kind)}`),
                children: kindLabel(t, activeEvent.kind)
              },
              'kind'
            ),
            jsx('span', { className: 'hsw-callout-text', children: activeEvent.summary }, 'txt')
          ]
        },
        'callout'
      )
    : jsx('div', { className: 'hsw-event-callout is-empty', children: t('graph.noEvents') }, 'callout-empty')

  const renderFlowPill = (n, { isCenter = false, isAuthority = false } = {}) => {
    const isHot = activeEvent && (activeEvent.from_id === n.id || activeTargets.has(n.id))
    const dotKind = nodeDotKind(n.replayState, n.replayRetired, n.waiting_on)
    const wakeCount = Number(n.wake_count) || 0
    const statusTxt = n.waiting_on
      ? t('overview.waitingOn', n.waiting_on)
      : stateWord(t, { state: n.replayState, display_state: n.replayState })
    const wakeTxt = wakeCount > 1 ? ` · ${t('members.wakeCount', wakeCount)}` : ''
    const eStat = edgeStatsFor.get(n.id)
    const edgeTotal = eStat ? eStat.sent + eStat.recv : 0
    const isDimmed = Boolean(
      !isCenter && !isAuthority && selectedMemberSet && !selectedMemberSet.has(n.id) && !isHot
    )

    return jsxs(
      'button',
      {
        type: 'button',
        className: cn(
          'hsw-mnode hsw-mflow-pill',
          isCenter && 'is-center',
          isAuthority && 'is-authority',
          n.replayRetired && 'is-retired',
          n.replayQueued && 'is-queued',
          dotKind === 'working' && 'is-working',
          isHot && 'is-hot',
          isDimmed && 'is-dimmed'
        ),
        disabled: !n.session,
        title: `@${n.label} · ${n.role_profile || n.avatar_role} · ${statusTxt}${wakeTxt}`,
        onMouseEnter: () => onHoverNode && onHoverNode(n.id),
        onMouseLeave: () => onHoverNode && onHoverNode(null),
        onClick: () => n.session && onSelectMember && onSelectMember(n.session),
        children: [
          jsxs(
            'span',
            {
              className: 'hsw-hex-av-wrap',
              children: [
                jsx(
                  RoleAvatar,
                  {
                    role: n.avatar_role || 'coder',
                    memberName: n.label || '',
                    size: 32,
                    retired: Boolean(n.replayRetired),
                    state: n.replayState || n.state || '',
                    seed: n.session || n.id || n.label
                  },
                  'av'
                ),
                !isCenter ? jsx('span', { className: cn('hsw-hex-dot', `is-${dotKind}`) }, 'dot') : null
              ]
            },
            'avw'
          ),
          jsx('span', { className: 'hsw-mnode-label', children: n.label }, 'lbl'),
          edgeTotal > 0 ? jsx('span', { className: 'hsw-mono hsw-dim hsw-mflow-cnt', children: `⇄${edgeTotal}` }, 'ec') : null
        ]
      },
      n.id
    )
  }

  if (isNarrow) {
    return jsxs('div', {
      className: 'hsw-graph-stage hsw-mentions-stage hsw-mentions-compact',
      children: [
        jsxs(
          'div',
          {
            className: 'hsw-mflow-scroll',
            children: [
              authorityNodes.length
                ? jsxs(
                    'div',
                    {
                      className: 'hsw-mflow-tier',
                      children: [
                        jsx('span', { className: 'hsw-mflow-tier-lbl', children: t('graph.primary') }, 'lbl'),
                        jsx(
                          'div',
                          {
                            className: 'hsw-mflow-row',
                            children: authorityNodes.map(an => renderFlowPill(an, { isAuthority: true }))
                          },
                          'row'
                        )
                      ]
                    },
                    'auth-tier'
                  )
                : null,
              authorityNodes.length
                ? jsx('div', { className: 'hsw-mflow-arrow', 'aria-hidden': 'true', children: '↓' }, 'arr-1')
                : null,
              jsxs(
                'div',
                {
                  className: 'hsw-mflow-tier',
                  children: [
                    jsx('span', { className: 'hsw-mflow-tier-lbl', children: t('graph.coordinator') }, 'lbl'),
                    jsx(
                      'div',
                      {
                        className: 'hsw-mflow-row',
                        children: renderFlowPill(
                          { ...graph.center, replayState: replay.centerState, replayRetired: false, replayQueued: false },
                          { isCenter: true }
                        )
                      },
                      'row'
                    )
                  ]
                },
                'center-tier'
              ),
              clusterGroups.length
                ? jsx('div', { className: 'hsw-mflow-arrow', 'aria-hidden': 'true', children: '↓' }, 'arr-2')
                : null,
              jsxs(
                'div',
                {
                  className: 'hsw-mflow-lanes',
                  children: clusterGroups.map(grp =>
                    jsxs(
                      'div',
                      {
                        className: cn('hsw-mflow-lane', selectedClusterId === grp.id && 'is-selected'),
                        children: [
                          jsx(
                            'button',
                            {
                              type: 'button',
                              className: 'hsw-mflow-lane-head',
                              onClick: () => grp.cluster && onSelectCluster && onSelectCluster(grp.cluster),
                              children: grp.title
                            },
                            'head'
                          ),
                          jsx(
                            'div',
                            {
                              className: 'hsw-mflow-lane-nodes',
                              children: grp.members.map(n => renderFlowPill(n))
                            },
                            'nodes'
                          )
                        ]
                      },
                      grp.id
                    )
                  )
                },
                'lanes'
              )
            ]
          },
          'flow-scroll'
        ),
        calloutNode
      ]
    })
  }

  return jsxs('div', {
    className: 'hsw-graph-stage hsw-mentions-stage',
    children: [
      jsxs(
        'svg',
        {
          className: 'hsw-mentions-svg',
          viewBox: svgViewBox,
          preserveAspectRatio: 'xMidYMid meet',
          role: 'img',
          'aria-label': t('graph.mentions'),
          children: [
            jsx(MentionsSvgDefs, {}, 'defs'),
            ...ringGuides.map((g, gi) =>
              jsx('ellipse', { cx: stageCx, cy: ringCy, rx: g.rx, ry: g.ry, className: 'hsw-mentions-ring' }, `ring-${gi}`)
            ),
            ...depEdgePaths.map(dp =>
              jsx(
                'path',
                {
                  d: dp.d,
                  className: cn('hsw-dep-edge', dp.dimmed && 'is-dimmed'),
                  markerEnd: 'url(#hsw-arr-dep)'
                },
                dp.key
              )
            ),
            ...edgePaths.map(ep =>
              jsx(
                'path',
                {
                  d: ep.d,
                  className: cn(
                    'hsw-edge',
                    `is-${ep.tone}`,
                    ep.isHot && 'is-hot',
                    ep.dimmed && 'is-dimmed'
                  ),
                  markerEnd: `url(#hsw-arr-${ep.isHot ? 'hot' : ep.tone})`
                },
                ep.key
              )
            ),
            ...edgePaths.map(ep => {
              if (ep.count <= 1 || ep.dimmed) return null
              return jsxs(
                'g',
                {
                  className: cn('hsw-edge-badge', ep.isHot && 'is-hot'),
                  transform: `translate(${ep.midX.toFixed(1)}, ${ep.midY.toFixed(1)})`,
                  children: [
                    jsx(
                      'rect',
                      {
                        x: -11,
                        y: -7,
                        width: 22,
                        height: 14,
                        rx: 7,
                        className: 'hsw-edge-badge-bg'
                      },
                      'bg'
                    ),
                    jsx(
                      'text',
                      {
                        x: 0,
                        y: 3,
                        textAnchor: 'middle',
                        className: 'hsw-edge-badge-txt',
                        children: `×${ep.count}`
                      },
                      'txt'
                    )
                  ]
                },
                `cnt-${ep.key}`
              )
            }),
            jsx(
              'foreignObject',
              {
                x: stageCx - 61,
                y: ringCy - 30,
                width: 122,
                height: 60,
                className: 'hsw-hex-fo',
                children: jsxs('button', {
                  type: 'button',
                  className: cn(
                    'hsw-mnode is-center',
                    activeEvent && (activeEvent.from_id === graph.center.id || activeTargets.has(graph.center.id)) && 'is-hot'
                  ),
                  disabled: !graph.center.session,
                  onMouseEnter: () => onHoverNode && onHoverNode(graph.center.id),
                  onMouseLeave: () => onHoverNode && onHoverNode(null),
                  onClick: () => graph.center.session && onSelectMember && onSelectMember(graph.center.session),
                  children: [
                    jsx(
                      RoleAvatar,
                      {
                        role: graph.center.avatar_role || 'coordinator',
                        memberName: graph.center.label || '',
                        size: 32,
                        retired: replay.centerState === 'retired' || graph.center.state === 'retired',
                        state: replay.centerState || graph.center.state || '',
                        seed: graph.center.session || graph.center.id || 'coordinator'
                      },
                      'av'
                    ),
                    jsx('span', { className: 'hsw-mnode-label', children: graph.center.label || t('graph.coordinator') }, 'lbl')
                  ]
                })
              },
              'center-node'
            ),
            ...allRenderNodes.map(n => {
              const p = nodePos.get(n.id)
              if (!p) return null
              const isHot = activeEvent && (activeEvent.from_id === n.id || activeTargets.has(n.id))
              const dotKind = nodeDotKind(n.replayState, n.replayRetired, n.waiting_on)
              const wakeCount = Number(n.wake_count) || 0
              const isDimmed = Boolean(selectedMemberSet && !p.isAuthority && !selectedMemberSet.has(n.id) && !isHot)
              const statusTxt = n.waiting_on
                ? t('overview.waitingOn', n.waiting_on)
                : stateWord(t, { state: n.replayState, display_state: n.replayState })
              const wakeTxt = wakeCount > 1 ? ` · ${t('members.wakeCount', wakeCount)}` : ''
              const foW = isDenseRing && !p.isAuthority ? 94 : 110
              const foH = isDenseRing && !p.isAuthority ? 40 : 48
              return jsx(
                'foreignObject',
                {
                  x: p.x - foW / 2,
                  y: p.y - foH / 2,
                  width: foW,
                  height: foH,
                  className: 'hsw-hex-fo',
                  children: jsxs('button', {
                    type: 'button',
                    className: cn(
                      'hsw-mnode',
                      isDenseRing && !p.isAuthority && 'is-dense',
                      p.isAuthority && 'is-authority',
                      n.replayRetired && 'is-retired',
                      n.replayQueued && 'is-queued',
                      dotKind === 'working' && 'is-working',
                      isHot && 'is-hot',
                      isDimmed && 'is-dimmed'
                    ),
                    disabled: !n.session,
                    title: `@${n.label} · ${n.role_profile || n.avatar_role} · ${statusTxt}${wakeTxt}`,
                    onMouseEnter: () => onHoverNode && onHoverNode(n.id),
                    onMouseLeave: () => onHoverNode && onHoverNode(null),
                    onClick: () => n.session && onSelectMember && onSelectMember(n.session),
                    children: [
                      jsxs(
                        'span',
                        {
                          className: 'hsw-hex-av-wrap',
                          children: [
                            jsx(
                              RoleAvatar,
                              {
                                role: n.avatar_role,
                                memberName: n.label || '',
                                size: 32,
                                retired: n.replayRetired,
                                state: n.replayState || n.state || '',
                                seed: n.session || n.id || n.label
                              },
                              'av'
                            ),
                            jsx('span', { className: cn('hsw-hex-dot', `is-${dotKind}`) }, 'dot')
                          ]
                        },
                        'avw'
                      ),
                      jsx('span', { className: 'hsw-mnode-label', children: n.label }, 'lbl')
                    ]
                  })
                },
                n.id
              )
            })
          ]
        },
        'svg'
      ),
      calloutNode
    ]
  })
})

function ScrubberTrack({ events, cursor, onScrub }) {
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

  return jsxs('div', {
    ref: trackRef,
    role: 'slider',
    tabIndex: count > 1 ? 0 : -1,
    className: cn('hsw-scrubber-track', count <= 1 && 'is-disabled'),
    'aria-label': 'Timeline position',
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
        const left = `clamp(3px, ${tickPct.toFixed(3)}%, calc(100% - 3px))`
        return jsx('span', { className: 'hsw-scrubber-tick', style: { left } }, `tk-${ev.seq}`)
      }),
      jsx(
        'div',
        {
          className: 'hsw-scrubber-thumb-pos',
          style: { left: `clamp(5px, ${pct.toFixed(3)}%, calc(100% - 5px))`, transform: 'translate3d(0, 0, 0)' },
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
  const model = useMemo(() => buildTimelineModel(graph, state, replay, criticalOnly, t), [graph, state, replay, criticalOnly, t])
  const { lanes, minTs, totalSpan, hasAnyCritical } = model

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
          children: lanes.map(ln => {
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
                              jsx('span', { className: 'hsw-tl-name', children: `@${ln.label}` }, 'nm'),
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
      )
    ]
  })
})

const FlamegraphCanvas = memo(function FlamegraphCanvas({
  flameData,
  state,
  criticalOnly = false,
  onSelectMember,
  t
}) {
  const rows = useMemo(() => {
    const rawSpans = flameData && Array.isArray(flameData.spans) ? flameData.spans : null
    if (rawSpans && rawSpans.length) {
      return rawSpans.map((sp, idx) => ({
        key: String(sp.span_id || sp.id || sp.session || idx),
        session: String(sp.session || sp.member_session || ''),
        label: String(sp.label || sp.member || sp.name || sp.role || `span-${idx + 1}`),
        tokens: Number(sp.tokens || sp.total_tokens || 0) || 0,
        latencyMs: Number(sp.dur_ms || sp.latency_ms || sp.duration_ms || 0) || 0,
        critical: Boolean(sp.is_critical_path || sp.critical || sp.on_critical_path)
      }))
    }
    const members = (state && Array.isArray(state.members) ? state.members : []).filter(Boolean)
    const maxTok = Math.max(1, ...members.map(m => Number((m.telemetry && (m.telemetry.tokens || m.telemetry.proc)) || 0) || 0))
    return members.map((m, idx) => {
      const tok = Number((m.telemetry && (m.telemetry.tokens || m.telemetry.proc)) || 0) || 0
      const calls = Number((m.telemetry && (m.telemetry.tool_calls || m.telemetry.calls)) || 0) || 0
      return {
        key: String(m.session || idx),
        session: String(m.session || ''),
        label: String(m.name || m.role || `agent-${idx + 1}`),
        tokens: tok,
        latencyMs: Number((m.telemetry && m.telemetry.duration_ms) || calls * 420) || 0,
        critical: tok >= maxTok * 0.55 || Boolean(m.is_coordinator)
      }
    })
  }, [flameData, state])

  const shown = useMemo(
    () => (criticalOnly ? rows.filter(r => r.critical) : rows).slice().sort((a, b) => (b.tokens + b.latencyMs) - (a.tokens + a.latencyMs)),
    [rows, criticalOnly]
  )
  const maxWeight = Math.max(1, ...shown.map(r => Math.max(r.tokens, r.latencyMs, 1)))

  if (!shown.length) {
    return jsx('div', { className: 'hsw-flame-empty hsw-dim', children: t('v20.flameEmpty') })
  }

  return jsx('div', {
    className: 'hsw-flame-wrap',
    role: 'list',
    'aria-label': t('v20.flamegraph'),
    children: shown.map(row => {
      const pct = Math.max(6, Math.min(100, Math.round((Math.max(row.tokens, row.latencyMs) / maxWeight) * 100)))
      const latSec = row.latencyMs >= 1000 ? `${(row.latencyMs / 1000).toFixed(1)}s` : `${Math.round(row.latencyMs)}ms`
      return jsxs(
        'button',
        {
          type: 'button',
          role: 'listitem',
          className: cn('hsw-flame-row', row.critical && 'is-critical'),
          onClick: () => row.session && typeof onSelectMember === 'function' && onSelectMember(row.session),
          children: [
            jsxs(
              'div',
              {
                className: 'hsw-flame-meta',
                children: [
                  jsx('span', { className: 'hsw-flame-name hsw-ellipsis', children: row.label }, 'nm'),
                  row.critical ? jsx('span', { className: 'hsw-flame-crit-tag', children: t('v20.criticalTag') }, 'cr') : null,
                  jsx(
                    'span',
                    {
                      className: 'hsw-flame-nums hsw-mono hsw-tabular',
                      children: `${t('panel.tokensCompact', num(row.tokens))} · ${latSec}`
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
                children: jsx('div', { className: 'hsw-flame-fill', style: { width: `${pct}%` } }, 'fill')
              },
              'trk'
            )
          ]
        },
        row.key
      )
    })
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
  const [forkOpen, setForkOpen] = useState(false)
  const [forkNote, setForkNote] = useState('')
  const [forkBusy, setForkBusy] = useState(false)
  const [forkStatus, setForkStatus] = useState('')
  const [flameData, setFlameData] = useState(null)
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
      return undefined
    }
    let alive = true
    const qs = new URLSearchParams()
    if (viewer) qs.set('viewer', viewer)
    if (scopeId) qs.set('scope_id', scopeId)
    qs.set('seq', String(activeReplaySeq))
    ctx
      .rest(`/replay?${qs.toString()}`)
      .then(res => {
        if (alive && res && typeof res === 'object') setReplaySnap(res)
      })
      .catch(() => {
        if (alive) setReplaySnap(null)
      })
    return () => {
      alive = false
    }
  }, [isLive, activeReplaySeq, ctx, viewer, scopeId])

  useEffect(() => {
    if (mode !== 'flamegraph' || !ctx || typeof ctx.rest !== 'function') return undefined
    let alive = true
    const qs = new URLSearchParams()
    if (viewer) qs.set('viewer', viewer)
    if (scopeId) qs.set('scope_id', scopeId)
    ctx
      .rest(`/flamegraph?${qs.toString()}`)
      .then(res => {
        if (alive && res && typeof res === 'object') setFlameData(res)
      })
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [mode, ctx, viewer, scopeId])

  const handleForkFromSeq = async e => {
    if (e) e.preventDefault()
    if (!activeReplaySeq || !ctx || typeof ctx.rest !== 'function' || forkBusy) return
    setForkBusy(true)
    setForkStatus('')
    try {
      const res = await ctx.rest('/fork', {
        method: 'POST',
        body: {
          viewer,
          scope_id: scopeId,
          at_seq: activeReplaySeq,
          steer_note: forkNote.trim()
        }
      })
      setForkOpen(false)
      setForkNote('')
      setForkStatus(
        res && res.fork_scope_id
          ? t('v20.forkCreated', String(res.fork_scope_id))
          : t('v20.forkSuccess', activeReplaySeq)
      )
      if (typeof onMutate === 'function') onMutate()
    } catch {
      setForkStatus(t('v20.actionFailed'))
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
            jsx(ScrubberTrack, { events, cursor: effCursor, onScrub: scrubTo }, 'track'),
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
      !isLive && (forkOpen || forkStatus || replaySnap)
        ? jsxs(
            'div',
            {
              className: 'hsw-replay-strip',
              children: [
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
                forkStatus ? jsx('span', { className: 'hsw-dim', children: forkStatus }, 'fs') : null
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
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-graph-pill',
                      onClick: () => setPacing(p => (p === 'even' ? 'realtime' : 'even')),
                      children: t(pacing === 'even' ? 'graph.evenPacing' : 'graph.realTime')
                    },
                    'pace'
                  ),
                  jsx(
                    'button',
                    {
                      type: 'button',
                      className: 'hsw-graph-pill hsw-mono',
                      onClick: () => setSpeed(s => (s === 1 ? 2 : s === 2 ? 4 : 1)),
                      children: `${speed}x`
                    },
                    'spd'
                  )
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


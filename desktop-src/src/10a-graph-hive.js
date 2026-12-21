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
  const tools = tel.tool_calls !== undefined && tel.tool_calls !== null ? Number(tel.tool_calls) || 0 : Number(tel.calls) || 0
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
  const hiddenClusterCount = Math.max(0, nonEmptyClusters.length - clusters.length)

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
  const centerTone = clusterTone(replay.centerState)
  const rawCenterSt = String(replay.centerState || (graph.center && graph.center.state) || '').toLowerCase()
  const scopeClosed =
    centerTone === 'done' ||
    centerTone === 'cancelled' ||
    rawCenterSt === 'closed' ||
    rawCenterSt === 'retired' ||
    rawCenterSt === 'done' ||
    rawCenterSt === 'cancelled' ||
    rawCenterSt === 'canceled' ||
    Boolean(graph.status && graph.status.closed)
  const allowActivePost = Boolean(activeEvent) && (!isLive || !scopeClosed)
  const pulseCenter =
    allowActivePost && (activeEvent.from_id === graph.center.id || activeTargets.has(graph.center.id))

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
                allowActivePost &&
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
                            const isHot = allowActivePost && (activeEvent.from_id === n.id || activeTargets.has(n.id))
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
        ),
        hiddenClusterCount > 0
          ? jsx(
              'div',
              {
                className: 'hsw-more-bar hsw-dim hsw-mono',
                'data-hive-overflow': String(hiddenClusterCount),
                children: `+${hiddenClusterCount} more teams`
              },
              'cl-overflow'
            )
          : null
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
                allowActivePost &&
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
                allowActivePost &&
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
                                      allowActivePost && (activeEvent.from_id === n.id || activeTargets.has(n.id))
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
      ),
      hiddenClusterCount > 0
        ? jsx(
            'div',
            {
              className: 'hsw-more-bar hsw-dim hsw-mono',
              'data-hive-overflow': String(hiddenClusterCount),
              children: `+${hiddenClusterCount} more teams`
            },
            'cl-overflow'
          )
        : null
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

  const { nodePos, placedNodes, ringTotalCount, authorityNodes, ringGuides, stageW, stageH, stageCx, ringCy, isDenseRing } = useMemo(() => {
    const pos = new Map()
    const auth = replay.nodes.filter(
      n => n.id !== graph.center.id && (n.is_authority || n.cluster_id === '__authority__')
    )
    const hasAuth = auth.length > 0
    const clusterOrder = new Map(graph.clusters.map((c, idx) => [c.id, idx]))
    const allRingNodes = replay.nodes
      .filter(n => n.id !== graph.center.id && !n.is_authority && n.cluster_id !== '__authority__')
      .slice()
      .sort((a, b) => {
        const ca = clusterOrder.get(a.cluster_id) ?? 99
        const cb = clusterOrder.get(b.cluster_id) ?? 99
        if (ca !== cb) return ca - cb
        return (a.started_ts || 0) - (b.started_ts || 0)
      })
    const ringNodes = allRingNodes.slice(0, 36)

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
      ringTotalCount: allRingNodes.length,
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
                      jsx('span', { className: 'hsw-mnode-label', children: jsx('bdi', { dir: 'ltr', children: n.label }) }, 'lbl')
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
      ringTotalCount > placedNodes.length
        ? jsx(
            'div',
            {
              className: 'hsw-more-bar hsw-dim hsw-mono',
              'data-mentions-overflow': String(ringTotalCount - placedNodes.length),
              children: `Top ${placedNodes.length} of ${ringTotalCount} agents by message volume`
            },
            'm-overflow'
          )
        : null,
      calloutNode
    ]
  })
})


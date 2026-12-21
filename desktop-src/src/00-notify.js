// ── root-level swarm notifications (UX-07) ────────────────────────────────
//
// Notifications used to live inside the composer surface: one `prevRef` + one `lastKeyRef` per
// mounted pane. That broke in three ordinary cases — the panel collapsed in a chat that then
// switched scope, two swarms live at once (one pane's `lastKey` swallowed the other's transition),
// and a transition that landed while a surface was unmounted (nothing observed it).
//
// Observation now happens at the plugin root, keyed on `(root_swarm_id, transition, seq)`:
//   * every surface (and every WS `patch`) feeds `observeRootSwarmState`, which keeps ONE snapshot
//     per root swarm, so a second swarm never overwrites the first;
//   * emission is deduped on the composite key in a bounded LRU set, so the same transition at the
//     same board seq can never fire twice — no matter how many panes, remounts or scope switches;
//   * a lifecycle event can `flushRootSwarmNotifications` to emit a transition the user still needs
//     to see (e.g. needs_you detected while the band was collapsed);
//   * first sighting of a root swarm never notifies (a cold mount must not announce history).

const NOTIFY_KEY_CAP = 400
const NOTIFY_ROOT_CAP = 24

/** transition key → seen (bounded LRU; insertion order is the eviction order). */
const notifySeenKeys = new Set()
const notifySeenOrder = []
/** root_swarm_id → last derived snapshot. */
const notifyRootSnapshots = new Map()

const NOTIFY_TRANSITIONS = {
  closed: 'closed',
  converged: 'converged',
  needs_you: 'needs_you',
  budget_freeze: 'budget_freeze',
  paused: 'paused',
  epoch: 'epoch'
}

/** Root swarm id of a state payload (falls back to the active scope, then the room label). */
function resolveNotifyRootId(data) {
  if (!data || typeof data !== 'object') return ''
  const rs = data.root_swarm || data.swarm || {}
  const scope = data.active_scope && typeof data.active_scope === 'object' ? data.active_scope : {}
  const id = rs.id || rs.root_swarm_id || rs.scope_id || scope.root_swarm_id || data.root_swarm_id || scope.scope_id || rs.short
  return String(id || '').trim()
}

/** `(root, transition, seq)` — the identity that makes a notification fire exactly once. */
export const rootNotificationKey = (rootId, transition, seq) =>
  `${rootId || 'root'}|${transition}|${Number(seq) || 0}`

function markRootNotificationSeen(key) {
  if (notifySeenKeys.has(key)) return false
  notifySeenKeys.add(key)
  notifySeenOrder.push(key)
  while (notifySeenOrder.length > NOTIFY_KEY_CAP) {
    const oldest = notifySeenOrder.shift()
    if (oldest !== undefined) notifySeenKeys.delete(oldest)
  }
  return true
}

/** Bounded, order-stable snapshot of everything a transition can be derived from. */
export function deriveNotifySnapshot(data) {
  if (!data || typeof data !== 'object' || data.ok !== true) return null
  const status = data.status || {}
  const awaiting = data.awaiting || {}
  const overview = data.overview || {}
  const camp = data.campaign && typeof data.campaign === 'object' ? data.campaign : null
  const prefs = data.ui_prefs && typeof data.ui_prefs === 'object' ? data.ui_prefs : {}
  const prog = overview.summary_progress || {}
  const activeScope = data.active_scope && typeof data.active_scope === 'object' ? data.active_scope : {}
  const budgetSummary =
    (activeScope.budget_summary && typeof activeScope.budget_summary === 'object' && activeScope.budget_summary) ||
    (status.budget_summary && typeof status.budget_summary === 'object' && status.budget_summary) ||
    null
  const budgetSt = String(
    (budgetSummary && budgetSummary.status) ||
      (camp && camp.budget_status && camp.budget_status.status) ||
      ''
  ).toLowerCase()
  const closed = Boolean(status.closed)
  const campState = camp ? String(camp.state || '').toLowerCase() : ''
  const statusPaused = Boolean(
    status.suspended ||
      status.budget_frozen ||
      String(status.run_status || '').toLowerCase() === 'paused' ||
      (activeScope.loop_spec && activeScope.loop_spec.suspended) ||
      (budgetSummary && budgetSummary.frozen)
  )
  const isBudgetFrozen = budgetSt === 'freeze_100' || Boolean(status.budget_frozen || (budgetSummary && budgetSummary.frozen))
  const isPaused = !closed && (campState === 'paused' || statusPaused)
  return {
    budgetSt,
    campState,
    closed,
    done: Number(prog.done_only ?? prog.done) || 0,
    epoch: camp ? Number(camp.current_epoch) || 0 : 0,
    isBudgetFrozen,
    isPaused,
    needsYou: !closed && Boolean(awaiting.needs_you ?? overview.needs_you),
    notifyAllowed: prefs.notify_on_complete !== false,
    seq: Number(data.board_head_seq ?? data.head_seq ?? 0) || 0,
    title: String((data.root_swarm && data.root_swarm.title) || overview.goal_title || 'Hermes Swarm'),
    total: Number(prog.total) || 0
  }
}

const notifyMessage = (t, snapshot, transition) => {
  const label = (key, fallback, ...args) => {
    if (typeof t !== 'function') return fallback
    const out = t(key, ...args)
    return typeof out === 'string' && out && out !== key ? out : fallback
  }
  if (transition === NOTIFY_TRANSITIONS.closed) {
    return label('campaign.notifyComplete', `Swarm completed (${snapshot.done}/${snapshot.total} tasks).`, snapshot.done, snapshot.total)
  }
  if (transition === NOTIFY_TRANSITIONS.converged) {
    return label('campaign.notifyConverged', `Campaign converged at Epoch E${snapshot.epoch}.`, snapshot.epoch)
  }
  if (transition === NOTIFY_TRANSITIONS.needs_you) return label('campaign.notifyNeedsYou', 'Swarm needs your decision.')
  if (transition === NOTIFY_TRANSITIONS.budget_freeze) {
    return label('campaign.notifyBudgetFreeze', 'Swarm paused at budget limit — primary tools remain unlocked.')
  }
  if (transition === NOTIFY_TRANSITIONS.paused) return label('campaign.notifyUserPause', 'Swarm paused by user.')
  return ''
}

/** Transitions that became true between two snapshots of the SAME root swarm. */
export function deriveRootSwarmTransitions(prev, next) {
  if (!next) return []
  const seq = next.seq
  const out = []
  if (!prev) return out
  const prevFrozen = prev.isBudgetFrozen ?? prev.budgetSt === 'freeze_100'
  const nextFrozen = next.isBudgetFrozen ?? next.budgetSt === 'freeze_100'
  const prevPaused = prev.isPaused ?? prev.campState === 'paused'
  const nextPaused = next.isPaused ?? next.campState === 'paused'
  if (!prev.closed && next.closed) out.push({ transition: NOTIFY_TRANSITIONS.closed, seq })
  else if (prev.campState !== next.campState && (next.campState === 'converged' || next.campState === 'completed')) {
    out.push({ transition: NOTIFY_TRANSITIONS.converged, seq })
  } else if (!prev.needsYou && next.needsYou) out.push({ transition: NOTIFY_TRANSITIONS.needs_you, seq })
  else if (!prevFrozen && nextFrozen) {
    out.push({ transition: NOTIFY_TRANSITIONS.budget_freeze, seq })
  } else if (!prevPaused && nextPaused) {
    out.push({ transition: NOTIFY_TRANSITIONS.paused, seq })
  } else if (next.epoch > prev.epoch && prev.epoch > 0) {
    out.push({ transition: NOTIFY_TRANSITIONS.epoch, seq, fromEpoch: prev.epoch })
  }
  return out
}

/** Transitions still true for this snapshot — what a lifecycle flush should make sure was emitted. */
function activeRootSwarmTransitions(snapshot) {
  if (!snapshot) return []
  const out = []
  if (snapshot.closed) out.push({ transition: NOTIFY_TRANSITIONS.closed, seq: snapshot.seq })
  if (!snapshot.closed && snapshot.campState === 'converged') out.push({ transition: NOTIFY_TRANSITIONS.converged, seq: snapshot.seq })
  if (snapshot.needsYou) out.push({ transition: NOTIFY_TRANSITIONS.needs_you, seq: snapshot.seq })
  const isFrozen = snapshot.isBudgetFrozen ?? snapshot.budgetSt === 'freeze_100'
  const isPaused = snapshot.isPaused ?? snapshot.campState === 'paused'
  if (isFrozen) {
    out.push({ transition: NOTIFY_TRANSITIONS.budget_freeze, seq: snapshot.seq })
  } else if (isPaused) {
    out.push({ transition: NOTIFY_TRANSITIONS.paused, seq: snapshot.seq })
  }
  return out
}

function emitRootSwarmTransition(rootId, entry, snapshot, hooks) {
  if (!snapshot) return null
  const key = rootNotificationKey(rootId, entry.transition, entry.seq)
  if (!markRootNotificationSeen(key)) return null
  const api = hooks || {}
  // A round advancing is ambient progress, not an interruption: it stays a pet line, never an OS
  // notification. needs_you ignores the user's "notify on completion" preference — it is a block.
  const petOnly = entry.transition === NOTIFY_TRANSITIONS.epoch
  const allowed = !petOnly && (snapshot.notifyAllowed !== false || entry.transition === NOTIFY_TRANSITIONS.needs_you)
  const text = petOnly
    ? typeof api.t === 'function'
      ? api.t('campaign.petEpoch', entry.fromEpoch || 0, snapshot.epoch)
      : `Epoch E${entry.fromEpoch || 0} verified — advancing to E${snapshot.epoch}!`
    : notifyMessage(api.t, snapshot, entry.transition)
  try {
    if (allowed && typeof api.emitNotify === 'function' && text) {
      api.emitNotify({ body: text, title: snapshot.title })
    }
    if (typeof api.emitPet === 'function' && text) api.emitPet(text)
  } catch {
    /* host delivery is best-effort — never let a notification break the cockpit */
  }
  return { body: text, root: rootId, seq: entry.seq, transition: entry.transition }
}

/**
 * Feed one state payload into the root observer. Returns the transitions emitted for THIS payload
 * (empty on a first sighting or when another pane already emitted them).
 */
export function observeRootSwarmState(data, hooks) {
  const snapshot = deriveNotifySnapshot(data)
  if (!snapshot) return []
  const rootId = resolveNotifyRootId(data) || 'root'
  const prev = notifyRootSnapshots.get(rootId)
  notifyRootSnapshots.set(rootId, snapshot)
  while (notifyRootSnapshots.size > NOTIFY_ROOT_CAP) {
    const oldest = notifyRootSnapshots.keys().next().value
    if (oldest === undefined || oldest === rootId) break
    notifyRootSnapshots.delete(oldest)
  }
  if (!prev) return []
  const emitted = []
  for (const entry of deriveRootSwarmTransitions(prev, snapshot)) {
    const out = emitRootSwarmTransition(rootId, entry, snapshot, hooks)
    if (out) emitted.push(out)
  }
  return emitted
}

/**
 * Re-offer every currently-true transition for every known root swarm. A lifecycle event calls this
 * so a transition that no surface was mounted to observe still reaches the user exactly once.
 */
export function flushRootSwarmNotifications(hooks) {
  const emitted = []
  for (const [rootId, snapshot] of notifyRootSnapshots) {
    for (const entry of activeRootSwarmTransitions(snapshot)) {
      const out = emitRootSwarmTransition(rootId, entry, snapshot, hooks)
      if (out) emitted.push(out)
    }
  }
  return emitted
}

/** Test/teardown seam: forget keys and snapshots (a plugin reload starts clean). */
export function resetRootSwarmNotifications() {
  notifySeenKeys.clear()
  notifySeenOrder.length = 0
  notifyRootSnapshots.clear()
}

/** Bind `ctx` once at the plugin root so notifications work without a mounted surface. */
function makeRootSwarmNotifyHooks(ctx, t) {
  const notifyTitle = text => String(text || '').slice(0, 80)
  return {
    emitNotify: input => {
      const body = String((input && input.body) || '')
      if (!body) return
      try {
        if (ctx && ctx.os && typeof ctx.os.notify === 'function') {
          ctx.os.notify({ body, title: notifyTitle(input && input.title) })
        }
      } catch {
        /* native notifications are best-effort */
      }
    },
    emitPet: text => {
      try {
        if (ctx && ctx.pet && typeof ctx.pet.say === 'function') ctx.pet.say(String(text || ''))
      } catch {
        /* the pet is optional */
      }
    },
    t: typeof t === 'function' ? t : undefined
  }
}

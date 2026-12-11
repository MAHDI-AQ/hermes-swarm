# Architecture 07 — Capacity, Decode Profiles and Residency

> **Scope:** `packages/plugin/_bus/capacity.py` (plan V25.8). This is a logical
> admission policy. The inference engine owns sessions, KV caches, decode slots,
> memory residency and context paging; the plugin never allocates memory,
> evicts KV cache, truncates context or switches the engine.

---

## 1. Ownership boundary

| Concern | Owner |
|---|---|
| Session execution, KV cache, decode scheduling, restore from host memory | inference engine / host |
| Parallel decode count, per-agent context ceiling, TPS class | engine profile, reported to the plugin |
| Logical active-session admission, reservations, queue, leases | plugin (`capacity.py`) |
| Requesting a profile switch (drain + hysteresis) | plugin requests, host executes |
| Actually parking/unparking a session's memory | host; plugin only records the logical transition |

`park()` and `unpark()` are **logical** state transitions. The integration wave
turns them into host calls; nothing in this module touches memory or models.

---

## 2. Capacity profile

`CapacityConfig` is **read from the host** at runtime. The plugin ships no capacity
numbers for a particular deployment: a host that reports nothing leaves the profile
**unconfigured** — `active_sessions = 0` (no admission ceiling), `decode_slots = 0`
(no decode width asserted) and `context_limit = 0` (no context routing).

| Field | Source | Meaning |
|---|---|---|
| `profile` | host | engine profile label currently served (e.g. `depth`, `breadth`) |
| `active_sessions` | host | logical admission ceiling the host can keep resident |
| `decode_slots` | host | sessions decoding in parallel (a latency property) |
| `context_limit` | host | per-agent context supported by the current profile |
| `tps_class` | host | latency/throughput class label reported by the host |
| `max_parked` | host or config | parked-session bound; `0` = unbounded |
| `restore_latency_s` | host | host restore cost, informational |
| `profile_switch_min_interval_s` | config | hysteresis window |
| `degraded_latency_factor` | config | latency multiplier above `decode_slots` |

Profiles are **shapes**, not fixed sizes. A host may advertise any number of them;
the plugin only needs the reported fields:

| Profile shape | Decode slots | Context | TPS class | Best for |
|---|---|---|---|---|
| `depth` | `<decode_slots>` | `<context_limit>` | `<tps_class>` | long-context, interactive, verification |
| `breadth` | `<decode_slots>` | `<context_limit>` | `<tps_class>` | many short parallel tasks |

Active sessions above the host's `decode_slots` are legal on the same engine; they
are simply **degraded** because active sessions exceed decode slots. The plugin marks
`latency_class = "degraded"` and applies `degraded_latency_factor`; it does not
prevent them. Parked/restored sessions are host state, so their real bound and
restore cost come from `max_parked` and `restore_latency_s`.

---

## 3. Logical states

| State | Meaning | Holds an active slot |
|---|---|---|
| `active` | admitted and executing/ready | yes |
| `queued` | spawn request waiting for a slot or profile; **holds nothing** | no |
| `parked` | session the host may restore later | no |
| `retired` | session ended | no |

Parked sessions are unbounded by default (`max_parked = 0`); the plugin does not cap
their count. A parked session does not consume `active_sessions`.

---

## 4. Slot classes and reservations

Reservations are derived from the host-reported `active_sessions` (exact overrides are
available) and always fit inside it; an unconfigured ceiling (`active_sessions = 0`)
reserves nothing and every class may run.

| Class | Reserve | Preemptible |
|---|---|---|
| `control` | `max(2, ceil(15%))` | never |
| `verify` | `max(1, ceil(10%))` | never |
| `lead` | `max(1, ceil(12.5%))` | only by control, at a safe point |
| `worker` | elastic | at a safe point |
| `helper` | elastic, lowest | immediately |

Workers and helpers may borrow a free reserved slot when the reserving class has
no active lease or queued request. When that class has demand again it parks the
borrower and takes the slot — the session is never killed. Control may also page
an idle lead; verification and control leases are never parked by another class.

A lease starts at a safe point. The runtime clears it while a turn executes:
`safe_point = False` blocks worker/lead preemption until the turn ends.

---

## 5. Queue and aging

* `spawn()` never reserves or holds a slot while waiting. It returns
  `status="queued"` with a **1-based position**.
* Promotion order is `class floor + caller hint ±500 + aging (1_000/s, capped at
  90_000)`. The class gap is 100_000, so aging can reorder within a class but can
  never let a worker overtake a lead, a lead a verifier, or a verifier control.
* `pump()` promotes queued requests after a release, retire, lease expiry, park,
  profile switch, or deadlock resolution.
* No role, task, member or parked-session count is capped. More role definitions
  than `active_sessions` queue the surplus rather than rejecting it.

`_enqueue_or_reject` returns `capacity_full` only when the caller passes
`queue=False` or `max_queue` is configured and reached. Helpers with no slot
return `fallback` ("do it yourself") instead of occupying the queue.

---

## 6. Context routing (depth vs breadth)

`SpawnRequest.context_budget` is the tokens the task needs (0 = unspecified).
Context is **never truncated**.

| Budget | Routes to |
|---|---|
| ≤ current `context_limit` | current profile |
| within another advertised profile's `context_limit` | that profile (requested, host executes) |
| above every advertised `context_limit` | no profile → typed `fallback` ("split the task") |

When the current profile cannot hold the budget, the request is **queued** with
`reason="profile_context_wait"` and `detail.required_profile` naming a wider
profile the host reports. The plugin never switches the engine itself.
`recommended_profile()` is advisory: interactive control/verify and long context
prefer the wide profile; small batch work may use the narrow one. A preference
never queues an otherwise-admissible control/verify request.

---

## 7. Profile switching: drain, safe point, hysteresis

`request_profile_switch(name)` starts a drain:

1. New admissions queue with `reason="profile_drain"`; existing sessions finish or
   park.
2. `commit_profile_switch()` refuses while any active session remains
   (`status="draining"`, `reason="active_sessions_remain"`, `remaining`, `unsafe`).
3. With zero active sessions it applies the profile's `decode_slots`,
   `context_limit` and `tps_class`, clears the drain and promotes queued requests
   that now fit (`status="switched"`).
4. After a successful switch, another request inside
   `profile_switch_min_interval_s` returns `noop` / `hysteresis` with
   `retry_after_s`.

There is **no mid-flight switch**. `cancel_profile_switch()` abandons a pending
drain and resumes promotion.

---

## 8. Leases and crash recovery

`Lease` records holder, slot, class, grant time, heartbeat and TTL. `heartbeat()`
extends it; `expire_leases()` parks holders whose lease lapsed (crash/restart),
keeps the session known, and pumps the queue. `retire()`/`cancel()` release the
slot immediately and end the session.

---

## 9. Wait-for graph and deadlock

`add_wait(waiter, blocker)` records a dependency; `detect_deadlock()` returns:

* `{"kind": "cycle", "cycle": [...]}` for a wait-for cycle, or
* `{"kind": "control_wait", ...}` when a control/verify/lead request has waited
  past `control_wait_threshold_s` and nothing is safely parkable.

`resolve_deadlock()` parks helpers first (immediate). If the cycle has no helper,
it parks workers at a safe point. If nothing is safely parkable it returns the
typed `capacity_deadlock` with `DEADLOCK_FALLBACK` — never a loop, never a false
success. `check_deadlock()` is the non-mutating probe.

---

## 10. Verification capacity

`request_verification()` acquires a verifier slot or returns
`verification_capacity_wait` with `VERIFICATION_FALLBACK`. It never returns
`granted` unless a real slot (or a parkable worker/helper) was obtained, so a
close can never claim a false `verified: true`. A pending profile drain also
returns `verification_capacity_wait`.

---

## 11. Result statuses

`granted`, `queued`, `capacity_full`, `capacity_deadlock`, `fallback`,
`verification_capacity_wait`, `parked`, `released`, `retired`, `resolved`,
`draining`, `switched`, `noop`.

Every `CapacityResult` carries `agent_id`, `request_id`, `slot_class`, `state`,
`profile`, `context_budget`, `position`, `lease_id`, `waited_s`, `latency_class`,
`latency_factor`, `reason`, `fallback` and `detail`.

---

## 12. Board snapshot

`snapshot()` returns the plan's capacity object plus routing fields:

```text
profile, configured, decode_slots, context_limit, tps_class, restore_latency_s,
active, active_sessions, parked, queued, retired, total, max_parked,
latency_class, degraded_latency_factor,
used_by_class, queued_by_class, queued_by_context,
preemptions, unparks, leases_expired, deadlocks, leases,
reservations, draining, pending_profile, wait_p95, wait_samples
```

`queued_by_context` buckets are `"<=limit"`, `">limit"` and `"unspecified"`, where
`limit` is the host's `context_limit` (labels only, no engine numbers).

---

## 13. Invariants and evidence

* Control/verify/lead are never starved: their reservations are reclaimable from
  borrowers, and control may page idle leads. Filling all active slots with
  workers still lets all three act.
* A queued request holds no slot; `active_count` does not change while waiting.
* Context is never truncated; a too-large task is queued or told to split.
* `active > decode_slots` → `degraded`; speculative helpers are suppressed unless
  `essential=True`.
* Parked sessions are unbounded by default; `max_parked` produces
  `capacity_full` / `parked_full`.
* More role definitions than `active_sessions` → the surplus queues, zero rejects.
* All active slots filled with workers still admit control, lead and verify
  immediately by parking borrowers; a single class cannot monopolize capacity.

Tests: `packages/plugin/tests/test_v25_capacity.py` (profile matrices for the
`depth`/`breadth` shapes the host reports, active > decode degradation, context
routing, profile-switch drain/hysteresis, reservations, queue aging, leases,
park/unpark, oversubscription, deadlock, 200 roles, concurrency).
The governor is wired into `hive_spawn` as the integration wave lands; until a host reports a
profile it stays unconfigured and imposes no admission ceiling.

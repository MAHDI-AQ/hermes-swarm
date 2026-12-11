# Architecture 07 — Capacity, Decode Profiles and Residency

> **Scope:** `packages/plugin/_bus/capacity.py` (plan V25.8). This is a logical
> admission policy. The inference engine owns sessions, KV caches, decode slots,
> VRAM/RAM/NVMe residency and context paging; the plugin never allocates memory,
> evicts KV cache, truncates context or switches the engine.

---

## 1. Ownership boundary

| Concern | Owner |
|---|---|
| Session execution, KV cache, decode scheduling, restore from RAM/NVMe | inference engine / host |
| Parallel decode count, per-agent context ceiling, TPS class | engine profile, reported to the plugin |
| Logical active-session admission, reservations, queue, leases | plugin (`capacity.py`) |
| Requesting a profile switch (drain + hysteresis) | plugin requests, host executes |
| Actually parking/unparking a session's memory | host; plugin only records the logical transition |

`park()` and `unpark()` are **logical** state transitions. The integration wave
turns them into host calls; nothing in this module touches memory or models.

---

## 2. Capacity profile

`CapacityConfig` is normally read from the host:

| Field | Default | Meaning |
|---|---|---|
| `profile` | `depth` | engine profile currently served |
| `active_sessions` | 32 | logical admission ceiling |
| `decode_slots` | 16 | sessions decoding in parallel (latency property) |
| `context_limit` | 512_000 | per-agent context of the current profile |
| `tps_class` | `normal` | `normal` (depth) / `batch` (breadth) |
| `max_parked` | 0 | parked-session bound; `0` = unbounded |
| `restore_latency_s` | 2.0 | host restore cost, informational |
| `profile_switch_min_interval_s` | 30.0 | hysteresis window |
| `degraded_latency_factor` | 2.0 | latency multiplier above `decode_slots` |

Two engine profiles are known:

| Profile | Decode slots | Context | TPS class |
|---|---|---|---|
| `depth` | 16 | 512k | `normal` |
| `breadth` | 32 | 200k | `batch` (20–30 TPS) |

48/64 active sessions are legal on the same engine; they are simply **degraded**
because active sessions exceed decode slots. The plugin marks
`latency_class = "degraded"` and `latency_factor = 2.0`; it does not prevent them.

---

## 3. Logical states

| State | Meaning | Holds an active slot |
|---|---|---|
| `active` | admitted and executing/ready | yes |
| `queued` | spawn request waiting for a slot or profile; **holds nothing** | no |
| `parked` | session the host may restore later | no |
| `retired` | session ended | no |

Parked sessions are unbounded by default (`max_parked = 0`); hundreds are expected.
A parked session does not consume `active_sessions`.

---

## 4. Slot classes and reservations

Reservations are derived from `active_sessions` (overridable exactly):

| Class | Reserve | Preemptible |
|---|---|---|
| `control` | `max(2, ceil(15%))` | never |
| `verify` | `max(1, ceil(10%))` | never |
| `lead` | `max(1, ceil(12.5%))` | only by control, at a safe point |
| `worker` | elastic | at a safe point |
| `helper` | elastic, lowest | immediately |

For 32 active: `control 5 / verify 4 / lead 4 / elastic 19`.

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
* No role, task, member or parked-session count is capped. Two hundred role
  definitions against 32 active slots queue 168 requests rather than rejecting.

`_enqueue_or_reject` returns `capacity_full` only when the caller passes
`queue=False` or `max_queue` is configured and reached. Helpers with no slot
return `fallback` ("do it yourself") instead of occupying the queue.

---

## 6. Context routing (depth vs breadth)

`SpawnRequest.context_budget` is the tokens the task needs (0 = unspecified).
Context is **never truncated**.

| Budget | Routes to |
|---|---|
| ≤ 200k | current profile; Depth/Breadth both fit |
| 200k–512k | Depth only |
| > 512k | no profile → typed `fallback` ("split the task") |

When the current profile cannot hold the budget (e.g. 250k on Breadth), the
request is **queued** with `reason="profile_context_wait"` and
`detail.required_profile="depth"`. The plugin never switches the engine itself.
`recommended_profile()` is advisory: interactive control/verify and long context
prefer Depth; small batch work may use Breadth. A preference never queues an
otherwise-admissible control/verify request.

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
profile, decode_slots, context_limit, tps_class, restore_latency_s,
active, active_sessions, parked, queued, retired, total, max_parked,
latency_class, degraded_latency_factor,
used_by_class, queued_by_class, queued_by_context,
preemptions, unparks, leases_expired, deadlocks, leases,
reservations, draining, pending_profile, wait_p95, wait_samples
```

`queued_by_context` buckets are `"<=200k"`, `">200k"`, `"unspecified"`.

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
* 200 role definitions against 32 active slots → 32 granted, 168 queued, zero
  rejects.
* 100 active slots filled with workers still admit control, lead and verify
  immediately by parking borrowers; a single class cannot monopolize capacity.

Tests: `packages/plugin/tests/test_v25_capacity.py` (16×512k, 32×200k,
48/64 active, context routing, profile-switch drain/hysteresis, reservations,
queue aging, leases, park/unpark, 100s parked, deadlock, 200 roles, concurrency).
The module is not yet wired into `hive_spawn`; that is a later integration wave.

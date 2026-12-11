# Architecture 08 — Profile ladder

> **Scope:** the seat-preset ladder in `packages/plugin/_bus/profiles.py`, its consumers
> (`packages/plugin/commands.py`, `packages/plugin/_tools/spawn.py`) and the boundary it must not
> cross into `packages/plugin/_bus/capacity.py`.
>
> Operator-facing guide: **[docs/PROFILES.md](../PROFILES.md)** — the full matrix, per-profile notes
> and selection rules live there. This page covers the module, the invariants and the wiring.

---

## 1. What a profile is

A profile (`P3 … P128`) is a **preset**, not a role cap and not a capacity claim. One preset supplies
seven things:

| Dial | Field | Example (P7) |
|---|---|---|
| default seat composition | `composition` | 1 primary, 1 coordinator, 1 lead, 3 workers, 1 verifier |
| reporting lines | `Seat.reports_to` | workers → lead → coordinator → primary |
| mail topology | `mail` | `lead_hub`, no channels, peers may DM |
| escalation ladder | `escalation` | lead (1) → coordinator (2) → primary (3) → human (4) |
| verification depth | `verification` | per-step, lead review, one independent verifier |
| worktree / campaign defaults | `worktrees`, `campaigns` | required for code lanes / optional |
| default UI surface | `ui` | `board`; panels `board, workstream_progress, claims, needs_you` |

A preset **does not**:

- cap role count, member count or concurrency (`caps_roles: false` on every spec);
- whitelist role names — an unmapped role is a custom seat and spawns normally;
- name a model, decode width, context window, TPS class or host capability;
- relax an invariant (see §6);
- apply retroactively — changing the config value never retires a live member, because no code path
  enforces seat counts.

---

## 2. Module shape

```
ProfilePreset
├─ name            "P7"                     canonical token
├─ slug            "team"                   alias accepted by normalise_profile()
├─ display_name    "Team"
├─ topology        "single_lead"            descriptive reporting shape
├─ composition     (Seat, ...)              the default seats
├─ mail            {topology, channels, digest, peer_dm, owner_wake, description}
├─ escalation      ({level, seat, wake_human}, ...)   always ends at "human"
├─ verification    {verifiers, mode, per_step, dual_high_risk, cross_review,
│                   independent, self_approval}
├─ worktrees       "optional" | "required_code" | "required"
├─ campaigns       "off" | "optional" | "on"
├─ ui              {surface, panels[]}
├─ best_for        prose used by the guide
├─ overflow_behavior  "none" | "degraded" | "queue_park"
└─ notes           prose
```

`Seat(role, count, reports_to, label)` is one block of identical seats. Every seat derives a **slot
class**, the vocabulary the admission layer understands:

| Seat | Slot class |
|---|---|
| `primary`, `coordinator`, `chief_of_staff`, `division_coordinator`, `program_office` | `control` |
| `lead` | `lead` |
| `worker`, `builder` | `worker` |
| `verifier` | `verify` |

Derived views: `seats` / `seat_count` (sum of counts), `roles`, `reporting_lines` (child seat →
parent seat), `seats_by_class`. `to_dict()` is the wire shape and always stamps `is_preset: true` and
`caps_roles: false`; it also mirrors `seats` as `required_active_sessions`, so a client never has to
assume the two fields are interchangeable.

---

## 3. The ladder

| Profile | Preset | Seats | Control / Lead / Worker / Verify | Reporting shape |
|---|---|---:|---|---|
| **P3** | Pocket | 3 | 1 / 0 / 1 / 1 | flat |
| **P5** | Squad | 5 | 2 / 0 / 2 / 1 | coordinator hub |
| **P7** | Team | 7 | 2 / 1 / 3 / 1 | single lead |
| **P9** | Program | 9 | 2 / 2 / 4 / 1 | two leads |
| **P12** | Studio | 12 | 3 / 3 / 4 / 2 | three leads + chief of staff |
| **P16** | Crew | 16 | 3 / 3 / 8 / 2 | coordinator + three leads |
| **P24** | Division | 24 | 4 / 4 / 12 / 4 | two divisions + program office |
| **P32** | Enterprise | 32 | 6 / 6 / 16 / 4 | three divisions + program office |
| **P48** | Federation | 48 | 8 / 8 / 24 / 8 | four divisions + program office |
| **P64** | Corporation | 64 | 10 / 12 / 30 / 12 | six divisions + program office |
| **P128** | Portfolio | 128 | 13 / 20 / 72 / 23 | eight divisions + program office |

Default is `P5`. `PROFILE_SEATS` is derived from the presets, never hand-maintained.

### Layering rule

Each rung adds a layer or widens an existing one; nothing is removed on the way up:

| Rung | What it adds |
|---|---|
| P3 | Primary, one builder, one verifier — no coordination layer |
| P5 | a coordinator hub between Primary and workers |
| P7 | a lead layer under the coordinator |
| P9 | a second lead, workstream channels, campaigns on |
| P12 | chief of staff + two verifiers (quality and security) |
| P16 | the same shape with a deeper worker bench |
| P24 | division coordinators + a program office |
| P32 | a third division, a two-seat program office |
| P48 | a fourth division; overflow posture becomes queue/park |
| P64 | six divisions; cross-division verification mode |
| P128 | eight divisions, the widest bench and verifier pool |

The verifier always reports to the **Primary**, never into the line it judges, so the verifier stays
outside the coordinator/lead chain at every profile. That is what makes independent judgement
structural rather than procedural. P3's single `builder` seat is also why a request for a role named
`worker` is not reported as custom there (§5).

---

## 4. Resolution and validation

| Function | Contract |
|---|---|
| `normalise_profile(v)` | accepts `"P5"`, `"p5"`, `" 5 "`, `5`, `"PROFILE5"`, slug (`"squad"`) and `display_name`; returns `""` for anything unknown |
| `resolve_profile(v)` | preset object; unknown or empty falls back to `DEFAULT_PROFILE` |
| `profile_spec(name, strict=False)` | JSON spec; unknown name → P5 spec plus `requested`, `fallback: true`, `valid: false` (or `ValueError` when `strict`) |
| `is_valid_profile(v)` | boolean, never raises |
| `validate_profile_config(v)` | `(ok, reason)` tuple for config loading; never raises |
| `current_profile(config)` | resolves the `profile` config key, defaulting to P5 |
| `profile_for_seats(n)` | smallest preset that covers `n` seats |

Validation is total: no input — `None`, `True`, a dict, a malformed string — can raise out of these
entry points. The plugin is plugin-only, so every consumer tolerates the module being absent and
degrades to "no profile line" rather than failing a turn.

### Config precedence

`/swarm status` resolves the profile from three sources, in order:

1. the value recorded on the swarm's board (`profile`, `swarm_profile`, `seat_profile`,
   `profile_preset`);
2. the plugin config (`plugins.entries.hermes-swarm.config.profile`);
3. the module's `current_profile(config)`, which always yields a preset (P5 by default).

`capacity.profile` is skipped on purpose: it names the engine's decode shape, not the team preset.
The rendered line is `Profile    <code> <name> · <n> seats`, and it is emitted whenever a profile
resolves, so a default install still shows P5.

`_hooks/config.py` normalises the effective value when config is applied: upper-case, prefix `P` when
the token is a bare number, then fall back to `P5` if the result is not one of the eleven choices. This
is forgiveness, not validation — the config key should carry a `P<number>` token.

### Lockstep

Three copies of the ladder exist and must agree:

| Copy | Role |
|---|---|
| `_bus/profiles.py` | source of truth (compositions and every dial) |
| `_policies/config.py` | `PROFILE_CHOICES` tuple and the `P5` default mirrored for config validation |
| `commands.py` → `_SEAT_LADDER` | `{code: (name, seats)}` fallback for a host without the module |

`plugin.yaml` exposes the same eleven choices on the `profile` key with default `P5`, described as "a
preset, not a role cap". `test_profile_config_key_is_in_lockstep_across_manifest_and_defaults` plus the
ladder tests are the tripwire for drift.

---

## 5. Advisory checks, never gates

`hive_spawn` asks `validate_seats(preset, roles)` and returns the result as a `profile` block:

```json
{"name": "P5", "display_name": "Squad", "seats": 5, "requested": 5,
 "custom_roles": ["legal_counsel"],
 "overage": {"worker": {"requested": 3, "preset": 2}},
 "within_preset": false, "caps_roles": false,
 "note": "P5 is a preset composition, not a cap: custom roles and extra lanes are allowed."}
```

- `custom_roles` — names outside the composition; allowed, reported so a client can label them.
- `overage` — a class requested beyond its preset count; allowed, reported as a planning hint.
- `within_preset` — convenience flag: no customs and no overage.
- `caps_roles` — constant `false`, present so a UI cannot mistake the check for enforcement.
- `seat` / `seat_known` — added only when a single role was requested; a mapped name such as
  `designer` resolves to the profile's worker seat rather than being reported as custom.

The role→seat map is fixed and forgiving; when a profile has no seat of that kind, the lookup falls
back before calling a role custom:

| Requested kind | Falls back to |
|---|---|
| worker | builder |
| builder | worker |
| lead | coordinator |
| chief of staff | coordinator |
| division coordinator | coordinator |
| program office | chief of staff, then coordinator |

Any failure inside the check is swallowed and the spawn proceeds without a `profile` block. A preset
never refuses work.

---

## 6. Invariants (every profile, including P3)

- append-only messages; no cross-room leakage
- one writer per claim; claims are write ACLs
- independent verification; no self-approval (`verification.self_approval: "forbidden"`)
- human-only `needs_you`; only the Primary row carries `wake_human: true`
- audit chain; every refusal is recorded
- restart reconciliation from the board
- close is a gate, not a decision
- no role-count cap; the preset is not a ceiling

Lower profiles remove layers and optional machinery, never these. Escalation always ends at a `human`
rung whose `wake_human` is `false`: the human is reachable, but only the Primary opens the door.
Rung numbers are local to a profile — P3's Primary is rung 3 with nothing below it — so they compare
within a preset, not across presets.

Verification dials by preset:

| Mode | `per_step` | `dual_high_risk` | `cross_review` | Presets |
|---|---|---|---|---|
| `single` | no | no | `none` | P3, P5 |
| `per_step_lead_review` | yes | no | `lead` | P7 |
| `per_step_cross_lead` | yes | no | `cross_lead` | P9 |
| `dual_high_risk` | yes | yes | `cross_lead` (P12) / `cross_division` (P48, P128) | P12, P48, P128 |
| `per_step_dual` | yes | yes | `cross_lead` | P16 |
| `cross_review` | yes | yes | `cross_division` | P24, P32 |
| `cross_division` | yes | yes | `cross_division` | P64 |

---

## 7. Boundary to the capacity layer

Profiles describe how many **logical seats** a composition implies and how the room behaves when the
host cannot keep them all resident. They never own capacity:

| Concern | Owner |
|---|---|
| seat composition, reporting lines, governance dials | `_bus/profiles.py` |
| active-session admission, per-class reservations, queue, leases | `_bus/capacity.py` |
| decoders, KV cache, context window, residency, model choice | inference engine / host |

`overflow_behavior` is the preset's declared posture, not a measurement:

- `none` — P3, P5: a small room is expected to fit.
- `degraded` — P7 … P32: seats above the host's reported capacity still run, at degraded latency.
- `queue_park` — P48+: surplus seats queue or park; control and verification stay reserved.

Reservation order is control → verify → lead → worker/helper regardless of profile, so verification
can never deadlock behind worker traffic. Nothing in the profile module asserts a host number: a host
that reports nothing leaves capacity unconfigured and the plugin imposes no ceiling of its own.
Details: [07 — Capacity and residency](07-capacity-and-residency.md).

---

## 8. Where it is consumed

| Consumer | Use |
|---|---|
| `commands.py` — `/swarm status` | renders `Profile    <code> <name> · <n> seats` |
| `_tools/spawn.py` — `hive_spawn` | attaches the advisory `profile` block |
| `_hooks/config.py` | normalises the effective `profile` value on config apply |
| `_policies/config.py` | mirrored choices and default for config validation |
| `plugin.yaml` | `profile` key: eleven choices, default `P5` |
| `packages/desktop` | renders the board's capacity/profile chips; it does not import this module |

The desktop half never imports `_bus.profiles`; it reads whatever the board payload carries, so a
profile change needs no rebuild of the cockpit.

---

## 9. Tests

| Test | Proves |
|---|---|
| `test_v25_profiles.py::test_ladder_is_complete_and_seat_counts_match` | the eleven presets exist and their sums match the token |
| `…::test_ladder_layers_appear_in_order` | flat → coordinator → lead → chief of staff → divisions → program office |
| `…::test_reporting_lines_resolve_to_real_seats` | every `reports_to` names a seat in the same preset |
| `…::test_verification_and_worktree_dials_follow_the_doc` | verifier counts, worktree and campaign dials |
| `…::test_escalation_ends_at_human_and_only_primary_wakes_the_owner` | the ladder terminates; exactly one waker |
| `…::test_validate_seats_is_advisory_never_a_cap` | custom roles and overage never reject |
| `…::test_profile_config_key_is_in_lockstep_across_manifest_and_defaults` | manifest, module and fallback ladder agree |
| `test_v25_profile_e2e.py::test_p3_flat_profile_end_to_end` / `…p5…` / `…p7…` | live spawn paths at three rungs |
| `…::test_p7_configured_capacity_queues_surplus_worker` | preset seats versus configured capacity, no deadlock |

Run them with `pytest packages/plugin/tests -q --tb=short`.

---

## Related

- [PROFILES.md](../PROFILES.md) — choosing a profile, full matrix, per-profile notes.
- [07 — Capacity and residency](07-capacity-and-residency.md) — the host-owned numbers.
- [03 — Execution, worktrees, watchdog](03-execution-runner-worktrees-watchdog.md) — how lanes, claims
  and worktrees carry a preset's defaults.

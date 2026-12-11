# Team profiles — choosing P3 … P128

A **profile** is a preset: one named answer to "how big is this room, and how is it governed".
Choose one and a new swarm starts with that seat composition, reporting lines, mail flow, escalation
ladder, verification depth, worktree/campaign defaults and default cockpit surface.

It is a **preset, not a role cap and not a capacity claim**:

- nothing in a profile limits how many roles, members or lanes you run;
- a role that is not part of the preset composition is a *custom* seat and is allowed;
- a profile never names a model, a decode width, a context window or a host capability — the
  inference engine reports those separately (see
  [07 — Capacity and residency](architecture/07-capacity-and-residency.md));
- no profile switches off a core invariant (independent verification, append-only messages,
  one writer per claim, human-only `needs_you`, claims as write ACLs, close as a gate).

Lower profiles remove **layers and optional machinery**, never invariants.

Source of truth for every number on this page: [`packages/plugin/_bus/profiles.py`](../packages/plugin/_bus/profiles.py)
(`PROFILE_NAMES`, `PROFILES`, `PROFILE_SEATS`). If this page and that module disagree, the module wins.

---

## Setting the profile

```yaml
plugins:
  entries:
    hermes-swarm:
      config:
        profile: P7
```

- **Default: `P5`** (Squad). A fresh install with no explicit value behaves as P5.
- The settings UI offers exactly the eleven presets. The config key accepts `P7`, `p7` or a bare `7`;
  config apply upper-cases the token, prefixes `P` when needed and falls back to `P5` for anything it
  does not recognise. That fallback is forgiving, not validating — prefer the `P<number>` spelling.
  (The module's `normalise_profile()` is wider and also accepts slugs such as `team` or `squad`; that
  wider spelling applies to values arriving from a board record or an API call.)
- `/swarm status` prints the active line:

  ```text
  Profile    P7 Team · 7 seats
  ```

- Resolution order for that line is: the profile recorded on the swarm's board, then the plugin
  config, then the module default. `capacity.profile` is deliberately **not** consulted — that field
  names the engine's decode shape, which is a different thing from the team's seat preset.
- An unknown value is never fatal. Config validation returns a reason
  (`unknown profile 'P9x' (expected one of: P3 | P5 | …)`), and at runtime the resolver falls back to
  P5 while `profile_spec()` reports `requested`, `fallback: true`, `valid: false` so the correction is
  visible instead of silent.

---

## The matrix

Seat classes: **control** = Primary + coordinator/chief-of-staff/program-office layers, **lead** =
workstream leads, **worker** = builders and specialists, **verify** = independent verifiers.

| Profile | Preset | Seats | Control | Lead | Worker | Verify | Reporting shape |
|---|---|---:|---:|---:|---:|---:|---|
| **P3** | Pocket | 3 | 1 | 0 | 1 | 1 | flat |
| **P5** | Squad | 5 | 2 | 0 | 2 | 1 | coordinator hub |
| **P7** | Team | 7 | 2 | 1 | 3 | 1 | single lead |
| **P9** | Program | 9 | 2 | 2 | 4 | 1 | two leads |
| **P12** | Studio | 12 | 3 | 3 | 4 | 2 | three leads + chief of staff |
| **P16** | Crew | 16 | 3 | 3 | 8 | 2 | coordinator + three leads |
| **P24** | Division | 24 | 4 | 4 | 12 | 4 | two divisions + program office |
| **P32** | Enterprise | 32 | 6 | 6 | 16 | 4 | three divisions + program office |
| **P48** | Federation | 48 | 8 | 8 | 24 | 8 | four divisions + program office |
| **P64** | Corporation | 64 | 10 | 12 | 30 | 12 | six divisions + program office |
| **P128** | Portfolio | 128 | 13 | 20 | 72 | 23 | eight divisions + program office |

Governance dials, exactly as the presets declare them:

| Profile | Mail topology | Independent verifiers | Verification mode | Worktrees | Campaigns | Default surface | Above its declared seats |
|---|---|---:|---|---|---|---|---|
| **P3** | direct | 1 | `single` | optional | off | `status` | none |
| **P5** | hub | 1 | `single` | optional | off | `inbox_board` | none |
| **P7** | lead hub | 1 | `per_step_lead_review` | required for code | optional | `board` | degraded |
| **P9** | workstream channels | 1 | `per_step_cross_lead` | required | on | `workstreams` | degraded |
| **P12** | channels + secretary digest | 2 | `dual_high_risk` | required | on | `cockpit` | degraded |
| **P16** | channels + chief-of-staff digest | 2 | `per_step_dual` | required | on | `cockpit` | degraded |
| **P24** | division channels | 4 | `cross_review` | required | on | `divisions` | degraded |
| **P32** | division + program | 4 | `cross_review` | required | on | `enterprise` | degraded |
| **P48** | federated channels | 8 | `dual_high_risk` | required | on | `federated` | queue / park |
| **P64** | federated + digest | 12 | `cross_division` | required | on | `corporation` | queue / park |
| **P128** | federated + portfolio digest | 23 | `dual_high_risk` | required | on | `portfolio` | queue / park |

Every row also carries `independent: true`, `self_approval: "forbidden"` and
`owner_wake: "primary_only"`. Those are not dials you can turn down.

---

## Reading one profile: P5 (the default)

```
Primary (vision)
   ├── Coordinator
   │     ├── Worker
   │     └── Worker
   └── Verifier (independent)
```

- **Seats:** 5 logical seats — 2 control, 2 worker, 1 verify.
- **Reporting:** workers report to the coordinator; the coordinator and the verifier report to the
  Primary. The verifier is *not* inside the coordinator's chain, so it can judge the coordinator.
- **Mail:** hub topology. Workers → coordinator; coordinator → Primary; peers may DM each other.
- **Escalation:** coordinator (rung 2) → Primary (rung 3) → human (rung 4). Only the Primary row may
  open a human `needs_you`; the human rung is reachable but never wakes anyone by itself.
- **Verification:** one verifier, `single` mode — each task gets a PASS/FAIL from someone who did not
  build it. No self-approval, ever.
- **Worktrees:** optional; a shared repo plus claims is the default. No campaign machinery.
- **Surface:** `inbox_board` — status line, inbox, simple board, needs-you.
- **Use:** a small feature, a report, a docs set, or one workstream.

The same seven dials exist on every profile; only their values change.

---

## Per-profile notes

### P3 — Pocket (3)

```
Primary (vision + close)
   ├── Builder / specialist
   └── Verifier (independent)
```

No coordinator, no lead, no campaign, no workstream board: three people and a mailbox.
Direct messages only; escalation is Primary (rung 3) → human (rung 4).
Worktrees optional, campaigns off, surface `status` (status line, inbox, needs-you).
Use for **one focused thing**: a bug, a page, a brief, a single research question.
A role named `worker` maps onto that builder seat, so a plain worker request is not reported as custom
at P3.

### P5 — Squad (5)

Covered above. One coordinator, two workers, one independent verifier; shared repo plus claims;
optional worktree; surface `inbox_board`. Use for a small feature, report, docs set, or one
workstream.

### P7 — Team (7)

```
Primary
   ├── Coordinator
   │     └── Lead
   │          └── Worker ×3
   └── (Verifier reports to Primary, not the Lead)
```

Adds the lead layer: workers → lead → coordinator → Primary. Verification becomes per-step with a
lead review (`per_step_lead_review`). A native git worktree is required for code lanes and
integration happens through git; campaigns remain optional. Surface `board` (board, workstream
progress, claims, needs-you). Use for a real feature, a multi-file change, or a small product slice.

### P9 — Program (9)

Two leads under one coordinator, four workers, one verifier. Mail moves to workstream **channels**;
cross-lead traffic goes through the coordinator. Verification is per-step with cross-lead review
(`per_step_cross_lead`). Worktrees required, campaigns on, surface `workstreams` (workstream board,
claims, dependencies, needs-you). Use when two workstreams have real cross-team dependencies.

### P12 — Studio (12)

Three domain leads, a chief of staff / secretary, four workers and **two** verifiers — quality and
security judged separately. Adds a secretary digest on top of the channels and a `dual_high_risk`
verification mode with cross-lead review. Integration is a gate. Surface `cockpit` (cockpit,
capacity, health, needs-you, workstreams, digest). Use for a release-sized product slice or a
company-style build.

### P16 — Crew (16)

The same shape as P12 with a deeper worker bench: three leads, eight workers, two verifiers, chief of
staff digest. Verification is `per_step_dual` — per-step gates plus a second judge on high-risk
changes. Use for one release team that needs two independent verifiers without division overhead.

### P24 — Division (24)

Two division coordinators, a program office, four leads, twelve workers, four verifiers. Cross-division
dependencies belong to the program office, not to a lead. Verification is `cross_review` with
cross-division review. Escalation gains a rung: lead (1) → division coordinator (2) → program office
(3) → Primary (4). Surface `divisions`. Use for two divisions with a shared program office.

### P32 — Enterprise (32)

Three divisions, six leads, sixteen workers, four verifiers, and a two-seat program office. Same
`cross_review` verification and cross-division review as P24, one layer wider. Surface `enterprise`.
Use for an enterprise program with six leads.

### P48 — Federation (48)

Four divisions, eight leads, twenty-four workers, eight verifiers, three program-office seats.
Federated channel mail. This is where the posture changes: **above its declared seats the profile
queues/parks rather than promising 48 simultaneous sessions** (`overflow_behavior: "queue_park"`).
Interactive use wants a host that reports at least that many active sessions; otherwise treat it as
batch work where waiting is acceptable.

### P64 — Corporation (64)

Six divisions, twelve leads, thirty workers, twelve verifiers, three program-office seats. Verification
is `cross_division`; mail is federated plus a program-office digest; surface `corporation` with a
portfolio digest. Queue/park above declared seats. Use for a large program.

### P128 — Portfolio (128)

Eight divisions, twenty leads, seventy-two workers, twenty-three verifiers, four program-office seats.
Portfolio-level digest and `dual_high_risk` verification. Queue/park above declared seats, and the
profile's own note is explicit: surplus seats queue on a smaller host, and control/verification never
deadlocks. This is a portfolio/batch profile, not an interactive one.

---

## Choosing one

| The job is… | Start at |
|---|---|
| one bug, page, brief, or question | **P3** |
| one small feature, report, or docs set | **P5** (default) |
| one feature with several files and a real integration point | **P7** |
| two workstreams that depend on each other | **P9** |
| a release-sized slice across domains, quality **and** security judged separately | **P12** |
| a release team with a bench, two verifiers, no divisions | **P16** |
| two divisions with cross-division dependencies | **P24** |
| a program with six leads | **P32** |
| multi-division batch work, waiting acceptable | **P48+** |

Rules that hold across the ladder:

1. **Start one rung lower than feels right.** A profile adds coordination overhead; a one-file change
   does not need a chief of staff.
2. **Move up when ownership multiplies, not when volume does.** Three files in one lane is still P5.
   Three people who each own a surface is P7. Two surfaces that must agree is P9.
3. **Move up when you need a second independent judge** (security next to quality) — that is P12/P16,
   because the verifier seat count is part of the preset.
4. **Move up when a middle layer is missing** — if the coordinator is becoming the bottleneck for two
   teams, you want leads (P7/P9), not more workers.
5. **P48+ is a posture, not a promotion.** It declares divisions and a queue/park overflow policy.
   Choose it for batch/portfolio work or when the host actually reports that capacity.
6. **Changing the value does not retrench a running swarm.** The profile is read when status is
   rendered and when a spawn is checked against it; no code path enforces seat counts, so editing it
   never retires existing teammates. To genuinely shrink, `/swarm stop` and start again.

---

## Preset, not a cap

`hive_spawn` checks requested roles against the active preset **advisory only** and returns the result
under `profile` in its JSON. For a P5 swarm asking for a coordinator, three workers and a
`legal_counsel`:

```json
{
  "name": "P5",
  "display_name": "Squad",
  "seats": 5,
  "requested": 5,
  "custom_roles": ["legal_counsel"],
  "overage": {"worker": {"requested": 3, "preset": 2}},
  "within_preset": false,
  "caps_roles": false,
  "note": "P5 is a preset composition, not a cap: custom roles and extra lanes are allowed."
}
```

- `custom_roles` — role names that do not map to a preset seat. Allowed.
- `overage` — a seat class asked for more members than the preset composes. Allowed.
- `caps_roles` — always `false`; it is in the payload so a client cannot mistake the check for a cap.

Note that a mapped name is never custom: `designer`, `coder`, `researcher` and friends count as worker
seats, so asking for three workers plus a designer at P5 reports a single `worker` overage rather than
a custom role.

Role names map onto seat kinds through a fixed table (`coordinator`/`orchestrator`/`coord` →
coordinator, `auditor`/`critic`/`security`/`qa_verifier` → verifier, `coder`/`designer`/`researcher`/
`analyst`/… → worker, and so on). When a profile has no seat of that kind, the lookup falls back
before declaring a custom role:

| Requested kind | Falls back to |
|---|---|
| worker | builder |
| builder | worker |
| lead | coordinator |
| chief of staff | coordinator |
| division coordinator | coordinator |
| program office | chief of staff, then coordinator |

So `worker` is not custom in P3 (it is the builder seat) and `lead` is not custom in P5 (it is the
coordinator seat). Anything still unmapped is custom — and still spawns.

---

## Escalation and human wake

| Profile | Rungs |
|---|---|
| P3 | primary (3) → human (4) |
| P5 | coordinator (2) → primary (3) → human (4) |
| P7, P9, P12, P16 | lead (1) → coordinator (2) → primary (3) → human (4) |
| P24 … P128 | lead (1) → division coordinator (2) → program office (3) → primary (4) → human (5) |

Rung numbers are **local to a profile** — rung 1 is simply the lowest layer that profile has, so P3's
primary sits at rung 3 with no rungs below it. What is identical everywhere: workers, leads,
coordinators, the chief of staff, division coordinators and the program office escalate *internally*
and never wake the owner; only the Primary may open a human `needs_you`. Verification can block
without becoming a management layer.

## Verification depth

| Mode | Meaning | Profiles |
|---|---|---|
| `single` | one independent verifier judges each task | P3, P5 |
| `per_step_lead_review` | per-step gates; the lead reviews inside the team | P7 |
| `per_step_cross_lead` | per-step gates plus cross-lead review of shared surfaces | P9 |
| `dual_high_risk` | two verifiers; a second judge on high-risk changes | P12, P48, P128 |
| `per_step_dual` | per-step gates plus a second judge on high-risk changes | P16 |
| `cross_review` | per-step, dual high-risk, cross-division review | P24, P32 |
| `cross_division` | cross-division review as the standing mode | P64 |

`per_step` is off only at P3 and P5. `dual_high_risk` is on from P12. `independent` and
`self_approval: forbidden` are constant. A verifier never approves its own work, and a close is a
gate rather than a decision at every rung.

## Worktrees and campaigns

| Setting | Profiles | Meaning |
|---|---|---|
| `optional` worktrees | P3, P5 | shared repo + claims is the default; a native worktree is available but not required |
| `required_code` | P7 | code lanes get a native git worktree; integration happens through git |
| `required` | P9+ | every lane is isolated in a worktree; integration is a gate |
| campaigns `off` | P3, P5 | one pass, no multi-round loop machinery |
| campaigns `optional` | P7 | a campaign can be opened, but is not the default |
| campaigns `on` | P9+ | multi-round campaigns are part of the preset |

These are planning defaults, not permissions: nothing in the profile module refuses a campaign or a
worktree request at a low rung.

## UI surface

`ui.surface` and `ui.panels` declare the **default** view a profile expects:

| Surface | Panels | Profiles |
|---|---|---|
| `status` | status line, inbox, needs-you | P3 |
| `inbox_board` | status line, inbox, board, needs-you | P5 |
| `board` | board, workstream progress, claims, needs-you | P7 |
| `workstreams` | workstream board, claims, dependencies, needs-you | P9 |
| `cockpit` | cockpit, capacity, health, needs-you, workstreams, digest | P12, P16 |
| `divisions` | cockpit, divisions, capacity, health, dependencies, needs-you | P24 |
| `enterprise` | cockpit, divisions, capacity, health, dependencies, needs-you | P32 |
| `federated` | cockpit, federation, capacity, health, needs-you | P48 |
| `corporation` | cockpit, federation, portfolio digest, capacity, needs-you | P64 |
| `portfolio` | cockpit, federation, portfolio digest, capacity, needs-you | P128 |

The cockpit in the Desktop panel is one surface that renders whatever the board carries, so a P3
swarm still opens the full panel — it just has less to show. `/swarm status` works at every profile
and always includes the profile line.

## Capacity boundary

Profiles describe **logical seats**, never engine capacity:

- `seats` and `required_active_sessions` both report the preset's logical seat count.
- `seats_by_class` splits that count into `control`, `lead`, `worker`, `verify` so the admission layer
  can reserve control/verify/lead before handing slots to workers.
- `overflow_behavior` states the preset's posture when the host cannot keep every seat resident:
  `none` (P3, P5 — a small room is expected to fit), `degraded` (P7 … P32 — extra seats run at
  degraded latency), `queue_park` (P48+ — surplus seats queue or park).
- Nothing here asserts a decode width, a context window or a model. The host reports those, and
  [`capacity.py`](../packages/plugin/_bus/capacity.py) applies them. See
  [07 — Capacity and residency](architecture/07-capacity-and-residency.md).
- Whatever the host reports, reservation order holds: control, then verification, then leads, then
  workers/helpers. A smaller host degrades or queues work; it never deadlocks verification.

## Programmatic API

`_bus/profiles.py` exposes the ladder for commands, the cockpit and tests:

| Function | Returns |
|---|---|
| `PROFILE_NAMES` | canonical ascending order: `P3, P5, P7, P9, P12, P16, P24, P32, P48, P64, P128` |
| `DEFAULT_PROFILE` | `"P5"` |
| `profile_spec(name)` | JSON-ready spec for one preset (composition, classes, mail, escalation, verification, worktrees, campaigns, ui, `is_preset`, `caps_roles: false`) |
| `list_profiles()` | the whole ladder, ascending |
| `normalise_profile(value)` | canonical token or `""` |
| `resolve_profile(value)` | preset object, falling back to P5 |
| `validate_profile_config(value)` | `(ok, reason)`, never raises |
| `validate_seats(preset, roles)` | advisory check: `custom_roles`, `overage`, `within_preset` |
| `seat_for_role(preset, role)` | the preset seat a role occupies, or `None` when custom |
| `profile_for_seats(n)` | smallest preset that covers `n` seats |

## Related

- [08 — Profile ladder (architecture)](architecture/08-profile-ladder.md) — module map, invariants,
  resolution rules and the boundary to the capacity layer.
- [07 — Capacity and residency](architecture/07-capacity-and-residency.md) — what the host owns.
- [QUICKSTART](QUICKSTART.md) — the five-minute path, with the short version of this page.
- [ARCHITECTURE](ARCHITECTURE.md) — how the pieces fit together.

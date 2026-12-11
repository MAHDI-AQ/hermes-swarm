# Profile ladder — 3 to 128 seats

These are **presets**, not hard role caps. A profile sets the default seats, topology, mail flow,
verification depth and visible surface. The owner can customize roles inside a profile; the core
invariants never change.

## Core invariants — always on, even at 3 seats

- append-only messages; no cross-room leakage
- one writer per claim; claims are write ACLs
- independent verification; no self-approval
- human-only `needs_you`; internal escalations never wake the owner
- audit chain; every refusal is recorded
- restart reconciliation from the board
- close is a gate, not a decision
- no role-count cap; the profile is a preset, not a ceiling

Lower profiles remove **layers and optional machinery**, never these invariants.

## The ladder

| Profile | Name | Seats | Topology | Verification | Worktrees | Campaigns | Mail | Best for |
|---|---|---:|---|---|---|---|---|---|
| **P3** | Pocket | 3 | flat | 1 independent verifier | shared/optional | off | direct | one focused task |
| **P5** | Squad | 5 | coordinator hub | 1 independent verifier | optional | off | coordinator hub | small feature or report |
| **P7** | Team | 7 | one lead | 1 verifier + lead review | required for code | optional | lead hub | feature team |
| **P9** | Program | 9 | two leads | 1 verifier + cross-lead review | required | on | workstream channels | multi-workstream |
| **P12** | Studio | 12 | three leads + chief of staff | 2 verifiers + dual high-risk | required | on | channels + secretary digest | company-lite |
| **P16** | Crew | 16 | coordinator + 3 leads | 2 verifiers + per-step | required | on | channels + digest | release team |
| **P24** | Division | 24 | 2 division coordinators + 4 leads | 4 verifiers + cross-review | required | on | division channels | two divisions |
| **P32** | Enterprise | 32 | 3 division coordinators + 6 leads | 4 verifiers + cross-review | required | on | division + program | enterprise program |
| **P48** | Federation | 48 | 4 divisions + program office | 8 verifiers + dual high-risk | required | on | federated channels | multi-division (host-capacity dependent) |
| **P64** | Corporation | 64 | 6 divisions + program office | 12 verifiers + cross-division | required | on | federated + digest | large program (parked/queued) |
| **P128** | Portfolio | 128 | 8 divisions + program office | 23 verifiers + dual high-risk | required | on | federated + portfolio digest | portfolio / hundreds of agents |

## P3 — Pocket

```
Primary (vision + close)
   ├── Builder / specialist
   └── Verifier (independent)
```

- **Feel:** three people and a mailbox. No coordinator, no lead, no campaign, no workstream board.
- **Mail:** worker ↔ Primary; verifier ↔ worker/Primary; direct messages only.
- **Escalation:** worker → Primary (level 3) → human (level 4).
- **Verification:** verifier checks the worker; Primary closes only after PASS.
- **Worktrees:** shared repo + claims by default; native worktree optional for code.
- **UI:** one status line, inbox, needs-you.
- **Use:** one bug, one page, one brief, one research question.

## P5 — Squad

```
Primary (vision)
   └── Coordinator
        ├── Worker A
        ├── Worker B
        └── Verifier (independent)
```

- **Feel:** a small squad with one coordinator and a shared inbox.
- **Mail:** workers → coordinator; coordinator → Primary; peers may mail each other.
- **Escalation:** worker → coordinator (2) → Primary (3) → human (4).
- **Verification:** one independent verifier; per-task PASS.
- **Worktrees:** optional; shared repo + claims is the default.
- **UI:** status + inbox + simple board.
- **Use:** small feature, report, docs set, one workstream.

## P7 — Team

```
Primary (vision)
   └── Coordinator
        └── Lead
             ├── Worker A
             ├── Worker B
             ├── Worker C (docs/research)
             └── Verifier (independent)
```

- **Feel:** one team with a lead; the coordinator only sees the lead.
- **Mail:** workers → lead; lead → coordinator; coordinator → Primary.
- **Escalation:** worker → lead (1) → coordinator (2) → Primary (3) → human (4).
- **Verification:** per-step PASS; lead reviews within the team; verifier is independent.
- **Worktrees:** native `git worktree` required for code lanes; integration by git.
- **UI:** board + workstream progress.
- **Use:** a real feature, a multi-file change, a small product slice.

## P9 — Program

```
Primary (vision)
   └── Coordinator
        ├── Lead A (engineering)      ├── 2 engineers
        ├── Lead B (product/design)   ├── 1 designer
        │                             └── 1 docs/researcher
        └── Verifier (independent)
```

- **Feel:** two workstreams with channels; the coordinator is the cross-team hub.
- **Mail:** workstream channels; leads → coordinator; cross-lead only through coordinator.
- **Escalation:** worker → lead (1) → coordinator (2) → Primary (3) → human (4).
- **Verification:** per-step; cross-lead review for shared surfaces; one independent verifier.
- **Worktrees:** required; disjoint lanes; native git integration.
- **UI:** workstream board, claims, dependencies.
- **Use:** two parallel workstreams, product + docs, code + research.

## P12 — Studio (company-lite)

```
Primary (vision)
   └── Coordinator
        ├── Chief of Staff / Secretary (digest, inbox, decisions)
        ├── Lead Engineering   → 2 engineers
        ├── Lead Product/Design → 1 designer
        ├── Lead Quality/Sec   → 1 docs/researcher
        ├── Verifier QA
        └── Verifier Security (independent)
```

- **Feel:** a small company. The secretary keeps the digest; leads own domains; two verifiers
  separate quality and security.
- **Mail:** workstream channels + secretary digest; leads → coordinator; coordinator → Primary;
  verifiers independent; only Primary reaches human.
- **Escalation:** worker → lead (1) → coordinator (2) → Primary (3) → human (4); security/quality
  can block at verification without becoming a manager.
- **Verification:** per-step + dual verification for high-risk changes; cross-review between leads.
- **Worktrees:** required; integration is a gate; no false verified close.
- **UI:** full cockpit, capacity, health, needs-you, workstreams.
- **Use:** a release-sized product slice, a multi-team program, a company-style build.

## Large profiles

### P16 — Crew

```
Primary
Coordinator
Chief of Staff
3 Leads (Engineering, Product/Design, Quality/Security)
8 Workers
2 Verifiers (QA, Security)
```

- One release team; per-step verification; two independent verifiers.
- Fits exactly when the host reports 16 or more active sessions; above its `decode_slots` the seats run degraded.
- Campaigns on; worktrees required; full cockpit.

### P24 — Division

```
Primary
2 Division Coordinators
Program/Chief
4 Leads
12 Workers
4 Verifiers
```

- Two divisions, each with two leads; the program office handles cross-division dependencies.
- 24 logical seats; capacity is host-reported. Seats above the host's `decode_slots` run degraded.
- Four verifiers allow parallel QA/security lanes.

### P32 — Enterprise

```
Primary
3 Division Coordinators
2 Program/Chief
6 Leads
16 Workers
4 Verifiers
```

- Three divisions, six leads, sixteen workers; program office owns cross-division risk.
- 32 logical seats; capacity is host-reported. A host with fewer active sessions queues/parks the excess, and
  seats above `decode_slots` run degraded.
- Four verifiers; cross-review; worktrees required; full cockpit + capacity.

### P48 — Federation

```
Primary
4 Division Coordinators
3 Program/Chief
8 Leads
24 Workers
8 Verifiers
```

- Four divisions; 48 logical seats.
- **Exceeds many host profiles.** The capacity governor queues/parks the excess above the host-reported
  `active_sessions` and marks the room `oversubscribed`; control/verify/lead reservations still hold.
  Expect queueing and long wall-clock.
- Use only when the host advertises at least 48 active sessions, or for batch work where waiting is acceptable.

### P64 — Corporation

```
Primary
6 Division Coordinators
3 Program/Chief
12 Leads
30 Workers
12 Verifiers
```

- Six divisions; 64 logical seats; cross-division review.
- Requires a host with 64+ active capacity or a federated deployment; otherwise the extra seats are parked.
- Twelve verifiers; dual verification for high-risk lanes; portfolio digest.

### P128 — Portfolio

```
Primary
8 Division Coordinators
4 Program/Chief
20 Leads
72 Workers
23 Verifiers
```

- Eight divisions; 128 logical seats; portfolio-level digest.
- Requires a host advertising 128+ active sessions or multiple federated swarms. On a smaller host the surplus
  is queued/parked; this is a batch/portfolio profile, not interactive.
- 23 verifiers; dual high-risk; cross-division review; program office owns dependencies.

**Rule for P48+:** the profile is a requested composition, not a promise of 48/64/128 simultaneously decoding.
The host-reported capacity profile is authoritative. If the host cannot support it, the plugin queues/parks
sessions, marks the room oversubscribed, and never deadlocks control/verification.

## Governance dials

| Dial | P3 | P5 | P7 | P9 | P12 |
|---|---|---|---|---|---|
| Layers | flat | coordinator | + lead | + second lead | + chief of staff |
| Independent verifier | 1 | 1 | 1 | 1 | 2 |
| Per-step verification | — | — | ✓ | ✓ | ✓ |
| Cross-review | — | — | lead review | cross-lead | dual high-risk |
| Campaigns/loops | off | off | optional | on | on |
| Worktrees | optional | optional | required (code) | required | required |
| Mail | direct | hub | lead hub | channels | channels + digest |
| Human `needs_you` | Primary only | Primary only | Primary only | Primary only | Primary only |
| Capacity seats | 3 | 5 | 7 | 9 | 12 |
| UI | status | status + inbox | board | workstreams | full cockpit |

### Large profile dials

| Dial | P16 | P24 | P32 | P48 | P64 | P128 |
|---|---|---|---|---|---|---|
| Division coordinators | — | 2 | 3 | 4 | 6 | 8 |
| Program/chief | 1 | 1 | 2 | 3 | 3 | 4 |
| Leads | 3 | 4 | 6 | 8 | 12 | 20 |
| Workers | 8 | 12 | 16 | 24 | 30 | 72 |
| Verifiers | 2 | 4 | 4 | 8 | 12 | 23 |
| Campaigns | on | on | on | on | on | on |
| Worktrees | required | required | required | required | required | required |
| UI | cockpit | divisions | enterprise | federated | corporation | portfolio |
| `active_sessions` needed for full seats | 16 | 24 | 32 | 48 | 64 | 128 |
| Behavior above host capacity | — | degraded | degraded | queue/park | queue/park | queue/park |

## Capacity relationship

Profile seats are **logical active agents**, not model decode slots. The engine still owns KV cache,
decode slots and residency, and reports the capacity numbers.

- P3/P5 run in any host profile that advertises at least 5 active sessions.
- P7/P9 fit comfortably within `decode_slots` on a host that reports 9 or more decode slots.
- P12 fits within `decode_slots` with control/verifier reservations; a batch profile may run it wider.
- P16 fits a host advertising 16 `active_sessions` exactly; P24/P32 need `active_sessions` at least equal to
  their seat count, so seats above `decode_slots` are degraded.
- P48/P64/P128 usually exceed host `active_sessions`: the governor queues/parks the excess, marks the room
  `oversubscribed`, and keeps control/verifier/lead reservations. They need a larger host or federated
  swarms for interactive use.
- Control, verifier and lead seats are reserved; workers/helpers queue or park.
- No profile adds a role-count cap; it only selects a default composition.

## Config shape

```yaml
plugins:
  entries:
    hermes-swarm:
      config:
        profile: 7              # 3 | 5 | 7 | 9 | 12 | 16 | 24 | 32 | 48 | 64 | 128
        profile_customize: true # allow role names/personas to vary
        capacity:
          active_sessions: <host-reported>
          profile: <host profile name>   # e.g. a wide-context or batch shape
```

A profile preset supplies:

- seat list and reporting lines
- mail topology and escalation ladder
- verification depth
- worktree/campaign defaults
- default UI surface

It does **not** override core invariants.

## Selection rules

- **P3:** one task, one specialist, one verifier.
- **P5:** one small workstream, coordinator needed.
- **P7:** one team, one lead, multiple files.
- **P9:** two workstreams, cross-team dependencies.
- **P12:** release-sized, multiple domains, security/quality separation.
- **P16:** release team with two verifiers and a chief of staff.
- **P24:** two divisions with cross-division program office.
- **P32:** enterprise program on a host advertising 32 or more active sessions.
- **P48/P64/P128:** batch/portfolio or a larger host; queue/park above host capacity.

Default: **P5**. Escalate to P7/P9/P12/P16/P24/P32 when the work has multiple owners or a real integration gate.
Use P48+ only for batch/portfolio or a host that advertises the capacity; they are not interactive on a
smaller host. Do not use P12+ for a one-file change; it is overhead.

## Implementation phases

1. **Presets and validation** — profile table, seat composition, config schema, docs.
2. **Spawn topology** — enforce reporting lines and seat classes; profile is a preset, not a cap.
3. **Mail and escalation** — authority ladder per profile; no worker/lead direct owner wake.
4. **Verification** — per-task/per-step/dual modes; independent verifier required at every profile.
5. **Worktrees and campaigns** — optional at P3/P5, required at P7+, campaigns at P9+.
6. **UI** — status-only at P3, inbox at P5, board at P7, workstreams at P9, cockpit at P12+.
7. **Federation** — division coordinators and program office at P24+; queue/park semantics above engine capacity.
8. **Live runs** — one task at P3, one feature at P5/P7, two workstreams at P9, release team at P16, divisions at P24/P32, batch at P48+.
9. **Marketplace** — document the ladder; keep P3/P5 as the simple front door.

## Acceptance

- P3: worker cannot self-verify; verifier PASS; Primary close; no owner wake from worker.
- P5: coordinator routes; worker → coordinator → Primary; needs_you only human.
- P7: lead layer; per-step PASS; worktree isolation; close gate.
- P9: two leads; cross-lead mail through coordinator; no cross-team claim collision.
- P12: secretary digest; two verifiers; dual high-risk; capacity board; no false verified close.
- P16: 16 seats; fits a host reporting 16+ active sessions; two verifiers; chief of staff digest; no false close.
- P24/P32: division coordinators; program office; seats above `decode_slots` degraded; control/verifier reserved.
- P48/P64/P128: queue/park above host capacity; oversubscribed marker; no deadlock; no false verified close.
- All profiles: no role-count cap, no arbitrary governance layer, no worker/lead human wake.

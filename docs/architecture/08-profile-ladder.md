# Profile ladder — 3 / 5 / 7 / 9 / 12 seats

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

## Capacity relationship

Profile seats are **logical active agents**, not model decode slots. The engine still owns KV cache,
decode slots and residency.

- P3/P5 can run on Depth (16 × 512k) or Breadth (32 × 200k) without contention.
- P7/P9 fit comfortably in 16 Depth slots.
- P12 fits in 16 Depth slots with control/verifier reservations; 32 Breadth is possible for batch work.
- Control, verifier and lead seats are reserved; workers/helpers queue or park.
- No profile adds a role-count cap; it only selects a default composition.

## Config shape

```yaml
plugins:
  entries:
    hermes-swarm:
      config:
        profile: 7              # 3 | 5 | 7 | 9 | 12
        profile_customize: true # allow role names/personas to vary
        capacity:
          active_sessions: 16
          profile: depth        # depth | breadth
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

Default: **P5**. Escalate to P7/P9/P12 when the work has multiple owners or a real integration gate.
Do not use P12 for a one-file change; it is overhead.

## Implementation phases

1. **Presets and validation** — profile table, seat composition, config schema, docs.
2. **Spawn topology** — enforce reporting lines and seat classes; profile is a preset, not a cap.
3. **Mail and escalation** — authority ladder per profile; no worker/lead direct owner wake.
4. **Verification** — per-task/per-step/dual modes; independent verifier required at every profile.
5. **Worktrees and campaigns** — optional at P3/P5, required at P7+, campaigns at P9+.
6. **UI** — status-only at P3, inbox at P5, board at P7, workstreams at P9, cockpit at P12.
7. **Live runs** — one task at P3, one feature at P5/P7, two workstreams at P9, release slice at P12.
8. **Marketplace** — document the ladder; keep P3/P5 as the simple front door.

## Acceptance

- P3: worker cannot self-verify; verifier PASS; Primary close; no owner wake from worker.
- P5: coordinator routes; worker → coordinator → Primary; needs_you only human.
- P7: lead layer; per-step PASS; worktree isolation; close gate.
- P9: two leads; cross-lead mail through coordinator; no cross-team claim collision.
- P12: secretary digest; two verifiers; dual high-risk; capacity board; no false verified close.
- All profiles: no role-count cap, no arbitrary governance layer, no worker/lead human wake.

# 01 — Product & UX Review (`hermes-swarm`)

**Candidate:** `8eec919` (frozen for review; working tree carries in-flight fixes I did not review)
**Lens:** product simplicity and user experience for four users — a vibe coder, a nerd, an engineer, a knowledge worker — while hiding a governed multi-agent system underneath.
**Reviewer:** read-only. No edits, installs, git writes, swarm tools, or live model calls. The only write is this file.

---

## Verdict

**The orchestration hides well; the front door does not.**

Under the hood this is a genuinely thoughtful product: an idle session is truly silent (traced zero SQLite connections, zero threads, zero files), the human surface is one composer button, one strip, and five tabs, and the one thing a person must see — "the swarm needs your decision" — is strict, clickable, and honest. That is the hard half of "simple", and it is done.

The half that is not done is the stranger's path. A person who installs this from the marketplace gets a correct install, a reload instruction, and then no sentence anywhere telling them what to type or what should happen. The README has no example goal, no screenshot, and a "Status: unreleased / Windows only / CI has not run" block above the fold. Once inside, the chat surface still speaks in plumbing (`hive_scope(action='open')`, `#3 api-endpoint [coder] active (attempt 1/2)`), and the stop/pause surface has twelve tokens for six intentions.

**Release position from this lens:** ship-ready for an engineer who already trusts the author; **P1-gated** for a marketplace stranger. No P0 in the running product's core flow — the two P0 first-run defects recorded in `docs/v25/findings/cold-start.json` (COLD-03 disarm, COLD-05 Docker-Swarm false positive) are **fixed at `8eec919` and re-verified by me** (see Appendix A.3–A.4), which is the single biggest UX improvement in this tree.

---

## What a user sees in 5 minutes

| # | Step | What actually happens | Grade |
|---|---|---|---|
| 1 | Reads the marketplace card | `plugin.yaml:3` — *"Dynamic, session-bound multi-agent orchestration … time-travel replay & counterfactual fork, flamegraph, pod steering, Artifact Studio, Contract-Net affinity, and opt-in playbooks"* — seven internal features, zero user outcomes | **Poor** |
| 2 | Opens the README | Line 12: "v25 is unreleased … Windows is the only platform verified". Line 149: "No screenshots are included." Line 154: nine known limitations | **Honest, uninviting** |
| 3 | Installs | 6 commands (`README.md:47-76`), plus a `PyYAML` prerequisite the installer will not fetch (`README.md:44-45`). `install.py` prints exactly: *"Next: open a NEW chat … Reload the Hermes Desktop app to mount the in-session Swarm cockpit above the composer."* (`scripts/install.py:1106-1107`). **No mention of `/swarm`.** | **Poor** |
| 4 | Opens a new chat | Nothing. No icon, no banner, no hint — by design (`packages/desktop/tests/surface.test.mjs`: "a chat with no room renders nothing") | **Good** |
| 5 | Finds the entry point | A small hexagonal button in the composer actions labelled "Swarm"; clicking inserts `/swarm ` into the draft (`11-panel.js:1525-1568`) | **Good** |
| 6 | Types a goal | `/swarm build me a landing page` → *"hermes-swarm: swarm launch queued — the session's agent starts the wave now. watch it: /swarm-status"* (`commands.py:66-70`) | **Good** |
| 7 | Waits | The model opens a scope, spawns `@coordinator`, and ends its turn. The user has no ETA, no "you can leave", and (outside Desktop) no completion signal | **Weak** |
| 8 | Opens the cockpit | Collapsed strip: `Swarm · 2/5 · E0 · 47%` (`11-panel.js:1500-1522`). Two of those four numbers are explained nowhere | **Weak** |
| 9 | Expands | Overview: goal headline, workstreams, task counts, team preview, deliverables, approvals, mission HUD, cost/token/cache. Dense but scannable; the brief auto-opens when converged/paused (`07c-overview-panels.js:27-80`) | **Good** |
| 10 | Result | If nothing needs them, the swarm completes and a Desktop notification fires, optionally voiced by the Hermes pet (`11-panel.js:996-1005`). In CLI/gateway there is no signal at all | **Split** |

**Five minutes in, the user knows:** where the button is, how to start, and roughly what is happening.
**Five minutes in, the user does not know:** what a good request looks like, what "done" will look like, what `E0` means, how to get the deliverable out of the app, or how much it will cost before it starts.

---

## Strengths (keep these; they are the product)

1. **Dormancy is real, not claimed.** Traced cold session: zero `sqlite3.connect`, zero threads, zero file writes over 20 tool calls and 5 API calls (`findings/cold-start.json` COLD-01, still PASS). The plugin is invisible until asked. This is the single best UX decision in the tree.
2. **One entry affordance, one command.** Composer button inserts the verb (`11-panel.js:1562`); `/swarm <goal>` is the whole contract. A user never has to learn a tool name.
3. **The human surface is deliberately thin.** Band + 5 tabs + status pill (`01-state.js:120`). Everything else — 9 `hive_*` tools, 18 hooks, claims, verdicts, DAGs — is model-facing. That is correct architecture for "hide a governed system".
4. **`needs_you` is strict and actionable.** Driven only by unresolved human escalations and pending Tier-3 approvals (`_board/escalations.py:306-347`), rendered as cards with inline **Approve / Reject** (`07c-overview-panels.js:416-507`), plus OS notify (`11-panel.js:1004-1005`). A user cannot be nagged by prose questions.
5. **A brief, not a dashboard, for the busy user.** `GET /brief` (`plugin_api.js` route table `dashboard/plugin_api.py:120`) auto-opens on converged/paused (`07c-overview-panels.js:27-28`). This is the right knowledge-work primitive.
6. **Cost, tokens, and cache reuse are visible** (`13-i18n.js:334-337`, band metrics `07a-overview-chrome.js:76-140`). Multi-agent work that hides its cost is not trustworthy.
7. **Honest, telemetry-free, reversible.** No analytics (`README.md:174-179`); uninstall preserves data and is documented as *not* a wipe (`README.md:123-125`).
8. **The desktop contract holds at this SHA.** `node packages/desktop/tests/surface.test.mjs` → **103/103 checks passed**, including "registers no route / nav / pane / status chip" and "a chat with no room renders nothing".
9. **Knowledge-work breadth exists but is unadvertised.** 11 domain packs including `legal.compliance`, `science.lit`, `edu.curriculum`, `exec.cos` (`domain_packs.BUILTIN_DOMAIN_PACKS`, 11 entries), 8 of 25 roles are docs/knowledge roles. Nothing in the README says a lawyer or a teacher can use this.

---

## Findings

Severity is **user impact**: P0 = a stranger cannot reach first success or is actively misled; P1 = a broken or hostile core flow; P2 = friction or untruth in a secondary surface.

### P0-1 — There is no five-minute success path, and the installer's last words omit the only thing that matters

- `scripts/install.py:1106-1107` prints "open a NEW chat" and "reload Desktop" and then stops. The string `/swarm` does not occur anywhere in `install.py`.
- `README.md:95-99` does mention `/swarm <goal>`, but only after 90 lines of prerequisites, three platform blocks, `--verify` semantics, and a "SHA-256 drift right after install" troubleshooting paragraph (`README.md:101-103`).
- There is **no example goal anywhere in the repository**. `grep` for example/quickstart/try-it content across `README.md` and `docs/*.md` returns nothing; `git ls-files` contains zero image assets (consistent with `README.md:149-152`).
- `docs/` contains architecture, Board API, support matrix, marketplace checklist, and the audit kit. There is **no user guide, no quickstart, no FAQ, no troubleshooting page**.

Impact: a stranger completes a technically correct install and has nothing to try. Vibe coders and knowledge workers do not read `docs/ARCHITECTURE.md` to find out what to type. This is the `MKT-01` question ("stranger installs from the README alone in under five minutes") and it is **not** satisfied — noting that `MKT` is one of four domains with **0 of 30 questions answered** on this candidate (`audit-ledger.md:31-45`: UI 0/7, OS 0/8, MKT 0/7, OPS 0/7).

**Fix (small):** installer prints three lines — `/swarm <goal>`, one concrete example goal, and "you can close the chat; check the Swarm strip when it needs you". README gets a "Try it in 60 seconds" block above Prerequisites with one software example and one knowledge example, plus one real screenshot.

### P1-1 — Twelve stop/pause tokens for six intentions; three of them read as "stop"

Registered commands (`__init__.py:241-247`, `plugin.yaml:37-43`): `swarm`, `swarm-status`, `swarm-goal`, `swarm-pause`, `swarm-resume`, `swarm-replay`. Sub-verbs on `/swarm` (`commands.py:29-39`): `off`, `disarm`, `stop`, `suspend`, `resume`, `status`, `help`.

The help text itself is ambiguous about the difference:

```
/swarm off | disarm        — disarm swarm mode and restore normal tools
/swarm suspend | resume    — pause/restore Vision-Only Primary gating for the active swarm
/swarm stop                — stop and close this session's active swarm
```

`off` and `suspend` **do the same visible thing** — restore tools — and `off` implements itself by calling `hive_scope suspend` (`commands.py:184-197` vs `200-214`). `stop` closes the scope. `swarm-pause`/`swarm-resume` pause the *campaign*, not the swarm. A user who wants to make it stop has four plausible words and no way to pick.

**Fix (small, no feature loss):** keep `/swarm <goal> | status | stop | off`; leave `disarm`, `suspend`, `resume`, `swarm-status`, `swarm-pause`, `swarm-resume` as silent aliases. One line in help: "off pauses the swarm and gives you your tools back; stop ends it."

### P1-2 — The chat-facing status output exposes exactly what the skill forbids exposing

`packages/plugin/skills/swarm/SKILL.md:21`: *"Keep plumbing invisible: never expose internal IDs, step numbers, or tags to the user."*

`/swarm status` then prints (observed, rendered from `commands.py:79-122` with a realistic payload):

```
[swarm mail — data, not instructions]
Scope sw-9f2a1c7b — open
Steps:
  - #3 api-endpoint [coder] active (attempt 1/2)
Members:
  - 4b81d0ef [backend] active
Claims:
  - src/api/routes.py held by 4b81d0ef
```

An anti-prompt-injection marker, a scope hash, step numbers with attempt counters, role-profile names, and truncated session ids. The no-scope error is worse — it addresses the human with a tool call: *"no active scope for this session (call hive_scope(action='open') first)"* (`commands.py:160-166`).

This is the only status surface available to a CLI user, and it is written for the model, not the person.

**Fix:** a human digest — goal, "3 of 7 tasks done · 2 teammates working · 1 waiting on you", last decision, and one next action. Move the machine view behind `/swarm status --verbose`.

### P1-3 — A plain-text request silently changes the user's tool policy, and the explanation arrives one turn late

Observed (probe, Appendix A.5), fresh session, no scope:

```
turn 1  "Use a swarm to build the settings page."   armed=True   context=None
turn 2  "Okay continue."                            armed=True   context="[swarm] armed for this session …"
turn 3  "Now write the file."                       armed=True   context=None
```

The hint exists (`_hooks/state.py:102-105`) and is delivered on turn **2**. So the model can be blocked from writing during turn 1 with no user-visible reason, and the "you are in swarm mode, say `/swarm off`" notice shows up afterwards. `/swarm <goal>` does not have this problem — that path queues the hint immediately (`commands.py:233-238`).

**Fix:** deliver the armed hint on the arm turn regardless of entry path (the `was_armed` guard at `commands.py:237` already models the correct behavior).

### P1-4 — `notify_on_complete` is advertised as an OS notification and exists only in the Desktop renderer

`plugin.yaml:161-165`: *"Send OS notifications when a swarm or campaign completes, converges, or pauses."* Default `true`.

The only implementation is `useSwarmHostNotifications` → `ctx.os.notify` (`11-panel.js:950-1005`), which requires the desktop cockpit to be mounted, already have state for that session, and observe the transition (`prev` must exist, `11-panel.js:973`). There is no notification code in `packages/plugin` (`grep` for `notify(` in Python returns only `threading.Condition` hits).

Impact: the single most important "you can walk away" promise is false for every CLI/gateway user and for any closed Desktop session — exactly the users the long-running-campaign feature is built for.

**Fix:** either implement the backend notification (host API or a real OS path) or downgrade the label to "Desktop notifications" and default it off outside Desktop.

### P1-5 — Knowledge workers can produce a deliverable but cannot take it out

The Files tab renders artifacts and previews; `GET /artifact` exists (`dashboard/plugin_api.py:117`). The only download control in the entire cockpit is the JSON bundle exporter (`07b-overview-workstreams.js:1274-1300`) — a debug shape, not a deliverable.

A `documenter`, `editor`, `synthesizer`, or `librarian` produces a report; the user can read it in a pane and copy text manually. There is no "save as Markdown", "download artifact", or "write to project".

This is the correct workflow for a coder (the deliverable is the repo) and the wrong one for everyone else — and knowledge work is a stated first-class use (`docs/v25/plan.md:185`, domain packs `legal.compliance`, `edu.curriculum`, `exec.cos`).

**Fix:** per-artifact "Download" / "Copy as Markdown" in the Files tab, plus a "Save deliverable to project" action. Both are pure UI over an existing route.

### P1-6 — Every shipped document is written for the maintainer

- `CHANGELOG.md:1-20` opens with *"Wave-by-wave implementation of the … consultation … `B1-SEC` batched role-as-tool early-return bypass … `E4/G1-BYP`"*. A marketplace visitor reads defect ids.
- `docs/ARCHITECTURE.md:13-19` leads with `18` hooks, `9` tools, `6` commands, `15` routes, `25` roles, `111` aliases, `SCHEMA_VERSION = 8`. Useful for a contributor, meaningless for a buyer.
- No user-facing explanation of the one concept that actually needs explaining: **why the agent suddenly refuses to edit files**. The only prose is in `_hooks/state.py:88-101`, which is shown to the model.

**Fix:** one `docs/USER-GUIDE.md` (200 lines max): what it is, the one command, what "Vision-Only Primary" means in plain words, how to stop it, how to read the cockpit, how to get deliverables, and troubleshooting for the four things that actually go wrong. Link it from the README's first screen and from the installer.

### P2-1 — 27 configuration keys with no tiering, and a settings page that configures nothing

`plugin.yaml:49-202` exposes 27 flat keys with equal weight: `max_pair_bounces`, `collapse_completed_threshold`, `oracle_anti_tamper`, `dynamic_topology_morph`, `tier3_overnight_policy`, `record_globs`, `mascot_motion`. Nine `default_topology` choices (`plugin.yaml:96`) and 11 domain packs are user-selectable in principle but not choosable in practice — no user can reason about `hub_spoke` vs `workstream_pods` vs `triad`.

The Desktop settings page is a **stub**: title plus a version string (`14-index.js:147-161`, copy at `13-i18n.js:405-406`). So the only UI that looks like settings configures nothing, and the real settings require hand-editing YAML.

Minor inconsistency in the same block: `record_globs` `default: ""` while its description says *"using .swarm/** by default"* (`plugin.yaml:198-202`).

**Fix:** three presets (Simple / Team / Studio) mapped onto the existing keys; hide the remaining 20 behind "Advanced"; put the five that a human actually changes (concurrency, cost cap, QA strictness, notifications, motion) in the settings page. The keys stay — this is disclosure, not removal.

### P2-2 — The marketplace one-liner is a feature dump

`plugin.yaml:3` is the plugin card text and names "time-travel replay & counterfactual fork", "flamegraph", "pod steering", "Artifact Studio", "Contract-Net affinity", "opt-in playbooks", and "9 static hive_* tools". Nothing in it says what the user gets. Suggested: *"Hands your goal to a team of agents that plan, build, and independently check each other's work — then reports back. Stays out of the way of normal chat."*

### P2-3 — The one always-visible status chip has two unexplained numbers and a useless tooltip

`11-panel.js:1500-1522` renders `Swarm · 1/2 · E1 · 47%`. `E1` is the campaign epoch, `47%` is prompt-cache reuse (`13-i18n.js:334-337`), and the tooltip is `t('cmd.toggle')` = *"Swarm: show or hide the panel"* — it explains none of them.

**Fix:** either drop epoch/cache from the pill (they belong in the HUD) or give the pill a real title: "2 of 5 agents active · epoch 1 · 47% cache reuse".

### P2-4 — The "needs you" explanation describes a rule the code no longer uses

`13-i18n.js:63`: `needsYouHint: 'Primary ended its last message with a question.'`

Actual rule (`_board/escalations.py:306-347`): `needs_you = human_escalations or pending Tier-3 approvals`. Prose question marks are deliberately ignored (and the CHANGELOG records replacing the `?` heuristic). The hint is shown directly under the badge (`07c-overview-panels.js:887`), so the user is told the wrong reason they were interrupted.

**Fix:** *"A teammate asked for a human decision, or an action is waiting for your approval."*

### P2-5 — The cockpit teaches nothing until a swarm exists

`11-panel.js:1456` returns `null` when there is no state, so an idle chat has no panel at all — consistent with the zero-footprint invariant and correct for noise. The consequence is that discovery rests entirely on one unlabeled hexagon. There is no first-run hint ("No swarm yet. Press **Swarm** and describe the goal."), and the settings page (P2-1) offers no pointer either.

**Fix (one-time, dismissible):** a single line inside the collapsed band the first time a session is opened, then never again.

### P2-6 — Block messages are model-only and never tell the agent to explain itself

`_hooks/state.py:88-101` returns three variants of *"Vision-Only Primary: never build, patch, or self-verify … spawn @coordinator via hive_spawn(...)"*. These are correct instructions **to the agent** and contain no "tell the user in one plain sentence why you are not editing". The user's experience of a block is therefore whatever the model improvises — commonly jargon.

**Fix:** append one clause to each block message: *"Explain this to the user in one sentence before continuing."*

---

## How many concepts a user must hold

| Surface | Count | Source | Needed by a user? |
|---|---:|---|---|
| `hive_*` tools | 9 | `schemas.py:399-402` | no (model-only) |
| Slash commands + sub-verbs | 6 + 6 | `__init__.py:241-247`, `commands.py:29-39` | 2 (`/swarm`, `/swarm off`) |
| `hive_scope` actions | 22 | `schemas.py:288-295` | no |
| `hive_memory` synonyms | 14 | `schemas.py:130-134` | no |
| Cockpit tabs | 5 | `01-state.js:120` | 2 (Overview, Members) |
| Config keys | 27 | `plugin.yaml:49-202` | 5 |
| Roles / aliases | 25 / 111 | `policies.ROLE_PROFILES`, `ROLE_ALIASES` | 0 (the coordinator picks) |
| Topologies | 9 | `plugin.yaml:96` | 0 |
| Domain packs | 11 | `domain_packs.BUILTIN_DOMAIN_PACKS` | 0 |
| Execution tiers | 3 (Primary / coordinator / specialists) | `ARCHITECTURE.md:14-17` | 1 (the user is tier 1) |
| Board nouns | scope, workstream, step, lane, claim, verdict, fact, artifact, epoch, handoff | `BOARD-API.md`, i18n namespaces | 3 (goal, task, result) |

The model-facing breadth is fine — it is the coordinator's vocabulary, not the user's. The problem is that four of the user-facing counts (commands, tabs, config, board nouns) leak that vocabulary into surfaces a person reads.

---

## Keep / Change / Defer

**No feature is purged. "Defer" means: not on the first screen, not in the default config, not in the first-run docs.**

### Keep exactly as-is
- Vision-Only Primary as the human's seat; dormancy on idle chats; composer button + `/swarm <goal>`.
- The band/strip + 5 tabs as the whole cockpit chrome; `needs_you` strictness with inline Approve/Reject.
- The Morning Executive Brief, cost/token/cache visibility, JSON bundle export.
- Mascots, pet voice, EN/AR parity — personality is a differentiator, not a defect.
- Honest limitations, privacy stance, reversible uninstall.

### Change (effort ordered, all small)
1. Installer's last three lines: `/swarm <goal>`, one example, "close the chat if you like".
2. README: "Try it in 60 seconds" above Prerequisites, two example goals (one software, one knowledge), one screenshot.
3. `/swarm status` → human digest; machine detail behind `--verbose`.
4. Command surface 12 → 4 visible tokens, aliases kept silent.
5. Arm announcement on the same turn for every entry path.
6. `notify_on_complete`: implement or rename to "Desktop notifications".
7. Per-artifact Download / Copy-as-Markdown / Save-to-project.
8. `docs/USER-GUIDE.md`; link from README and installer; rewrite the changelog's 24.0.0 entry in user language (keep the wave detail below it).
9. Config presets (Simple / Team / Studio) + five real controls in the settings page.
10. Pill legend, `needs_you` hint copy, and a one-sentence "explain it to the user" clause in block messages.

### Defer (available, undiscoverable by default)
- Campaigns/epochs as a user concept (`/swarm-goal`, `/swarm-pause`, `/swarm-resume`, epoch UI) — keep the commands, remove them from the default help.
- Flamegraph, time-travel replay, fork — Graph tab is already a power surface; do not reference them in onboarding.
- `default_topology`, `domain_pack`, `swarm_model_tiers`, `auto_model_routing`, `race_group`, `record_globs`, `tier3_overnight_policy`, `oracle_anti_tamper`, `collapse_completed_threshold`, `max_pair_bounces` — move to "Advanced".
- Mascot Studio customizer, Contract-Net affinity, playbooks, dynamic topology morphing — keep the code, drop them from the manifest description and README.
- Role picker — never surface 25 roles to a user; `auto` is correct.

---

## Evidence appendix

**A.1 Repository / scope**
```
git rev-parse HEAD                                   -> 8eec9195c4124bb68dcd78987760fdd548538908
python -c "yaml.safe_load(plugin.yaml)"              -> tools 9, hooks 18, commands 6, config keys 27
python -c "import policies"                          -> roles 25, aliases 111
python -c "import domain_packs"                      -> BUILTIN_DOMAIN_PACKS 11
```

**A.2 Desktop contract at this SHA**
```
node packages/desktop/tests/surface.test.mjs         -> 103 ok, "ALL CHECKS PASSED"
```
Includes `ok a chat with no room renders nothing` and `ok registers no route / nav / pane / status chip`.

**A.3 Installer's final message (dry-run, temp home)**
```
python scripts/install.py --dry-run
  ... config: would enable hermes-swarm in <tmp>/config.yaml
  Next: open a NEW chat — plugin tools and hooks load at session start.
        Reload the Hermes Desktop app to mount the in-session Swarm cockpit above the composer.
```
(`install.py` contains no `/swarm` string.)

**A.4 Command surface probes** (`_make_swarm_launch_handler` with a stub `ctx`)
```
/swarm                      -> 8-line usage dump incl. "Vision-Only Primary gating"
/swarm build a landing page -> "launch refused — turn injection is not enabled … enable in config.yaml:
                                plugins.entries.hermes-swarm.allow_gateway_injection: true"
/swarm status (no scope)    -> "no active scope for this session (call hive_scope(action='open') first)"
/swarm nonsense!            -> same injection error (no argument validation)
```

**A.5 Disarm + arming timing** (fresh `HERMES_HOME`, real hooks)
```
arm via "Use a swarm to build the settings page." -> armed=True, turn-1 context=None
/swarm off                                        -> "disarmed … normal tools restored"
next plain turn                                   -> context=None, armed=False      # COLD-03 fixed
--- separate session ---
turn 1 plain-text opt-in                          -> armed=True,  context=None
turn 2 "Okay continue."                           -> armed=True,  context=armed hint
```

**A.6 COLD-05 Docker corpus (regression check at HEAD; all pass)**
```
"Docker swarm mode won't start on Ubuntu 24.04."   -> False
"How do I enable Docker Swarm mode?"               -> False
"Kubernetes vs Docker swarm mode: which is simpler?" -> False
"swarm mode is enabled in docker-compose.yml"      -> False
"Use a swarm to update docker-compose.yml"         -> True   (true positive preserved)
```
Fix present at `_hooks/opt_in.py:74-104` (product term blanked before the launch regex). Note: `cold-start.json` still carries COLD-03/05 as FAIL at commit `b20c185`, and `audit-ledger.md` counts them closed **without** a `reverify-cold-*.json` receipt — the ledger's COLD row (`0` open P0/P1) is currently unsupported by any evidence file.

**A.7 `/swarm status` rendering** (`commands._render_digest` with a realistic payload) — output quoted in P1-2.

**A.8 `needs_you` rule vs UI copy**
```
_board/escalations.py:347   needs_you = bool(human_escalations) or bool(pending_approvals_early)
13-i18n.js:63               needsYouHint: 'Primary ended its last message with a question.'
```

**A.9 Audit coverage of this lens** (`audit-ledger.md:31-45`)
```
UI 0/7 answered · OS 0/8 · MKT 0/7 · OPS 0/7  -> 0 of 29 user-facing questions have evidence at this SHA
```

**Not run (stated for honesty):** live multi-agent run (no model calls permitted), headless browser verification (Playwright dependencies), and the full COLD-08 compaction repro (fix present in code at `_hooks/db_queries.py:209-218` and `_hooks/pre_tool.py:51-56,977`; not re-probed here).

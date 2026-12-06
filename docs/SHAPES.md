# Shapes

**One bus, many ways to work.** This document is the architecture plan for moving `hermes-swarm` from a single
fixed design (primary → coordinator → workers) to a coordination layer that can express most of the agentic design
patterns in the literature — without becoming an agent framework, and without claiming execution we do not own.

Status: design, not implementation. Every claim here is either a fact about the current code or a stated intention
with an acceptance test. Nothing is measured yet unless it says so.

---

## 1. The boundary, stated mechanically

The plugin has exactly five capabilities. Everything it will ever do is one of them.

| capability | mechanism in Hermes | what it gives us |
|---|---|---|
| **observe** | hooks: `subagent_start`, `subagent_stop`, `pre_tool_call`, `transform_tool_result`, `pre_llm_call`, `post_compaction` | roster, tool events, unread mail |
| **persist** | SQLite (`swarm_bus.db`, WAL) | messages, roster, claims, notes, slots, cursors, wakes, events |
| **refuse** | `pre_tool_call`; spawn validation; post validation; close gate | the only hard enforcement we have |
| **speak** | text injected into the next model call | wake line, steer, compaction rearm |
| **serve** | gateway routes reading the store read-only | `/state`, `/events`, `/say`, canvas |

There is no scheduler thread, no work queue, no executor. **Agents run when the host runs them; the bus is only what
they meet each other on.**

This has a consequence worth stating plainly, because most of the industry's vocabulary assumes otherwise: we cannot
implement `interrupt()`, `run_node()`, checkpointed supersteps, or a group-chat speaker selector. Those are executor
features. Any design that needs them is not a design we can ship.

But an agent loop already *is* an interruptible node — it pauses whenever it stops calling tools, and it resumes when
its own model is invoked again. So the patterns that matter can be re-expressed as **data and protocol** rather than
as execution.

---

## 2. The generalization

Today the plugin hardcodes one shape: room = session, members = children, rank = delegation depth, one coordinator
elected by being the oldest live direct child.

The generalization is six nouns and one permission.

| noun | definition | today |
|---|---|---|
| **Room** | a session's board. The isolation unit. | exists (`swarm_id == parent_session`) |
| **Wave** | one run of work: goal, acceptance criteria, budget, shape, state, owner | implicit — a room is open or closed |
| **Shape** | a graph of steps and edges, stored as data | hardcoded in code |
| **Step** | a unit of work with a state machine; kind `lane` (needs an agent) or `gate` (deterministic check) | `slots`, but only as a spawn plan |
| **Artifact** | a typed, named output (`plan`, `patch`, `report`, `verdict`, `test-log`) with a producer and a schema | messages with a `kind`, unstructured body |
| **Gate** | a predicate over the store that must pass before a step counts as done | one gate exists: `verdict` |
| **Pen** | the permission to mutate the shape. Exactly one holder at a time. | implicit: whoever is the coordinator |

**The coordinator is not a job title. It is whoever holds the pen.**

That single move collapses three patterns into one mechanism:

- *coordinator* = the pen holder decides which step runs next;
- *hierarchical decomposition* = the pen holder delegates the pen for a sub-shape;
- *handoff* = the pen moves to another lane, with an artifact as the baton.

The invariants that made the current design safe survive unchanged: one room per session, append-only messages, reads
never write, handlers never raise, `hive_*` namespace. What changes is that *rank follows from the step you are
executing*, not from how deep the host spawned you.

---

## 3. Pattern coverage — the honest matrix

The industry names are canonical (Google Cloud's design-pattern guide, ADK workflows, Antigravity's teamwork
documents). We do not invent new names for them; we say which ones we can enforce and how.

| pattern | expressed as | what enforces it | verdict |
|---|---|---|---|
| **Single agent** | no wave | nothing needed | **supported** (do nothing) |
| **Sequential / pipeline** | `s1 → s2 → s3`, artifact on each edge | adjacency: a step may not start until its inbound artifacts exist | **supported** (new) |
| **Parallel / fan-out** | one step, `n` lanes, a join step | join waits for `n` results; the budget caps `n` | **supported** (already: `n=`) |
| **Loop / iterative refinement** | back-edge with `max_iterations` + `until` gate | attempt counter on the edge; the gate blocks the exit | **supported** (new) |
| **Review & critique** | producer step + judge step + verdict gate | verdict must come from a lane that is not the producer, and cite the seq it judges | **partial today** (verdict exists; evidence missing) |
| **Coordinator** | pen holder chooses the next ready step | the allowed-moves set is computed from the shape; anything else is refused | **supported** (already, formalized) |
| **Hierarchical decomposition** | a lane step whose body is its own sub-shape | depth is a per-step budget, not a global 2 | **not supported** (depth 2, one coordinator) |
| **Swarm / debate** | k lanes on one channel, r rounds, a judge or a human to stop | channel-scoped addressing + a judge gate for convergence | **structural support only** — convergence needs a judge lane; the bus cannot judge quality |
| **Handoff** | `hive_handoff(to, artifact)` moves the pen, optionally to a fresh lane | the pen is a row; the write is refused for everyone else | **supported** (new) |
| **ReAct** | the host's own agent loop | nothing to enforce; the bus records the trajectory | **n/a by design** — we do not wrap the loop |
| **Human-in-the-loop** | step state `awaiting` + `request_input` + owner resolve | nothing proceeds while a step is `awaiting`; the owner action is the only release | **partial today** (`open_gate`/`approve` exist; no waiting state) |
| **Graph / dynamic workflow (arbitrary code)** | — | — | **not supported, and won't be.** We store a graph and enforce adjacency; we do not execute code. Saying otherwise would be the false claim |

Two rows deserve emphasis because they are where vendors oversell:

- **Debate / swarm pattern.** We can give N agents a channel, rounds, and a stopping rule. We cannot make them
  converge. The stopping rule is a judge lane's verdict or a human's decision. That is an honest architecture, and
  it is also what the literature says: free-form multi-agent conversation is the most expensive and least reliable
  pattern in the set.
- **Dynamic workflows.** ADK can run arbitrary Python as a node. We cannot, because we are not the runtime. What we
  can do is let a *gate* call a deterministic function we ship (file exists, tests exited 0, claim released). That is
  a smaller promise and a real one.

---

## 4. Data model

Four tables and two columns. Additive: a room with no wave behaves exactly as it does today, so the `/state` contract
does not change and 5.0.0 boards keep working.

```sql
-- one run of work in a room
CREATE TABLE waves (
  id            INTEGER PRIMARY KEY,
  swarm_id      TEXT NOT NULL,
  goal          TEXT NOT NULL,
  acceptance    TEXT,                 -- what "done" means, in words
  shape_name    TEXT NOT NULL,        -- 'chain', 'fanout', 'review-loop', 'teamwork', … or 'legacy'
  shape_json    TEXT NOT NULL,        -- the graph, as declared
  state         TEXT NOT NULL,        -- planning|running|blocked|closing|closed|abandoned
  pen           TEXT,                 -- member session id holding the pen
  budget        TEXT,                 -- json: lanes_max, depth_max, wall_clock, messages_max
  created_ts    INTEGER NOT NULL,
  closed_ts     INTEGER
);

-- a node in the shape
CREATE TABLE steps (
  id          INTEGER PRIMARY KEY,
  wave_id     INTEGER NOT NULL,
  name        TEXT NOT NULL,          -- 'extract', 'critique', 'audit-1'
  kind        TEXT NOT NULL,          -- lane | gate
  role        TEXT,                   -- what a lane may do: producer|judge|explorer|worker|orchestrator
  goal        TEXT,                   -- what this step must produce
  outputs     TEXT,                   -- json: [{name, type, schema_ref, required}]
  state       TEXT NOT NULL,          -- planned|ready|running|awaiting|done|failed|skipped
  assignee    TEXT,                   -- roster session id, when running
  attempt     INTEGER NOT NULL DEFAULT 1,
  max_attempts INTEGER NOT NULL DEFAULT 1,
  started_ts  INTEGER, ended_ts INTEGER,
  UNIQUE (wave_id, name)
);

-- an edge carries artifacts and may be conditional
CREATE TABLE edges (
  id        INTEGER PRIMARY KEY,
  wave_id   INTEGER NOT NULL,
  from_step INTEGER NOT NULL,
  to_step   INTEGER NOT NULL,
  when_json TEXT,                     -- optional condition, evaluated by the bus
  label     TEXT                     -- 'on-pass', 'on-fail', 'retry'
);

-- a typed output, addressed to a step
CREATE TABLE artifacts (
  id        INTEGER PRIMARY KEY,
  swarm_id  TEXT NOT NULL,
  wave_id   INTEGER NOT NULL,
  step_id   INTEGER,
  name      TEXT NOT NULL,            -- 'patch', 'review', 'test-log'
  type      TEXT NOT NULL,            -- plan|result|patch|report|verdict|evidence|handoff
  body      TEXT NOT NULL,            -- capped; long bodies stay in the file they name
  meta      TEXT,                     -- json: paths, seqs, commit shas, command + exit code
  producer  TEXT NOT NULL,            -- member session id
  created_ts INTEGER NOT NULL
);
```

Two columns on existing tables:

- `messages.step_id` — which step a post belongs to (null for ordinary chat);
- `roster.step_id` — which step a member is currently running.

`slots` is not deleted. It becomes the spawn plan that *precedes* a shape (`hive_plan` keeps working, and a plan with
no wave is a wave with `shape_name='legacy'`).

**Migration.** Existing rooms get one wave, `shape_name='legacy'`, with the coordinator and each member as steps in
their current states. Nothing reinterprets old mail; `step_id` is null on all of it.

### 4.5 Order, identity, ownership — the preconditions

Four properties must exist before a shape means anything. None is in the schema above, one is missing from the current
store, and the literature is blunt about why they come first.

**One sequence per wave.** Today `messages`, `events`, `claims` and `notes` each have their own rowid, so nothing
establishes that a message caused a tool call. Without a total order there is no trajectory — only an archive, and no
way to grade a run or to say where it first went wrong. Every event kind therefore writes a row into one counter:

```sql
CREATE TABLE trail (                 -- the trajectory, per wave
  seq       INTEGER PRIMARY KEY,     -- monotonic within a wave, assigned by the bus
  swarm_id  TEXT NOT NULL,
  wave_id   INTEGER NOT NULL,
  actor     TEXT,                    -- member session id
  kind      TEXT NOT NULL,           -- message|tool_call|claim|result|verdict|wake|state
  ref_table TEXT NOT NULL,
  ref_id    INTEGER,
  caused_by INTEGER,                 -- seq of the event that caused this one
  ts        INTEGER NOT NULL
);
```

Agents cannot be trusted to declare causality, so `caused_by` is best-effort: the bus fills it from cursor order (the
post a lane had just read), and a lane may cite `input_refs` explicitly in `hive_result`. Null is honest; a guess
presented as fact is not.

**Idempotency is a constraint, not a promise.** A retried result must not create a second artifact, and a retried
spawn must not create a second lane. Two mechanisms: `UNIQUE (producer, step_id, attempt)` on `artifacts`, so a repeat
replaces rather than appends; and a bus-minted `lane_key` handed to every member before it starts, echoed on every
result. A2A leaves duplicate detection to a `MAY` on `messageId`; here it is an index.

**A lease with a generation.** An expired claim can be re-taken while its first holder is still alive and about to
write. So every claim carries `lease_gen`, bumped on re-take, and a write from a stale generation is refused instead
of silently accepted. `claims` also gains `heartbeat_ts`, because a stale claim and a free claim look identical
otherwise — and "crashed" and "cancelled" are different facts a wave must be able to tell apart.

**No silent merges.** LangGraph may apply a non-commutative reducer to a key because exactly one writer owns a
superstep. A bus has many writers. So a note declares its merge mode once, and the raw write is never rewritten:

| mode | meaning | who may write |
|---|---|---|
| `append` | every write kept, in order | anyone |
| `lww` | last write wins; the old value stays in history | owner |
| `once` | first write wins, later writes refused | owner |
| `replace(base)` | overwrite only if `base` still matches — optimistic concurrency | owner |

A patch whose base is stale is rejected, not merged. Without that rule, two lanes that disagree are indistinguishable
from one lane that changed its mind.

### 4.6 Status is an event, not a column

Borrowed from A2A's `TaskStatus` and from the same instinct that makes an append-only log trustworthy: a state change
carries a reason, an actor and a time, and is never a silent overwrite.

```
submitted → claimed → working → (done | failed | rejected | cancelled)
                            ↘ input_required → working
```

`rejected` and `failed` are kept apart on purpose: declined before doing the work is not the same fact as attempted
and erred, and conflating them is how a board starts lying about who is in trouble. `cancelled` is idempotent and a
no-op on a terminal step, and every terminal step is immutable — a refinement is a new step in the same wave, never a
reopened one.

---

## 5. Tools

Six new handlers, seventeen kept. No tool is removed, because every existing one still has a job inside a shape.

| tool | who may call | what it does |
|---|---|---|
| `hive_shape` | pen holder | declare or replace the wave's shape. Validates: acyclic except declared loops, every gate reachable, outputs referenced by an edge exist. Refuses an edge to a step that cannot start. |
| `hive_brief` | any lane, for itself | **the agent-experience tool.** In one call: the step's objective, its `output_format`, its `allowed_tools`, its `out_of_scope`, the artifacts it must consume (inline, capped), the artifacts it must produce, the gate it must pass, who to report to, and the exact set of legal next moves. Replaces "read the whole room and guess". |
| `hive_result` | any lane, for its step | post a typed artifact against a step, with `lane_key` and `base` for idempotency. Validates against the declared output schema. A repeat for the same attempt replaces; a stale `base` is refused. On success the bus evaluates the step's outbound gates. |
| `hive_step` | pen holder, or the lane's own step | transition: `start`, `complete`, `fail`, `skip` — each with a reason. Illegal transitions are refused with the legal set. |
| `hive_gate` | anyone, evaluates only | evaluate a gate now and return pass/fail **plus what would make it pass**. Used by agents before they claim done, and by the bus internally. |
| `hive_await` | any lane | declare the step `awaiting`, naming the question **and how the lane comes back** (`resume: fresh` or `continue`). A child that asked and exited cannot be resumed by a message, so the answer must wake a lane — otherwise `awaiting` is a flag over an empty seat. |
| `hive_handoff` | pen holder | offer the pen to another member with a `handoff` artifact. The receiver **accepts or declines**: control transfer is cooperative and refusable, never an assignment someone cannot refuse. `fresh=true` retires the current lane first — the milestone-successor pattern. |

Deliberately **not** added: `hive_run` (an executor), `hive_loop` (the loop is an edge + a counter), `hive_parallel`
(fan-out is `n`), `hive_select_speaker` (that is a pen decision, not a primitive).

### 5.1 The delegation contract, as four required fields

Anthropic's published failure is the best evidence available for what a spawn must carry: a lead asked for "research
the semiconductor shortage", one subagent investigated the 2021 automotive chip crisis and two others duplicated the
same current work. Their fix is a contract, not a better model — objective, output format, tools and sources, explicit
boundaries. So the four become required fields on a step, validated at spawn:

| field | why it is required | what refusing looks like |
|---|---|---|
| `objective` | a vague task produces duplicated work | `hive_register` refuses without it |
| `output_format` | must be machine-checkable, or synthesis cannot verify completeness | a JSON Schema or an exact section list |
| `allowed_tools` | tool scoping is the only scoping a model respects | enforced at the tool-call gate, not in prose |
| `out_of_scope` | the boundary is what stops a lane from doing its neighbour's job | a short list, checked by `contract(step)` |

Effort scaling belongs in the same place, because agents cannot self-calibrate it: Anthropic found early agents
spawning fifty subagents for simple queries and had to hardcode numbers into the prompt (1 agent / 3–10 tool calls for
fact-finding; 2–4 subagents / 10–15 calls each for a comparison; more than 10 only for open research). We can do
better than a prompt rule — that is precisely the `budget` gate, refusing rather than requesting.

`hive_plan` becomes a thin wrapper: it declares a `chain`/`fanout` shape from a prose plan. `hive_close` gains one
rule — a wave may not close while any step is `running` or `awaiting`, or any gate is unmet.

---

## 6. Gates — the only hard part

An instruction is a request. A gate is a refusal. Everything that must be true must be a gate, because model
compliance is probabilistic and this is the one place the plugin can be certain.

| gate | reads | passes when |
|---|---|---|
| `artifact(step, name)` | `artifacts` | the named artifact exists and was produced by that step |
| `verdict(step)` | `artifacts` + `messages` | a `verdict` artifact with `subject=PASS` cites this step's `task_done` seq, produced by a lane that is **not** the producer |
| `evidence(command, exit)` | `events` ring | a real tool event exists for that command with that exit code — not a claim about it |
| `claims_free(items)` | `claims` | none of the named items is held by a non-terminal lane |
| `no_open_questions(to)` | `messages` | no unresolved `question` addressed to that member |
| `human(step)` | `waves.pen` + owner action | the room's parent posted `approve` for this step |
| `all(steps)` | `steps` | every step in a set is `done` or `skipped` |
| `judge(step)` | `artifacts` | shorthand for `verdict` + `evidence` together |
| `contract(step)` | `steps.outputs` + artifact meta | the result names its objective, lists the tools it used, and stayed inside `out_of_scope` |
| `question_answered(step)` | `messages` | every `question` this step raised has a reply and a resolution note |
| `stall(no_progress = n)` | `trail` | the last n events for this step are repetitions or status-only — Magentic-One's progress ledger, made mechanical |
| `budget(lanes, calls)` | `waves.budget` + counts | the wave is inside its envelope; this is what actually refuses the 51st spawn |

Two rules that make gates usable by agents rather than only by auditors:

1. **A failed gate returns the legal way to pass it.** `{"ok": false, "gate": "evidence", "need": "run the test
   command and post its exit code — a claim is not evidence"}`. Errors are the protocol documentation.
2. **Gates are cheap and read-only.** They never write, never spawn, never wait. A gate that needs judgement is a
   lane with `role='judge'` whose output is a `verdict` artifact — a person in agent clothing, not a magic predicate.
3. **Done is asserted, never inferred.** A join gate may *read* that all n steps are terminal, but "the wave is over"
   is a claim by a named closer. A barrier a log cannot enforce is a barrier a slow lane can breach; so `hive_close`
   requires an explicit close from the pen holder and refuses while any step is `running` or `awaiting`.
4. **Every gate applies at the tool boundary too.** In a multi-agent chain, a per-agent input check only ever fires for
   the first agent and a per-agent output check only for the last; the middle of the chain is unguarded. The
   `pre_tool_call` gate is therefore the load-bearing one, and a step's `allowed_tools` is enforced there, not in prose.

---

### 6.5 What a bus can actually see

The MAST taxonomy (Cemri et al., 14 modes in 3 categories, 1,642 traces across 7 frameworks) is the useful yardstick,
because it was derived from real failures rather than invented. Mapped onto what this plugin can record:

| mode | detectable here? | what it needs |
|---|---|---|
| FM-1.1 disobey task spec | one field | structured `acceptance` constraints + a judge lane |
| FM-1.2 disobey role | **yes** | `role` + `allowed_tools` on the step; a tool call outside the set is mechanical |
| FM-1.3 step repetition | **yes** | a `(tool, args_hash)` counter persisted at write time — the 50-event ring destroys lookback, so never compute it after the fact |
| FM-1.4 loss of conversation history | **no** | truncation happens inside a context window we do not own |
| FM-1.5 unaware of termination | one field | a declared `stop_condition` on the wave |
| FM-2.1 conversation reset | one field | `context_epoch` on messages |
| FM-2.2 fail to ask for clarification | **no** | semantic; the absence of a question proves nothing |
| FM-2.3 task derailment | one field | `step_id` on messages and tool calls; off-plan becomes a candidate set |
| FM-2.4 information withholding | **no** | silence is unobservable from traffic alone |
| FM-2.5 ignored another agent's input | one field | `input_refs` on results |
| FM-2.6 action–reasoning mismatch | one field | an `intended_action` recorded beside the tool call |
| FM-3.1 premature termination | one field | `required` on steps; done-with-a-required-step-unclaimed is computable |
| FM-3.2 weak verification | one field | `verdict` carrying its criteria and evidence reference |
| FM-3.3 no verification | **yes** (done with zero verdicts) | — |
| FM-3.3 incorrect verification | **no** | needs an oracle that executes the artifact |

Three of fourteen need the runtime or a mind-reader, ten need one field each, and correctness is never visible to the
bus at all — it only ever arrives as a verdict written by something that ran the thing. That sentence is the reason
`teamwork`'s gates matter more than its role names.

## 7. Judgment calls and what we deliberately do not build

| decision | reasoning |
|---|---|
| **Shapes are data, not code** | a shape that needs code is a feature that needs a release; a shape in JSON can be written by a coordinator at runtime, shipped as a template, or produced by a user. `ORCHESTRATION-MODES.md` already said a mode should be a policy block, not a fork of `bus.py`; this is that, made executable. |
| **No executor** | we do not own the loop. An executor we cannot interrupt is a lie with a scheduler attached. |
| **No sandbox** | the host's tool permissions are the sandbox. A plugin-level sandbox would be security theatre. |
| **No token accounting** | we cannot see token counts from inside a hook. We will publish what we *can* count — messages, tool calls, bytes, wall clock — and label them as such, never as cost. |
| **No A2A / federation** | a single-user local plugin serving an Agent Card that advertises JSON-RPC is disprovable in thirty seconds by anyone who tries it. Borrow the *data model* — task states, message-vs-artifact, idempotent cancel, `ttl`/`pollInterval` on claims — and say "borrows A2A's vocabulary" in exactly those words, once, in the README. |
| **No LLM speaker selector** | choosing the next speaker per turn costs a model call per turn and requires a driver we are not. The pen holder choosing a ready step is the same decision made once per step, at a boundary we can enforce. |
| **No marketplace** | six templates and one tool beat a registry nobody can validate. |
| **Keep the rank matrix** | permissions still come from one place. A shape changes *which* rank a step grants, never *how* ranks are checked. |

---

## 8. The shipped shapes

Six templates, each a JSON file in `packages/plugin/shapes/`, each with a test that builds it and asserts its gates
refuse the wrong thing. They are the answer to "support most patterns" that a user can actually exercise.

| template | steps | gates | maps to |
|---|---|---|---|
| `solo` | one lane | — | single agent |
| `chain` | `a → b → c` | `artifact` on each edge | sequential |
| `fanout` | n lanes → join → synthesise | `all` | parallel, map-reduce |
| `review-loop` | produce → critique → revise (≤3) | `verdict` + `evidence` | review & critique, iterative refinement |
| `debate` | k positions → judge → synthesis | `verdict` from a non-participant | swarm pattern |
| `teamwork` | brief → orchestrator → explorers/workers → critic/challenger/auditor → success audit | adversarial set: `evidence`, `verdict`, `claims_free` | the Antigravity teamwork import |

`teamwork` is the interesting one, because it is the shape the industry converged on for long-horizon work: a
scoping phase that produces an approved brief artifact, milestone decomposition, exclusive file ownership, and
**verification by agents that did not do the work**. We can express all of that as data plus gates. What we cannot
express is its dedicated project directory — that needs the per-lane worktree work in §10.

---

## 9. Risks, stated without comfort

1. **Compliance is the ceiling, not the design.** Every pattern here is a protocol the agent must follow, enforced
   only where it touches a gate. A shape with no gates is documentation. Mitigation: the shipped templates put gates
   on every edge that matters, and `hive_close` refuses without them.
2. **Cost multiplies per lane.** Published multi-agent systems run several times the tokens of a single agent for the
   same task; the orchestration overhead is real. We do not yet measure tokens. Mitigation: publish what we count,
   cap lanes per wave, and make `solo` the default shape so the expensive ones are chosen, never accidental.
3. **Context degradation is the real enemy of long waves.** The fix that works in practice is not a bigger context,
   it is handing off to a fresh lane with an artifact. `hive_handoff(fresh=true)` exists for that reason and the
   `teamwork` template uses it at every milestone.
4. **Over-abstraction kills adoption.** If authoring a shape takes more effort than just writing five briefs, nobody
   will author one. Mitigation: six templates, one tool, and a shape that can be declared in prose and coerced into a
   `chain` when the model is lazy.
5. **Novelty risk.** Every name here is borrowed. That is deliberate: a reader who knows ADK, LangGraph or Antigravity
   should recognize the pattern, and the doc should say so rather than rename it.

---

### 9.5 Metrics that survive scrutiny

The failure mode of multi-agent dashboards is that every number goes up when the system gets worse. These are chosen
to avoid that, and each is reported only beside the thing that keeps it honest.

| metric | proves | must be reported with |
|---|---|---|
| `done_rate` | how often a wave terminates by its own claim | `unverified_completion_rate` — because `task_done` is self-reported, and premature termination raises `done_rate` while lowering messages-per-done |
| `unverified_completion_rate` | done with zero verdict rows — the closest proxy for FM-3.3 | the verdict columns' existence; it proves the verifier was absent, not that the output was wrong |
| `redundant_work_rate` | repeated `(tool, args_hash)` in a wave — a proxy for FM-1.3, the most frequent MAST mode at 15.7% | a floor on legitimate re-reads |
| `claim_conflict_rate` | coordination contention, invisible in message counts | the resolution outcome; a conflict is not automatically a failure |
| `verdict_fail_rate` | the verifier is awake | a seeded-defect check — a verifier that always passes reports 0 and looks perfect |
| `time_to_first_post`, `post_completion_turn_count` | ramp-up and overrun | — |

Not metrics: tasks attempted, agents spawned, messages exchanged. They rise monotonically with activity, and activity
rises with failure.

Two hard limits worth writing down once: attribution accuracy at step level tops out around 14% in the published
literature, so anything this plugin calls a "root cause" is a *candidate with an evidence pointer*, never a verdict;
and a metric shown to the agents becomes a target, so the metrics stay read-only and outside the optimisation loop.

## 10. Roadmap

| release | content | proof |
|---|---|---|
| **6.0.0 — shapes** | first the preconditions: the shared `trail` sequence, `lane_key` uniqueness, `lease_gen` on claims, merge modes on notes. Then the four tables, `messages.step_id`, `roster.step_id`, `hive_shape`, `hive_brief`, `hive_result`, `hive_step`; `hive_close` refuses non-terminal steps; six templates; board renders steps read-only | one test per template; a step cannot start before its inbound artifact exists; a duplicated `hive_result` produces one artifact, not two; a stale `lease_gen` write is refused |
| **6.1.0 — gates** | `hive_gate`, `hive_await`; evidence gate against the events ring; judge lanes; adversarial sets for `teamwork`; every refusal returns the legal moves | a test that a fabricated "tests passed" claim fails `evidence`; a test that a producer cannot judge itself |
| **6.2.0 — the human door** | `awaiting` state; owner `approve`/`resolve`/`reject`; resume by re-briefing the lane; the band shows what waits on the human and for how long | a test that nothing closes while a step is awaiting; a test that a stale approval does not release a newer step |
| **6.3.0 — trace and evaluation** | append-only `traces` view over messages+events+artifacts; JSONL export; metrics that are honest (messages per done-step, verdict FAIL rate, claim conflicts, time-to-first-post, orphaned claims); a trajectory fixture format | a replay test: a recorded wave re-evaluates to the same gates |
| **7.0.0 — isolation and depth** | per-lane `git worktree` so `hive_diff` attributes by path prefix instead of by claim; depth as a per-step budget so hierarchical decomposition is real; more than one wave per room | a test that two lanes on worktrees cannot see each other's edits |

Ordering reasoning: shapes before gates, because a gate without a step has nothing to refuse; gates before the human
door, because approval is a gate; trace last among the small ones, because it needs all three to be worth recording.

---

## 11. Open questions — to be answered by measurement, not argument

1. Does `hive_brief` reduce messages per completed step? (baseline: count messages between `subagent_start` and
   `task_done` today)
2. Does the evidence gate reduce false "verified"? (baseline: verdict PASS where no matching tool event exists)
3. What is the real cost of a `review-loop` run versus `chain`, in messages and wall clock?
4. Do agents author a shape, or do they always fall back to prose? (the adoption risk, measured)
5. Does `fresh=true` handoff at milestones measurably reduce re-reads of the room?

---

## Sources

- Google Cloud Architecture Center, *Choose a design pattern for your agentic AI system* (single agent; sequential,
  parallel, loop, review-and-critique, iterative refinement, coordinator, hierarchical decomposition, swarm; ReAct;
  human-in-the-loop).
- Google ADK: *Workflows* (graph, dynamic, collaborative, template), *Collaborative agent teams* (chat / task /
  single-turn modes, context isolation), *Human input*, *Tool confirmation*, *Retries and timeouts*, *State*,
  *Evaluation*.
- Antigravity, *Teamwork agent teams*: Sentinel / Project Orchestrator / Explorers / Workers, and the adversarial
  gates Critic / Challenger / Auditor / Success Auditor; execution paths; two-phase scoping; structured artifacts;
  integrity modes; exclusive file ownership.
- LangGraph: *Graph API* (supersteps, channels/reducers, `Send`, `Command`), *Checkpointers* (thread ids, checkpoint
  namespaces, pending writes), *Interrupts*, *Time travel*, *Fault tolerance*, *Subgraphs*, *Multi-agent*; and the
  empirical study of 443 deployed LangGraph systems (arXiv 2612.05071): 67.3% are fixed workflows or single-agent,
  40.7% overstate their agent multiplicity.
- OpenAI Agents SDK: *Handoffs*, *Multi-agent* (`Agent.as_tool`), *Guardrails*, *Tracing*, *Sessions*. Anthropic:
  *How we built our multi-agent research system* (90.2% over single-agent on their internal eval, ~15× chat tokens;
  delegation contract = objective + output format + tools + boundaries), *Building effective agents*. Claude Code:
  *Sub-agents* (isolated context, roster snapshot, `PreToolUse` as the backstop), *Agent teams*.
- CrewAI (*Crews*, *Processes*, *Tasks*, *Flows*, *Memory*), AutoGen AgentChat (*Teams*, *Selector group chat*,
  *Swarm*, *Termination*, *Magentic-One* ledgers), AG2 (*Group chat*, *Declarative handoffs*, *Context variables*),
  MetaGPT (arXiv 2308.00352: SOP pipeline, section-typed artifacts, the role ablation, and its own limitation that a
  run cannot be interrupted or checkpointed per role).
- A2A v1.0.0 specification (Task/TaskState/Message/Part/Artifact, idempotency §3.3.1, cancel semantics) and MCP
  (2025-06-18 architecture; 2025-11-25 experimental tasks, `ttl`/`pollInterval`).
- Cemri et al., *Why Do Multi-Agent LLM Systems Fail?* (arXiv 2503.13657, MAST: 14 modes, 3 categories, κ=0.88 human
  agreement) and the MAST `definitions.txt`; *Which Agent Causes Task Failures and When?* (arXiv 2505.00212, 53.5%
  agent-level / 14.2% step-level attribution); Google ADK *Evaluate* (`EXACT`/`IN_ORDER`/`ANY_ORDER` trajectory
  scoring, report-only efficiency criteria); OpenTelemetry GenAI semantic conventions (`gen_ai.*`).
- This repo: `docs/ORCHESTRATION-MODES.md` (the five questions a mode answers), `docs/ARCHITECTURE.md`,
  `docs/PARITY.md`.

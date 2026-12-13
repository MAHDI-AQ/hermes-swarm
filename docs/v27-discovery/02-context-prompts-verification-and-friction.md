# v27 discovery 02 — context, prompts, verification and friction

**Read-only audit. No runtime code, test, config or git state was modified.**

| | |
|---|---|
| Repository | `hermes-swarm-native` |
| Branch / frozen SHA | `v25.1-invisible-plumbing` @ `dfa85db` |
| Tag | `v26.0.0` |
| Domains | CTX (10), FRIC (10), VER (10), UX (10) |
| Questions answered | 40 / 40 |
| Evidence refs | 93, each mechanically re-verified against the working tree |
| Scorecard | `scorecard-02.json` (40 entries, same data) |

## Method and provenance

Every answer was produced by reading the code path the question names, then running a small
read-only probe where the question asks for a number. No probe wrote to the repository, the
coordination store, the Hermes home or git state; probes that needed a database or a git
repository used a throwaway copy under the session scratch directory. Each cited `file:line`
was re-checked mechanically after drafting: the renderer for this report re-reads every cited
line from the working tree and refuses to emit the report if a quote does not match its line.
Where a question's own line hint is stale, the answer cites the real line and says so — for
example the brief points `_on_pre_verify` at `post_tool.py:801`; it is at `:841`.

Classification vocabulary is the one in `QUESTION-BANK.md`; severity is P0 (data loss,
false-green verification, silent instruction loss) through P3 (cosmetic or already correct).

## Bottom line

Of 40 questions, **4 are solid**, **15 leak friction**, **13 are half-wired**, **5 are silent bugs** and **3 are missing capabilities**. Two P0s matter more than everything else here:

1. **`VER-01` — the verifier judges the wrong directory.** Worktrees are provisioned only for
   writers (`_tools/spawn.py:1033`), so a read-only judge gets no worktree and therefore no cwd
   (`_runner/spawn.py:532`); it runs in the parent's `project_root` while the coder's edits wait
   on the integrate branch until close. Step-level verification is, structurally, verification
   of the pre-change tree.
2. **`CTX-05` — steers are silently dropped.** The wake renders the newest 20 unread messages
   (`wake_steer.py:596`) but advances the watermark past *all* unread ids (`:644-654`), so a
   steer older than 20 posts is marked delivered and never shown again.

The next tier is quieter but expensive: refusals that do not say what to do next (18.6% of
`_fail()` calls carry a `next=`), evidence that any exit-0 command satisfies (`python --version`
passes the gate), no combined-tree test between per-worktree greens and `project_root`, and a
coordinator prompt that contradicts itself on the same line twice.

## Counts

| Classification | CTX | FRIC | VER | UX | Total |
|---|---|---|---|---|---|
| SOLID | 1 | 1 | 1 | 1 | 4 |
| FRICTION | 4 | 6 | 2 | 3 | 15 |
| HALF_WIRED | 3 | 2 | 3 | 5 | 13 |
| SILENT_BUG | 1 | 1 | 2 | 1 | 5 |
| MISSING | 1 | 0 | 2 | 0 | 3 |
| **Total** | 10 | 10 | 10 | 10 | **40** |

| Severity | Count | Ids |
|---|---|---|
| P0 | 2 | CTX-05, VER-01 |
| P1 | 10 | CTX-03, CTX-04, CTX-07, CTX-08, CTX-09, UX-03, UX-05, VER-02, VER-03, VER-06 |
| P2 | 21 | CTX-01, CTX-06, FRIC-02, FRIC-03, FRIC-04, FRIC-05, FRIC-07, FRIC-08, FRIC-09, FRIC-10, UX-01, UX-02, UX-06, UX-08, UX-09, UX-10, VER-05, VER-07, VER-08, VER-09, VER-10 |
| P3 | 7 | CTX-02, CTX-10, FRIC-01, FRIC-06, UX-04, UX-07, VER-04 |

## Kill list (ranked)

- **P0 · CTX-05** (SILENT_BUG) — The wake renders only the newest 20 unread messages but advances the wake watermark past every unread id and marks every unread steer delivered, so a steer older than the newest 20 posts is neither shown to the model nor ever re-delivered.
- **P0 · VER-01** (SILENT_BUG) — A worktree-isolated coder's edits live only in its own worktree (and, after submit, on the integrate branch), while the @verifier step is spawned read-only, gets no worktree and therefore no cwd, so its shell and read_file run in the inherited parent cwd - project_root - where the coder's changes do not exist yet.
- **P1 · CTX-03** (FRICTION) — After compaction a lane is re-armed with a digest of swarm state, goal, plan, task names and claims only, so worktree_path, allowed_paths, acceptance and step_id disappear from the prompt while the warm-wake path never re-emits the packet that carried them.
- **P1 · CTX-04** (FRICTION) — The coordinator packet tells the model to start a wave in ONE hive_spawn(workers=[...]) call and, on the very next line, to run one hive_spawn per tool call and avoid batching - the same self-contradiction appears twice - while two competing QA taxonomies are stated as policy in the same packet.
- **P1 · CTX-07** (HALF_WIRED) — The Reflexion loop cannot close: rules are only ever inserted as 'quarantined', promote_eligible_rules() has zero production callers, record_rule_outcome() is likewise never called, and injection is additionally gated behind playbooks_opt_in (default false), so no learned rule can reach a packet.
- **P1 · CTX-08** (HALF_WIRED) — Blinding strips the objective prose, the context_pack notes and the workspace tree, but 'Active hive_memory facts' and the whole message board stay unfiltered, so a blinded breaker/critic/security judge still reads the author's recorded rationale.
- **P1 · CTX-09** (MISSING) — No diff is ever handed to @verifier: the packet emits only a relative 'Review scope (read-only)' path list, and the only unified-diff generator in the tree (shadow_git.diff, 60,000-char cap) has zero callers, so a 400-line change must be re-read file by file.
- **P1 · UX-03** (HALF_WIRED) — `/swarm-goal <new goal>` is not a course correction: it inserts a new campaign row at epoch 0 and nothing else - it never edits or reprioritises steps, never steers or wakes a running lane, never cancels conflicting completed work, and its ON CONFLICT clause cannot dedupe because every call mints a fresh campaign id.
- **P1 · UX-05** (HALF_WIRED) — The Desktop needs_you card is a real four-button resolution surface wired to POST /say (which both resolves the escalation and wakes the lane), but the CLI only prints a one-line summary whose call to action is 'answer it in the Swarm panel (Desktop)' - a plain chat reply cannot resolve anything.
- **P1 · VER-02** (MISSING) — No agent and no gate ever runs the test suite on the combined tree: each coder's submit merges its branch into the integrate branch, and integrate_scope_worktrees later merges that branch into project_root, with zero test or gate evaluation anywhere between the two merges.
- **P1 · VER-03** (SILENT_BUG) — With evidence_cmd empty, gate_eval accepts any recorded exit=0 evidence whose tree hash matches the delta tree, and the only filter is a ~40-verb read-only denylist - so python --version, node -v, pytest --collect-only and python -c "print(1)" all satisfy the gate.
- **P1 · VER-06** (MISSING) — compile_work_packet never emits git_base_sha, base_sha or any base..head diff hint to a verifier, even though steps.git_base_sha is stored and accepted at step creation, so deleted or weakened tests have no base to diff against from the packet.

---

## Domain 4 — Context engineering, prompt quality and KV-cache economics (`CTX-01..CTX-10`)

### CTX-01 — True cold-session token footprint

**Classification:** `FRICTION` · **Severity:** `P2`

**Finding.** Every Hermes chat, including one that never mentions the swarm, carries all nine hive_* tool schemas, because register() forces defer="never" on every public tool at plugin load while the swarm prompt section is correctly empty for that same session.

**Analysis.** Registration is not gated on activation: __init__.py:197 loops PUBLIC_HIVE_TOOL_NAMES and :206 forces defer="never", so the host cannot defer the schema and the model sees nine tools it must not use. The prompt side is clean (pre_llm.py:933 returns an empty string for a cold session), which isolates the entire cold-chat cost to the tool block. That block is the largest single prompt artifact in the product: 16,838 chars compact, 18,211 chars default-serialized, i.e. 4.2k-4.6k tokens burned in every non-swarm conversation. Fix direction: honour the host defer default unless the session is armed, and/or collapse the surface to a two-tool front door (hive_scope, hive_spawn) that lazily exposes the rest.

**Evidence.**

- `packages/plugin/__init__.py:206` — `reg_kw["defer"] = "never"`
- `packages/plugin/__init__.py:197` — `if name not in _rs.PUBLIC_HIVE_TOOL_NAMES or name in seen_tools:`
- `packages/plugin/_hooks/pre_llm.py:933` — `return _ROOT_PROMPT_PREFIX if sticky else ""`

**Metric.** 9 tools registered; 16,838 chars compact JSON / 18,211 chars with default separators = ~4,209-4,553 tokens per request; system-prompt section for a cold non-swarm session = 0 chars; 18 hooks + 6 commands also registered unconditionally.

**Probe.** `HERMES_HOME=<scratch> python3 (stub ctx -> plugin.register(ctx)): 'tools 9 chars 18211 tokens~ 4552 defers {never}'; _system_prompt_section({'platform':'desktop','session_id':'cold_nonswarm_xyz'}) -> ''`

### CTX-02 — KV-cache prefix stability on turn 2+

**Classification:** `SOLID` · **Severity:** `P3`

**Finding.** Turn 2+ appends exactly one wake message and never rewrites the earlier array or the memoised prompt prefix, and none of the seven role packets contains a timestamp, date or counter, so the plugin does not invalidate the KV prefix itself.

**Analysis.** A warm wake takes the history branch (wake_steer.py:576-585): it appends a <=1,200-char objective clip plus prior feedback and skips compile_work_packet entirely, so the byte prefix of the conversation is untouched. The full packet is rendered once, on the first wake. I compiled each role packet twice in a row and got byte-identical output, and grepped seven packets for date/timestamp/'ago' patterns with zero hits. Residual risk is host-side only: the rebuilt child agent at child_turn.py:821 is re-rendered by Hermes, and that render was not observable read-only (marked unverified, not assumed safe).

**Evidence.**

- `packages/plugin/_runner/wake_steer.py:582` — `lines.append(f"Task #{step_id} (@{lane_lbl}): {_clip(obj_txt, 1200)}")`
- `packages/plugin/_runner/wake_steer.py:587` — `lines.append(compile_work_packet(c, m_scope_id, st_obj))`
- `packages/plugin/_hooks/pre_llm.py:933` — `return _ROOT_PROMPT_PREFIX if sticky else ""`

**Metric.** 0 timestamp/date/'ago' matches across 7 rendered packets (coordinator 3,805 / critic 1,720 / verifier 1,682 / security 1,522 / breaker 1,518 / coder 1,196 / planner 1,097 chars); two consecutive coordinator compiles byte-identical; warm wake adds a <=1,200-char clip.

**Probe.** `python3 ctx9.py -> 'double_compile_identical: True len 1522'; grep of rendered packets for r'\d{4}-\d{2}-\d{2}|UTC|ago' -> 0`

### CTX-03 — Post-compaction amnesia

**Classification:** `FRICTION` · **Severity:** `P1`

**Finding.** After compaction a lane is re-armed with a digest of swarm state, goal, plan, task names and claims only, so worktree_path, allowed_paths, acceptance and step_id disappear from the prompt while the warm-wake path never re-emits the packet that carried them.

**Analysis.** The post_compaction hook (pre_llm.py:671-800) builds four sections: goal (<=640 chars), plan (<=880), up to 24 task names, up to 20 claims. Nothing in that range mentions the writable root, 'Editable paths', constraints or acceptance - and because wake_steer.py:587 is skipped once the session has history, the packet is never re-printed to repair it. A compacted coder therefore keeps working from memory inside a worktree it can no longer name, and its next out-of-root write is refused by the guard, costing a recovery turn. Fix direction: carry worktree_path + allowed_paths + step_id in the rearm digest; they are already in the step packet.

**Evidence.**

- `packages/plugin/_hooks/pre_llm.py:774` — `"WHERE scope_id=? AND status IN ('active','waiting','pending') ORDER BY step_id ASC LIMIT 24",`
- `packages/plugin/_hooks/pre_llm.py:793` — `parts.append(f"claims: {c_txt}")`
- `packages/plugin/_runner/wake_steer.py:587` — `lines.append(compile_work_packet(c, m_scope_id, st_obj))`

**Metric.** Post-compaction digest = 4 sections (goal <=640 chars, plan <=880, <=24 task names, <=20 claims); 0 occurrences of worktree_path / allowed_paths / acceptance / constraints in pre_llm.py:671-800; warm-wake re-injection = <=1,200-char objective clip.

**Probe.** `grep -nE 'worktree|allowed_paths|acceptance' packages/plugin/_hooks/pre_llm.py restricted to lines 671-800 -> only scope_id hits; no worktree/allowed_paths/acceptance`

### CTX-04 — Prompt contradictions and instruction overload

**Classification:** `FRICTION` · **Severity:** `P1`

**Finding.** The coordinator packet tells the model to start a wave in ONE hive_spawn(workers=[...]) call and, on the very next line, to run one hive_spawn per tool call and avoid batching - the same self-contradiction appears twice - while two competing QA taxonomies are stated as policy in the same packet.

**Analysis.** work_packet.py:687-688 is a single bullet: 'start the whole first wave in ONE hive_spawn(workers=[...]) call' followed by '(one hive_spawn per tool call; avoid batching multiple entries inside a single tool_call)'. Lines 709-710 repeat the pair verbatim for child leads, so a lead that reads only the second copy hits the same trap. The packet also carries both 'separate verifier/breaker/critic record PASS' and '3-Tier QA ... Tier 2 single integrated verifier/critic gate' without saying which wins. A model that follows the first half emits the batch call, trips the guard, and spends a turn on the retry; a weak model follows whichever instruction it read last, which is prompt-order luck. Fix direction: one rule, one phrasing, delete the duplicate.

**Evidence.**

- `packages/plugin/_runner/work_packet.py:687` — `"- Launch several specialists at once with ONE hive_spawn(workers=[{name, role, brief, paths}, ...]) call "`
- `packages/plugin/_runner/work_packet.py:688` — `"(one hive_spawn per tool call; avoid batching multiple entries inside a single tool_call).\n"`
- `packages/plugin/_runner/work_packet.py:709` — ``"`architect` or `planner`) and start the whole first wave in ONE hive_spawn(workers=[{name, role, brief, paths}, ...]) call "``

**Metric.** @coordinator packet 3,805 chars (~951 tokens) vs @coder 1,196 (~299); 1 self-contradictory bullet duplicated at 709-710; 2 conflicting QA policies; the patch-not-write rule appears 3x.

**Probe.** `python3 mkpkt.py -> '== coordinator: chars=3805 tokens~951'; rendered text contains both 'ONE hive_spawn(workers=[...])' and 'one hive_spawn per tool call' on adjacent lines`

### CTX-05 — Board noise and inbox pollution (dropped steer)

**Classification:** `SILENT_BUG` · **Severity:** `P0`

**Finding.** The wake renders only the newest 20 unread messages but advances the wake watermark past every unread id and marks every unread steer delivered, so a steer older than the newest 20 posts is neither shown to the model nor ever re-delivered.

**Analysis.** wake_steer.py:596 iterates unread[-20:] (each body clipped to 2,000 chars) and renders them under 'Unread messages'. The accounting is computed separately over the full set: injected_steer_ids (:557-561) and max_injected_seq (:562-564) walk all unread rows, and roster_advance_wake_seq (:644-654) advances the roster watermark to that maximum. The consequence is silent instruction loss, not display truncation: a human steer at id 1 followed by 26 chatter posts is acked as delivered and vanishes. There is no kind ranking and no 'and N more' marker, so 20 info posts can also crowd out a contract message. Fix direction: rank by kind (steer/contract/decision first), advance the watermark only to the highest rendered id, and always print a '(+N older, use hive_inbox)' tail.

**Evidence.**

- `packages/plugin/_runner/wake_steer.py:596` — `for m in unread[-20:]:`
- `packages/plugin/_runner/wake_steer.py:557` — `injected_steer_ids = [`
- `packages/plugin/_runner/wake_steer.py:644` — `if max_injected_seq > 0 or injected_steer_ids:`

**Metric.** 27 unread (1 steer at id 1 + 26 info posts) -> 20 rendered, steer_in_wake_slice=False, 36,356 chars (~9,089 tokens) of bodies injected in one turn; hard ceiling 40,000 chars (20 x 2,000) regardless of message kind.

**Probe.** `python3 ctx5.py -> 'unread_total 27 first_kind steer first_id 1' / 'injected_slice_len 20 ids_slice [8..27]' / 'steer_in_wake_slice False' / 'injected_body_chars ~36356'`

### CTX-06 — hive_memory fact injection: no ranking, silent drop

**Classification:** `HALF_WIRED` · **Severity:** `P2`

**Finding.** The packet's 'Active hive_memory facts' block is not relevance-ranked at all - it takes the 12 newest rows by id descending with no facts_fts match - and a broad 'except Exception: return []' silently drops the whole section; the FTS5 injection crash the brief anticipated is not reachable because hive_memory regex-extracts and quotes its terms.

**Analysis.** work_packet.py:421-425 reads namespace/key/value_json ordered by id descending, i.e. recency, then dedupes by (namespace,key) and clips. No query is derived from the step objective, so 'relevant facts' is a naming promise the code does not keep: a fact written 40 rows ago on the same topic loses to any newer note. Seven hostile FTS5 strings ('api-port', 'a "quoted', '-', '*', '8080 OR 1=1', ':', '"*') all returned ok=True with zero exceptions, so the classic OperationalError is not exposed on this path; the real defect is the silent drop at :426-427, which turns a schema or JSON problem into 'no facts' with no log line. Fix direction: derive the query from the objective, use facts_fts with escaped terms, and log the fallback count.

**Evidence.**

- `packages/plugin/_runner/work_packet.py:423` — `"WHERE scope_id = ? AND status IN ('active', 'verified') ORDER BY id DESC LIMIT ?",`
- `packages/plugin/_runner/work_packet.py:426` — `except Exception:`
- `packages/plugin/_runner/work_packet.py:813` — `lines.append("Active hive_memory facts:\n" + "\n".join(fact_lines))`

**Metric.** 0 FTS5 match calls in the packet path (2 in the repo, both in fact_search); 12 facts x <=140 chars/field => <=~1,800 chars per packet regardless of relevance; 7/7 hostile FTS5 queries ok=True, 0 exceptions raised.

**Probe.** `python3 ftscall.py -> "'api-port' ok=True count=1 used_fts5=True"; "'-' ok=True count=1"; "'8080 OR 1=1' ok=True count=1"; no OperationalError lines`

### CTX-07 — playbooks.db Reflexion loop is unreachable

**Classification:** `HALF_WIRED` · **Severity:** `P1`

**Finding.** The Reflexion loop cannot close: rules are only ever inserted as 'quarantined', promote_eligible_rules() has zero production callers, record_rule_outcome() is likewise never called, and injection is additionally gated behind playbooks_opt_in (default false), so no learned rule can reach a packet.

**Analysis.** There are exactly four call sites in runtime code: record_candidate_rule from scope close when a step needed two or more attempts (scope_lifecycle.py:913), select_active_rules from the packet (work_packet.py:833), playbook_stats from the timeline, and nothing at all for promote_eligible_rules or record_rule_outcome. Because promotion is the only writer of the 'active' status and the reader selects only 'active', the injection branch is dead code behind a second dead switch. The database and schema exist and the tests exercise promotion directly, which is exactly the shape that yields a false-green feature: the unit test proves the function works, not that anything calls it. Fix direction: call promote_eligible_rules at scope close or in the sweep, and wire record_rule_outcome on the next verdict.

**Evidence.**

- `packages/plugin/playbooks.py:193` — `def promote_eligible_rules(`
- `packages/plugin/_runner/work_packet.py:814` — `if not is_blinded and _runtime_cfg_flag(None, "playbooks_opt_in", False) and _playbooks is not None:`
- `packages/plugin/_tools/scope_lifecycle.py:913` — `record_candidate_rule`

**Metric.** Production call sites: record_candidate_rule=1, select_active_rules=1, playbook_stats=1, promote_eligible_rules=0, record_rule_outcome=0; promotion is also blocked by playbooks_opt_in default False.

**Probe.** `grep -rn promote_eligible_rules packages/plugin --include=*.py | grep -v pycache -> playbooks.py:193 (def) and tests/ only`

### CTX-08 — Blinded judge leakage

**Classification:** `HALF_WIRED` · **Severity:** `P1`

**Finding.** Blinding strips the objective prose, the context_pack notes and the workspace tree, but 'Active hive_memory facts' and the whole message board stay unfiltered, so a blinded breaker/critic/security judge still reads the author's recorded rationale.

**Analysis.** The contrast sits inside one function: work_packet.py:813 appends the facts block unconditionally, while :814 immediately guards the playbooks block with 'if not is_blinded'. The same asymmetry holds for messages - 'blinded' appears in no message, inbox or memory read path - so the judge's hive_inbox returns the author's decision post verbatim. Anti-sycophancy is the entire point of the role, and a decision fact like 'chose the simpler parse path because time' is precisely the rationale a blinded judge must not see. Fix direction: filter facts by producer_session for blinded roles, and mask authored bodies in the judge's inbox view while keeping sender and verdict-relevant fields.

**Evidence.**

- `packages/plugin/_runner/work_packet.py:813` — `lines.append("Active hive_memory facts:\n" + "\n".join(fact_lines))`
- `packages/plugin/_runner/work_packet.py:814` — `if not is_blinded and _runtime_cfg_flag(None, "playbooks_opt_in", False) and _playbooks is not None:`

**Metric.** Breaker packet 1,502 chars: contains the author's decision fact (True) while the author's context_pack note is filtered (False); hive_inbox returned the author's rationale verbatim (1/1 messages); 'blinded' appears 10x, all in work_packet.py, 0x in any message/inbox/memory reader.

**Probe.** `python3 ctx8.py -> 'breaker_pkt_has_author_rationale_fact: True' / 'breaker_sees_shared_notes: False' / 'blinded_inbox_sees_author_rationale: True'`

### CTX-09 — Artifact and diff handoff efficiency

**Classification:** `MISSING` · **Severity:** `P1`

**Finding.** No diff is ever handed to @verifier: the packet emits only a relative 'Review scope (read-only)' path list, and the only unified-diff generator in the tree (shadow_git.diff, 60,000-char cap) has zero callers, so a 400-line change must be re-read file by file.

**Analysis.** work_packet.py:790 prints up to 16 review paths and nothing else - no changed-file list, no touched-line map, no hunk text. shadow_git.py:350 implements exactly the right primitive (a bounded unified diff) and no runtime module calls it; the handback path uses a name-only diff for bookkeeping. The verifier therefore re-reads whole files to judge a patch, which is the most expensive and least reliable review mode: it hides deletions and renames, and it burns context proportional to file size rather than change size. Fix direction: attach a bounded diff from the worktree base plus a touched-line map to the verifier packet, and let the judge request whole files only on demand.

**Evidence.**

- `packages/plugin/_runner/work_packet.py:790` — `lines.append(f"Review scope (read-only): {', '.join(str(p) for p in review_paths[:16])}")`
- `packages/plugin/_runner/shadow_git.py:350` — `def diff(git_dir: str, work_tree: str, *, max_chars: int = 60_000) -> dict[str, Any]:`

**Metric.** Verifier packet 1,522 chars: 0 '@@' hunks, 0 occurrences of 'diff', 1 'Review scope' line, no changed-line map; shadow_git.diff callers = 0 in runtime code.

**Probe.** `python3 ctx9.py -> 'verifier_pkt_unified_diff_hunks: 0 | mentions diff: 0'; grep -rn 'diff_stat(|\.diff(' packages/plugin --include=*.py | grep -v shadow_git.py -> no runtime hits`

### CTX-10 — Schema token diet

**Classification:** `FRICTION` · **Severity:** `P3`

**Finding.** The nine hive_* schemas measure 16,838 chars compact (18,211 default-serialized, ~4,209-4,553 tokens) - 18-28% above the 3,570-token figure in the brief - and hive_scope alone is 3,953 chars across 42 properties whose action enum carries 26 values.

**Analysis.** Per tool (chars / ~tokens, compact JSON): hive_scope 3,953/988, hive_task 2,703/675, hive_spawn 2,432/608, hive_submit 1,794/448, hive_review 1,405/351, hive_post 1,309/327, hive_artifact 1,240/310, hive_inbox 1,016/254, hive_memory 986/246. Polymorphism is concentrated in hive_scope: 42 sibling properties and a 26-value action enum mean every call must satisfy a union of mutually exclusive shapes, which is where small models miss required fields. The cheapest 30-40% cut is mechanical: split hive_scope into per-action schemas (open/close/status), drop properties never read for a given action, and hoist repeated boilerplate (summary/files/next) into shared definitions.

**Evidence.**

- `packages/plugin/schemas.py:457` — `ALL_SCHEMAS = (*LEAF_SCHEMAS, *COLLAB_SCHEMAS, *MANAGE_SCHEMAS)`
- `packages/plugin/schemas.py:298` — `"name": "hive_scope",`

**Metric.** TOTAL 16,838 chars compact = ~4,209 tokens (18,211 = ~4,553 with default separators), +18% to +28% vs the claimed 3,570; hive_scope 42 properties, action enum 26 values; largest schema is 4.7x the smallest (hive_memory 986 chars).

**Probe.** `python3 -c "import schemas as s,json; ..." -> hive_scope 3953 props=42 / hive_spawn 2432 props=19 / ... / TOTAL 16838 ~tok 4209`

---

## Domain 7 — Friction, latency and failure-loop forensics (`FRIC-01..FRIC-10`)

### FRIC-01 — Cold-start latency breakdown

**Classification:** `FRICTION` · **Severity:** `P3`

**Finding.** Cold start is one unavoidable ~128-141 ms import spike - touching any single _hooks module or _guard.shell_lex drags in the whole guard/tool/bus/hub stack - plus a synchronous boot reconcile scan inside register(), after which hooks cost ~2 ms.

**Analysis.** Timed with perf_counter in a fresh interpreter: import plugin 128.1 ms, import hooks 131.0 ms, import _hooks.pre_tool 136.5 ms, import _guard.shell_lex 125.4 ms; the first _on_pre_llm_call after that costs 1.7-2.2 ms. register() also runs _reconcile_on_boot() (__init__.py:138 -> db_queries.py:699) before the session's first token, which opens the coordination database on every process start even for a session that never opens a swarm. Not measured, because it needs a live write: hive_scope(open), worktree provisioning and hive_spawn-to-first-token. Those are the >100 ms stalls the brief asks about and they stay unverified in this report (see 'Unmeasured rows'). Fix direction: lazy-import the guard subtree behind the hooks that need it, and skip the boot reconcile when no swarm database exists.

**Evidence.**

- `packages/plugin/__init__.py:138` — `reconciled_n = _rs._reconcile_on_boot()`
- `packages/plugin/_hooks/db_queries.py:699` — `def _reconcile_on_boot() -> int:`

**Metric.** import plugin 128.1 ms; import hooks 131.0 ms; import _hooks.pre_tool 136.5 ms; _guard.shell_lex 125.4 ms (cumulative 141.2 ms); warm _on_pre_llm_call 1.7-2.2 ms; 9 tools + 18 hooks + 6 commands + 2 skills registered per process.

**Probe.** `python3 -c "sys.path.insert(0,'packages'); t0=perf_counter(); import plugin" -> 128.1 ms; probe_cold.py -> 'pre_llm call 2.2 ms'`

### FRIC-02 — Refusal message actionability

**Classification:** `FRICTION` · **Severity:** `P2`

**Finding.** Only 50 of 269 _fail() calls (18.6%) pass a next= remediation, and only 23 of the 49 long [swarm] block strings name a concrete tool or command, so most refusals leave the model to guess the valid next call.

**Analysis.** Counted by AST over packages/plugin with tests excluded: 269 Call nodes named _fail, 50 carrying a next= keyword (18.6%). 94 string literals contain '[swarm]', 49 of them are longer than 60 chars (real model-facing blocks), and only 23 name a tool or command (hive_*, /swarm, terminal(, patch( ...). The two counter-examples show the shape that works: the role-as-tool hint and the Windows lockout hint both name the exact call to make next, which is why they resolve in one turn. The rest emit messages a model must translate into a retry, costing a turn each. Fix direction: make next= mandatory in _fail for user-correctable errors, and assert in a test that every >=60-char block names a tool.

**Evidence.**

- `packages/plugin/_hooks/post_tool.py:30` — `_NON_EVIDENCE_SHELL_VERBS = frozenset(`
- `packages/plugin/_tools/common.py:135` — `def _read_qa_gate_mode(ctx: Any = None) -> str:`

**Metric.** 269 _fail() calls, 50 with next= (18.6%); 94 '[swarm]' literals, 49 user-facing (>60 chars), 23 name a tool/command, 26 name none.

**Probe.** `python3 AST scan over packages/plugin (tests excluded): '_fail calls: 269 with next=: 50 18.6%' / '[swarm] string literals: 94' / '>60 chars: 49' / 'naming a concrete tool/command: 23'`

### FRIC-03 — Loop-entropy false positive on legitimate reruns

**Classification:** `SILENT_BUG` · **Severity:** `P2`

**Finding.** The breaker keys its failure streak on (session, tool, full-args hash) and a successful patch does not clear that streak, so a coder who runs the same pytest command against four different failures is hard-blocked on the fourth run.

**Analysis.** telemetry_budget.py:172-188 hashes the entire argument JSON and increments per (session, tool, args_hash); pre_tool.py:3266-3281 blocks when the streak reaches CIRCUIT_BREAKER_THRESHOLD, which is 3 (state.py:54). A failing run increments, a success clears only its own key, and a successful patch clears the separate normalised-error counter (_consec_err_clear_session) rather than this streak. Sequence for a real fix loop: run 1 fails -> 1, run 2 fails -> 2, run 3 runs then fails -> 3, run 4 is blocked before execution with 'failed 3 consecutive times with identical arguments'. That is the normal TDD rhythm, so the breaker punishes the loop the skill prescribes. Fix direction: decay or clear the streak on any successful mutating tool in the same session, or key on normalised command plus failure signature instead of (tool, args).

**Evidence.**

- `packages/plugin/_hooks/telemetry_budget.py:173` — `key = (session_id, tool_name, args_hash)`
- `packages/plugin/_hooks/pre_tool.py:3274` — `if streak >= _rs.CIRCUIT_BREAKER_THRESHOLD:`
- `packages/plugin/_hooks/state.py:54` — `CIRCUIT_BREAKER_THRESHOLD = 3`

**Metric.** Threshold 3 for identical (tool, args); args identity is the full sorted JSON, so re-running the same command after a different patch keeps accruing; the fourth run is blocked; a successful patch clears only its own (patch, args) key.

**Probe.** `read of telemetry_budget.py:172-188 + pre_tool.py:3266-3290; simulated counter: fail 1,2,3 -> pre-check 3 >= 3 blocks run 4`

### FRIC-04 — pre_verify vs hive_submit double bounce

**Classification:** `HALF_WIRED` · **Severity:** `P2`

**Finding.** A rejected hive_submit(done) leaves the step active, so at turn end _on_pre_verify injects a second 'continue' demanding the same two things in different words, and the two gates share no flag: submit never touches the per-turn nudge ledger and pre_verify never reads submit's result.

**Analysis.** The nudge ledger exists and works (post_tool.py:941-944 keys 'ep:{turn}:att:{attempt}' and skips a second nudge in the same turn), but it is only consulted inside post_tool. _on_pre_verify (post_tool.py:841) and the submit refusal (submit.py:978-990, which re-checks evidence when a writer submits done) both fire for the same missing evidence, so the model gets a tool error and then an injected continue at turn end. The wording differs, which reads as two separate requirements and can trigger a third action. Fix direction: have submit set the same turn key before returning a refusal, and make pre_verify consult it.

**Evidence.**

- `packages/plugin/_hooks/post_tool.py:841` — `def _on_pre_verify(`
- `packages/plugin/_tools/submit.py:980` — `and not caller_is_coord`
- `packages/plugin/_hooks/post_tool.py:943` — `if _rs._nudged_turn_check_and_mark(canon_sid, turn_key):`

**Metric.** 2 independent nag sites for the same missing check; 1 shared dedupe ledger consulted by pre_verify only; 0 references to _nudged_turn_check_and_mark outside post_tool.py.

**Probe.** `grep -rn _nudged_turn_check_and_mark packages/plugin --include=*.py -> post_tool.py:943 plus its definition in _hooks/session_maps.py; submit.py: 0 hits`

### FRIC-05 — Opt-in classifier false negatives and positives

**Classification:** `FRICTION` · **Severity:** `P2`

**Finding.** The opt-in matcher requires a launch verb from a nine-verb list immediately followed by 'swarm', so it misses common agentic phrasings (6 of 12 wanted launches in my probe) while arming on any 'use the swarm-*' brand mention.

**Analysis.** opt_in.py:67-81 is the whole gate: (use|start|launch|run|create|spin up|open|invoke|activate|trigger|deploy) plus an optional article plus 'swarm', or a with/via/using/as clause, plus a few product forms. I ran 17 realistic phrasings through the real predicate: 10 correct, 7 wrong. False negatives: 'get the swarm on it', 'have a swarm look at the diff', 'can you run this by a swarm of reviewers', 'break this into parallel workstreams owned by agents', 'spawn a swarm to refactor' (spawn is absent from the verb list), 'use hive to build it'. False positive: 'use the swarm-js library to download this torrent'. The asymmetry is costly both ways: a missed launch is invisible because the user believes the swarm is running, and an unwanted arm hijacks Primary. Fix direction: add spawn/assemble/put a team on, accept 'swarm of <role>' with a preposition, and require the bare token rather than the swarm-* identifier.

**Evidence.**

- `packages/plugin/_hooks/opt_in.py:67` — `_OPT_IN_LAUNCH_RE = re.compile(`
- `packages/plugin/_hooks/opt_in.py:69` — `r"\b(?:use|start|launch|run|create|spin\s+up|open|invoke|activate|trigger|deploy)\s+"`

**Metric.** 17 realistic phrasings through _is_explicit_swarm_opt_in_message: 10 correct / 7 wrong = 6 false negatives + 1 false positive (59% accuracy).

**Probe.** `python3 -c 'from _hooks import opt_in; opt_in._is_explicit_swarm_opt_in_message(t)' -> 'PASS 10 of 17'; WRONG ('spawn a swarm to refactor', True->False), ('use the swarm-js library ...', False->True)`

### FRIC-06 — Vision-Only Primary over-locking

**Classification:** `SOLID` · **Severity:** `P3`

**Finding.** Read-only side questions survive an armed swarm: git log/status, ls, rg, read_file, search_files and non-mutating execute_code are all allowed, and only write tools, browser_* and QA-ish shell verbs are denied.

**Analysis.** primary_gates.py gates by action shape rather than by a command denylist, so inspection passes and mutation is refused. I probed 12 representative actions: 9 allowed, 3 blocked (pytest, git commit -am, browser_exec). The blocked set is coherent - running the project's test suite or driving a browser during a live swarm can fight the lanes for ports and CPU - and a user's 'calculate this in python' works because an inline python evaluation is not treated as a QA run. The one residual over-reach is that the user cannot launch the project's own tests to check something themselves while a swarm runs, which is arguably the correct trade.

**Evidence.**

- `packages/plugin/_guard/primary_gates.py:100` — `def _is_pure_doc_path(raw: str) -> bool:`

**Metric.** 12 probed actions: 9 allowed, 3 blocked (pytest, git commit -am, browser_exec); 0 write tools allowed.

**Probe.** `python3 -c 'from _guard import primary_gates as pg; pg._is_primary_disallowed_action(tool,args)' -> False for terminal {'command':'git log -3'} and for python3 -c print(2+2); True for pytest / -am / browser_exec`

### FRIC-07 — Coordinator bottleneck serialization

**Classification:** `FRICTION` · **Severity:** `P2`

**Finding.** Five workers finishing within two seconds produce five separate coordinator wakes: the 30 s coalescing window is keyed on (scope, target, sender) and additionally gated on ticket_int <= 0, while every submit allocates a fresh ticket, so no two different senders are ever merged.

**Analysis.** wake_steer.py:834 requires resolved_target, by_session and ticket_int <= 0; :848 then builds c_key = (scope_id, resolved_target, by_session). Because the sender is part of the key, the dedupe can only collapse repeat wakes from the same member's same step (step_sig) inside 30 s. submit.py:98-104 calls allocate_wake_ticket() on every submit, so the ticket gate short-circuits the branch as well. Net effect: five DB writes and five steer injections or coordinator turns for one wave of finishes - the exact serialisation the coordinator exists to avoid. Fix direction: key coalescing on (scope, target) only, keep a per-target pending batch, and wake once when the batch has been quiet for ~2 s.

**Evidence.**

- `packages/plugin/_runner/wake_steer.py:834` — `if not bypass_dedup and resolved_target and by_session and ticket_int <= 0 and conn is not None:`
- `packages/plugin/_runner/wake_steer.py:845` — `c_key = (scope_id, resolved_target, by_session)`
- `packages/plugin/_tools/submit.py:98` — `alloc_ticket = getattr(_t._driver, "allocate_wake_ticket", None)`

**Metric.** 5 senders -> 5 wakes; coalescing window is 30 s but only for identical (scope, target, sender, step_sig); 0 cross-sender batching paths exist.

**Probe.** `read of wake_steer.py:833-869 and submit.py:98-115; c_key includes by_session, so 5 workers produce 5 distinct keys`

### FRIC-08 — Worktree provisioning latency

**Classification:** `FRICTION` · **Severity:** `P2`

**Finding.** Worktree provisioning is unpooled and pays Windows process-spawn costs on every lane: a cold worktree add measured 1,218 ms (167-239 ms warm), submodule probing adds 1.2-1.9 s when .gitmodules exists, and dependency hydration is a cheap junction at 23 ms, so the money is in git, not node_modules.

**Analysis.** Measured in a throwaway repository under the scratch dir, never inside the product repo: worktree add 1,218 ms cold, then 239 ms and 167 ms; worktree list 21-65 ms; directory junctions for node_modules 23 ms and .venv 15 ms; submodule status 613-959 ms called twice per provision plus a recursive submodule update 608-684 ms when .gitmodules is present. There is no prewarm or pool: a grep for prewarm/pre_warm/warm_pool/worktree_pool returns 0 hits, and reuse only covers the same lane re-spawning. For a six-lane P5 that is ~7-14 s of pure provisioning on the critical path. Fix direction: keep a hot pool of detached worktrees per project_root and skip submodule status unless the tree changed.

**Evidence.**

- `packages/plugin/_runner/spawn.py:343` — `wt_res = provision_worker_worktree(wt_proj_sp, bus_root_sp, scope_id, lane_key)`
- `packages/plugin/_tools/spawn.py:1046` — `cand_wt = _t._driver.provision_worker_worktree(wt_proj, _t._bus_root_for_conn(conn), scope_id, lane_name, **prov_kw)`

**Metric.** worktree add 1,218 ms cold / 239 ms / 167 ms warm; worktree list 21-65 ms; junctions 23 ms (node_modules) and 15 ms (.venv); submodule status 613-959 ms x2 per provision; pooling hits = 0.

**Probe.** `scratch repo: 'worktree_add_1 rc=0 ms=1218 / _2 ms=239 / _3 ms=167'; 'mklink_J node_modules ms=23'; 'git submodule status min=613 max=959'`

### FRIC-09 — Stuck waiting/spawning dead-ends

**Classification:** `HALF_WIRED` · **Severity:** `P2`

**Finding.** The only watchdog rule for a parked member holding an open step requires step status 'active', so a step parked in 'waiting' with pending_wake=0 is matched by neither S3 nor S4 and is revived only if the coordinator happens to notice the verdict.

**Analysis.** sweep.py:384 skips every step whose status is not 'active', and the requires_verdict path sets 'waiting' at steps.py:561. S4 (sweep.py:426-455) covers a parked member only when pending_wake == 1 or when a direct unread is older than unread_mention_stale_s; a verdict or needs_info wait with pending_wake=0 and no stale unread falls through both, and the unread path additionally skips steers already marked delivered (sweep.py:453). The three places that clear pending_wake on entry to waiting (a cancelled wait, a child turn hand-off, a parent step) are exactly the states that can then sit forever. Fix direction: add a rule keyed on 'open active-or-waiting step + parked member + no live session', independent of pending_wake.

**Evidence.**

- `packages/plugin/_watchdog/sweep.py:384` — `if st.get("status") != "active":`
- `packages/plugin/_watchdog/sweep.py:438` — `has_pw = int(m.get("pending_wake") or 0) == 1`
- `packages/plugin/_bus/steps.py:561` — `final_status = "waiting" if`

**Metric.** 3 transitions into 'waiting' that clear pending_wake; 2 watchdog rules could fire (S3 parked_active_step, S4 pending_wake_or_unread_mention); 'waiting' steps are invisible to S3 and, with pending_wake=0 and no stale unread, to S4 as well.

**Probe.** `read of sweep.py:380-460, steps.py:561, scope_ops.py:381; S3 gate on step status == 'active' at sweep.py:384`

### FRIC-10 — Close ceremony overhead

**Classification:** `FRICTION` · **Severity:** `P2`

**Finding.** A trivial one-file task costs 11 mandatory tool calls across at least five LLM turns (open, spawn coordinator, plan, spawn worker, edit, test, submit, spawn judge, judge test, judge submit, close) against a theoretical minimum of three, because the close gate refuses any unverified step and the judge must produce its own evidence.

**Analysis.** Counted from the shipped skills plus the gates: swarm/SKILL.md:11 and swarm-cooperation/SKILL.md:9-12 make the sequence canonical; the close gate refuses open or unverified steps (scopes.py:1266-1281); submit.py:641-668 refuses a PASS from a judge that has not run its own verification when qa_gate_mode is not advisory. Six of the eleven calls are pure orchestration tax (open, two spawns, plan, close, judge spawn), i.e. 55% of the ceremony for a change one agent could make in three calls. This is the number a 'solo fast path' must beat: coordinator edits and self-tests, one judge checks the diff, close.

**Evidence.**

- `packages/plugin/_tools/submit.py:641` — `if eff_judge_role in ("verifier", "breaker", "critic") and _t._read_qa_gate_mode(ctx) != "advisory":`

**Metric.** 11 mandatory tool calls / 5 LLM turns vs theoretical 3; 6 of 11 calls are orchestration-only; 0 paths exist where a worker self-verifies and closes in one turn.

**Probe.** `counted from packages/plugin/skills/swarm/SKILL.md:11 + skills/swarm-cooperation/SKILL.md:9-12 + the close gate + submit.py:641-668`

---

## Domain 9 — Verification depth and anti-gaming (`VER-01..VER-10`)

### VER-01 — Which directory does @verifier actually test?

**Classification:** `SILENT_BUG` · **Severity:** `P0`

**Finding.** A worktree-isolated coder's edits live only in its own worktree (and, after submit, on the integrate branch), while the @verifier step is spawned read-only, gets no worktree and therefore no cwd, so its shell and read_file run in the inherited parent cwd - project_root - where the coder's changes do not exist yet.

**Analysis.** Three facts compose into the bug. (1) Worktrees are provisioned only for writers: _tools/spawn.py:1033 gates provisioning on eff.can_write, so a can_judge/read-only verifier never gets one; the verifier default even falls back to shared_claims at :1036. (2) The child's working directory is set only when a worktree exists: spawn.py:361-368 writes packet cwd from the worktree path and :532 emits launch_spec cwd only if wt_path_sp, so with no worktree the launch spec carries no cwd and the child inherits the spawning agent's directory, i.e. project_root. (3) The coder's work is not in project_root: submit enqueues the lane branch (submit.py:1227-1242) and the merge onto project_root happens later, at close, inside integrate_scope_worktrees (worktrees_handback.py:512). Meanwhile the verifier's packet offers only relative paths ('Review scope (read-only): src/checkout.py', work_packet.py:790), which resolve against whatever cwd it inherited. Consequence: Step 1 is judged against the pre-change tree. Tests either pass trivially (the old code was green) or fail for reasons unrelated to the diff, and read_file shows the old file; a PASS is a rubber stamp and a FAIL blames innocent work. This is the single highest-severity finding in report 02. Fix direction: give every judge a worktree pinned to the submission's tree (or point it at the integrate worktree explicitly) and pass absolute review paths inside that root.

**Evidence.**

- `packages/plugin/_tools/spawn.py:1033` — `if (created_here or adopted_step) and eff.can_write and not _t._driver.is_coordinator_role(profile.name):`
- `packages/plugin/_runner/spawn.py:532` — `**({"cwd": wt_path_sp} if wt_path_sp else {}),`
- `packages/plugin/_runner/work_packet.py:790` — `lines.append(f"Review scope (read-only): {', '.join(str(p) for p in review_paths[:16])}")`
- `packages/plugin/_runner/worktrees_handback.py:512` — `def integrate_scope_worktrees(`

**Metric.** Verifier launch_spec cwd key: absent (0 of 1); coder launch_spec cwd: its worktree, plus SWARM_WORKSPACE_ROOT exported; verifier packet review paths: relative (1 line, <=16 paths); project_root mutation timing: at integrate/close only.

**Probe.** `python3 probe_ver01.py -> 'CODER: True spec_only cwd= <...>/coder1' then 'VERIFIER: True spec_only cwd= <ABSENT>'`

### VER-02 — Multi-coder integration testing gap

**Classification:** `MISSING` · **Severity:** `P1`

**Finding.** No agent and no gate ever runs the test suite on the combined tree: each coder's submit merges its branch into the integrate branch, and integrate_scope_worktrees later merges that branch into project_root, with zero test or gate evaluation anywhere between the two merges.

**Analysis.** worktrees_handback.py (833 lines) contains 0 occurrences of 'pytest' and 0 of 'gate_eval'; its only checks are git merge success and ancestor/conflict inspection. So Coder A green in Worktree A and Coder B green in Worktree B produce an integrate branch that is green by assumption: semantic conflicts (two files that compile alone and break together, duplicate helper definitions, migration ordering) are exactly the class of failure per-worktree tests cannot see. The first agent to observe the combined tree is the user, at close. Fix direction: after each merge into integrate, run the scope's acceptance commands (already captured in the preflight manifest) on the integrate worktree and fail the step that broke it, before project_root is touched.

**Evidence.**

- `packages/plugin/_runner/worktrees_handback.py:512` — `def integrate_scope_worktrees(`
- `packages/plugin/_runner/worktrees_handback.py:732` — `apply_error = (mg.stderr or mg.stdout or "git merge integrate into project_root failed").strip()[:300]`

**Metric.** 0 occurrences of 'pytest' and 0 of 'gate_eval' in worktrees_handback.py (833 lines); 1 merge point into project_root with no post-merge verification.

**Probe.** `grep -c 'gate_eval' packages/plugin/_runner/worktrees_handback.py -> 0 ; grep -c 'pytest' ... -> 0`

### VER-03 — Trivial command gaming

**Classification:** `SILENT_BUG` · **Severity:** `P1`

**Finding.** With evidence_cmd empty, gate_eval accepts any recorded exit=0 evidence whose tree hash matches the delta tree, and the only filter is a ~40-verb read-only denylist - so python --version, node -v, pytest --collect-only and python -c "print(1)" all satisfy the gate.

**Analysis.** post_tool.py:30-43 denylists inspection verbs (ls/cat/grep/git status/diff/log/...); :432-444 reduces a command to its first segment and first token and returns False (i.e. evidence-worthy) for anything else. gate_eval (verification.py:618-670) then only requires meta.returncode == 0 and a matching git_tree_sha, so a command that prints a version string passes as easily as a test suite. My probe: 4 of the 10 commands I tried were accepted as evidence, and all 4 are meaningless as proof (python --version, node -v, pytest --collect-only, python -c print(1)); only echo/pwd/ls/git status were rejected. Because the tree hash is computed after the edit, the accepted evidence is also correctly 'fresh', which makes the false green look legitimate. Fix direction: invert to an allowlist (test runners, build, type-check, lint, project acceptance commands) or require the command to match the step's acceptance manifest.

**Evidence.**

- `packages/plugin/_hooks/post_tool.py:30` — `_NON_EVIDENCE_SHELL_VERBS = frozenset(`
- `packages/plugin/_hooks/post_tool.py:442` — `if verb in _NON_EVIDENCE_SHELL_VERBS:`
- `packages/plugin/_bus/verification.py:665` — `evidence_ok = True`

**Metric.** 10 probed commands: 4 accepted as evidence (python --version, node -v, pytest --collect-only, python -c print(1)), 6 rejected; denylist size 40 verbs.

**Probe.** `python3 -c 'from _hooks import post_tool as pt; pt._is_non_evidence_shell_cmd(c)' -> 'ACCEPTED | python --version', 'ACCEPTED | pytest --collect-only', 'NON_EVIDENCE | echo ok'`

### VER-04 — Evidence invalidation completeness

**Classification:** `SOLID` · **Severity:** `P3`

**Finding.** The evidence-invalidation exemption is narrow - five exact basenames plus files under docs/ ending .md/.txt/.rst - so editing .json, .yaml, .html, .sql or .toml does invalidate prior green test evidence.

**Analysis.** primary_gates.py:100-107 is the whole predicate: readme.md, changelog.md, notes.md, notes.txt, todo.md by basename, or anything under docs/ ending in .md/.txt/.rst. I probed seven non-doc extensions (a.json, cfg.yaml, docs/data.json, index.html, schema.sql, pyproject.toml, src/app.py) and all returned False, i.e. none is exempt, so a config edit correctly kills the previous green run. This is the anti-gaming property the brief worried about, and it holds. The residual gap is the opposite direction: a genuine docs-only edit that changes rendered output in a docs site is exempt, which is a deliberate trade, not a bug.

**Evidence.**

- `packages/plugin/_guard/primary_gates.py:100` — `def _is_pure_doc_path(raw: str) -> bool:`
- `packages/plugin/_guard/primary_gates.py:105` — `if base in ("readme.md", "changelog.md", "notes.md", "notes.txt", "todo.md"):`

**Metric.** 7 probed paths: 3 exempt (README.md, docs/x.md, docs/x.rst), 0 of 7 non-doc extensions exempt (json/yaml/html/sql/toml/py all invalidate).

**Probe.** `python3 probe: 'README.md'->True, 'docs/x.md'->True, 'docs/data.json'->False, 'cfg.yaml'->False, 'schema.sql'->False, 'pyproject.toml'->False`

### VER-05 — Visual / UI verification ergonomics

**Classification:** `FRICTION` · **Severity:** `P2`

**Finding.** There is no built-in render, screenshot or console-error helper for @verifier: capture_screenshot appears only as an allowed host tool name, nothing in the plugin produces the base_url/prev_url pair the desktop LightboxVisualCompare consumes, so before/after visual comparison means hand-written CDP in the verifier lane every time.

**Analysis.** capability.py:628 lists capture_screenshot among permitted read-only host tools, which is the entire visual story: the verifier must start its own server, drive CDP, time screenshots and attach them via hive_artifact. The desktop side already renders a visual compare view keyed on base_url/prev_url/compare_url, but no plugin code produces those keys, so the viewer is upstream of a handoff that never happens. This is the most repeated custom glue in UI work and it is where verifier agents silently degrade to 'looks fine to me'. Fix direction: a first-class hive_artifact(kind='visual_diff') that accepts a served URL plus a selector, renders both sides in one call, captures console errors, and attaches the pair with metadata.

**Evidence.**

- `packages/plugin/_policies/capability.py:628` — `"web_search", "web_extract", "browser_exec", "browser_vault", "capture_screenshot",`

**Metric.** 0 plugin-side screenshot or render helpers; 0 producers of base_url/prev_url/compare_url in packages/plugin (2 readers in desktop source only).

**Probe.** `grep -rn 'capture_screenshot' packages/plugin --include=*.py -> only _policies/capability.py:628 (allow-list); grep -rn 'base_url|prev_url|compare_url' packages/plugin --include=*.py -> no attachment-related hits`

### VER-06 — Regression vs new-feature testing

**Classification:** `MISSING` · **Severity:** `P1`

**Finding.** compile_work_packet never emits git_base_sha, base_sha or any base..head diff hint to a verifier, even though steps.git_base_sha is stored and accepted at step creation, so deleted or weakened tests have no base to diff against from the packet.

**Analysis.** work_packet.py (1,039 lines) contains 0 occurrences of 'base_sha', 'git_base_sha' or 'git diff'. The column exists (step_create accepts git_base_sha, steps.py:54/77) and the worktree provisioner records a base SHA in the packet at spawn.py:353-355 - but that key is only for the writer lane, and the verifier's packet is rendered from the step, not the roster. A verifier therefore cannot tell whether a diff deleted an assertion, added @pytest.mark.skip, or narrowed a test fixture; it can only re-read the final files and judge them on their own merits. Fix direction: include base_sha plus the 'tests changed' file list in the verifier packet, and make a deleted-test line an automatic FAIL check.

**Evidence.**

- `packages/plugin/_bus/steps.py:54` — `work_packet: Any = None, requires_verdict: bool | int = 0, evidence_cmd: str = "",`
- `packages/plugin/_runner/spawn.py:353` — `if wt_res.get("base_sha"):`

**Metric.** 0 occurrences of base_sha / git_base_sha / 'git diff' in work_packet.py (1,039 lines); 1 storing writer (spawn.py:353-355) and 0 readers in the verifier packet.

**Probe.** `grep -c 'base_sha\|git diff\|git_base_sha' packages/plugin/_runner/work_packet.py -> 0`

### VER-07 — qa_gate_mode and profile verification modes

**Classification:** `HALF_WIRED` · **Severity:** `P2`

**Finding.** The eleven per-preset verification descriptors (per_step_lead_review, dual_high_risk, cross_review, verifier counts) are serialised metadata only - _bus/verification.py contains no branch on them - and the only enforced knob is the single global qa_gate_mode, enforced in submit and the outer loop rather than in the verification engine.

**Analysis.** profiles.py defines 11 presets with a verification block; grep for those mode names inside verification.py returns 0, so a profile that promises 'dual_high_risk' runs exactly the same gate as 'single'. The real switch is qa_gate_mode: submit.py:641 refuses a PASS from a judge that has not run its own verification unless the mode is advisory, and outer_loop.py:893 treats non-advisory as strict. That means the user-visible promise ('this profile runs two independent high-risk reviewers') is unbacked, while the setting that does work is global and coarse. Fix direction: either enforce verifier_count/cross_review in verification.py (_has_valid_verdict quorum) or delete the descriptors so profiles stop advertising behaviour they do not have.

**Evidence.**

- `packages/plugin/_tools/submit.py:641` — `if eff_judge_role in ("verifier", "breaker", "critic") and _t._read_qa_gate_mode(ctx) != "advisory":`
- `packages/plugin/_runner/outer_loop.py:893` — `strict = str(_read_config_value(ctx, "qa_gate_mode", "strict") or "strict").strip().lower() != "advisory"`

**Metric.** 11 preset verification modes defined in profiles.py; 0 references to per_step / dual_high_risk / cross_review inside _bus/verification.py (874 lines); 2 enforcement sites for the global mode (submit.py:641, outer_loop.py:893).

**Probe.** `grep -cE 'per_step\|dual_high_risk\|cross_review' packages/plugin/_bus/verification.py -> 0 ; grep -c 'mode=' packages/plugin/_bus/profiles.py -> 11`

### VER-08 — Partial failure feedback loop

**Classification:** `HALF_WIRED` · **Severity:** `P2`

**Finding.** On FAIL the coder receives only the verdict's free-text body: _retry_or_freeze_coder writes failure_delta from the reason string and wakes the teammate with '[Retry Attempt N] <body>', while structured failed_checks and the falsifier live only in the verdict artifact meta and the board renderer.

**Analysis.** outer_loop.py:325-378 is the retry path: failure_delta is the verdict body, stored into the step packet (:365) and used as the wake text (:378). The structured fields a judge actually produced - failed_checks, falsifier - are written into artifact meta and rendered by the board (artifacts_board.py:395), but 0 references to 'falsifier' exist anywhere in _runner, so the coder's prompt never carries them in labelled form. A model reading three failing checks inside prose tends to fix the first and re-submit, which is why verification loops converge slowly. Fix direction: format failed_checks as a numbered list and the falsifier as an explicit 'disprove this' line in the retry packet, ahead of the prose.

**Evidence.**

- `packages/plugin/_runner/outer_loop.py:365` — `_update_step_packet(conn, scope_id, int(target_step_id), {"failure_delta": failure_delta})`
- `packages/plugin/_runner/outer_loop.py:378` — `f"[Retry Attempt {int(retry_res.get('attempt') or 2)}] {failure_delta}",`

**Metric.** 0 references to 'falsifier' in packages/plugin/_runner/*.py; 1 display-only consumer (_board/artifacts_board.py:395); retry wake text = 1 line, <= verbatim verdict body.

**Probe.** `grep -rc 'falsifier' packages/plugin/_runner/*.py | grep -v ':0' -> no matches ; grep -rn 'falsifier' packages/plugin/_board -> artifacts_board.py:395 only`

### VER-09 — needs_info verdict path

**Classification:** `FRICTION` · **Severity:** `P2`

**Finding.** needs_info is a real transition to 'waiting' plus an open escalation routed to coordinator and primary, and 'waiting' blocks scope close, but a needs_info from a judge writes no verdict artifact, so the outer loop never retries the target step and progress depends on a watchdog nudge or a human reply.

**Analysis.** Both submit paths handle the value (steps.py:536-561 sets final_status 'waiting' when a verdict is required and absent; submit.py:586 routes the needs_info branch), and the escalation is visible to the board. What is missing is the retry half: no verdict artifact is recorded, so _retry_or_freeze_coder is never invoked for the target step and its coder is not woken with a question. The step sits in 'waiting' until the escalation is answered or the 60 s stale-escalation nudge fires. That is not a deadlock in the strict sense - a human can always answer - but it is a stall with no owner, and it interacts with FRIC-09 (a 'waiting' step is invisible to watchdog rule S3). Fix direction: treat needs_info as an actionable wake of the owning step, with the judge's question as the failure_delta.

**Evidence.**

- `packages/plugin/_bus/steps.py:561` — `final_status = "waiting" if`
- `packages/plugin/_tools/submit.py:586` — `elif raw_status == "needs_info":`

**Metric.** 2 code handlers of needs_info (steps.py:536, submit.py:671); 1 re-nudge rule (watchdog stale-escalation); 0 verdict artifacts produced by a needs_info verdict; 0 retries of the target step.

**Probe.** `grep -rn 'needs_info' packages/plugin --include=*.py -> handlers only in _bus/steps.py, _tools/submit.py, a post_tool hint, the schema enum and steps_dag.py:562`

### VER-10 — Knowledge-work verification

**Classification:** `HALF_WIRED` · **Severity:** `P2`

**Finding.** Non-code deliverables get structural checks only - for .md/.txt that means non-empty UTF-8, required headings and local relative-link existence - while the research pack's 'DOI / URI / metadata schema resolution' and 'citation count > 0' entries are descriptive data that nothing executes, so research claims, citations and maths have no real oracle.

**Analysis.** The oracle runner classifies files into html/svg/python/javascript/json/yaml/toml/markdown/text and applies deterministic structural checks; that catches broken JSON and missing headings, not a wrong number. domain_packs.py declares verification_oracles blocks per pack (research, data, docs, ...) but grep shows the key is only ever defined there and never read by _runner or _tools, so it is schema theatre. The practical result: a researcher lane and an analyst lane are verified by a peer's opinion, which is the weakest anti-gaming posture in the product and the one most likely to ship a confident wrong sentence. Fix direction: executable oracles for knowledge work - link/DOI resolution against a local allowlist, numeric recomputation from attached data, and required-citation-count checks driven by the step's contract.

**Evidence.**

- `packages/plugin/domain_packs.py:22` — `"verification_oracles": {`
- `packages/plugin/_oracles/builtins.py:90` — `def classify(raw_path: Any) -> str:`

**Metric.** 9 built-in oracle kinds (html/svg/python/javascript/json/yaml/toml/markdown/text); 0 executors for citation, DOI or numeric checks; 'verification_oracles' has 10 definitions in domain_packs.py and 0 readers.

**Probe.** `grep -rn 'verification_oracles' packages/plugin --include=*.py | grep -v tests -> only domain_packs.py literal definitions, no consumer`

---

## Domain 10 — Human UX, jargon and steering ergonomics (`UX-01..UX-10`)

### UX-01 — Jargon leakage audit

**Classification:** `FRICTION` · **Severity:** `P2`

**Finding.** Human-facing copy is largely plain English, but the advanced verbs still say 'epoch' and 'campaign' and print raw ids, while the other audited terms (tier B, cas, lease_gen, refinery, oracle, stand-in, watermark) never reach a human string at all.

**Analysis.** Counts: 'epoch' appears 91 times across packages/desktop/src, concentrated in the campaign panels (07c-overview-panels and 11-panel), and commands.py prints it in the /swarm-goal help and in its success line ('opened campaign {cid} (max_epochs=...)'). 'scope' appears in 4 human-facing command strings. The rest of the list is dead jargon: cas, lease_gen, refinery, oracle, stand-in, watermark and 'tier B' return 0 hits in user-facing strings, so the folklore about internal vocabulary leaking is mostly wrong - the actual leak is two words plus raw ids. Replacements: epoch -> 'round' (with 'round N of M'), campaign -> 'long-running goal', scope -> 'swarm' or 'run', raw ids -> a 6-char label plus title.

**Evidence.**

- `packages/plugin/commands.py:1517` — `"  Runs the goal over several rounds until it converges or the epoch and cost caps are reached."`
- `packages/plugin/commands.py:1552` — `return f"hermes-swarm: opened campaign {cid} (max_epochs={args['max_epochs']})."`

**Metric.** commands.py: 2 'epoch' strings + 4 human-facing 'scope' strings; desktop source: 91 'epoch' occurrences, concentrated in 07c-overview-panels and 11-panel; 0 hits for cas / lease_gen / refinery / oracle / stand-in / watermark / 'tier b' in human strings.

**Probe.** `grep -oiE 'epoch' packages/desktop/src/*.js | wc -l -> 91 ; for t in lease_gen refinery watermark 'tier b' oracle; do grep -roiE "$t" ... done -> all 0`

### UX-02 — First 60 seconds experience

**Classification:** `FRICTION` · **Severity:** `P2`

**Finding.** `/swarm build X` prints its acknowledgement only after the whole fused launch (open, preflight, plan, spawn, inject) has returned, and between that single line and the completion packet the CLI shows nothing - the only live progress surface is the Desktop band.

**Analysis.** commands.py:151 runs _fused_launch synchronously, and :167 builds the 'swarm launch queued' line afterwards; there is no 'opening scope', 'running preflight' or 'spawning @planner' output at any point. On a cold machine the preflight plus worktree provisioning measured elsewhere in this report can take 1-10 s, so the user's first 5-10 s are dead air with no evidence that anything happened. Desktop is better (a named pending state plus the SSE-driven board), which means the CLI-only user - the SSH case the brief cares about - has the worst experience. Fix direction: emit a line per phase (opening / preflight N checks / plan ready / lanes spawned) and stream the first board event as soon as the scope id exists.

**Evidence.**

- `packages/plugin/commands.py:151` — `fused = _fused_launch(ctx, goal, session) if goal else {}`
- `packages/plugin/commands.py:167` — `"hermes-swarm: swarm launch queued — {bits['profile']} ({bits['seats']} seats, "`

**Metric.** 1 CLI line at t~launch time, emitted only after the full fused launch returns; 0 CLI progress lines between launch and the final completion packet; Desktop: 1 named pending state + live board.

**Probe.** `grep -n 'swarm launch queued' packages/plugin/commands.py -> 167, downstream of the _fused_launch call at 151`

### UX-03 — Mid-flight course correction

**Classification:** `HALF_WIRED` · **Severity:** `P1`

**Finding.** `/swarm-goal <new goal>` is not a course correction: it inserts a new campaign row at epoch 0 and nothing else - it never edits or reprioritises steps, never steers or wakes a running lane, never cancels conflicting completed work, and its ON CONFLICT clause cannot dedupe because every call mints a fresh campaign id.

**Analysis.** The handler (commands.py:1520-1552) sends one hive_scope(action='campaign_open') with goal, mode and max_epochs. On the tool side (scope.py:1595-1638) that resolves an owned scope, writes one campaigns row, adds backlog items (none are passed) and starts one epoch; campaign_open itself mints camp-<10 hex> (campaigns_audit.py:140) so ON CONFLICT(campaign_id) at :157 can never fire, and the row is inserted with current_epoch 0 (:156). Nothing in the path touches steps, roster or wake state. So a user who discovers halfway that the goal is wrong gets a second, overlapping campaign attached to the same scope and the original lanes keep working on the old objective, which is the opposite of steering. Fix direction: define explicit semantics - either amend the scope's goal and re-plan non-started steps (with a board note explaining what was dropped), or refuse and ask for /swarm-pause then /swarm-goal.

**Evidence.**

- `packages/plugin/commands.py:1535` — `"action": "campaign_open",`
- `packages/plugin/_bus/campaigns_audit.py:140` — `cid = (campaign_id or f"camp-{uuid.uuid4().hex[:10]}").strip()[:96]`
- `packages/plugin/_bus/campaigns_audit.py:157` — `" ON CONFLICT(campaign_id) DO UPDATE SET updated_ts=excluded.updated_ts",`

**Metric.** 1 campaigns row + 1 epoch_start row + 1 board event per call; 0 step, roster or wake writes in the campaign_open path; 0 dedupe across active campaigns for one scope.

**Probe.** `grep -n 'campaign_open' packages/plugin/commands.py -> 1535; edges inspected in _tools/scope.py:1595-1638 and _bus/campaigns_audit.py:123-166`

### UX-04 — Reversibility / undo today

**Classification:** `SOLID` · **Severity:** `P3`

**Finding.** Undo is already automated rather than manual: /swarm undo resets to the recorded base when HEAD is still the landed tip, otherwise reverse-applies exactly the base..landed range as a revert commit, parks the old tip on a backup ref, refuses when swarm-touched paths are dirty, preserves unrelated dirty paths and writes an undo receipt artifact.

**Analysis.** scope_lifecycle.py:2239 picks the method from one comparison (head_before == landed): reset when nothing else happened, revert when the user has moved on, which is the right split. Wrapping it are a backup ref for the old tip, a keep-unrelated-changes path, a dry-run and a receipt artifact - i.e. the data model the brief assumed was missing already exists and is wired to the cockpit Undo button. The only manual fallbacks are the two data-absence cases (no landed range, head drifted), which is the correct place to stop automating. No finding here beyond keeping the receipt in the close digest.

**Evidence.**

- `packages/plugin/_tools/scope_lifecycle.py:2239` — `method = "reset" if head_before == landed else "revert"`

**Metric.** 2 automated methods (reset / reverse-apply revert commit) + backup ref + keep-unrelated + dry-run + receipt artifact; 2 manual fallbacks, both data-absence cases.

**Probe.** `grep -n 'head_before == landed' packages/plugin/_tools/scope_lifecycle.py -> 2239`

### UX-05 — needs_you decision quality

**Classification:** `HALF_WIRED` · **Severity:** `P1`

**Finding.** The Desktop needs_you card is a real four-button resolution surface wired to POST /say (which both resolves the escalation and wakes the lane), but the CLI only prints a one-line summary whose call to action is 'answer it in the Swarm panel (Desktop)' - a plain chat reply cannot resolve anything.

**Analysis.** commands.py:349/351/357 turn every escalation into text pointing at Desktop (7 such strings in the file). Resolution lives on the /say path, which maps a button choice onto an escalation resolve plus a wake; a user typing 'yes, do it' in CLI chat is only heard if the Primary agent then decides to call a tool on their behalf, which is a second inference away from the user's intent and easily missed while Primary is vision-only. This is the worst gap for CLI and SSH users: the product tells them to go find a desktop. Fix direction: accept a structured reply in chat ('needs_you #3: approve') by teaching Primary one resolution verb, and print the escalation id in the CLI line so the reply can name it.

**Evidence.**

- `packages/plugin/commands.py:349` — `nxt = "answer it in the Swarm panel (Desktop)"`

**Metric.** 7 occurrences of 'Swarm panel (Desktop)' in commands.py; 4 escalation buttons in the cockpit card; 0 CLI verbs that resolve an escalation.

**Probe.** `grep -c 'Swarm panel (Desktop)' packages/plugin/commands.py -> 7`

### UX-06 — /swarm slash command completeness

**Classification:** `HALF_WIRED` · **Severity:** `P2`

**Finding.** The CLI exposes 6 slash commands and 10 verbs while the gateway exposes 5 write routes carrying 20 action verbs, leaving 8 capabilities Desktop-only (Tier-3 approve/reject, per-pod steer, per-pod pause/resume, retire lane, nudge/wake member, dismiss watchdog, fork, pin) and only 3 CLI-only, and the CLI's own help text points users at Desktop instead of saying the action is unavailable.

**Analysis.** The registered commands are swarm, swarm-status, swarm-goal, swarm-pause, swarm-resume and swarm-replay (plugin.yaml:37-43); writes on the gateway are /say, /campaign/control, /approvals/resolve, /fork and /swarms/pin (plugin_api.py:128-141). The asymmetry is documented in the product's own strings: commands.py:35 says 'fork it in Desktop', :1040 says 'Desktop -> Past Swarms pins and forks', :1090 says 'Fork/Continue starts a new swarm from it'. So a CLI user is told, in three places, that the feature they asked about does not exist here. Fix direction: add /swarm-fork, /swarm-approve <id> and /swarm-retire <lane> (they are thin wrappers over the same write routes) and replace the 'in Desktop' phrasing with the command name.

**Evidence.**

- `packages/plugin/commands.py:35` — `"  /swarm history   past swarms in this repo (open one, or fork it in Desktop)\n"`
- `packages/plugin/commands.py:1040` — `lines.append("  /swarm history --inspect <id> opens one · Desktop → Past Swarms pins and forks.")`
- `packages/plugin/dashboard/plugin_api.py:134` — `router.post("/fork")(_routes_write.fork_endpoint)`

**Metric.** CLI: 6 registered commands (plugin.yaml:37-43) / 10 canonical verbs; Desktop: 5 POST routes / 20 action verbs; diff = 8 Desktop-only capabilities vs 3 CLI-only; 3 help strings redirect the user to Desktop.

**Probe.** `grep -c 'router.post' packages/plugin/dashboard/plugin_api.py -> 5 ; grep -n 'fork it in Desktop' packages/plugin/commands.py -> 35`

### UX-07 — Notification and attention discipline

**Classification:** `SILENT_BUG` · **Severity:** `P3`

**Finding.** Notifications fire at most once per transition through one shared dedupe slot that is never reset per swarm, so a second swarm closing with the same done/total (or a campaign reconverging at the same epoch) has its notification silently dropped, and nothing is sent at all while the panel is unmounted.

**Analysis.** 11-panel.js:987 holds a single lastKeyRef; :1011 returns early when the key repeats and :1012 stores it. Four emitNotify sites and three emitPet sites all share that one slot, and there is no reset when the root swarm changes, so the key space is global across swarms for the lifetime of the panel. The needs_you keys are effectively unique (they carry a board sequence), which is why the escalation case behaves; the closed: and converged: keys carry no swarm identity, so the second close in a session is silent. Unmount is the second half: the effect lives in the panel component, so a user who closes the panel gets no notification even though notify_on_complete is on. Fix direction: key on (root_swarm_id, transition, counter) and move the watcher to the plugin entrypoint so it survives panel unmount.

**Evidence.**

- `packages/desktop/src/11-panel.js:987` — `const lastKeyRef = useRef('')`
- `packages/desktop/src/11-panel.js:1011` — `if (!allowNotify || lastKeyRef.current === key) return`
- `packages/desktop/src/11-panel.js:1012` — `lastKeyRef.current = key`

**Metric.** 4 emitNotify sites + 3 emitPet sites, all guarded by 1 non-reset dedupe slot; 0 swarm-identity fields in the closed:/converged: keys; 1 mount point (the panel), so 0 notifications when unmounted.

**Probe.** `grep -n 'lastKeyRef' packages/desktop/src/11-panel.js -> 987 (decl), 1011 (compare), 1012 (store); no reset path in the file`

### UX-08 — Localization parity and RTL layout

**Classification:** `HALF_WIRED` · **Severity:** `P2`

**Finding.** EN/AR string parity is complete (524 leaves each, 0 missing) but the plugin never sets or observes a text direction, and the stylesheet contains zero RTL rules, so an Arabic locale renders fully translated strings inside a left-to-right layout.

**Analysis.** 13-i18n.js:3 (EN) and :596 (AR) flatten to 524 leaves on both sides with no missing or extra keys; only 3 values are legitimately identical (transport.ws/sse/poll). The newest surfaces are translated too: 07d-capacity-strip.js has 18 t() calls and no hardcoded prose, 07f-reversibility.js has 24. What is missing is the layout half: grep for dir="rtl", setAttribute('dir') or ':dir(rtl)' across desktop source and 12-styles.js returns 0, and there are no [dir=rtl] overrides - only 20 text-align:start declarations, which follow the document direction that is never set. Arabic users therefore get correct words in the wrong visual order, with icon/chevron affordances pointing the wrong way. Fix direction: set dir on the plugin root from ctx.i18n.locale (ar/he/fa -> rtl), and add RTL overrides for the 20 directional rules.

**Evidence.**

- `packages/desktop/src/13-i18n.js:596` — `const AR = {`
- `packages/desktop/src/13-i18n.js:3` — `const EN = {`

**Metric.** EN 524 leaves = AR 524 leaves, 0 missing, 0 extra, 3 identical values (transport.ws/sse/poll); 07d 18 t() calls, 07f 24 t() calls; 0 dir assignments and 0 'rtl' occurrences in 12-styles.js; 20 text-align:start rules.

**Probe.** `node -e "...new Function(readFileSync('packages/desktop/src/13-i18n.js')...)" -> 'EN leaves 524 AR leaves 524 / missing in AR 0 / extra in AR 0 / identical values 3 [transport.ws, transport.sse, transport.poll]'; grep -c rtl packages/desktop/src/12-styles.js -> 0`

### UX-09 — Completion summary quality

**Classification:** `FRICTION` · **Severity:** `P2`

**Finding.** The close digest carries counts, a verification ratio, a 'Needs attention' caveat and shared deliverable names, but it never lists changed file paths or next steps, and the completion packet that wraps it still opens with raw scope=/msg_id= identifiers.

**Analysis.** outer_loop.py:62-112 assembles five parts: 'Completed N/M tasks' (+skipped), 'Goal: ...', 'Needs attention: <failed/waiting names>', 'Verifications recorded: P/T passed', 'Shared deliverables: <up to 12 names>'. That is a decent executive summary and better than raw ids, but it omits the two things a user acts on: which files changed and what to do next. Because it is also capped (SCOPE_DIGEST_MAX_CHARS) with failed names clipped to 12, a large scope degrades to counts. Fix direction: append 'Changed: <paths from the landed range, top 10>' and 'Next: review the diff / run /swarm undo / close the chat', and strip the scope=/msg_id= header from the user-facing frame.

**Evidence.**

- `packages/plugin/_runner/outer_loop.py:62` — `def _compile_scope_digest(conn: Any, scope: dict, steps: list[dict]) -> str:`
- `packages/plugin/_runner/outer_loop.py:70` — `parts = [f"Completed {done}/{total} tasks" + (f" ({len(skipped)} skipped)." if skipped else ".")]`

**Metric.** 5 digest elements (counts, goal, caveats, verification ratio, <=12 deliverable names); 0 changed-path lines; 0 next-step lines; 1 internal-id header (scope=, msg_id=).

**Probe.** `read of packages/plugin/_runner/outer_loop.py:62-112 -> parts = ['Completed d/t tasks', 'Goal: ...', 'Needs attention: ...', 'Verifications recorded: p/t passed.', 'Shared deliverables: ...']`

### UX-10 — Settings overload

**Classification:** `HALF_WIRED` · **Severity:** `P2`

**Finding.** config_schema is a flat list of 28 keys (the brief says 27) carrying only type/label/description/default/min/choices with no group, section, advanced or order field, 22 of them have no in-product control at all, and the plugin's own Settings page renders a title plus one description line - zero controls.

**Analysis.** The schema keys are exactly: activation_mode, max_concurrent_children, tree_cap, swarm_max_members, max_spawn_depth, max_wakes_per_member, max_pair_bounces, profile, default_topology, qa_gate_mode, require_visual_qa, mascot_motion, default_members_density, collapse_completed_threshold, max_cost_usd_default, default_epoch_cap, retention_days, claims_enforce, auto_model_routing, swarm_model_tiers, notify_on_complete, isolation_mode, tier3_overnight_policy, oracle_anti_tamper, playbooks_opt_in, enable_flamegraph_spans, dynamic_topology_morph, record_globs. Only six reach the cockpit as ui_prefs (config.py:76-83: mascot_motion, default_members_density, collapse_completed_threshold, default_topology, qa_gate_mode, notify_on_complete), and registerSettingsPage (14-index.js:154-166) renders a heading and the version description, no inputs. So 'settings overload' is really 'settings vacuum': the user can change six things in the cockpit and the other 22 only by editing YAML. Fix direction: a primary five (activation_mode, profile, max_concurrent_children, notify_on_complete, max_cost_usd_default) plus an Advanced drawer generated from the schema, and add an explicit grouping field to the schema.

**Evidence.**

- `packages/plugin/_policies/config.py:76` — `UI_PREF_KEYS: tuple[str, ...] = (`
- `packages/desktop/src/14-index.js:154` — `ctx.registerSettingsPage({`
- `packages/desktop/src/14-index.js:162` — `ctx.i18n.t('v20.settingsDesc', resolvePluginVersion())`

**Metric.** 28 config_schema keys; 6 mirrored into the cockpit payload; 22 with no in-product control; 0 controls rendered by the settings page (title + 1 description line); 0 grouping/advanced/order fields in the schema.

**Probe.** `parse plugin.yaml config_schema -> 28 keys; grep -nE '^    (group|section|advanced|order|hidden|category):' plugin.yaml -> no matches; grep -n 'registerSettingsPage' src/14-index.js -> 154`

---

## Cross-cutting themes

**1. The verification loop is pointed at the wrong tree.** `VER-01` (wrong cwd) plus `VER-02`
(no combined-tree test) plus `VER-06` (no base SHA for regression diffing) mean the product can
issue a legitimate-looking PASS for work that was never exercised. `VER-03` then accepts
`python --version` as evidence. Four independent answers land on the same weakness, which is
why this is the first thing a v27 plan should fix, before any new capability.

**2. Half-wired is the dominant failure mode, not broken code.** `CTX-07` (promotion never
called), `CTX-08` (blinding skips two channels), `CTX-09` (diff generator unused), `VER-07`
(profile QA modes are metadata), `VER-08` (structured failures flattened to prose), `UX-03`
(`/swarm-goal` writes a campaign and nothing else), `UX-08` (translations without direction),
`UX-10` (28 settings, 6 reachable). In each case the schema, the function and often the test
exist; the last hop — a caller, a reader, a UI hook — does not. That is why the unit suite is
green while the feature is inert.

**3. Prompt economics are dominated by the tool block, not the prose.** `CTX-01` shows the 9
schemas cost ~4.2-4.6k tokens in every chat, swarm or not; `CTX-10` shows hive_scope alone is
42 properties and a 26-value enum. Trimming the prose packets (1.1-3.8k chars) is rounding
error next to that, and the schema is also where weak models fail.

**4. The CLI is the second-class surface.** `UX-02` (no progress output), `UX-05` (7 strings
telling you to open Desktop), `UX-06` (8 Desktop-only capabilities, 3 help strings redirecting).
A CLI/SSH user cannot approve, fork, retire or resolve from chat; the product's own copy admits
it. The fix is thin: the write routes already exist.

**5. Cost of a trivial task is ~4x its information content.** `FRIC-10` counts 11 mandatory
tool calls and 5 turns against 3; `FRIC-07` shows five finishes produce five coordinator wakes;
`FRIC-08` shows 1.2 s of worktree cost per cold lane. A solo fast path plus wake coalescing is
worth more than any new feature in this area.

## Unmeasured rows (explicit)

- FRIC-01: hive_scope(open), worktree provisioning and hive_spawn-to-first-token wall-clock require a live scope; only the import and boot-reconcile costs are measured here.
- CTX-02: the host-side re-render of a rebuilt child agent (child_turn.py:821) is not observable read-only; the plugin-side prefix is what is proven stable.
- FRIC-08: timings are from a throwaway repository under the scratch dir, not from this repo, and only on Windows.
- CTX-04/CTX-05/CTX-08: packet sizes and inbox leakage come from read-only packet compiles against a scratch coordination store, not from a live model run.

Nothing in the 40 answers is inferred from documentation alone; the four items above are the
only places where a measurement stops short of the live system.

## Reproduction appendix

Read-only commands used, in the order they appear in the answers:

```bash
cd packages/plugin && python3 -c "import schemas as s,json;print(sum(len(json.dumps(x)) for x in s.ALL_SCHEMAS))"
cd packages/plugin && python3 -c "from _hooks import post_tool as pt; print(pt._is_non_evidence_shell_cmd('python --version'))"
cd packages/plugin && python3 -c "from _hooks import opt_in; print(opt_in._is_explicit_swarm_opt_in_message('spawn a swarm to refactor'))"
grep -n 'for m in unread\[-20:\]' packages/plugin/_runner/wake_steer.py
grep -rn 'promote_eligible_rules' packages/plugin --include=*.py | grep -v pycache
grep -cE 'per_step|dual_high_risk|cross_review' packages/plugin/_bus/verification.py
node -e "/* count EN/AR leaves in packages/desktop/src/13-i18n.js */"
```

(The `node -e` probe reads one fixed repository file, `packages/desktop/src/13-i18n.js`, and
evaluates only its own literal object definitions to count translation leaves; no external or
untrusted input is involved.)

## Exit-gate checklist

- [x] 40/40 questions in this report answered and classified.
- [x] Every answer cites exact `file:line`, re-verified mechanically against `dfa85db`.
- [x] A measured metric accompanies every answer that asks for one; the four gaps are named above.
- [x] `scorecard-02.json` carries the same 40 entries with classification, severity, refs, finding, metric.
- [x] Nothing under `packages/`, `scripts/` or the desktop source was modified by this audit.


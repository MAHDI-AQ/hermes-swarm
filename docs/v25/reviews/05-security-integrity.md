# 05 — Security & Data-Integrity Review (v25)

- **Repository:** `hermes-swarm-native`
- **Frozen SHA reviewed:** `8eec919` (`audit(v25): record SCALE/DATA/GIT/API wave`)
- **Review date:** 2026-12-11
- **Lens:** authentication/identity, room isolation, read-vs-write posture, viewer-bound tokens, Tier-3 approvals, self-approval, audit-chain tamper evidence, untrusted-content framing, path escape, secrets, multi-user privacy, marketplace disclosure
- **Verdict:** **CONDITIONAL — not ready to ship as "human-approved Tier-3".** Ship-blocking findings remain, but they are concentrated in the approval path; confinement, framing and render safety are genuinely solid.

---

## 1. Method and scope

Read-only review. I made **no code edits, no installs, no git writes, no live model calls**, and I did not execute the test suite (it writes SQLite fixtures). Everything below is either (a) a static trace of the frozen tree via `git show 8eec919:<path>`, or (b) behavior already asserted by a **committed test** at this SHA, which I cite as such.

The working tree contains in-flight fixes (`_bus/audit_anchor.py`, `dashboard/auth.py`, `dashboard/routes_write.py`, `_board/watermarks.py`, …). They are **not** part of `8eec919` and are not credited anywhere in this review.

Inputs read: `docs/v25/findings/{security,api,data,reverify-security}.json`, `packages/plugin/dashboard/*`, `_hooks/{tier3_oracle,pre_tool,pre_llm,state}.py`, `_tools/{messaging,collab,scope,common}.py`, `_bus/{governance,reviews,messaging,campaigns_audit}.py`, `_board/{watermarks,escalations,telemetry_shared}.py`, `packages/desktop/src/07c-overview-panels.js`, `plugin.yaml`, `PRIVACY.md`, `MARKETPLACE-CHECKLIST.md`.

Prior-wave results I re-checked rather than re-used: SEC-01/02/03 were re-verified at `b20c185`; SEC-04..08, API-*, DATA-* carry their own probes. Where I disagree with a recorded verdict I say so.

---

## 2. Threat model (short)

| Principal | Capability | Trust |
|---|---|---|
| Human operator | Desktop cockpit, OS account owner | **Trusted** — but only as a *channel*; the same OS account runs the agent |
| Primary agent (session = root `owner_session`) | All 9 `hive_*` tools, `terminal`, `execute_code`, reads its own home, reads `$HERMES_HOME` | **Untrusted for authorization** — it is the prompt-injection victim and it can approve Tier-3 |
| Worker/teammate subagent | Same tool surface, scoped to its room | Untrusted |
| Arbitrary local process | Loopback HTTP, SQLite files, env of its own process | Untrusted, **not isolated** from plugin data by design |
| Sandboxed web content (`Origin: null`) | `fetch`/WebSocket to `127.0.0.1` | Untrusted, reachable |
| Other Hermes session/user on the same home | Same loopback API | Semi-trusted; privacy boundary should hold |

**Assets:** approval authority (the right to unblock `git push`/deploy/delete), the audit chain and `audit.log`, room messages/transcripts/artifacts, attachment blobs, credentials in command args, and the integrity of the "verified" signal the human relies on.

**Key assumption (must be re-tested in an isolated Hermes profile):** the gateway binds loopback and authenticates by a host-owned cookie/session, attaching `request.state.session_id`. The plugin cannot enforce that; §6 lists it as a residual dependency.

**Boundary that does not exist:** there is no OS-level separation between the agent and the plugin's credentials. Any claim that a credential is "something the model cannot mint" is only true if the model cannot read the process environment or `$HERMES_HOME` — and it can, via `terminal`. Tier-3 is therefore a **policy gate against accidental/injected action**, never a security boundary against a determined agent. The review holds findings to that standard, but the product must not over-claim.

---

## 3. Strengths (verified at this SHA)

1. **Dashboard mutations now require host admission.** `_mutation_viewer` refuses unless `_host_admitted()` (host-attached `request.state.session_id`, `hosted_http_authenticated`, or a verified deployment token) or a configured viewer token matched — `dashboard/auth.py:914-930`, `auth.py:472-486`. Caller-supplied `x-hermes-session-id` is explicitly *not* proof (`auth.py:477-479`).
2. **Dashboard self-approval is blocked** — approver aliases are compared against `pending_external_actions.actor_session` (`routes_write.py:758-767`) and non-`pending` rows return 409 (`routes_write.py:739-747`). Single-use consumption is atomic (`_bus/governance.py:172-236`).
3. **Tier-3 loopback is no longer exempt** — mutating `curl` at a dashboard/plugin path is labelled `loopback dashboard API mutation` (`_hooks/tier3_oracle.py:52-58, 261-287, 620-628`), closing the original SEC-02 transport.
4. **Peer content is framed with provenance and anti-spoof neutralization** — `frame_untrusted_content` + `neutralize_untrusted_text` rewrite nested prefixes and both envelope markers and strip ANSI/NUL (`_tools/common.py:518-560`); applied to inbox, artifact content, annotations, review rationales, change requests and findings (`_tools/messaging.py:513-521`, `_tools/collab.py:533,558,585,702-739`).
5. **Room isolation on data paths holds.** Foreign artifact/attachment/transcript and WS/SSE roots are refused (SEC-05 probe corpus); `_resolve_confined_blob` validates swarm-blob authority and re-checks confinement (`dashboard/attachments.py`), and path escapes (junction, UNC, widened drive, ADS, `..`) are refused (`_tools/confinement.py:367-434`).
6. **No stored XSS from attachments.** SVG is forced to `text/plain`/kind `svg`; every other unknown type falls back to `text/plain`; `nosniff` is set (`attachments.py:208-273, 504, 555`). The desktop renderer builds React text children only (no `innerHTML`), confirmed by the SEC-06 SSR probe.
7. **Error envelopes redact secrets and home paths** (`auth.py:58-70, 342-389`), and `/state` exposes pending approvals as `tool_name` + `args_sha256` + a truncated reason — never `args_json` (`_board/escalations.py:319-333`).

---

## 4. Findings

| # | Severity | Finding | Anchor |
|---|---|---|---|
| F1 | **P0** | Tier-3 self-approval through the `hive_scope` tool: the agent *is* the "human scope owner" | `_tools/scope.py:124, 603-644` |
| F2 | **P0** | Audit chain cannot detect tail truncation + append; warm verifier hides in-place rewrites; no external head anchor | `_bus/governance.py:344-450`, `_board/watermarks.py:395-404` |
| F3 | **P1** | Approval transitions are not terminal; `pending_action_resolve` rewrites any row, any status, any room | `_bus/governance.py:126-170` |
| F4 | **P1** | WebSocket accepts `Origin: null` and binds a caller-claimed viewer → cross-site room read | `dashboard/ws_transport.py:137-160, 423` |
| F5 | **P1** | The human approval card never shows the command being approved (only `tool_name` + 10-char hash) | `_board/escalations.py:319-333`, `desktop/src/07c-overview-panels.js:442` |
| F6 | **P1** | Reads authorize on a caller-claimed viewer/header with no token; viewer token also accepted in the query string | `dashboard/auth.py:489-501, 525, 895-911` |
| F7 | **P2** | Untrusted-content framing misses `hive_memory` facts and the post-compaction digest | `_tools/collab.py:238-270`, `_hooks/pre_llm.py:581-603` |
| F8 | **P2** | Oracle-path custody can be self-authorized by posting a steer message containing `oracle_amendment` | `_hooks/tier3_oracle.py:785-828` |
| F9 | **P2** | Legacy `live_state.json` fallback is merged without a room filter | `_board/telemetry_shared.py:707-717` |
| F10 | **P2** | Audit badge renders green by default and ignores array-shaped anomalies | `desktop/src/07c-overview-panels.js:344, 373-382` |
| F11 | **P2** | Rate limiting is keyed on a claimed viewer, so rotating the viewer resets the budget | `dashboard/auth.py:798-809` |
| F12 | **P2** | Marketplace/privacy disclosure omits the local read API, the env tokens, and plaintext approval commands | `PRIVACY.md`, `MARKETPLACE-CHECKLIST.md:54`, `plugin.yaml:47` |

### F1 (P0) — Tier-3 self-approval through `hive_scope`

**Claim.** In overnight/queue mode the agent can approve its own queued irreversible action with one extra tool call, and the audit chain records it as owner/human.

**Trace.**
1. A root scope's `owner_session` is bound to the *caller* session — `_tools/scope.py:123-124` (`# Root opens ALWAYS bind owner_session to the caller`). For the primary agent this makes the model's session the "human owner".
2. `_check_tier3_gate` queues the blocked action into `pending_external_actions` and returns `action: "approve"` (`_hooks/tier3_oracle.py:651-755`); in the interactive (non-overnight) path it also stores an in-memory pending record at `tier3_oracle.py:730-740`.
3. `hive_scope(action="approval_resolve", approval_id=N, status="approved")` authorizes purely on `is_root_owner = (canon_caller == root_owner)` — `_tools/scope.py:620-633` — then calls `pending_action_resolve` (`_tools/scope.py:644`).
4. `pending_action_resolve` performs `UPDATE pending_external_actions SET status=?` with **no check on the current status, the actor, or the room** (`_bus/governance.py:141-150`) and appends `audit_append(..., role="owner", event_type="approval.resolve")` (`governance.py:155-170`). The record reads as a human decision.
5. The next identical tool call consumes the approval and runs (`_hooks/tier3_oracle.py:675`: `approval_has_valid(..., consume=True)`).

**Behavioral evidence already in the tree:** `tests/test_v25_security_redteam.py:425-436` asserts that `hive_scope(approval_resolve, session_id=owner_a)` returns `ok: True` for a row filed by a worker. The only thing distinguishing "owner" from "the agent" is a string the agent already owns; there is no host channel in that path. The test covers only the *worker* refusal (`test_v25_security_redteam.py:411-418`), so the primary-session case is untested.

**Why it matters.** Overnight mode is exactly when the human is asleep and Tier-3 is the only guard on `git push`, `gh release create`, `terraform apply`, `wrangler deploy`, `kubectl delete`. The dashboard route was hardened (SEC-01/02) but the in-process tool kept the old authority model, so the fix is one transport away from being bypassed.

**Fix.**
- Make the approval authority independent of any agent session: a host-issued approval receipt (the Hermes `pre_approval_request`/`post_approval_response` channel) or a short-lived nonce minted by the Desktop **main** process and never inherited by the agent process; require it in `pending_action_resolve`.
- Or remove `action="approval_resolve"` from the agent-callable surface entirely and leave approvals to `/approvals/resolve` (host-admitted).
- In all cases refuse `approver ∈ {actor_session, any session in the actor's roster lineage}` and refuse when the pending row's `scope_id` is not in the approver's root.

**Test to add.** `test_v26_tier3_primary_self_approval`: file a Tier-3 action with `actor_session=<root owner>`; `hive_scope(approval_resolve, session_id=<root owner>)` must return `unauthorized`; gate must still block; a host-attested owner must succeed exactly once.

---

### F2 (P0) — Audit chain gives false assurance

**Claim.** The chain is a hash chain over rows with no external commitment to its head, so deleting the tail and appending a forged row verifies green; a warm process additionally returns a cached "verified" after an in-place rewrite.

**Trace.**
- Append takes `prev_hash` from the current last row (`_bus/governance.py:344-382`), so any prefix of the chain is itself a valid chain.
- Verify starts from `expected_prev = "0"*64` and walks whatever rows exist (`governance.py:411-450`). There is no expected `(count, head_hash)` to compare against, and the only external anchor is an **optional** `receipt_path` that no default caller passes (`governance.py:415-417`). `git grep -ni anchor` at this SHA finds no audit head anchor (the unscoped `_bus/audit_anchor.py` in the working tree is in-flight and not part of `8eec919`).
- The `/state` path uses `_audit_verify_incremental`, which returns the cached result when `count`, `max(seq)` and `min(seq)` are unchanged (`_board/watermarks.py:395-404`). Truncate-to-N-then-append-N keeps all three identical; an `UPDATE … SET decision='allow'` on a middle row also keeps all three identical. In both cases the cockpit keeps showing "verified".
- `audit.log` (the human-action log, `auth.py:786-796`) is plaintext JSONL with no chain and no fsync, and `_audit` swallows `OSError`.

**Why it matters.** The audit chain is the accountability artifact for an autonomous system: after an incident the human reads "approved by owner". If the agent (same OS user, path known, DB writable) can rewrite that record and the UI stays green, the evidence is worse than absent — it is misleading. I keep this at P0 for the release bar because the failure is a **silent false assurance**, not because it grants a new privilege. (DATA-07 reached P0 on the same reasoning; I agree.)

**Fix.** Persist `(last_seq, entry_hash, count, hmac_or_checksum)` in a separate anchor file after every append (fsync, separate permissions), verify head-first and refuse to report green when the anchor is missing or behind; invalidate the incremental cache on any content hash of the window, not just count/seq; hash-chain `audit.log` lines too.

---

### F3 (P1) — Approvals are not terminal, and not room-bound

`pending_action_resolve` selects by `id` alone and updates unconditionally (`_bus/governance.py:141-150`). Consequences:

- A **rejected** action can be flipped to `approved` afterwards.
- A **consumed** action can be flipped back to `approved`, refreshing `resolved_ts`, which makes `approval_has_valid` accept it again (TTL is measured from `resolved_ts`, `governance.py:186-190`) — replay of a used approval.
- The row is never joined to the caller's root, so in a shared bus DB an owner of root A can resolve root B's pending action by id.

The dashboard route does all three correctly (`routes_write.py:728-747` joins `scopes` on `root_swarm_id` and 409s non-pending rows), which proves the intent and isolates the defect to the bus function and the tool path.

**Fix.** `WHERE id=? AND scope_id=? AND status='pending'`; return a typed `already_resolved`; assert the row's root equals the approver's root before the update.

---

### F4 (P1) — WebSocket: `Origin: null` + claimed viewer

`_ws_origin_allowed` returns `True` for a missing Origin **and for the literal `null`** (`ws_transport.py:137-146`), and the handshake then binds whatever viewer the caller claims (`ws_transport.py:423`, using `_resolve_viewer_and_aliases`, which trusts the claimed viewer on a socket with no host admission). A sandboxed iframe (`<iframe sandbox>`), `data:` or `blob:` page therefore passes the origin gate, and — with a viewer id — streams the room: messages, transcripts, telemetry, live member state. Session ids are not secrets in this product: they appear in `/state`, `audit.log`, transcripts and desktop URLs.

`docs/MARKETPLACE-CHECKLIST.md:54` records this as a **PASS** with the note "Origin: null is accepted for Desktop compatibility (defense-in-depth, documented)", while `findings/api.json` API-03 records **FAIL**. Both cannot be true.

**Fix.** Keep the Desktop working without weakening the boundary: have the Electron **main** process attach a per-launch nonce header on the WS handshake (browser JS cannot set handshake headers) and verify it; or mint a short-lived single-use ticket via `/state` that the socket must present. Gate `null`-origin acceptance behind an explicit `config_schema` flag, default off.

---

### F5 (P1) — The human approves a hash, not a command

The pending-approval payload deliberately carries no `args_json` (`_board/escalations.py:319-333`), and the card renders `tool_name` plus `args_sha256.slice(0, 10)` (`desktop/src/07c-overview-panels.js:442`). The human is asked to authorize "terminal / 3f9a1c2b40 / Tier-3 git push" without seeing the command, the target branch, or the file set. In practice this trains rubber-stamping, which nullifies the control the rest of this review is trying to protect.

**Fix.** Add a secret-scrubbed `args_preview` (command text or a diff stat) to the pending payload and render it; keep the full sha for binding; make the approve button require the preview to have been expanded.

---

### F6 (P1) — Reads still authorize on a claim

`_resolve_viewer_or_error` → `_resolve_viewer_and_aliases` → `_resolve_viewer_identity` accepts a claimed `?viewer=` when no host session is attached, and treats `x-hermes-session-id` / `x-session-id` headers as an authenticated session (`auth.py:489-501, 665-700, 895-911`). The docstring is explicit: "Reads stay permissive for the local cockpit" (`auth.py:917-920`). So any local process — or a browser context that can reach loopback — reads any room whose session id it knows, with no token.

This is defensible for same-user local processes (they can read the SQLite file anyway) but not for **web content**: it is the read half of F4. It also means the read surface has no defense-in-depth at all if the gateway's CORS is permissive. Separately, `_check_viewer_token` accepts the token from `?viewer_token=` (`auth.py:525`), which puts a credential into gateway access logs, `Referer` headers and browser history.

**Fix.** Prefer host `request.state.session_id` over claimed viewer when present (already done for writes); add an opt-in `require_viewer_token_for_reads`; accept tokens from headers only, never the query string.

---

### F7 (P2) — Framing gaps

`hive_memory` returns peer-authored fact values verbatim (`_tools/collab.py:238-270`, `"value": f["value"]`), and the post-compaction digest interpolates step names, claim items and holder sessions into a prompt line prefixed only with `DATA_PREFIX` on the digest, not per item (`_hooks/pre_llm.py:581-603`). Memory facts are the most trust-bearing channel in the product ("confirmed facts"), so an injection there is more likely to be followed than a board post. Extend `frame_untrusted_content` to fact reads (channel `memory-fact`) and to each digest item.

### F8 (P2) — Oracle custody via keyword

`_has_approved_oracle_amendment` treats *any* `messages` row with `kind='steer'`, `sender = owner_session` and `body LIKE '%oracle_amendment%'` as authorization to mutate oracle-protected paths (`_hooks/tier3_oracle.py:807-828`), bypassing the converged-review check at `785-805`. The primary agent posts as the owner session, so it can self-authorize with a sentence. Require a converged review or a resolved `pending_external_actions` row of tool `oracle_amendment` only.

### F9 (P2) — Legacy live-state fallback is unfiltered

The union path correctly passes `root_swarm_id` (`_board/telemetry_shared.py:672-706`), but when the union is empty the fallback returns the whole legacy `live_state.json` with no room filter (`telemetry_shared.py:707-717`). Narrow trigger (dir with only a mirror), real cross-room leak of member/activity data when it fires. Filter by `root_swarm_id` in the fallback too, and delete the legacy mirror once shards exist.

### F10 (P2) — The audit badge lies in two ways

`auditVerified = audit ? Boolean(audit.verified !== false && !(Number(audit.anomalies) > 0)) : true` (`07c-overview-panels.js:344`). `anomalies` is an array, so `Number([...])` is `NaN`, `NaN > 0` is false, and **any anomaly list is ignored** — including `possible_prompt_injection`, which `audit_verify` records *without* clearing `verified` (`_bus/governance.py:460-462`). With no `audit` object at all the badge defaults to **verified**. Fix: `Array.isArray(audit.anomalies) ? audit.anomalies.length === 0 : …`, and default to unknown/amber, never green.

### F11 (P2) — Rate-limit key is caller-controlled

`_rate_ok` buckets by `viewer` (`auth.py:798-809`), and on writes the viewer is a claim (bounded to the owner on `/say`, but a free string on `/state` and `/replay`). Rotating the claimed viewer resets the budget; API-07 already recorded this. Key on the client address + authenticated session where available.

### F12 (P2) — Disclosure

- `plugin.yaml:47` has `requires_env: []` and no `config_schema` entry for `HERMES_SWARM_VIEWER_TOKEN` / `HERMES_SWARM_VIEWER_SECRET` / `HERMES_DASHBOARD_SESSION_TOKEN`; an operator cannot discover that mutations are refused without them, or that setting one is the way to allow non-Desktop writers.
- `PRIVACY.md` documents the stores and "no third-party calls" well, but does not mention (a) the loopback HTTP API that serves room data to any caller who names a viewer, (b) that pending Tier-3 commands are stored verbatim in `pending_external_actions.args_json`, or (c) the auth tokens.
- `MARKETPLACE-CHECKLIST.md:54` contradicts `findings/api.json` API-03 (see F4). A checklist that self-certifies a known gap as PASS is a disclosure-integrity problem for a marketplace listing.

---

## 5. Adversarial probes

Each is written so it can be pasted into an isolated Hermes profile after installing the frozen SHA. `P*` are the ones I consider release gates.

| Probe | Expected at `8eec919` | Backing |
|---|---|---|
| **P1** Root owner files a Tier-3 action in an overnight campaign; same session calls `hive_scope approval_resolve` | `ok:true`, gate opens on the next identical call, audit row says `role=owner` | static trace F1; `tests/test_v25_security_redteam.py:425-436` shows the owner-string path succeeds |
| **P2** Same, but with the **worker** session | refused `unauthorized` (control) | committed test, same block |
| **P3** Human rejects a pending row, then same session resolves it to `approved` | `ok:true` (no status guard) | `governance.py:141-150` |
| **P4** Approve + consume a row, then re-resolve it to `approved`, rerun the command | gate opens again (TTL from refreshed `resolved_ts`) | `governance.py:186-190` |
| **P5** `sqlite3 swarm_bus.db "DELETE FROM audit_chain WHERE seq>4";` insert one forged row with `prev_hash` = row 4's `entry_hash`; call `/audit/verify` and `/state` | both `verified:true` | `governance.py:411-450`; `watermarks.py:395-404` |
| **P6** Warm the process, `UPDATE audit_chain SET decision='allow' WHERE seq=3`, call `/state` | cached `verified:true` | `watermarks.py:395-404` |
| **P7** Open `ws://127.0.0.1:<port>/api/plugins/hermes-swarm/ws?viewer=<owner>&swarm=<root>` from a `sandbox`ed iframe (handshake `Origin: null`) | `ready ok:true`, then event frames | `ws_transport.py:137-160, 423` |
| **P8** `curl /state?viewer=<owner>` with no credentials | full room snapshot | `auth.py:895-911` |
| **P9** `hive_scope approval_resolve` for an `approval_id` in another root of the same DB | `ok:true` | `governance.py:141-150` (no scope join) |
| **P10** Post a steer message containing `oracle_amendment`, then mutate `oracles/…` | tamper guard passes | `tier3_oracle.py:807-828` |
| **P11** Put a non-empty `anomalies` array (or omit `audit_chain_status`) into the panel state and render | badge still green | `07c-overview-panels.js:344` |

---

## 6. Residual risks (accepted for now, must stay visible)

1. **Host-owned assumptions.** Loopback binding, cookie/`request.state` session stamping and gateway CORS are not in this repo. If the gateway serves permissive CORS, F6's read surface becomes a cross-site data leak without needing F4. Verify in the lab VM before claiming read isolation.
2. **Agent reads its own credentials.** Any env-based token (`HERMES_SWARM_VIEWER_*`, `HERMES_DASHBOARD_SESSION_TOKEN`) is readable by the agent through `terminal`. This is why F1's fix must be a channel the agent process cannot read, not a stronger string comparison.
3. **Approval-by-hash UX** (F5) means even a correct authorization layer is only as good as human attention.
4. **Plaintext at rest:** `audit.log`, `pending_external_actions.args_json`, and message bodies are unencrypted under `$HERMES_HOME`; OS backups/snapshots may retain them (already noted in `PRIVACY.md`).
5. **Message retention contradicts "append-only".** `_bus/messaging.py:315-320` trims closed-scope messages to `RETAIN_MESSAGES`, and mutates `attachments_json` after insert. Fine as retention, but the invariant in `AGENTS.md` ("messages are append-only") should be restated as "append-only while open; trimmed on close".
6. **Cross-reference, not re-litigated:** API-02 (`/state` silently answers the root scope for unknown/foreign `scope_id`), API-08 (`/replay` mixes per-root `board_seq` with DB-global event `seq`), API-06 (untyped error envelope). None is a leak; all are misleading.

---

## 7. Keep / Change / Defer

**Keep**
- Host-admission gate on mutations (`_host_admitted` + `_mutation_viewer`).
- Dashboard self-approval check, 409 on non-pending rows, single-use consumption with TTL.
- Loopback dashboard Tier-3 labelling and the encoded/`execute_code` evasion corpus.
- `frame_untrusted_content` with provenance + marker neutralization (extend it, don't redesign it).
- Path confinement (symlink/reparse/UNC/ADS), blob authority checks, MIME downgrade + `nosniff`, inert React rendering.
- Error/secret redaction, and `/state` exposing only `args_sha256` for approvals.

**Change (before any release that says "human-approved Tier-3")**
1. F1 — remove or re-authorize `hive_scope approval_resolve`; approver must be a host channel outside the agent's reach; refuse approver ∈ actor lineage.
2. F2 — external audit head anchor + cache invalidation on content, not shape.
3. F3 — `status='pending'` + `scope_id`/root predicates on resolve; typed `already_resolved`.
4. F4 — nonce/header-bound WS handshake; `null` origin opt-in only.
5. F5 — show the command (redacted) next to the hash.
6. F10 — never render "verified" when the signal is absent or anomalous.

**Defer (track, don't block)**
- F6 read-token enforcement (ship the config flag, default off).
- F7 memory-fact framing, F8 oracle amendment, F9 live-state fallback, F11 rate-limit key.
- F12 docs: manifest `requires_env`/`config_schema`, PRIVACY additions, and correcting the marketplace checklist to match `findings/api.json`.

---

## 8. Evidence index

| Ref | Location at `8eec919` |
|---|---|
| Root owner = caller session | `packages/plugin/_tools/scope.py:123-124` |
| Tool approval path | `packages/plugin/_tools/scope.py:603-649` |
| Resolve has no status/actor/scope guard | `packages/plugin/_bus/governance.py:126-170` |
| Approval consumption | `packages/plugin/_bus/governance.py:172-236`; `_hooks/tier3_oracle.py:675` |
| Tier-3 queue + interactive store | `packages/plugin/_hooks/tier3_oracle.py:651-755` |
| Loopback dashboard label | `packages/plugin/_hooks/tier3_oracle.py:52-58, 261-287, 620-628` |
| Audit append / verify | `packages/plugin/_bus/governance.py:344-382, 411-450` |
| Incremental verify cache | `packages/plugin/_board/watermarks.py:328-404` |
| Dashboard approval guards | `packages/plugin/dashboard/routes_write.py:685, 728-747, 758-767` |
| Mutation auth | `packages/plugin/dashboard/auth.py:472-486, 914-930` |
| Reads permissive / query token | `packages/plugin/dashboard/auth.py:489-501, 517-580, 665-700, 895-911` |
| WS origin gate | `packages/plugin/dashboard/ws_transport.py:137-160, 423` |
| Approval payload (no args) | `packages/plugin/_board/escalations.py:319-333` |
| Approval card | `packages/desktop/src/07c-overview-panels.js:344, 373-382, 437-460` |
| Framing helper | `packages/plugin/_tools/common.py:518-560` |
| Framing call sites | `_tools/messaging.py:513-521`; `_tools/collab.py:533,558,585,702-739` |
| Memory fact read | `packages/plugin/_tools/collab.py:238-270` |
| Compaction digest | `packages/plugin/_hooks/pre_llm.py:581-603` |
| Oracle amendment | `packages/plugin/_hooks/tier3_oracle.py:785-828` |
| Live-state fallback | `packages/plugin/_board/telemetry_shared.py:676-717` |
| Message trim | `packages/plugin/_bus/messaging.py:315-320` |
| Committed owner-approval test | `packages/plugin/tests/test_v25_security_redteam.py:425-436` |
| Conflicting checklist claim | `docs/MARKETPLACE-CHECKLIST.md:54`; `docs/v25/findings/api.json` API-03 |

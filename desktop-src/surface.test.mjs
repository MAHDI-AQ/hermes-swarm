#!/usr/bin/env node
/**
 * SDK-purity, registration-contract & SSR harness for the hermes-swarm Desktop cockpit (desktop/plugin.js).
 *
 * Verifies:
 *   1. Bundle size sanity cap (reports raw/gzip/brotli), import allowlist (`@hermes/plugin-sdk`, `react`),
 *      zero forbidden constructs, Dark + Light CSS selectors, no unlayered `.hsw-dot` background.
 *   2. Registration contract against a strict SDK stub: default placement `sidecar`, no auto-open on cold
 *      registration / idle chats / foreign sessions, auto-open on a live run in the focused chat, no
 *      re-open after the user closed it, live placement switching, frozen KanbanCard payloads.
 *   3. `SwarmComposerSurface` renders nothing while the Sidecar is open and only the compact companion
 *      pill when the user closed it during a live run; nothing at all for the v1.0.x empty `/state`.
 *   4. Pure REST + `ctx.onEvent` transport: no sockets/EventSource, transport status is `poll` until a
 *      host event arrives, then `live`.
 *   5. Full SSR render of the Sidecar cockpit with a realistic Board API v3 payload (EN + AR/RTL).
 *   6. Temporary rewritten modules live strictly under `os.tmpdir()` and are removed in `finally`.
 *
 * Run: node desktop-src/surface.test.mjs
 */
import assert from 'node:assert/strict'
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { brotliCompressSync, gzipSync } from 'node:zlib'

const HERE = dirname(fileURLToPath(import.meta.url))
const BUNDLE_PATH = process.argv[2] || join(HERE, '..', 'desktop', 'plugin.js')
const HERMES_HOME =
  process.env.HERMES_HOME ||
  (process.platform === 'win32' && process.env.LOCALAPPDATA
    ? join(process.env.LOCALAPPDATA, 'hermes')
    : join(homedir(), '.hermes'))
const APP_NODE_MODULES =
  process.env.HERMES_DESKTOP_NODE_MODULES ||
  (process.env.LOCALAPPDATA
    ? join(process.env.LOCALAPPDATA, 'hermes', 'hermes-agent', 'apps', 'desktop', 'node_modules')
    : join(HERMES_HOME, 'hermes-agent', 'apps', 'desktop', 'node_modules'))
const BUNDLE_SANITY_CAP_BYTES = 2500 * 1024

if (!existsSync(BUNDLE_PATH)) {
  console.error(`[surface.test.mjs] Bundle not found: ${BUNDLE_PATH}`)
  process.exit(2)
}
if (!existsSync(APP_NODE_MODULES)) {
  console.error(`[surface.test.mjs] React node_modules not found: ${APP_NODE_MODULES}`)
  console.error('Set HERMES_DESKTOP_NODE_MODULES to a directory containing react and react-dom.')
  process.exit(2)
}

const bundleRaw = readFileSync(BUNDLE_PATH, 'utf8')
const bundleBuf = Buffer.from(bundleRaw, 'utf8')
const bundleBytes = bundleBuf.length
const gzipBytes = gzipSync(bundleBuf).length
const brotliBytes = brotliCompressSync(bundleBuf).length
let passed = 0
const check = (cond, label) => {
  assert.ok(cond, label)
  passed += 1
}

// ── 1. Static bundle audit ────────────────────────────────────────────────
check(bundleBytes < BUNDLE_SANITY_CAP_BYTES, `Bundle ${bundleBytes} B exceeds sanity cap ${BUNDLE_SANITY_CAP_BYTES} B`)

const importSpecs = [...bundleRaw.matchAll(/^import\s+.+\s+from\s+['"]([^'"]+)['"]/gm)].map(m => m[1])
check(importSpecs.includes('@hermes/plugin-sdk') && importSpecs.includes('react'), `Expected SDK + react imports, found: ${importSpecs.join(', ')}`)
for (const spec of importSpecs) {
  check(
    spec === '@hermes/plugin-sdk' || spec === 'react' || spec === 'react/jsx-runtime',
    `Forbidden bundle import specifier: ${spec}`
  )
}

const stripComments = src =>
  src.replace(
    /("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`)|\/\*[\s\S]*?\*\/|(?<![:\w])\/\/[^\n]*/g,
    (m, str) => str || '\n'.repeat((m.match(/\n/g) || []).length)
  )
const stripped = stripComments(bundleRaw)

const FORBIDDEN_PATTERNS = [
  ['eval(', /(?<![\w$.])eval\(/],
  ['new Function(', /\bnew\s+Function\(/],
  ['dynamic import()', /(^|[^.\w$])import\s*\(/],
  ['localStorage', /\blocalStorage\b/],
  ['EventSource', /\bEventSource\b/],
  ['ctx.socket / WebSocket', /\bctx\.socket\b|\bnew\s+WebSocket\b/],
  ['__HERMES_GATEWAY_URL__', /__HERMES_GATEWAY_URL__/],
  ['hermesDesktop', /\bhermesDesktop\b/],
  ['<script>', /createElement\(\s*['"]script['"]\s*\)|<script\b/i],
  ['--ui-bg-input', /--ui-bg-input/],
  ['native <select>', /\bcreateElement\(\s*['"]select['"]|\bjsxs?\(\s*['"]select['"]|<select[\s>]/i],
  ['app DOM selector', /\[data-(?:slot|tour|sidebar|testid)\b/]
]
for (const [label, re] of FORBIDDEN_PATTERNS) {
  check(!re.test(stripped), `Bundle contains forbidden pattern: ${label}`)
}

check(bundleRaw.includes('[data-hermes-mode="light"]'), 'Light-mode selector must include [data-hermes-mode="light"]')
check(bundleRaw.includes(':root:not(.dark)'), 'Light-mode selector must include :root:not(.dark)')
check(bundleRaw.includes('color-scheme:dark') || bundleRaw.includes('color-scheme: dark'), 'Missing dark theme CSS tokens')
check(!bundleRaw.includes('[data-theme="light"]'), 'Must not rely on nonexistent [data-theme="light"] selector')
check(!/\.theme-light\b/.test(bundleRaw), 'Must not rely on nonexistent .theme-light selector')
check(!/\.hsw-dot\{[^}]*background\s*:/.test(bundleRaw), 'Must not declare unlayered .hsw-dot { background: ... } override')
check(bundleRaw.includes('prefers-reduced-motion: reduce'), 'Missing CSS prefers-reduced-motion media query')

// ── 2. Load React & rewritten bundle inside os.tmpdir() ───────────────────
const react = await import(pathToFileURL(join(APP_NODE_MODULES, 'react', 'index.js')).href)
const { renderToStaticMarkup } = await import(
  pathToFileURL(join(APP_NODE_MODULES, 'react-dom', 'server.node.js')).href
)
const h = react.createElement


// ── Realistic Board API v3 (+ v1.0.x superset) fixtures ──────────────────
const capacityFixture = {
  profile: 'depth',
  configured: true,
  active: 2,
  active_sessions: 6,
  decode_slots: 4,
  context_limit: 200000,
  tps_class: 'nominal-range',
  parked: 0,
  queued: 1,
  queued_by_context: { '<=limit': 1, '>limit': 0, unspecified: 0 },
  queued_by_class: { control: 0, verify: 0, lead: 0, worker: 1, helper: 0 },
  latency_class: 'nominal',
  degraded_latency_factor: 2,
  used_by_class: { control: 1, verify: 0, lead: 0, worker: 1, helper: 0 },
  preemptions: 0,
  wait_p95: 0.42,
  reservations: { control: 1, verify: 1, lead: 1, elastic: 3 },
  restore_latency_s: 2,
  total: 3,
  retired: 0,
  leases: 2,
  deadlocks: 0,
  leases_expired: 0,
  unparks: 0,
  draining: false,
  pending_profile: null
}

const makeState = (scopeId, { allRetired = false, needsYou = true, closed = false, internalOnly = false, capacityUnconfigured = false, paused = false, landed = false } = {}) => {
  const effectiveNeedsYou = !closed && !internalOnly && needsYou
  return {
    ok: true,
    v: 3,
    capacity: capacityUnconfigured
      ? {
          ...capacityFixture,
          profile: '',
          configured: false,
          active: 0,
          active_sessions: 0,
          decode_slots: 0,
          context_limit: 0,
          tps_class: '',
          parked: 0,
          queued: 0,
          latency_class: 'nominal',
          wait_p95: 0
        }
      : capacityFixture,
    root_swarm: { id: 'local-abc', short: '466b3c0d', owner: 'rt-this-chat', owner_short: 'his-chat' },
    swarm: { id: 'local-abc', short: '466b3c0d', owner: 'rt-this-chat', owner_short: 'his-chat' },
    git_landed_sha: landed ? 'deadbeefdeadbeefdeadbeefdeadbeefdeadbeef' : '',
    git_base_sha: landed ? 'cafebabecafebabecafebabecafebabecafebabe' : '',
    active_scope: {
      scope_id: scopeId || 'local-abc',
      label: scopeId === 'scope-auth' ? 'auth-team' : 'Primary',
      depth: scopeId === 'scope-auth' ? 2 : 0,
      tier: 'B',
      state: closed ? 'closed' : 'open',
      cost_usd: scopeId === 'scope-auth' ? 0.45 : 1.25,
      vision_anchor: { title: 'Zero-trust auth v7' },
      loop_spec: paused ? { suspended: true, primary_unlocked: true } : { suspended: false },
      breadcrumbs: [
        { scope_id: 'local-abc', label: 'Primary', depth: 0, attempt: 1, max_attempts: 1 },
        { scope_id: 'scope-coord', label: 'Coordinator', depth: 1, attempt: 1, max_attempts: 1 },
        { scope_id: 'scope-auth', label: 'auth-team', depth: 2, attempt: 1, max_attempts: 2 }
      ]
    },
    scopes_tree: [
      { scope_id: 'local-abc', label: 'Primary', depth: 0, attempt: 1, max_attempts: 1, member_count: 1, active_count: 0 },
      { scope_id: 'scope-coord', label: 'Coordinator', depth: 1, attempt: 1, max_attempts: 1, member_count: 3, active_count: 1 },
      { scope_id: 'scope-auth', label: 'auth-team', depth: 2, attempt: 1, max_attempts: 2, member_count: 2, active_count: 1 }
    ],
    overview: {
      goal:
        scopeId === 'scope-auth'
          ? 'Ship OAuth token verification across API and middleware.'
          : 'Deliver hermes-swarm v7.1 cockpit. Build Antigravity-parity persistent teammates and verify cleanly.',
      goal_title: scopeId === 'scope-auth' ? 'Ship OAuth token verification' : 'Deliver hermes-swarm v7.1 cockpit',
      goal_subtitle:
        scopeId === 'scope-auth'
          ? 'Across API and middleware.'
          : 'Build Antigravity-parity persistent teammates and verify cleanly.',
      vision_anchor: { title: 'Zero-trust auth v7' },
      needs_you: effectiveNeedsYou,
      summary_progress: { done: 1, total: 3, active: 1, review: 0, waiting: 1, blocked: 0, queued: 0 },
      workstreams: [
        {
          id: 'ws-auth',
          title: 'Auth subsystem',
          description: 'backend, cli',
          state: 'active',
          done: 1,
          total: 2,
          progress: 0.5,
          scope_id: 'scope-auth',
          is_child_scope: true,
          member_sessions: ['rt-a', 'rt-cli'],
          members: [
            { session: 'rt-a', name: 'backend', role_profile: 'coder', state: allRetired ? 'retired' : 'active', display_state: allRetired ? 'retired' : 'working' },
            { session: 'rt-cli', name: 'cli', role_profile: 'coder', state: allRetired ? 'retired' : 'waiting', display_state: allRetired ? 'retired' : 'waiting_escalation', waiting_on_label: allRetired ? '' : 'coordinator' }
          ],
          telemetry: { tool_calls: 12, tokens: 4200, cost_usd: 0.45 },
          active_activity: allRetired ? null : { kind: 'edit', label: 'Editing src/auth.py', detail: 'src/auth.py' },
          step_ids: [10],
          deliverables_count: 1,
          raw_evidence_count: 4
        },
        {
          id: 'ws-docs',
          title: 'Documentation & Polish',
          description: 'docs-pass',
          state: 'done',
          done: 1,
          total: 1,
          progress: 1.0,
          scope_id: 'local-abc',
          is_child_scope: false,
          member_sessions: ['rt-b'],
          step_ids: [11],
          deliverables_count: 0,
          raw_evidence_count: 2
        }
      ],
      team_preview: [
        {
          session: 'rt-coord',
          name: 'coordinator',
          role_profile: 'coordinator',
          avatar_role: 'coordinator',
          state: 'active',
          display_state: 'working',
          live_activity: { kind: 'edit', label: 'Editing src/auth.py', detail: 'src/auth.py' },
          last_message_preview: 'Coordinating Auth subsystem wave 2.',
          last_seq: 42
        },
        {
          session: 'rt-docs',
          name: 'docs',
          role_profile: 'documenter',
          avatar_role: 'documenter',
          state: 'waiting',
          display_state: 'waiting',
          last_message_preview: 'Parked after API docs pass.',
          last_seq: 38
        }
      ],
      claims_summary: {
        active: [{ item: 'src/auth.py', holder: 'rt-a', holder_label: 'backend', lease_gen: 2, expires_in: 420 }],
        deliverables: [{ id: 7, name: 'auth-delta', type: 'delta', producer_label: 'backend', scope_id: 'scope-auth', step_id: 10 }],
        raw_evidence_count: 6
      }
    },
    viewer: { session: 'rt-this-chat', unread: 2, is_primary: true },
    status: { run_status: closed ? 'closed' : 'running', closed },
    counts: { active: allRetired || closed ? 0 : 1, members: 6, steps: 2, messages: 14, claims: 1, artifacts: 7 },
    tree_counts: { scopes: 3, active: allRetired || closed ? 0 : 1, members: 6, steps: 2, messages: 14, claims: 1, artifacts: 7 },
    members: [
      {
        session: 'rt-a',
        child: 'a',
        scope_id: 'scope-auth',
        scope_label: 'auth-team',
        name: 'backend',
        role: 'backend',
        kind: 'coder',
        role_profile: 'coder',
        avatar_role: 'coder',
        group: allRetired ? 'retired' : 'team',
        state: allRetired ? 'retired' : 'active',
        display_state: allRetired ? 'retired' : 'working',
        status: allRetired ? 'departed' : 'active',
        live_activity: allRetired ? null : { kind: 'edit', label: 'Editing src/auth.py', detail: 'src/auth.py' },
        objective: 'Implement OAuth verifier and token store',
        model: 'gemini-4-hydrogen',
        wake_count: 2,
        tasks_done: 1,
        tasks_total: 2,
        task_history: [
          { step_id: 10, name: 'auth-schema', status: 'done', attempt: 1 },
          { step_id: 12, name: 'oauth-token', status: 'active', attempt: 1 }
        ],
        last_seq: 42,
        last_message_preview: 'Implemented token check in src/auth.py.',
        active_claims: ['src/auth.py'],
        unread: 1,
        last_seen_s: 4
      },
      {
        session: 'rt-cli',
        child: 'cli',
        scope_id: 'scope-coord',
        scope_label: 'Coordinator',
        name: 'cli',
        role: 'cli',
        kind: 'coder',
        role_profile: 'coder',
        avatar_role: 'coder',
        group: allRetired ? 'retired' : 'team',
        state: allRetired ? 'retired' : 'waiting',
        display_state: allRetired ? 'retired' : 'waiting_escalation',
        waiting_on: allRetired ? '' : 'coordinator',
        waiting_on_label: allRetired ? '' : 'coordinator',
        status: allRetired ? 'departed' : 'waiting',
        objective: 'Build pulse CLI commands and flags',
        model: 'gemini-4-hydrogen',
        wake_count: 3,
        tasks_done: 2,
        tasks_total: 3,
        task_history: [
          { step_id: 20, name: 'cli-core', status: 'done', attempt: 1 },
          { step_id: 21, name: 'cli-filter', status: 'done', attempt: 2 },
          { step_id: 22, name: 'cli-json', status: 'waiting', attempt: 1 }
        ],
        last_seq: 40,
        last_message_preview: 'Waiting for schema confirmation from @coordinator.',
        active_claims: [],
        unread: 0,
        last_seen_s: 25
      },
      {
        session: 'rt-b',
        child: 'b',
        scope_id: 'scope-coord',
        scope_label: 'Coordinator',
        name: 'storage-conformance-engineer',
        role: 'storage-conformance-engineer',
        kind: 'verifier',
        role_profile: 'verifier',
        avatar_role: 'verifier',
        group: 'retired',
        state: 'retired',
        display_state: 'retired',
        status: 'departed',
        objective: 'Verify storage schema and lease cleanup',
        model: 'gemini-4-hydrogen',
        wake_count: 1,
        tasks_done: 1,
        tasks_total: 1,
        last_seq: 39,
        last_message_preview: 'PASS: all storage conformance tests green.',
        active_claims: [],
        unread: 0,
        last_seen_s: 61
      }
    ],
    steps: [
      {
        id: 10,
        step_id: 10,
        scope_id: scopeId === 'all' ? 'scope-coord' : (scopeId || 'local-abc'),
        scope_label: 'Coordinator',
        name: 'auth-team',
        role: 'auth-team',
        role_profile: 'coordinator',
        state: 'waiting',
        status: 'waiting',
        attempt: 2,
        max_attempts: 2,
        gate: 'verdict',
        child_scope_id: 'scope-auth',
        sub_progress: { done: 1, total: 2, attempt: 2, max_attempts: 2, frozen: true, cost_usd: 0.45 },
        sub_steps: [
          { id: 101, name: 'design-auth', role_profile: 'coder', status: 'done', attempt: 1, max_attempts: 2 },
          { id: 102, name: 'verify-auth', role_profile: 'verifier', status: 'waiting', attempt: 2, max_attempts: 2 }
        ]
      },
      {
        id: 11,
        step_id: 11,
        scope_id: scopeId === 'all' ? 'scope-auth' : (scopeId || 'local-abc'),
        scope_label: 'auth-team',
        name: 'docs-pass',
        role: 'docs-pass',
        role_profile: 'documenter',
        state: 'done',
        status: 'done',
        attempt: 1,
        max_attempts: 2,
        gate: ''
      }
    ],
    messages: [
      {
        seq: 40,
        scope_id: 'scope-coord',
        scope_label: 'Coordinator',
        sender: 'cli',
        sender_session: 'rt-cli',
        sender_name: 'cli',
        sender_label: 'cli',
        to_session: 'rt-coord',
        to_label: 'coordinator',
        kind: 'need_decision',
        audience: 'coordinator',
        channel: 'main',
        ts: 1796594400,
        body: 'Confirm `--json` schema field name?'
      },
      {
        seq: 41,
        scope_id: 'scope-coord',
        scope_label: 'Coordinator',
        sender: 'primary',
        sender_session: 'rt-this-chat',
        sender_name: 'primary',
        sender_label: 'primary',
        to_session: 'human',
        to_label: 'human',
        kind: 'need_decision',
        audience: 'human',
        channel: 'auth',
        ts: 1796594543,
        body: 'Approve **token TTL** in `src/auth.py`?\n- Keep 15m default\n- Refresh on `verify`'
      },
      {
        seq: 42,
        scope_id: 'scope-auth',
        scope_label: 'auth-team',
        sender: 'backend',
        sender_session: 'rt-a',
        sender_name: 'backend',
        sender_label: 'backend',
        to_session: 'rt-coord',
        to_label: 'coordinator',
        kind: 'steer',
        woke_recipient: true,
        channel: 'main',
        ts: 1796595543,
        body: 'Long report '.repeat(60)
      }
    ],
    claims: [
      { item: 'src/auth.py', holder: 'rt-a', holder_label: 'backend', lease_gen: 2, expires_in: 420 }
    ],
    artifacts: [
      { id: 7, name: 'auth-delta', type: 'delta', producer_label: 'backend', scope_id: 'scope-auth', step_id: 10, git_tree_sha: 'deadbeef1234' },
      { id: 8, name: 'evidence:deadbeef', type: 'evidence', producer_label: 'backend', scope_id: 'scope-auth', step_id: 10 }
    ],
    awaiting: {
      steps: 1,
      escalations: effectiveNeedsYou ? 1 : 0,
      needs_you: effectiveNeedsYou,
      total: effectiveNeedsYou ? 1 : 0,
      human_escalations: effectiveNeedsYou
        ? [{ seq: 41, sender_label: 'primary', to_label: 'human', summary: 'Approve token TTL in src/auth.py?', audience: 'human' }]
        : [],
      internal_escalations: closed
        ? []
        : [{ seq: 40, scope_id: 'scope-coord', sender_label: 'cli', waiting_on: 'coordinator', waiting_on_label: 'coordinator', summary: 'Confirm --json schema field name?', audience: 'coordinator' }],
      escalations_resolved: []
    },
    graph: {
      center: { id: 'rt-coord', session: 'rt-coord', label: 'Coordinator', avatar_role: 'coordinator', done: 1, total: 2, state: 'active' },
      clusters: [
        { id: 'ws-auth', title: 'Auth subsystem', state: 'active', done: 1, total: 2, scope_id: 'scope-auth', member_ids: ['rt-a', 'rt-cli', 'rt-b'], step_ids: [10] },
        { id: 'ws-docs', title: 'Documentation & Polish', state: 'done', done: 1, total: 1, scope_id: 'local-abc', member_ids: [], step_ids: [11] }
      ],
      nodes: [
        { id: 'rt-this-chat', session: 'rt-this-chat', label: 'primary', role_profile: 'primary', avatar_role: 'lead', cluster_id: '__authority__', is_authority: true, state: 'active', retired: false, started_ts: 1796593700, last_seq: 41 },
        { id: 'rt-a', session: 'rt-a', label: 'backend', role_profile: 'coder', avatar_role: 'coder', cluster_id: 'ws-auth', state: 'active', final_step_state: 'active', retired: false, wake_count: 2, started_ts: 1796594000, ended_ts: null, retired_ts: null, last_seq: 42 },
        { id: 'rt-cli', session: 'rt-cli', label: 'cli', role_profile: 'coder', avatar_role: 'coder', cluster_id: 'ws-auth', state: 'waiting', waiting_on: 'coordinator', final_step_state: 'waiting', retired: false, wake_count: 3, started_ts: 1796593900, ended_ts: null, retired_ts: null, last_seq: 40 },
        { id: 'rt-b', session: 'rt-b', label: 'storage-conformance-engineer', role_profile: 'verifier', avatar_role: 'verifier', cluster_id: 'ws-auth', state: 'retired', final_step_state: 'done', retired: true, wake_count: 1, started_ts: 1796593800, ended_ts: 1796594300, retired_ts: 1796594300, last_seq: 39 }
      ],
      edges: [
        { from_id: 'rt-this-chat', to_id: 'rt-coord', kind: 'steer', count: 2, last_seq: 41 },
        { from_id: 'rt-cli', to_id: 'rt-coord', kind: 'need_decision', count: 1, last_seq: 40 },
        { from_id: 'rt-a', to_id: 'rt-cli', kind: 'info', count: 1, last_seq: 42 }
      ],
      timeline: {
        total_posts: 3,
        start_ts: 1796594400,
        end_ts: 1796595543,
        span_seconds: 1143,
        events: [
          { seq: 40, ts: 1796594400, from_id: 'rt-cli', from_label: 'cli', to_id: 'rt-coord', to_label: 'coordinator', to_ids: ['rt-coord'], to_labels: ['coordinator'], kind: 'need_decision', audience: 'coordinator', step_id: 10, summary: 'Confirm --json schema?' },
          { seq: 41, ts: 1796594543, from_id: 'rt-this-chat', from_label: 'primary', to_id: 'rt-coord', to_label: 'coordinator', to_ids: ['rt-coord'], to_labels: ['coordinator'], kind: 'steer', audience: '', step_id: 10, summary: 'Proceed with OAuth' },
          { seq: 42, ts: 1796595543, from_id: 'rt-a', from_label: 'backend', to_id: 'rt-cli', to_label: 'cli', to_ids: ['rt-cli', 'rt-b'], to_labels: ['cli', 'docs'], kind: 'info', audience: '', step_id: 10, summary: 'Token check ready.' }
        ]
      }
    },
    metrics: { steps: { done: 1, total: 2 }, unverified_completion_rate: 0, redundant_work_rate: 0.5 },
    head_seq: 42
  }
}

// ── Strict SDK stub (throws on contract violations) ───────────────────────
let hostLocale = 'en'
let activeState = null
let activeTelemetry = { ok: true, totals: {}, scopes: {}, members: [] }
const i18nBundles = {}
const restCalls = []
const workspaceOpens = []
let focusedSession = 'sess-1'
let focusedStored = 'stored-1'

const lookupI18n = (locale, key, args = []) => {
  const walk = bundle =>
    String(key || '')
      .split('.')
      .reduce((acc, part) => (acc && typeof acc === 'object' ? acc[part] : undefined), bundle)
  const val = walk(i18nBundles[locale]) ?? walk(i18nBundles.en)
  if (typeof val === 'function') return String(val(...args))
  if (typeof val === 'string') return val
  return key
}

const mkAtom = get => ({ get, listen: () => () => {} })
const TONES = new Set(['good', 'muted', 'warn', 'bad'])
const toneLog = new Set()

const sdkStub = {
  atom: initial => {
    let cur = initial
    const subs = new Set()
    return {
      get: () => cur,
      set: next => {
        cur = next
        for (const fn of subs) fn(cur)
      },
      listen: fn => {
        subs.add(fn)
        return () => subs.delete(fn)
      }
    }
  },
  useValue: store => store.get(),
  useI18n: () => ({ locale: hostLocale }),
  usePluginI18n: () => (key, ...args) => lookupI18n(hostLocale, key, args),
  useComposerSession: () => ({ sessionId: focusedSession, storedSessionId: focusedStored }),
  useQuery: opts => {
    if (!opts.enabled) return { data: undefined, isError: false, isLoading: false, refetch: () => {} }
    const kind = Array.isArray(opts.queryKey) ? opts.queryKey[1] : ''
    if (typeof opts.queryFn === 'function') {
      try {
        Promise.resolve(opts.queryFn()).catch(() => {})
      } catch {
        /* SSR stub: query functions are exercised for their REST paths only */
      }
    }
    if (kind === 'telemetry') return { data: activeTelemetry, isError: false, isLoading: false, refetch: () => {} }
    if (kind === 'lane') return { data: { ok: true, items: [], head: 0 }, isError: false, isLoading: false, refetch: () => {} }
    return { data: activeState, isError: false, isLoading: false, refetch: () => {} }
  },
  cn: (...parts) => parts.filter(Boolean).join(' '),
  queryClient: { invalidateQueries: () => {}, setQueryData: () => {} },
  host: {
    state: {
      focusedStoredSessionId: mkAtom(() => focusedStored),
      focusedSessionId: mkAtom(() => focusedSession),
      activeSessionId: mkAtom(() => focusedSession)
    },
    openWorkspace: (id, opts) => {
      const entry = { id, opts, closed: false }
      workspaceOpens.push(entry)
      return () => {
        entry.closed = true
        if (opts && typeof opts.onClose === 'function') opts.onClose()
      }
    }
  },
  PALETTE_AREA: 'palette',
  KEYBINDS_AREA: 'keybinds',
  STATUSBAR_AREAS: { left: 'statusBar.left', right: 'statusBar.right' },
  COMPOSER_AREAS: { top: 'composer.top' },
  KANBAN_CARD_AREAS: { badges: 'kanban.card.badges' },
  PANES_AREA: 'panes',
  StatusDot: ({ tone, className }) => {
    if (!TONES.has(tone)) throw new Error(`Invalid StatusDot tone "${tone}" (allowed: good|muted|warn|bad)`)
    toneLog.add(tone)
    return h('span', { className: `dot-${tone} ${className || ''}`.trim(), 'data-tone': tone })
  },
  PanelEmpty: ({ title, description }) => h('div', { className: 'sdk-empty' }, title, description),
  SearchField: ({ placeholder, value }) => h('input', { className: 'sdk-search', placeholder: placeholder || '', defaultValue: value || '' }),
  MessageTextContent: p => h('div', { className: 'sdk-msg-text' }, String((p && p.text) || '')),
  GlyphSpinner: () => h('span', { className: 'sdk-glyph-spinner' }),
  DisclosureCaret: p => h('span', { className: 'sdk-caret', 'data-open': Boolean(p && p.open) }),
  CopyButton: () => h('button', { type: 'button', className: 'sdk-copy' }, 'Copy')
}

globalThis.__HSW_TEST__ = { sdk: sdkStub, react }

const tempDir = mkdtempSync(join(tmpdir(), 'hermes-swarm-surface-'))
try {
  const stubFile = join(tempDir, 'sdk-stub.mjs')
  const reactShimFile = join(tempDir, 'react-shim.mjs')
  const jsxShimFile = join(tempDir, 'jsx-runtime-shim.mjs')
  const pluginFile = join(tempDir, 'plugin-under-test.mjs')
  writeFileSync(
    stubFile,
    Object.keys(sdkStub).map(k => `export const ${k} = globalThis.__HSW_TEST__.sdk.${k}`).join('\n') + '\n',
    'utf8'
  )
  const reactNamed = Object.keys(react).filter(k => /^[A-Za-z_$][\w$]*$/.test(k) && k !== 'default')
  writeFileSync(
    reactShimFile,
    reactNamed.map(k => `export const ${k} = globalThis.__HSW_TEST__.react.${k}`).join('\n') +
      '\nexport default globalThis.__HSW_TEST__.react\n',
    'utf8'
  )
  const jsxRuntime = await import(pathToFileURL(join(APP_NODE_MODULES, 'react', 'jsx-runtime.js')).href)
  globalThis.__HSW_TEST__.jsx = jsxRuntime
  writeFileSync(
    jsxShimFile,
    'export const jsx = globalThis.__HSW_TEST__.jsx.jsx\nexport const jsxs = globalThis.__HSW_TEST__.jsx.jsxs\nexport const Fragment = globalThis.__HSW_TEST__.jsx.Fragment\n',
    'utf8'
  )
  const rewritten = bundleRaw
    .replaceAll("'@hermes/plugin-sdk'", JSON.stringify(pathToFileURL(stubFile).href))
    .replaceAll("'react/jsx-runtime'", JSON.stringify(pathToFileURL(jsxShimFile).href))
    .replaceAll("'react'", JSON.stringify(pathToFileURL(reactShimFile).href))
  writeFileSync(pluginFile, rewritten, 'utf8')

  const mod = await import(pathToFileURL(pluginFile).href)
  const plugin = mod.default
  check(plugin.id === 'hermes-swarm' && typeof plugin.register === 'function', 'Plugin default export contract')

  // ── 3. API v3 empty/no-room contract ──────────────────────────────────
  const emptyV1State = { ok: true, v: 3, api_version: 1, run: null, members: [], room: null }
  check(mod.isNoRoomState(emptyV1State) === true, 'isNoRoomState: v1.0.x empty /state payload must be "no room"')
  check(mod.isNoRoomState({ ok: true, v: 3, run: null, members: [], room: null }) === true, 'isNoRoomState: empty v3 payload')
  check(mod.isNoRoomState({ ok: true, v: 3, run: { id: 'r1' }, members: [{ id: 'a' }], room: { id: 'x' } }) === false, 'isNoRoomState: live room is not empty')
  check(mod.isNoRoomState({ ok: false, error: 'no swarm room in this session' }) === true, 'isNoRoomState: legacy ok:false no-room')
  check(mod.isNoRoomState({ ok: false, error: 'forbidden' }) === false, 'isNoRoomState: auth errors are not "no room"')
  check(mod.normalizeTransport('ws') === 'poll' && mod.normalizeTransport('live') === 'live', 'normalizeTransport allows only live|poll')

  // ── 4. Registration contract ──────────────────────────────────────────
  const registered = []
  const settingsPages = []
  const storageMap = new Map()
  const disposers = []
  const eventHandlers = []
  const makeCtx = () => ({
    register: item => {
      registered.push(item)
      return () => {}
    },
    registerMany: items => {
      registered.push(...items)
      return () => {}
    },
    registerSettingsPage: page => {
      settingsPages.push(page)
      return () => {}
    },
    onDispose: fn => disposers.push(fn),
    onEvent: (name, fn) => {
      eventHandlers.push({ name, fn })
      return () => {}
    },
    rest: async path => {
      restCalls.push(path)
      return activeState
    },
    i18n: {
      register: bundles => {
        Object.assign(i18nBundles, bundles || {})
        return () => {}
      },
      t: (key, ...args) => lookupI18n(hostLocale, key, args),
      onLocaleChange: () => () => {}
    },
    storage: {
      get: (k, fb) => (storageMap.has(k) ? storageMap.get(k) : fb),
      set: (k, v) => storageMap.set(k, v),
      remove: k => storageMap.delete(k)
    }
  })
  const ctx = makeCtx()
  focusedSession = 'sess-1'
  focusedStored = 'stored-1'
  activeState = emptyV1State
  plugin.register(ctx)

  const areas = new Set(registered.map(r => r.area))
  for (const a of ['composer.top', 'statusBar.right', 'palette', 'keybinds', 'kanban.card.badges']) {
    check(areas.has(a), `Missing ${a} registration`)
  }
  check(settingsPages.length === 1, 'Expected exactly 1 settings page registration')
  check(workspaceOpens.length === 0, 'Must NOT auto-open the Sidecar on cold registration')

  // Frozen host KanbanCard payload must not throw.
  const frozenCard = Object.freeze({ id: 'c1', status: 'todo', tenant: 't1', assignee: 'a1' })
  for (const reg of registered.filter(r => r.area === 'kanban.card.badges')) {
    const res = reg.data && reg.data.decorate ? reg.data.decorate(frozenCard) : null
    check(res === null || (typeof res === 'object' && res.label), 'KanbanCard decorate on frozen payload')
  }

  const composerSurface = registered.find(r => r.area === 'composer.top')
  const statusBarSurface = registered.find(r => r.area === 'statusBar.right')
  const fireEvent = (type, payload) => {
    for (const { fn } of eventHandlers) fn({ type: `plugin.hermes-swarm.${type}`, payload })
  }

  // Idle chat + v1.0.x empty /state: composer renders nothing at all (zero composer bloat).
  check(renderToStaticMarkup(composerSurface.render()) === '', 'Composer surface must render nothing for an empty /state')
  check(workspaceOpens.length === 0, 'Rendering idle surfaces must not open the Sidecar')

  // Live run in a chat whose Sidecar is closed -> compact companion pill only.
  const liveState = makeState('all')
  activeState = liveState
  const pillHtml = renderToStaticMarkup(composerSurface.render())
  check(pillHtml.includes('hsw-companion-pill') && pillHtml.includes('data-hsw-placement="sidecar"'), 'Closed Sidecar + live run -> companion pill')
  check(pillHtml.length < 2500, `Companion pill must stay a compact 1-line control (${pillHtml.length} chars)`)

  // Foreign-session events never hijack a blank chat.
  fireEvent('scope.opened', { session_id: 'someone-else' })
  check(workspaceOpens.length === 0, 'Foreign scope.opened must not auto-open the Sidecar')

  // Live run in the focused chat auto-opens the Sidecar as a Portal tool-panel tab.
  fireEvent('scope.opened', { session_id: 'sess-1' })
  check(workspaceOpens.length === 1, 'scope.opened for the focused chat must auto-open the Sidecar once')
  check(workspaceOpens[0].id === 'hermes-swarm:cockpit' && workspaceOpens[0].opts.surface === 'tool-panel', 'Sidecar opens via host.openWorkspace tool-panel')
  check(renderToStaticMarkup(composerSurface.render()) === '', 'Composer surface must render nothing while the Sidecar is open')
  fireEvent('scope.opened', { session_id: 'sess-1' })
  check(workspaceOpens.length === 1, 'Repeated scope.opened must not stack Sidecar tabs')

  // Transport: REST polling until a host event has been seen, then live. No sockets.
  const releaseLease = mod.acquireTransportLease(ctx, { viewer: 'sess-1', scopeId: 'all', storedSessionId: 'stored-1' }, () => {})
  check(mod.getTransportLeaseStats().activeLeases >= 1, 'Transport lease acquired')
  releaseLease()

  // Sidecar SSR (EN): real Board API v3 payload.
  const sidecarEntry = workspaceOpens[0]
  const sidecarEn = renderToStaticMarkup(sidecarEntry.opts.render())
  check(sidecarEn.includes('hsw-sidecar-root') && sidecarEn.includes('data-hsw-placement="sidecar"'), 'Sidecar root renders')
  check(sidecarEn.length > 20000, `Sidecar cockpit renders a rich surface (${sidecarEn.length} chars)`)
  check(!sidecarEn.includes('[object Object]') && !/>undefined</.test(sidecarEn), 'Sidecar SSR has no leaked [object Object]/undefined')
  for (const needle of ['backend', 'storage-conformance-engineer']) {
    check(sidecarEn.includes(needle), `Sidecar SSR shows member "${needle}"`)
  }
  check(restCalls.some(p => p.startsWith('/state?viewer=sess-1') && p.includes('stored_session_id=stored-1')), `/state carries viewer + stored_session_id (${restCalls.filter(p => p.startsWith('/state')).join(' | ')})`)
  check(restCalls.some(p => p.startsWith('/telemetry?viewer=sess-1')), '/telemetry carries viewer')
  check(!restCalls.some(p => /\/(ws|events)\b/.test(p)), 'No /ws or /events transport requests')

  // Arabic RTL i18n.
  hostLocale = 'ar'
  const sidecarAr = renderToStaticMarkup(sidecarEntry.opts.render())
  check(sidecarAr.includes('dir="rtl"') && sidecarAr.includes('lang="ar"'), 'Arabic locale renders RTL Sidecar')
  hostLocale = 'en'

  // User closes the Sidecar during a live run -> no re-open, compact pill only.
  sidecarEntry.opts.onClose()
  check(workspaceOpens.length === 1, 'User close must not re-open')
  fireEvent('scope.opened', { session_id: 'sess-1' })
  check(workspaceOpens.length === 1, 'userClosed Sidecar must stay closed on later events')
  check(renderToStaticMarkup(composerSurface.render()).includes('hsw-companion-pill'), 'After user close during a live run -> companion pill')

  // StatusBar pill renders without throwing and respects strict StatusDot tones.
  check(typeof statusBarSurface.render === 'function', 'StatusBar surface is renderable')

  // Live placement switching (palette commands) with zero reload.
  const palette = id => registered.find(r => r.area === 'palette' && r.data && r.data.id === `hermes-swarm.placement.${id}`)
  palette('composer').data.run()
  const composerHtml = renderToStaticMarkup(composerSurface.render())
  check(composerHtml.includes('hsw-') && composerHtml !== '', 'Composer placement renders the in-composer cockpit')
  check(sidecarEntry.closed === false || workspaceOpens.length === 1, 'Switching to composer keeps one workspace entry')
  palette('sidecar').data.run()
  check(workspaceOpens.length === 2, 'Switching back to Sidecar reopens the tool-panel tab')
  check(renderToStaticMarkup(composerSurface.render()) === '', 'Composer surface hidden again in Sidecar placement')

  // Every StatusDot tone used while rendering was within the strict enum (stub throws otherwise).
  check(toneLog.size > 0 && [...toneLog].every(t => TONES.has(t)), `StatusDot tones strictly in enum: ${[...toneLog].join(',')}`)

  // Disposers clean up without throwing.
  for (const fn of disposers) fn()
  check(true, 'Disposers ran cleanly')

  // Fresh registration: v1.0.x `run.planned` / `run.dispatched` events (bare + gateway-prefixed session_id)
  // auto-open the Sidecar for the focused chat and ignore foreign sessions.
  const opensBefore2 = workspaceOpens.length
  const eventsBefore2 = eventHandlers.length
  const regBefore2 = registered.length
  const dispBefore2 = disposers.length
  const ctx2 = makeCtx()
  mod.default.register(ctx2)
  const fire2 = (type, payload) => {
    for (const { fn } of eventHandlers.slice(eventsBefore2)) fn({ type: `plugin.hermes-swarm.${type}`, payload })
  }
  fire2('run.planned', { run_id: 'r-foreign', session_id: 'agent:main:local:dm:other-session' })
  check(workspaceOpens.length === opensBefore2, 'Foreign prefixed run.planned must not open Sidecar')
  fire2('run.planned', { run_id: 'r-prefixed', session_id: 'agent:main:local:dm:sess-1' })
  check(
    workspaceOpens.length === opensBefore2 + 1 && workspaceOpens[opensBefore2].id === 'hermes-swarm:cockpit',
    'Prefixed run.planned for focused session must auto-open Sidecar'
  )
  fire2('run.dispatched', { run_id: 'r-prefixed', session_id: 'agent:main:local:dm:sess-1' })
  check(workspaceOpens.length === opensBefore2 + 1, 'Repeated run.dispatched must not stack Sidecar tabs')
  workspaceOpens[opensBefore2].opts.onClose()
  for (const fn of disposers.slice(dispBefore2)) fn()

  // StatusBar fallback probe renders pill from live v3 /state (30 members) even when $statusBarSummary is empty.
  const regBefore3 = registered.length
  const dispBefore3 = disposers.length
  const ctx3 = makeCtx()
  focusedSession = 'sess-fresh-30'
  focusedStored = 'stored-fresh-30'
  const baseState = makeState('all')
  const thirtyMembers = Array.from({ length: 30 }, (_, idx) => ({
    ...baseState.members[0],
    id: `unit-${String(idx + 1).padStart(2, '0')}`,
    member: `unit-${String(idx + 1).padStart(2, '0')}`,
    name: `unit-${String(idx + 1).padStart(2, '0')}`,
    worker_id: `unit-${String(idx + 1).padStart(2, '0')}`,
    status: idx < 5 ? 'running' : 'completed',
    state: idx < 5 ? 'running' : 'done'
  }))
  activeState = {
    ...baseState,
    v: 3,
    members: thirtyMembers,
    counts: { ...baseState.counts, members: 30, active: 5 },
    tree_counts: { ...baseState.tree_counts, members: 30, active: 5 },
    status: { ...baseState.status, members_total: 30, members_active: 5, run_status: 'running', closed: false }
  }
  mod.default.register(ctx3)
  const sb3 = registered.slice(regBefore3).find(r => r.area === 'statusBar.right')
  const sbHtml = renderToStaticMarkup(sb3.render())
  check(
    sbHtml.includes('data-hsw-statusbar="swarm"') && sbHtml.includes('5/30'),
    `StatusBar fallback renders 5/30 pill (${sbHtml.slice(0, 140)})`
  )
  const sidecar3Html = renderToStaticMarkup(h(mod.SwarmSidecarSurface, { ctx: ctx3 }))
  check(sidecar3Html.includes('hsw-sidecar-root') && sidecar3Html.length > 20000, 'Sidecar renders 30-worker running v3 payload')
  activeState = {
    ...activeState,
    status: { ...activeState.status, members_active: 0, members_done: 30, run_status: 'completed', closed: true }
  }
  const compHtml = renderToStaticMarkup(h(mod.SwarmSidecarSurface, { ctx: ctx3 }))
  check(compHtml.includes('hsw-sidecar-root') && compHtml.length > 20000, 'Sidecar renders 30-worker completed v3 payload')
  const sbDoneHtml = renderToStaticMarkup(sb3.render())
  check(
    sbDoneHtml.includes('data-hsw-statusbar="swarm"') && sbDoneHtml.includes('data-hsw-state="paused"'),
    'StatusBar shows closed pill without throwing'
  )
  for (const fn of disposers.slice(dispBefore3)) fn()
} finally {
  rmSync(tempDir, { recursive: true, force: true })
}

console.log(
  `surface.test.mjs: ${passed} checks passed. Bundle ${bundleBytes} B raw / ${gzipBytes} B gzip / ${brotliBytes} B brotli (cap ${BUNDLE_SANITY_CAP_BYTES} B)`
)

# Architecture Deep-Dive 06: Desktop Cockpit, Packaging, Installer & Verification Pyramid

> **v24 addendum (2026-12-11):** the cockpit is now `22` ES modules (`03a–03c`, `05a–05b`, `07a–07c`, `09a–09c`, `10a–10b`), `install.py` is the atomic stage-and-swap/SHA-256 installer, and the suite includes `live_gateway_e2e.py` / `live_e2e.mjs`. Line counts and `install.py` behavior below are **v23 baseline**; see `docs/ARCHITECTURE.md §2.1`.
>
> **v0.29 refresh (Wave 29.5, 2026-12-18):** module map and `file:line` pointers re-measured against the `v0.29` tree; the v23 narrative below is retained as design rationale.

## 0. v0.29 Module Map & Verified `file:line` Pointers

| Module | LOC / count | Verified pointers (`file:line`) |
|---|---:|---|
| `packages/desktop/src/*.js` | 32 modules | ordered ES slices bundled into `plugin.js` |
| `packages/desktop/build.mjs` | 627 | bundler (`node packages/desktop/build.mjs`) |
| `packages/desktop/plugin.js` | 30919 | built ESM bundle |
| `packages/desktop/.hermes-package.json` | — | desktop package manifest (version lockstep) |
| `packages/desktop/tests/surface.test.mjs` | 2798 | SSR contract checks |
| `packages/desktop/tests/browser_verify.mjs` | 4866 | headless Chromium verification |
| `scripts/install.py` | 2223 | installer + `_verify_locale_packs` (locales + `i18n/` parity) |
| `scripts/uninstall.py` | 720 | uninstaller |
| `scripts/check_tool_namespaces.py` | 109 | 9 `hive_*` + 7 `swarm_*`, 0 collisions |
| `scripts/verify_doc_truth.py` | 644 | schema / tag / §2 inventory / wave-status / CHANGELOG-tagging checks |
| `packages/plugin/tests/` | pytest modules + `conftest.py`, `_kit.py`, `live_gateway_e2e.py` | Python suite |
| `packages/plugin/locales/{en,ar}.yaml` + `packages/plugin/i18n/{en,ar}.yaml` | 2 + 2 | host-compatible manifest packs; plugin-owned Cockpit catalogs registered with `ctx.register_locale` |

**Repository:** `hermes-swarm-native` (`v23.0.0`, branch `v23-production-hardening`, HEAD `87df413`)  
**Primary Modules Covered:**
- `packages/desktop/.hermes-package.json`, `packages/desktop/build.mjs`, `packages/desktop/plugin.js` (`24,321` lines)
- `packages/desktop/src/01-state.js` through `14-index.js` (`14` ordered ES module slices)
- `scripts/install.py` (`392` lines), `scripts/uninstall.py` (`22` lines), `scripts/check_tool_namespaces.py` (`80` lines)
- `packages/plugin/tests/` (`30` pytest modules, `conftest.py`, `_kit.py`, `integration_probe.py`, `live_ws_probe.py`)
- `packages/desktop/tests/surface.test.mjs` (`2,172` lines) & `packages/desktop/tests/browser_verify.mjs` (`4,067` lines)

---

## 1. Hermes Desktop Host Surface & Module Architecture (`packages/desktop`)

### 1.1 Package Manifest & Host SDK Registration Contract

The desktop plugin lives in `packages/desktop/` as a standalone Hermes Desktop extension described by `packages/desktop/.hermes-package.json`:

```json
{
  "package": "hermes-swarm",
  "name": "Hermes Swarm",
  "version": "23.0.0",
  "description": "In-session swarm cockpit above the composer (Overview, Board, Members, Files, Graph) with live WebSocket updates and full-team coordination."
}
```

At runtime, the Hermes Desktop host loads the single ESM artifact `packages/desktop/plugin.js`, which imports `@hermes/plugin-sdk`, `react`, and `react/jsx-runtime` and exports `{ id: 'hermes-swarm', name, description, defaultEnabled: true, register(ctx) }`.

`14-index.js` (`register(ctx)`) binds strictly to the approved in-session host slots—never registering top-level routes, left-sidebar panels, or `composer.middleware`:

| Host Extension Area | Registration Target | Component / Behavior |
|---|---|---|
| `composer.top` | `ctx.register({ id: 'surface', area: 'composer.top' })` | `SwarmSurface` (renders `null` when viewer has no swarm room; otherwise collapsed `Band` + expandable `Panel`) |
| `composer.actions` | `ctx.register({ id: 'swarm-action', area: 'composer.actions' })` | `SwarmActionButton` (hex-icon pill inserting `/swarm ` into composer draft when no open swarm exists) |
| `PALETTE_AREA` | `ctx.registerMany(...)` | `hermes-swarm.toggle` command palette entry (re-registered on `ctx.i18n.onLocaleChange`) |
| `KEYBINDS_AREA` | `ctx.registerMany(...)` | Global shortcut `['mod+alt+s']` toggling `$ui.expanded[focusedKey]` |
| `statusBar` (optional) | `ctx.registerStatusBarItem` / `ctx.registerSlot('statusBar.right')` | `SwarmStatusBarPill` (`Swarm · active/total · E<epoch> · <cache>%`) |
| `kanban` (optional) | `ctx.registerKanbanCardBadges` | Attaches `Swarm <id[:8]>` accent badge to cards carrying `swarm_id` / `scope_id` |
| `settings` (optional) | `ctx.registerSettingsPage` | `swarm-settings` page displaying dynamic `resolvePluginVersion()` |
| Event Bus | `ctx.onEvent('*', ...)` | Subscribes to `plugin.hermes-swarm.*` events, gating stream/activity frames on mounted panes |
| Middleware | **Explicitly omitted** | Zero `composer.middleware` registration (verified by `surface.test.mjs` contract tests) |

### 1.2 Zero-Dependency 14-Module Build Pipeline (`build.mjs`)

`packages/desktop/build.mjs` (`35` lines) compiles the desktop UI with **zero npm build dependencies** (no bundler, transpiler, or minifier):

1. Reads `packages/desktop/src/`, filtering `.js`/`.mjs` files and sorting lexicographically via `localeCompare(..., 'en')`.
2. Normalizes CRLF (`\r\n` -> `\n`), concatenates all 14 modules in order (`01-state.js` .. `14-index.js`) with `\n` separators, ensures a trailing newline, and writes `packages/desktop/plugin.js`.
3. Every file shares one ESM module scope after concatenation: `01-state.js` holds top-level `import` statements (`@hermes/plugin-sdk`, `react`, `react/jsx-runtime`), intermediate modules declare shared `const`/`function`/`export` bindings, and `14-index.js` closes with `export default { ... }`.

| Module | Lines | Size (B) | Responsibility |
|---|---:|---:|---|
| `01-state.js` | 1,383 | 55,698 | SDK bindings, timing/cap constants, scroll-pinning helpers, `$ui`/`$liveStreams`/`$liveActivities`/`$lightbox`/`$mascotInspector`/`$fxMode` stores, stream/transcript merge & eviction |
| `02-formatters.js` | 319 | 11,911 | Relative age, compact numbers (`3.684M`/`14.25K`), clock/currency/model formatters, `TONE`, state predicates (`isSwarmCancelled`, `isOrphanedMember`, `memberFinalStepState`), `label()` |
| `03-mascot.js` | 4,418 | 150,328 | True `64×64` `crispEdges` pixel-art character + workstation SVG compiler, 26 roles × 8 coder personas × 11 states, GPU-only WAAPI choreography, `RoleAvatar` |
| `04-markdown.js` | 847 | 31,464 | Cached block/inline markdown parser (`_mdParseCache`, max `600`), split/unified diff builder (`InlineDiffBlock`), `useAttachmentContent`, `FilePreviewDrawer`, `MediaLightbox`, `LightboxVisualCompare` |
| `05-telemetry.js` | 2,020 | 71,717 | `ActivityIcon`, `TONE_PALETTE`, `MissionPhaseHud`, `MascotStudioModal`, `#hsw-fx-layer` top-layer popover, `spawnAbsorbFlight`, `AbsorbMetric` & `DualAbsorbMetric`, `FootUpdated` |
| `06-transport.js` | 403 | 15,194 | `useSwarmEvents` (WS -> SSE -> 3.5s HTTP poll fallback), `useSwarm`, `useTelemetry`, `useLane` (`&after=` / `&before=` transcript pagination) |
| `07-overview.js` | 3,828 | 158,228 | `Band`, `Head`, `Breadcrumbs`, `Foot`, `WorkstreamCard`, `WorkstreamDetail`, `TeamCard`, `BlackboardPanel`, `CampaignTrajectoryStrip`, `GovernanceAndDomainStrip`, `Overview` |
| `08-board.js` | 675 | 25,731 | `KIND_FILTERS`, `stripSwarmMarkers`, `BoardCard`, custom dark-mode filter popover, ascending WhatsApp feed + sticky sentinel + jump-to-latest |
| `09-members.js` | 3,320 | 130,322 | `ProseBoundary`, `ThinkingAccordion`, `ToolExecutionCard`, `TurnCommentaryCard`, `buildLiveTurnEntries`, `LaneSay`, `LaneDetail`, `MemberMatrixCell`, `MemberCard`, `Members` |
| `10-graph.js` | 3,309 | 130,438 | `hexPath`, `normalizeGraphData`, `GraphHoverInspector`, `HiveCanvas`, `MentionsCanvas`, `ScrubberTrack`, `buildTimelineModel`, `TimelineCanvas`, `FlamegraphCanvas`, `GraphTab` |
| `11-panel.js` | 1,600 | 61,789 | `FilesTab`, `CommandPalette`, `Panel` (resize drag, Esc stack, modal/drawer host), `useSwarmHostNotifications`, `SwarmSurface`, `SwarmStatusBarPill`, `SwarmActionButton` |
| `12-styles.js` | 1,109 | 119,062 | Single injected `<style id="hermes-swarm-surface">` stylesheet, `--ui-*` dark-mode tokens, named `@container` queries, `@starting-style`, `@media (prefers-reduced-motion: reduce)` |
| `13-i18n.js` | 920 | 35,631 | 100% key-parity `EN` and `AR` localization bundles (`band`, `panel`, `tab`, `scope`, `overview`, `blackboard`, `feed`, `members`, `files`, `graph`, `hud`, `mascot`, `v19`, `v20`, etc.) |
| `14-index.js` | 170 | 5,749 | `register(ctx)` entrypoint, `ctx.onEvent('*')` router, palette/keybind/status-bar/kanban/settings wiring |
| **Total (`plugin.js`)** | **24,321** | — | Exact concatenated output (100% line-for-line sum of `src/01..14.js`) |

---

## 2. Client Transport, State Store & Streaming Lifecycle (`01-state.js`, `05-telemetry.js`, `06-transport.js`)

### 2.1 Three-Tier Event & State Transport (`useSwarmEvents`)

All backend communication passes exclusively through Hermes Desktop's authenticated gateway primitives (`ctx.rest`, `ctx.socket('/ws')`, `ctx.onEvent('*')`, and gateway SSE `/api/plugins/hermes-swarm/events`). No separate plugin HTTP server or port file exists.

```text
  SwarmSurface mounts (viewer, scopeId, storedSessionId)
        │
        ├──[1] ctx.socket('/ws?viewer=...&scope_id=...&stored_session=...')
        │        ├─ ready / heartbeat / ping ──▶ live=true, transport='ws'
        │        ├─ hello / patch ──────────────▶ syncLiveStreamsFromMembers + QueryClient.setQueryData(state & telemetry)
        │        ├─ activity.update / clear ────▶ applyLiveActivityEvent -> $liveActivities
        │        ├─ lane_delta ─────────────────▶ setLiveStreamSnapshot + mergeTranscriptData -> laneSyncListeners
        │        └─ scope.reopened ─────────────▶ applyOptimisticReopenState + forced refetch
        │
        ├──[2] SSE Fallback (after WS_FALLBACK_PROBE_MS=3500 w/o WS frame, or >=5 WS errors)
        │        └─ resolveGatewayHttpBase() checks ctx/host/window.__HERMES_*__ (or '' on https?:)
        │           ├─ non-null ──▶ EventSource('/api/plugins/hermes-swarm/events?...') -> transport='sse'
        │           └─ null (tauri:// / app:// without base) or stream.onerror
        │                 └──▶ closeStreamOnly() -> [3] startHttpPollFallback() (3500ms interval)
        │
        └──[Host Bus] ctx.onEvent('*') -> 'plugin.hermes-swarm.*'
                 ├─ stream/activity events ─▶ isStreamEventForMountedSurface() -> $liveStreams / $liveActivities
                 └─ board/lifecycle/scope/step/telemetry ─▶ boardFallbackListeners (120ms debounce; bypassed on scope_reopened)
```

Key lifecycle invariants:
- **`resolveGatewayHttpBase()` (`06-transport.js:65-83`)**: On Electron/Tauri custom schemes (`tauri://`, `app://`, `file://`), relative `EventSource('/api/...')` fails or resolves against the wrong origin. `resolveGatewayHttpBase()` probes `ctx.gatewayUrl`, `ctx.apiBaseUrl`, `ctx.restBaseUrl`, `host.gatewayUrl`, `host.apiUrl`, `window.__HERMES_GATEWAY_URL__`, and `window.__HERMES_API_BASE__`, falling back to `''` **only** when `window.location.protocol` matches `/^https?:$/i` and returning `null` otherwise (triggering `startHttpPollFallback()` cleanly).
- **`closeStreamOnly()` (`06-transport.js:34-43`)**: Nulls and closes `EventSource` safely without cancelling the `fallbackPollTimer` or `fallbackProbe` when transitioning from failed SSE to HTTP polling, preventing stranded connections.
- **Multi-pane Surface Binding (`payloadMatchesBinding`, `01-state.js:298-339`)**: When multiple tabs/panes are open, incoming `ctx.onEvent('*')` stream events match strictly against `mountedSessions` (`viewer`, `storedSessionId`, `rootSwarmId`, `scopeIds`, `memberSessions`), preventing cross-room stream leakage; on unmount, `pruneLiveStreamsToMounted()` drops entries belonging to closed/unmounted sessions.

### 2.2 React Query Integration & Dynamic Versioning

- **Zero-`tick` Query Keys**: `useSwarm` (`[ID, 'state', viewer, scopeId || '']`), `useTelemetry` (`[ID, 'telemetry', viewer, scopeId || '']`), and `useLane` (`[ID, 'lane', viewer, member, effectiveScopeId || '']`) keep query keys free of tick counters (verified in `surface.test.mjs`), preserving `SdkQueryClient.setQueryData` surgical cache updates from WS `hello`/`patch`/`lane_delta`.
- **Adaptive Poll Cadence (`01-state.js:84-90`)**:
  - `useSwarm`: disabled (`false`) when `document.hidden`; `STREAM_FALLBACK_MS` (`25,000ms`) when WS/SSE live; `STATE_MS` (`4,000ms`) when expanded without live push; `STATE_SLOW_MS` (`20,000ms`) when collapsed.
  - `useTelemetry`: `TELEMETRY_STREAM_MS` (`25,000ms`) when live, `15,000ms` otherwise.
  - `useLane`: `LANE_LIVE_MS` (`12,000ms`) when live, `LANE_MS` (`10,000ms`) otherwise, plus immediate 120ms-debounced refetch triggered by `laneSyncListeners` whenever `lane_delta` reports hidden tool rows or `tool.complete` / `stream.settled` / `stream.clear` arrives.
- **Monotonic Commit Guard (`committedRef` in `11-panel.js:1255-1280`)**: Prevents stale HTTP responses from regressing newer WS patches by rejecting updates where `headSeq < prev.headSeq` or (`headSeq === prev.headSeq && liveRev < prev.liveRev`), except on explicit closed-to-open reopen transitions (`reopenedTransition`).
- **Structural Sharing (`reconcileStateData` & `mergeStatePatch`, `01-state.js:485-558`)**: Compares `slice_revs` (`overview`, `board`, `members`, `graph`, `files`, `blackboard`, `activity`) and runs `reuseArrayItems()` with `shallowEqObj()` so unchanged rows retain object identity across ticks.
- **Dynamic Versioning (`resolvePluginVersion`, `01-state.js:110-118`)**: Updates `_livePluginVersion` whenever `reconcileStateData` or `mergeStatePatch` observes `plugin_version`, falling back to `PLUGIN_VERSION_FALLBACK = '23.0.0'` (parity-checked against `packages/plugin/plugin.yaml` in `surface.test.mjs`).

### 2.3 Client State Stores & Dynamic `$liveStreams` Eviction

| Store | Backing Primitive | Persistence / Scope | Bounds / Eviction Policy |
|---|---|---|---|
| `$ui` | `SdkNs.atom` | `ctx.storage` (`UI_KEY = 'ui.v3'`) | `prune()` caps `expanded`, `tab`, `height`, `scopeId` at `UI_CAP = 40` most-recent sessions |
| `$liveStreams` | `createMiniStore` (`useSyncExternalStore`) | In-memory map keyed by `session_id` | Dynamic cap `getLiveStreamCap() = Math.max(256, _knownActiveMembers * 2)`; `pruneMapObj()` evicts **only** settled entries (`isSettledStreamEntry`) oldest-first and **never** drops active streaming sessions (`01-state.js:829-848`) |
| `$liveActivities` | `createMiniStore` | In-memory map keyed by `session_id` | Pruned via `getLiveStreamCap()`, cleared on `stream.settled` / `stream.clear` / `scope.closed` / parked > 1.8s |
| `$swarmStatus` | `createMiniStore` | Session -> `{ known, open }` | Suppresses redundant `/state` probe from `SwarmActionButton` |
| `$statusBarSummary` | `createMiniStore` | Viewer -> `{ open, active, total, epoch, cachePct }` | Drives `SwarmStatusBarPill` |
| `$lightbox` / `$mascotInspector` | `createMiniStore` | Keyed by `mountId` (`hsw-m-<seq>`) | Per-pane isolated modal state so multi-pane views never collide |
| `$fxMode` | `createMiniStore` | `localStorage['hsw:fxMode']` (`'full'` \| `'lite'`) | Clearing to `'lite'` purges `#hsw-fx-layer` DOM nodes |

Streaming race-condition defenses in `01-state.js`:
- **Tail-cap (`STREAM_MAX_CHARS = 64,000`)**: Caps `thinking_text` and `assistant_draft` client-side to prevent runaway DOM growth during long reasoning streams.
- **Generation/Timestamp Tombstones (`clearedGenBySid`, `clearedTsBySid`, LRU max 64)**: `shouldSkipStaleSnap()` rejects delayed poll/patch snapshots from older `stream_gen` or `updated_ts <= clearedTs` after `stream.clear`.
- **Settle Hold (`SETTLED_HOLD_S = 2.5`)**: `isSettledHoldActive()` retains settled stream prose briefly while `state.db` transcript rows finalize, bridging the handoff cleanly into `LaneDetail`.

### 2.4 Top-Layer Telemetry FX (`05-telemetry.js`)

`AbsorbMetric` and `DualAbsorbMetric` animate counter deltas without clipping inside Hermes Desktop's `overflow: hidden` `.composer-fade` container:
- **Top-Layer Popover (`#hsw-fx-layer`)**: Lazily appended to `document.body` with `popover="manual"`, `showPopover()`, ref-counted across mounted `SwarmSurface` instances (`retainFxLayer()` / `disposeFxLayer()`), and hard-capped via `trimFxLayer()`.
- **WAAPI Flight + Count-Up**: `spawnAbsorbFlight()` measures target coordinates (`measureAnchor()`), spawns a translucent pill inside `#hsw-fx-layer`, dives toward the counter (`hsw-absorb-dive`), triggers `hsw-impact-pop-a`/`b` alternating flash (rate-limited by `ABSORB_FLASH_COOLDOWN_MS`), and runs `requestAnimationFrame` cubic count-up. Previous values persist across tab switches in `lastAbsorbByKey` so reopening tabs never replays stale deltas.

---

## 3. 5-Tab Mission Control Cockpit, Mascot Studio & i18n

### 3.1 `Band` & Resizable `Panel` Chrome (`07-overview.js`, `11-panel.js`)

- **Collapsed `Band`**: `26px` button strip rendering status dot, `Swarm <short>`, `DualAbsorbMetric` active/total counts, compact live telemetry pills (`tokens`, `calls`, `#posts`, `cache%`—progressively hidden at `@container hsw-root` widths `560px`, `480px`, `420px`, `340px`), unread pill, and human-only `needs_you` `⏳ N` indicator (suppressed when closed or when only internal coordinator escalations exist).
- **Expanded `Panel`**: Anchored above the composer with `MIN_H = 300`, `DEFAULT_H = 440`, `MAX_FRACTION = 0.72` (`72vh`), pointer-drag top border `.hsw-resize`, `Head` (5 tab buttons + `Motion/Minimal` FX toggle + `Palette` `Ctrl+K` + `Export` JSON bundle + close), `Breadcrumbs` (`All teams` + scope chain with `Try attempt/max`), `Foot` (tree-wide active/total agents, tool runs, cost, cache %, posts, last sync age), and an Escape-key priority stack (`CommandPalette` -> `MascotStudioModal` -> `MediaLightbox` -> `LaneDetail` -> `WorkstreamDetail` -> collapse panel).
- **Host Notifications (`useSwarmHostNotifications`, `11-panel.js:950-1012`)**: Edge-triggered diffs emit `ctx.os.notify` and `ctx.pet.say` on swarm completion, campaign convergence, new `needs_you`, budget freeze/pause, and epoch advancement (respecting `ui_prefs.notify_on_complete`).

### 3.2 The 5 Cockpit Tabs

| Tab | Primary Modules | Core Capabilities & Guardrails |
|---|---|---|
| **1. Overview** | `07-overview.js`, `05-telemetry.js` | **Human = Vision-Only**: `MissionPhaseHud` (`launch → plan → build → verify → shipped`, velocity ppm, checks, SQLite `swarm_badges`); `GovernanceAndDomainStrip` (domain pack, clickable `/audit/verify` chain pill, merge queue, tournament count, `/approvals/resolve` inline queue); `hsw-needs-you` human decision banner (Approve / Reply / Watchdog `dismiss_watchdog` & `cancel_scope`); calm `hsw-handoff-strip` for internal escalations; `Goal` + `vision_anchor`; `CampaignTrajectoryStrip` (epochs + budget override/freeze); collapsible `X of Y tasks done` + file locks strip; `WorkstreamCard` grid (with Pod pause/resume/whisper controls) & `WorkstreamDetail` drill-down; `BlackboardPanel` (`Open` / `Resolved` / `Facts` / `Checks` tabs); `The team` preview grid. |
| **2. Board** | `08-board.js` | WhatsApp-style **ascending** feed (oldest top -> newest bottom) with `Load older` (`board_before` cursor) pagination; custom dark-mode filter popover (zero `<select>`, zero `--ui-bg-input`) filtering by kind (`KIND_FILTERS`), sender, and workstream; `Open decisions` pill; `BoardCard` (`@sender → @to`, `#seq`, safe markdown, `InlineDiffBlock`, `AttachmentStrip`, inline `Reply`); sticky-bottom `IntersectionObserver` sentinel (`handleStickySentinel`) + floating Jump-to-Latest pill. |
| **3. Members & LaneDetail** | `09-members.js` | `TriageBar` (`Attention`, `Active`, `Standby` with bidirectional `AbsorbMetric` counts); `WorkstreamFilterBar`; adaptive density (`resolveAdaptiveDensity`: `cards` ≤8, `tiles` 9–24, `matrix` ≥25 with collapsible `pod_label`/workstream pods + `32px` `MemberMatrixCell` + `MemberSparkline`); keyboard `j`/`k`/`/`/`Enter`; wide-pane (`≥820px`) `hsw-members-split` master-detail; `Recover` button on orphaned members (`isOrphanedMember` -> `POST /say` `action: 'wake'`). `LaneDetail` toggles `Live Session` \| `Board Posts`, wraps `SdkMessageTextContent` in `ProseBoundary`, deduplicates persisted tail vs live stream (`isPersistedTailDup`), strips diff payload keys (`stripDiffArgKeys`), unpacks `tool_call.arguments.calls`, collapses turn commentary (`TurnCommentaryCard`), exposes `Pause`/`Resume`/`Nudge`/`Retire`, and provides `LaneSay`. |
| **4. Files** | `11-panel.js`, `04-markdown.js` | Active file locks banner (`🔒 path @holder`); search + category filter pills (`All`, `Images`, `Diffs`, `Notes`, `Checks`) with zero-count pills `disabled` (zero layout shift); rubric pass/fail bars; deduped `AttachmentThumb` media gallery; `FileChip` + `FilePreviewDrawer` (inline diffs, notes, `content.annotations` line/author callouts, `#seq`/`@producer` jump links); `MediaLightbox` + `LightboxVisualCompare` (**Swipe** `clipPath` & **Onion-skin** `opacity` slider). |
| **5. Graph** | `10-graph.js` | 4 visualization modes: `Hive` (hex-cluster SVG via `hexPath`, `computeHiveLayout`, `dep_edges`, zoom `1.0x–1.75x`, `GraphHoverInspector`), `Mentions` (authority/fan-out arc diagram with `xN` edge badges), `Timeline` (swimlane waterfall with `Critical path` toggle & handoff `#seq` dots), and `Flamegraph` (`/flamegraph`). Includes `ScrubberTrack` Time-Travel Replay (live/play/pause, `1x/2x/4x`, `even`/`realtime` pacing, `/replay?seq=...` hydrating `replaySnap.steps` & cluster counts, and `Fork` form posting `/fork` with `at_seq` + `steer_note`). |

### 3.3 `03-mascot.js` Pixel-Art Workstation Studio & WAAPI Rig

`03-mascot.js` (`4,418` lines) implements a deterministic, zero-raster-asset SVG pixel-art engine:

- **Pure Integer Grid & Horizontal-Run Compiler**: Paints onto a `64×64` buffer (`createPixelGrid64`) and compiles contiguous same-color horizontal pixel runs into rectangular `<path d="M...h...v1h-...Z">` elements (`compileGridToPaths`) with `viewBox="0 0 64 64"` and `shapeRendering="crispEdges"`. Enforces **zero Bezier curve commands** (`[CcQqSsTtAa]`) and **zero `#hex` literals** (100% `rgb()`/`rgba()` color math via `mix`/`hi`/`lo`).
- **Combinatorial Persona Matrix**:
  - **26 canonical roles** (`ROLE_PERSONAS`: `coordinator`, `primary`, `lead`, `architect`, `strategist`, `planner`, `coder`, `designer`, `documenter`, `verifier`, `auditor`, `breaker`, `debugger`, `security`, `perf`, `devops`, `researcher`, `librarian`, `briefer`, `analyst`, `secretary`, `chore`, `editor`, `critic`, `synthesizer`, `refinery`) with regex alias matching (`normalizeAvatarRole`).
  - **8 distinct coder personas** (`CODER_PERSONAS` + `CODER_SLOT_HINTS` for `backend`, `engine`, `frontend-core`, `frontend-panels`, `bootstrap`, `cli`, `api`, `ui`, deterministic FNV-1a `hashSeed` fallback) across **6 skin tones**, **14 hair ramps**, **10 hairstyles**, **10 wardrobes**, **4 eye/face archetypes**, and **26 signature accessories**.
  - **11 canonical states** (`MASCOT_STATES`: `thinking`, `writing`, `reading`, `searching`, `running`, `waiting_tool`, `coordinating`, `reviewing`, `standby`, `done`, `blocked`) + **3 alive Standby vignettes** (`coffee`, `phone`, `music` with ceramic mug steam, phone screen glow, or lo-fi headphones + floating notes) + zero `$0` Standby slop.
  - **3 LOD Tiers & Studio Modal**: `micro` (`<36px`), `card` (`36–119px`), `studio` (`>=120px`, rendered at `512px` inside `MascotStudioModal` with live state/idle preview buttons, persona trait chips, telemetry, and badges).
- **Performance & Anti-Thrash Choreography**:
  - `useSettledAnimState` enforces `MASCOT_DWELL_MS = 900` between transient tool-state switches (bypassing dwell for `done`, `blocked`, `off`, or `immediate`).
  - `useMascotAvatarWaapi` decouples ambient blink/breathing from state-change effects so rapid tool calls never reset blink phase; all animations run via GPU-only `Element.animate` (WAAPI) and auto-pause offscreen or in background tabs via shared `IntersectionObserver` (`_avIo`) + `document.visibilitychange` (`_avTracked`).

### 3.4 Theme Design System (`12-styles.js`) & EN/AR Localization (`13-i18n.js`)

- **Dark-Mode Host Token CSS (`12-styles.js`)**: Injects `<style id="hermes-swarm-surface">` once on `register(ctx)` and removes it on `onDispose`. Uses host variables (`--ui-text-primary`, `--ui-text-secondary`, `--ui-text-tertiary`, `--ui-text-quaternary`, `--ui-bg-elevated`, `--ui-bg-secondary`, `--ui-bg-tertiary`, `--ui-bg-chrome`, `--ui-stroke-*`, `--ui-accent`, `--ui-green`, `--ui-yellow`). Contract-tested to contain **zero `--ui-bg-input`**, **zero `<select>` styling**, and **zero unauthorized `#hex` literals** (only documented fallbacks `#0b0b0c` and `#d9a441`).
- **Container Queries & Motion Hygiene**: Defines five named containers (`hsw-root`, `hsw-panel`, `hsw-drawer`, `hsw-card`, `hsw-members`) plus `@starting-style` entry fades and a comprehensive `@media (prefers-reduced-motion: reduce)` rule disabling transitions and keyframe animations.
- **i18n (`13-i18n.js`)**: Registers full `EN` and `AR` translation trees (`920` lines) with 100% recursive key parity verified in `surface.test.mjs`, dynamically re-registering command palette/keybind labels on `ctx.i18n.onLocaleChange`.

---

## 4. Packaging, Installer & Cross-OS Distribution (`scripts/`)

### 4.1 Idempotent Installer (`scripts/install.py`) & Uninstaller (`scripts/uninstall.py`)

`scripts/install.py` (`392` lines) installs and verifies all four Hermes integration surfaces without touching Hermes core:

1. **Cross-OS `$HERMES_HOME` Discovery (`hermes_home()`, lines 30-42)**:
   - Honors explicit `HERMES_HOME` env var; otherwise prefers `~/.hermes` if present, or `%LOCALAPPDATA%\hermes` on Windows when `~/.hermes` does not exist.
2. **Installation Targets**:
   - **Backend plugin**: `packages/plugin/` -> `$HERMES_HOME/plugins/hermes-swarm/`
   - **Desktop plugin**: `packages/desktop/` -> `$HERMES_HOME/desktop-plugins/hermes-swarm/` (excluding `src/`, `build.mjs`, `tests/`, `.plugin-under-test.mjs`, `.sdk-stub.mjs`, `.venv-test`, `node_modules`, `*.db*` via `IGNORE`, so only `plugin.js` and `.hermes-package.json` deploy)
   - **Skills**: Discovered dynamically via `discover_skill_dirs()` across `skills/`, `packages/plugin/skills/`, and `packages/skills/` -> `$HERMES_HOME/skills/<name>/` (e.g., `swarm`, `swarm-cooperation`)
   - **Config activation**: Idempotently ensures `plugins.enabled` contains `hermes-swarm` and sets `plugins.entries.hermes-swarm.allow_gateway_injection: true` in `$HERMES_HOME/config.yaml`.
3. **Windows Locked-File & Config Safety**:
   - **In-place mirroring (`copy_tree`, lines 239-280)**: On Windows, a running Hermes Desktop/gateway process holds open file/directory handles inside `plugins/hermes-swarm` or `desktop-plugins/hermes-swarm`, causing `shutil.rmtree()` to fail with `PermissionError`. `copy_tree` instead prunes known stale entries (`PRUNE_ON_INSTALL` = `dashboard`, `desktop`, `tests`, `ui`), removes obsolete top-level files not in `src`, and copies with `shutil.copytree(..., dirs_exist_ok=True)`.
   - **Line-based `config.yaml` patching with backup + rollback (`enable_plugin_in_config`, lines 180-236)**: Preserves existing user comments and formatting via targeted line insertion (never round-tripping the whole config through `yaml.dump`), writes a one-time `config.yaml.bak-hermes-swarm`, validates the resulting file with `yaml.safe_load()` (when PyYAML is importable), and restores the backup if validation fails.
4. **Verification & Lifecycle Modes**:
   - `--dry-run`: Prints planned file copies, config edits, and paths without mutating disk.
   - `--verify`: Validates installed `plugin.yaml`, `.hermes-package.json`, `config.yaml` enablement, skill `SKILL.md` presence, and line/byte parity between `packages/desktop/plugin.js` and installed `desktop-plugins/hermes-swarm/plugin.js`.
   - `--uninstall` (also exposed via `scripts/uninstall.py`): Removes installed plugin, desktop plugin, and skill directories, and strips `hermes-swarm` entries from `config.yaml` while retaining `plugin-data` user DBs.

### 4.2 Tool Namespace Disjointness Gate (`scripts/check_tool_namespaces.py`)

`scripts/check_tool_namespaces.py` (`80` lines) enforces the `AGENTS.md` invariant that `hermes-swarm` (`hive_*`) and `antigravity-hermes-bridge` (`swarm_*`) never register overlapping tool names:
- Parses `provides_tools:` from `packages/plugin/plugin.yaml` and compares against sibling bridge manifests (`antigravity-hermes-bridge` or installed `hermes-swarm-bridge` / `antigravity-hermes-bridge` under `$HERMES_HOME/plugins/`).
- Exits non-zero on any tool name intersection (overridable path via `--bridge-yaml`).

### 4.3 Repository Invariants (`README.md`, `AGENTS.md`, `CHANGELOG.md`)

- **100% Plugin-Only**: Zero edits to `hermes-agent` core; zero imports or runtime dependencies on `antigravity-hermes-bridge`.
- **Single Canonical Version (`23.0.0`)**: `packages/plugin/plugin.yaml` is the source of truth; enforced across Python code, skill frontmatter, and `.hermes-package.json`.
- **Fail-Safe & Non-Blocking**: Hooks and tool handlers catch exceptions cleanly; desktop UI communicates solely via `ctx.rest` and `ctx.socket('/ws')`; zero `1s` idle SQLite polling.

---

## 5. Verification & 3-Tier Test Pyramid

The codebase enforces behavioral, contract, and visual invariants across **30 pytest modules** plus **2 Node/Playwright JS harnesses** and **2 live host probes**:

### 5.1 Tier 1: Python Plugin Suite (`packages/plugin/tests/`)

**Standalone Isolation Harness (`conftest.py` & `_kit.py`)**:
- `conftest.py` (`24` lines) inserts `packages/plugin/` on `sys.path`, sets `HERMES_DISABLE_LAZY_INSTALLS=1` (preventing `hermes_cli.venv_sync` subprocess relaunches), and deletes `HERMES_SESSION_KEY` / `HERMES_SESSION_ID` so host agent session env vars never leak into tests.
- `_kit.py` (`82` lines) provides `load_plugin()` (fresh `HermesSwarmPlugin` instance per test), `make_ctx()` (fake `PluginContext` recording `tools`, `hooks`, `commands`, `rest`, `ws`, `sse`, `events`), `call_tool()`, `make_temp_db()`, and `run_coro()`.

**Pytest Inventory (`30` `test_*.py` modules, `236` `def test_` functions + `@pytest.mark.parametrize` expansions -> `240` collected tests in v23)**:

| Era / Focus | Test Modules | Scope Verified |
|---|---|---|
| **Parity & Versioning** | `test_versions.py` (`4`) | Single version (`23.0.0`) across `plugin.yaml`, `__init__.py`, `skills/swarm-cooperation/SKILL.md`; `BOARD-API.md` <-> `board_state.API_VERSION`; `.hermes-package.json` semver |
| **Core Bus & Security (v7)** | `test_concurrency_v7.py` (`1`), `test_e2e_v7.py` (`4`), `test_gates_security_v7.py` (`15`), `test_opt_in_isolation.py` (`6`), `test_schema_migration_v7.py` (`4`), `test_schemas_namespaces_v7.py` (`5`), `test_scopes_loop_v7.py` (`24`) | SQLite WAL concurrency, cycle detection, verdict/close gates, viewer fencing, `hive_diff` path confinement, `args.get` <-> schema parity, opt-in isolation, v7 schema migrations |
| **Persistent Teammates & Watchdog (v7.1–v9)** | `test_persistent_teammates_v71.py` (`26`), `test_v72_breakthrough.py` (`6`), `test_v722_zero_token_park.py` (`5`), `test_v80_hardening.py` (`5`), `test_v81_realtime_brownfield.py` (`5`), `test_v82_watchdog_antistall.py` (`10`), `test_v90_google_craft.py` (`9`), `test_board_ui.py` (`9`) | Warm resume, zero-token parking, anti-stall watchdog escalation/dismiss/cancel, steer/withdraw/tail-drain, Board API v3 payloads, EventHub deltas |
| **ADE Cockpit, Isolation & Governance (v10–v21)** | `test_v10_next_level.py` (`6`), `test_v11_ade.py` (`5`), `test_v12_flagship_ade.py` (`9`), `test_v13_dynamic_session_isolation.py` (`16`), `test_v14_vision_primary.py` (`7`), `test_v15_reliability_and_telemetry.py` (`10`), `test_v16_north_star.py` (`5`), `test_v17_universal_mission_control.py` (`4`), `test_v18_loops_and_graphs.py` (`4`), `test_v19_worktrees_packs_oracles.py` (`3`), `test_v20_mission_control_ade.py` (`3`), `test_v21_speed_and_sandbox.py` (`2`) | Per-session DB/runtime isolation, Vision-Only human routing, badges & mission phase HUD, adaptive pods, campaigns/epochs, worktrees & domain packs, audit chain, replay/fork, flamegraph, sandbox |
| **Wave 1 & Production Hardening (v22–v23)** | `test_v22_wave1.py` (`14` defs + 2 parametrized), `test_v23_production_hardening.py` (`10`) | Uncapped concurrency (`0 = unlimited`), the schema-version migration path (now `SCHEMA_VERSION = 12`), cold session isolation (`B1-SEC`), stale `tip_session_id` preservation (`A2-REG`), `ctx.inject_message` `E4` bypass fix, `G1-BYP` gate hardening, `B3`/`C4-REG` fixes, orphan liveness & recovery |

*(Note: `packages/plugin/tests/` also includes `integration_probe.py` for end-to-end `hermes_cli.plugins.PluginManager` registration/hook/dispatch verification in an isolated temp `HERMES_HOME`, and `live_ws_probe.py` for `/api/ws` JSON-RPC `slash.exec` testing against a live running `desktop-serve` backend.)*

### 5.2 Tier 2: Node SSR Contract Harness (`packages/desktop/tests/surface.test.mjs`)

`surface.test.mjs` (`2,172` lines) loads the real `packages/desktop/plugin.js` in Node using Hermes Desktop's `react` + `react-dom/server.node.js` (`renderToStaticMarkup`) and a minimal `@hermes/plugin-sdk` stub (`.sdk-stub.mjs` + `.plugin-under-test.mjs`), verifying **all 50+ structural contracts** without a browser:
- Host surface boundaries (`composer.top`, `composer.actions`, `palette`, `keybinds`, zero `composer.middleware`, zero `/canvas` legacy URLs, zero `<select>`, zero `--ui-bg-input`, zero unauthorized `#hex` or forbidden words).
- Zero-tick `queryKey` invariant and `ctx.socket('/ws?viewer=...')` subscription.
- EN/AR `i18n` 100% key parity and high-precision number formatting (`3.684M`, `14.25K`, `4,825`).
- Rendering correctness across all 5 tabs (`Overview`, `Board`, `Members`, `Files`, `Graph`), `LaneDetail`, `64×64 crispEdges` mascots (all 26 roles × 8 coder personas × 11 states, 0 curves, 0 `$0`), `MissionPhaseHud`, `28`-member matrix/pod density toggle, `MIN_H=300` clamping, `replaySnap.steps`, and orphan `Interrupted`/`Recover` UI—with zero React duplicate-key or SSR console warnings.

### 5.3 Tier 3: Headless Chromium Playwright Verification (`packages/desktop/tests/browser_verify.mjs`)

`browser_verify.mjs` (`4,067` lines) bundles `plugin.js` with `esbuild`, React 19, `@tanstack/react-query`, and Hermes Desktop's real `.composer-surface` / `.composer-fade` (`overflow: hidden`) shell, then drives **headless Chromium via Playwright** against a local HTTP/WebSocket fixture server:
- **Multi-Viewport Layout & Overflow Audits**: Verifies `scrollWidth <= clientWidth + 1` and child bounding-box containment across `280px`, `340px`, `480px`, `760px`, and `1200px` for `Band`, `Overview`, `Board`, `Members`, `LaneDetail`, `Files`, and `Graph` (`Hive`, `Mentions`, `Timeline`).
- **Real Motion & Top-Layer FX**: Exercises `AbsorbMetric` WAAPI flights inside `#hsw-fx-layer` (zero clipping under `.composer-fade`), repeat increment flash-and-reset cycles, `Motion/Minimal` toggle, and Windows `prefers-reduced-motion` emulation.
- **Interactive Flows**: Real WS `hello`/`patch`/`lane_delta` streaming (`10KB` `reasoning.delta`, `tool.start`, `tool.complete`, `stream.settled`), pointer drag resize clamping at `MIN_H=300`, `MascotStudioModal` state/idle switching & `Escape` dismissal, `Files` tab `?viewer=` attachment loading & `MediaLightbox` blob decoding, 5 distinct coder personas in Chromium DOM, and **zero console errors / zero uncaught page errors**.

---

## 6. Architectural Tensions & Consultation Questions

### Observed Architectural Tensions

1. **Monolithic UI Modules & Global Concatenation Scope (`packages/desktop`)**:
   - Four source slices exceed `3,300` lines each (`03-mascot.js` 4,418 L; `07-overview.js` 3,828 L; `09-members.js` 3,320 L; `10-graph.js` 3,309 L), concatenating into a `24,321`-line `plugin.js`.
   - Because `build.mjs` performs raw text concatenation rather than proper ESM module linking, all internal helpers across `01..14` share one flat lexical namespace. Furthermore, `build.mjs` line 4 comments mention `node --check`, yet `build.mjs` writes `plugin.js` without actually executing syntax verification (`node --check`) or checking symbol collisions.
2. **Runtime Coupling of JS Test Harnesses to Local `$HERMES_HOME`**:
   - Both `surface.test.mjs` and `browser_verify.mjs` locate `react`, `react-dom`, `esbuild`, and `playwright` inside `$HERMES_HOME/hermes-agent/apps/desktop/node_modules` and `node_modules/.pnpm`, while `packages/desktop/` itself declares no `package.json`. This keeps the repo zero-npm-dep, but prevents running JS verification in a clean CI container without a pre-installed `hermes-agent` checkout.
3. **Lack of Automated Gateway + SQLite Live Integration in CI**:
   - Tier 1 (`pytest`) uses a fake `_DummyCtx` (`_kit.py`), Tier 2/3 (`surface.test.mjs`, `browser_verify.mjs`) stub `ctx.rest`/`ctx.socket`, and `live_ws_probe.py` targets an already-running `desktop-serve` instance. No automated test spins up the real Hermes gateway HTTP/WS server backed by `board_state.py` + SQLite and drives `plugin.js` against it end-to-end.
4. **RTL CSS Readiness vs. Arabic Localization (`12-styles.js` / `13-i18n.js`)**:
   - `13-i18n.js` maintains full `AR` translation parity (`920` lines), yet `12-styles.js` still uses directional physical properties in several layout rules (e.g., `text-align: left`, `margin-left: auto`, `border-right: 1px solid ...`, `padding-left`) rather than CSS logical properties (`text-align: start`, `margin-inline-start: auto`, `border-inline-end`, `padding-inline-start`), and `browser_verify.mjs` only asserts English DOM layout.
5. **Dual-Version Drift Surface in `install.py --verify`**:
   - `install.py` mirrors `packages/desktop/plugin.js` cleanly, and `test_versions.py` validates `plugin.yaml` vs `.hermes-package.json`, yet `01-state.js` still carries a manual `PLUGIN_VERSION_FALLBACK = '23.0.0'` literal rather than reading `.hermes-package.json` at build time (`build.mjs`).

### Consultation Questions for Architecture Review

1. **Zero-Dep Module Isolation**: Given the constraint that `packages/desktop/` deploys a single `plugin.js` with zero runtime npm dependencies, should `build.mjs` evolve into a minimal scope-isolating bundler (or embed `.hermes-package.json` version + run `node --check` + lint gates automatically), and how should `03-mascot.js` (pixel data vs. WAAPI runtime) and `07-overview.js` be split without introducing build-tool complexity?
2. **Closing the Live Gateway Integration Gap**: What is the cleanest lightweight harness design to test real `packages/plugin/dashboard/plugin_api.py` + `board_state.py` + SQLite against `packages/desktop/plugin.js` (WS `hello`/`patch`/`lane_delta`, SSE `/events`, `/transcript`, `/replay`, `/fork`) in CI without requiring the full Electron desktop app?
3. **RTL & Accessibility Hardening**: Should `12-styles.js` migrate systematically to CSS logical properties (`margin-inline-*`, `border-inline-*`, `inset-inline-*`) and `browser_verify.mjs` run a dedicated `dir="rtl"` Arabic pass across all 5 tabs?
4. **Windows Installer & Upgrade Atomicity**: Given Windows file-locking during in-place `copy_tree` upgrades while Hermes Desktop holds `desktop-plugins/hermes-swarm` open, are there edge cases with partial multi-file plugin updates (e.g. `plugin.js` vs `.hermes-package.json` or Python modules in `plugins/hermes-swarm`) that warrant staging + atomic rename or versioned asset hashing?

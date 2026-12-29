# Configuration, Commands, Tools & API Reference

Authoritative `v1.0.1` specification for `hermes-swarm` (`manifest_version: 2`, `requires_hermes: ">=1.1.0,<2.0.0"`, `requires-python = ">=3.11,<4.0"`, zero Python dependencies).

## 1. Plugin Configuration (`plugin.yaml` `config_schema`)

All plugin settings are optional and live under `plugins.config.hermes-swarm` in `$HERMES_HOME/config.yaml`.

| Setting | Type | Default | Allowed Values / Bounds | Description |
|---|---|---|---|---|
| `workspace_mode` | `string` | `"auto"` | `"auto"`, `"git_worktree"`, `"shared_scoped"`, `"isolated_copy"`, `"remote_scoped"` | Workspace isolation engine. `"auto"` selects `"git_worktree"` inside valid Git repositories, `"remote_scoped"` on `ssh`/`docker` terminal backends, and Non-Git scoped isolation elsewhere. |
| `role_routes` | `object` | `{}` | Map of role name to route/profile string | Optional mapping from logical swarm roles (for example `coordinator`, `lead`, `builder`, `reviewer`, `researcher`) to `advanced-delegation` `option` (`model_map`) or `profile` (`profile_routes`) names. |
| `fallback_to_default_route` | `boolean` | `true` | `true`, `false` | When `true`, falls back to the active Hermes default route if a mapped `advanced-delegation` route is unavailable or refused. |
| `max_swarm_depth` | `integer` | `2` | `>= 1` | Maximum orchestration depth for pyramid scaling (`0` coordinator, `1` leads, `2` leaf workers). Prevents unbounded recursive delegation. |
| `max_total_packets_per_run` | `integer` | `64` | `>= 1` | Hard circuit-breaker cap on total work packets dispatched within a single run. |
| `packet_timeout_s` | `integer` | `600` | `>= 10` | Per-packet execution timeout budget in seconds. |
| `max_stored_runs` | `integer` | `25` | `>= 1` | Maximum completed runs retained before automatic garbage collection prunes older SQLite entries and `.swarm/artifacts/<run_id>/` directories. |

### Inherited Hermes Core Setting (Single Source of Truth)

Hermes Swarm deliberately does **not** define its own worker concurrency key. It reads the active concurrency ceiling `M` directly from Hermes core:

| Hermes Core Setting | Effect in Hermes Swarm |
|---|---|
| `delegation.max_concurrent_children` | Authoritative concurrency ceiling `M`. Selects `flat` topology when `M <= 12` and proportional `pyramid` topology when `M > 12`. |
| `delegation.backend` | Detected read-only (`default`, `model_map`, or `profile_routes`) to determine whether `swarm_dispatch` supplies `option`, `profile`, or omits route parameters. |

## 2. Slash Commands

| Command | Arguments | Purpose |
|---|---|---|
| `/swarm` | *(optional `[goal]`)* | Arms a coordinated swarm run for `[goal]` in the current session, or displays active concurrency, workspace, and backend configuration when called without arguments. |
| `/swarm-status` | *(optional `[run_id]`)* | Displays live run status, `Active / M` concurrency & topology, workspace mode/health, worker routes/models, cache/yield telemetry, and any circuit-breaker alerts. |
| `/swarm-pause` | *(optional `[reason]`)* | Pauses the active session's swarm run while preserving completed work packets and artifacts. |
| `/swarm-resume` | *(optional `[run_id]`)* | Resumes a paused swarm run (blocked on stopped runs or while a `billing_or_auth` circuit breaker is open until `swarm_control(action="reset_breaker")` runs). |
| `/swarm-stop` | *(optional `[reason]`)* | Cleanly stops the active session's run without merging unintegrated changes and preserves completed packet artifacts. |

## 3. Agent Tools (`provides_tools`)

All 6 tools are registered declaratively via `hermes_sdk.Plugin` and return compact JSON payloads.

| Tool | Owner | Purpose |
|---|---|---|
| `swarm_plan` | Coordinator | Analyzes the workspace (`git_worktree` vs Non-Git), computes `flat`/`pyramid` topology from `M = delegation.max_concurrent_children`, validates `max_swarm_depth` and `max_total_packets_per_run`, and creates a persisted run with disjoint work packets. |
| `swarm_dispatch` | Coordinator / Lead | Compiles byte-stable prefix prompts + user-tail packet directives, maps `role_routes` to `advanced-delegation` `option` or `profile` inputs when active, enforces concurrency/backoff budgets, provisions workspaces, and records dispatch handles. |
| `swarm_submit` | Worker | Validates and records a worker's structured `WorkPacketResult`, spills verbose logs/evidence to `.swarm/artifacts/<run_id>/<worker_id>.md`, and returns a compact confirmation (`<= 600` tokens in parent context). |
| `swarm_status` | Any | Returns current run metadata, scaling state (`active_workers`, `max_concurrent_children`, `mode`), workspace health, worker route/model telemetry, cache efficiency, and circuit-breaker status. |
| `swarm_integrate` | Coordinator | Verifies completed packets, executes `git merge-tree` conflict dry-runs (Git Worktree mode) or SHA-256 provenance checks (Non-Git mode), merges clean outputs, optionally prunes temporary worktrees/copies, and finalizes run state. |
| `swarm_control` | Coordinator | Applies explicit lifecycle transitions (`pause`, `resume`, `stop`, `reset_breaker`, `cleanup`, `undo`, `approve_outbox`, `dismiss_outbox`) to an active or halted run while preserving completed packets. |

## 4. `WorkPacketResult` Schema

Every worker submission via `swarm_submit` adheres to the 7-field `WorkPacketResult` contract:

| Field | Type | Description |
|---|---|---|
| `status` | `string` | Terminal packet outcome: `"completed"`, `"partial"`, `"blocked"`, or `"failed"`. |
| `summary` | `string` | Concise synthesis of work completed (targeted to keep parent coordinator context `<= 600` tokens). |
| `changed_files` | `list[string]` | Project-relative paths created, modified, or deleted within the worker's owned scope. |
| `produced_artifacts` | `list[string]` | Output files, builds, charts, tables, or reports produced by the packet. |
| `verification` | `object` | Structured verification object (`{"passed": bool, "commands": list[string], "notes": string}`). Non-object values such as plain strings are rejected; omitting it defaults to `{"passed": status == "completed", "commands": [], "notes": ""}`. |
| `risks_or_blockers` | `list[string]` | Remaining edge cases, unresolved blockers, or conflict warnings for the coordinator. |
| `artifact_report_path` | `string` | Workspace-relative path to the full detailed spill report under `.swarm/artifacts/<run_id>/<worker_id>.md`. |

## 5. Dashboard REST API (`/api/plugins/hermes-swarm/`)

The standalone `dashboard/plugin_api.py` router exposes pure JSON REST endpoints (no SSE or WebSocket streams, keeping `plugins.isolation: host` fully `host_ready: true`):

| Method & Path | Purpose |
|---|---|
| `GET / HEAD /api/plugins/hermes-swarm/state` | Returns the active run snapshot for the Desktop Cockpit (`?run_id=<id>` and `?session_id=<id>` optional; returns `run: null` when idle). |
| `GET / HEAD /api/plugins/hermes-swarm/runs` | Lists recent stored runs (`?limit=<1..100>` default `25`, `?session_id=<id>` optional). |
| `GET / HEAD /api/plugins/hermes-swarm/artifact` | Returns buffered UTF-8 artifact content (`<= 64 KB`, `?run_id=<id>&kind=handover\|proof\|report\|conflict&worker_id=<id>`). For `kind=report`, falls back to SQLite `result_json` when compact yields were not spilled to disk. |
| `POST /api/plugins/hermes-swarm/control` | Applies a control action (`{"action": "pause" \| "resume" \| "stop" \| "reset_breaker" \| "undo" \| "approve_outbox" \| "dismiss_outbox", "run_id": "...", "session_id": "...", "item_ids": [...], "note": "..."}`) and returns the updated state payload. Returns HTTP `409` if `resume` or `undo` is rejected by state guards. |

### Canonical `/api/plugins/hermes-swarm/state` Payload

```json
{
  "ok": true,
  "api_version": 1,
  "plugin_version": "1.0.1",
  "run": {
    "run_id": "run-2026-001",
    "session_id": "sess-001",
    "goal": "Implement auth middleware and tests",
    "status": "running",
    "created_at": 1766678400.0,
    "updated_at": 1766678442.0,
    "packet_count": 4,
    "completed_packets": 2,
    "failed_packets": 0,
    "depth": 0,
    "max_swarm_depth": 2,
    "max_total_packets": 64,
    "packet_timeout_s": 600,
    "budget_directive": ""
  },
  "scaling": {
    "active_workers": 2,
    "max_concurrent_children": 10,
    "mode": "flat",
    "tier_count": 1,
    "leads": 0,
    "workers_per_lead": 0,
    "source": "host_settings"
  },
  "workspace": {
    "mode": "git_worktree",
    "effective_mode": "git_worktree",
    "configured_mode": "auto",
    "root": "/workspace/project",
    "is_git_repo": true,
    "conflicts": [],
    "scope_healthy": true
  },
  "workers": [
    {
      "id": "worker-1",
      "packet_id": "pkt-001",
      "role": "builder",
      "status": "running",
      "route": "balanced",
      "backend": "model_map",
      "model": "claude-sonnet-4-5",
      "provider": "anthropic",
      "fallback_activated": false,
      "refused": false,
      "tokens_saved": 14200,
      "duration_ms": 3800,
      "branch": "swarm/run-2026-001/worker-1"
    }
  ],
  "telemetry": {
    "cache_hit_pct": 94.5,
    "yield_tokens_saved": 48600,
    "prompt_tokens": 51000,
    "cached_tokens": 48195,
    "completion_tokens": 6400,
    "total_cost_usd": 0.145,
    "prefix_sha256": "e3b0c44298fc1c149afbf4c8996fb924",
    "prefix_invariant": true
  },
  "circuit_breaker": {
    "tripped": false,
    "category": "",
    "reason": "",
    "retry_after_s": 0.0,
    "adaptive_concurrency": 10
  }
}
```

## 6. Circuit-Breaker Fault Categories

`swarm_resilience.py` classifies provider errors into three non-empty categories serialized on `circuit_breaker.category` (empty string `""` when closed / healthy):

| `circuit_breaker.category` | Trigger Examples | Runtime Response |
|---|---|---|
| `billing_or_auth` | HTTP `401`, `402`, `403`, or error text matching `insufficient_quota`, `billing_hard_limit_reached`, `enforced_spend_limit_reached`, `credit balance is too low`, `payment_required`, `invalid_api_key`, `authentication_error`, `account_deactivated`, `quota exceeded` | Immediate terminal halt (`tripped: true`, `adaptive_concurrency: 0`); preserves all completed packets; blocks `resume` (HTTP `409` / `ToolError`) until billing or credentials are resolved and `reset_breaker` is invoked via Desktop **Reset Breaker**, `POST /control`, or `swarm_control(action="reset_breaker")`. |
| `transient_capacity` | HTTP `429`, `502`, `503`, `504`, `529`, or `rate_limit`, `too_many_requests`, `overloaded`, `service_unavailable`, `bad_gateway`, `gateway_timeout`, `capacity` | Parses `Retry-After` / `x-ratelimit-reset-*` headers, computes bounded exponential backoff with positive jitter, halves `adaptive_concurrency` (floor `1`), trips soft pause after 3 consecutive transient failures or an explicit `Retry-After`, and steps concurrency back up after consecutive successes. |
| `unknown` | Unclassified non-terminal provider error | Preserves the failure reason and any `Retry-After` header without tripping the terminal `billing_or_auth` halt. |

Workspace merge or write-scope overlaps (`git merge-tree` conflicts or Non-Git SHA-256 drift/out-of-scope edits) are reported separately in `workspace.conflicts` (array of conflict objects) with `workspace.scope_healthy: false` during `swarm_plan`, `swarm_dispatch`, and `swarm_integrate`, without overwriting working files.

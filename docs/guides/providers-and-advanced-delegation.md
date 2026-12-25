# Providers & `advanced-delegation` Integration Guide

Hermes Swarm works out of the box with whatever provider and model you already configured in Hermes Agent. When you want role-specialized multi-model routing (for example, a flagship reasoning model for planning and synthesis alongside fast coding models for leaf packets), pair `hermes-swarm` with Nous Research's official `advanced-delegation` plugin.

## Standalone Zero-Config Mode

If `advanced-delegation` is not installed (or `delegation.backend` is `default`), you do not need to configure `role_routes`:

- `swarm_delegation.py` checks active delegation backends via `services.backends.list("delegation")`.
- Every `delegate_task` call omits provider-specific routing keys cleanly.
- Workers inherit Hermes's default delegation model (or the parent session's active model).
- The Desktop Cockpit displays each worker with a `Default` route chip alongside its active model name.

## Pairing with `advanced-delegation`

Install the official plugin if you have not already:

```bash
hermes plugins install advanced-delegation --enable
```

Hermes Swarm respects `advanced-delegation`'s exact schema contract and **never** registers a competing `DelegationProvider`:

| `delegation.backend` | Per-Task Parameter Passed by `swarm_dispatch` | Where Routes Are Defined |
|---|---|---|
| `model_map` | `option` (must match an entry name in `options`) | `delegation.backends.model_map.options` |
| `profile_routes` | `profile` (must match an allowlisted Hermes profile) | `delegation.backends.profile_routes.profiles` |
| `default` | *(none)* | `delegation.model` / `delegation.provider` or parent session |

Note: `delegate_task` rejects undeclared per-task keys fail-closed. `route` is an output telemetry object returned on completed or refused `delegate_task` entries, never an input parameter.

### Recipe A: `model_map` Multi-Provider Routing (Cloud Providers)

Combine Anthropic, OpenAI, DeepSeek, Google Gemini, or OpenRouter routes in `~/.hermes/config.yaml`:

```yaml
delegation:
  max_concurrent_children: 10
  prefix_stagger_seconds: 1.5
  backend: model_map
  backends:
    model_map:
      default: coder
      options:
        - name: architect
          description: "Planning, architecture synthesis, and final review"
          provider: anthropic
          model: claude-opus-4-6
        - name: coder
          description: "Primary implementation, refactoring, and debugging"
          provider: openai
          model: gpt-5
        - name: reasoner
          description: "Algorithmic analysis, math proofs, and deep root-cause triage"
          provider: deepseek
          model: deepseek-reasoner
        - name: scout
          description: "Fast parallel reading, test generation, and document extraction"
          provider: google
          model: gemini-2.5-flash
        - name: openrouter_fast
          description: "Cost-effective open-weight fallback via OpenRouter"
          provider: openrouter
          model: qwen/qwen3-coder

plugins:
  config:
    hermes-swarm:
      role_routes:
        coordinator: architect
        lead: architect
        builder: coder
        reviewer: reasoner
        researcher: scout
      fallback_to_default_route: true
```

### Recipe B: `profile_routes` Isolation Routing

When different roles require separate Hermes profiles (distinct `SOUL.md`, credentials, or terminal policies), switch `delegation.backend` to `profile_routes`:

```yaml
delegation:
  max_concurrent_children: 8
  backend: profile_routes
  backends:
    profile_routes:
      default: builder-profile
      profiles:
        - name: architect-profile
          description: "High-reasoning planning and integration profile"
        - name: builder-profile
          description: "Sandboxed software implementation profile"
        - name: research-profile
          description: "Read-only document and web synthesis profile"

plugins:
  config:
    hermes-swarm:
      role_routes:
        coordinator: architect-profile
        builder: builder-profile
        researcher: research-profile
      fallback_to_default_route: true
```

## Partial-Batch Refusals & Automatic Fallback

If a mapped route name does not exist in the active `advanced-delegation` configuration (or fails a profile/toolset check), `delegate_task` marks that task entry with `route.refused: true`:

- **`fallback_to_default_route: true` (default):** Hermes Swarm detects the refusal, logs the warning, and automatically re-dispatches the packet on the active default Hermes route so your swarm completes cleanly.
- **`fallback_to_default_route: false`:** Hermes Swarm halts that packet immediately and reports the exact refusal error from `advanced-delegation` so strict route policies are never silently bypassed.

## Local Self-Hosted Inference Engines (`vLLM`, `SGLang`, `llama.cpp`, `Ollama`)

Hermes Swarm runs smoothly against local OpenAI-compatible inference servers configured in Hermes Agent. Tuning two core Hermes settings maximizes throughput and KV-cache reuse on local hardware:

| Engine | Recommended `delegation.max_concurrent_children` (`M`) | Recommended `delegation.prefix_stagger_seconds` | Notes |
|---|---|---|---|
| **vLLM** | Match your server `--max-num-seqs` (typically `4` to `16`) | `1.0` to `2.5` | Enable `--enable-prefix-caching` on the server so sibling workers share the byte-stable static prefix |
| **SGLang** | Match your configured RadixAttention batch concurrency (`4` to `16`) | `1.0` to `2.0` | RadixAttention automatically caches shared `[tools + system]` prefixes across all swarm lanes |
| **llama.cpp (`llama-server`)** | Match `-np` parallel slots (typically `2` to `8`) | `1.0` to `2.0` | Pair `-np` with sufficient `--ctx-size` so each worker retains room for its work packet |
| **Ollama** | Match `OLLAMA_NUM_PARALLEL` (typically `2` to `4`) | `0.5` to `1.5` | Keep `M <= OLLAMA_NUM_PARALLEL` to prevent request queuing timeouts |

### Example Local + Cloud Hybrid `model_map`

```yaml
delegation:
  max_concurrent_children: 8
  prefix_stagger_seconds: 1.5
  backend: model_map
  backends:
    model_map:
      default: local_coder
      options:
        - name: cloud_lead
          description: "Frontier model for planning and final verification"
          provider: anthropic
          model: claude-sonnet-4-5
        - name: local_coder
          description: "Local OpenAI-compatible vLLM / SGLang / llama.cpp / Ollama endpoint"
          provider: openai
          base_url: http://127.0.0.1:8000/v1
          model: your-local-model-id

plugins:
  config:
    hermes-swarm:
      role_routes:
        coordinator: cloud_lead
        lead: cloud_lead
        builder: local_coder
        researcher: local_coder
      fallback_to_default_route: true
```

## Rate-Limit & Billing Behavior Across Providers

- **Cloud API `401`/`402`/`403` or quota exhaustion:** Trips the `billing_or_auth` circuit breaker immediately, preserving completed packets so you can top up or switch routes, reset the breaker via **Reset Breaker** in Desktop or `swarm_control(action="reset_breaker")`, and run `/swarm-resume`.
- **Cloud or local `429`/`502`/`503`/`504`/`529`:** Respects `Retry-After` / `x-ratelimit-reset-*` headers with bounded exponential backoff, jitter, and elastic concurrency step-down.

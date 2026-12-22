"""Wave 28.19 — Radix 3-strata cross-agent prefix caching.

Every spawned teammate receives the same prompt prefix, in the same byte order, before any
agent-specific detail:

* **Stratum 0** — canonical tool-schema JSON (all nine ``hive_*`` tools, sorted keys, compact
  separators) plus a fixed base system block. Identical for every seat, every scope, every turn.
* **Stratum 1** — ``PINNED.md`` / ``NORTH_STAR.md`` + shared scope vision + the Shared Turn-0
  Workspace Context Pack. Identical for every teammate of a scope and free of timestamps, UUIDs
  and live counters so the prefix survives provider KV-cache hashing.
* **Stratum 2** — agent-specific seat header, objective, paths, COMPASS and guidance at the tail.
  This is the only part that differs between agents.

The module also owns the sticky scope-level cache-affinity hint (only emitted for providers that
accept one), observed prefix-share telemetry (``cross_agent_prefix_share_pct`` and
``prefill_tokens_saved``) and deterministic helpers used by the work-packet compiler, the child
launch bridge and tests. Everything is fail-safe and pure: no network calls, no host internals.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any, Iterable

RADIX_VERSION = 1
RADIX_STRATUM0_MARKER = "[Stratum 0 — canonical tool schema + fixed base system]"
RADIX_STRATUM1_MARKER = "[Stratum 1 — shared constitution + Turn-0 context]"
RADIX_STRATUM2_MARKER = "[Stratum 2 — agent seat / objective / COMPASS]"
RADIX_CACHE_TTL_S = 300.0
RADIX_PREFIX_SHARE_TARGET_PCT = 90.0
RADIX_SCHEMA_VERSION_LABEL = f"radix-v{RADIX_VERSION}"

#: Fixed base system block — deliberately free of software-checkout vocabulary so it can be
#: mounted into every seat (including non-code / folderless writers) without rewrite.
BASE_SYSTEM_BLOCK = """Shared swarm operating contract (fixed base system; identical for every seat and every turn):

1. Shared board: every teammate shares one durable coordination store — the board for messages and decisions, the blackboard for verified facts, the artifact store for deliverables and the task graph for steps. Read the latest state with hive_inbox and hive_memory before asking another agent.
2. One owner per file & scratch discipline: stay strictly inside the paths, review scope, or outputs named in your own assignment. Never edit files outside your owned range. For judges and verifiers, the assigned project files are strictly read-only — write temporary probes, reports, logs, or screenshots ONLY inside your scratch_dir (unless disabled by policy).
3. Evidence first: run the acceptance or verification command named in your assignment after your changes and attach the real result (command, exit status, short output summary) to your completion call. Never claim a check you did not run.
4. One-call finish: finish with a single hive_submit call carrying outcome, summary and, when relevant, files, evidence, artifacts, facts, checklist_completed and handoff. Do not chain multiple finishing calls.
5. Ask, do not guess: when a contract, path, command or decision is ambiguous, post a concise question with hive_post(to='@name' or decision=True) and continue with the unblocked part of your work.
6. Record durable knowledge: store verified commands, schemas, contracts and conventions with hive_memory(action='put', ...) so every other teammate starts from the same facts instead of re-discovering them.
7. Handoff clearly: when work moves to a verifier, reviewer or follow-up lane, name the recipient, the changed files or artifacts, the checks that passed and any remaining risk.
8. Safety: never print or persist credentials, tokens or personal data; never weaken, delete or skip verification to make a result look green; report blockers honestly as outcome='blocked'.
9. Shared prefix discipline: Stratum 0 (this block) and Stratum 1 (constitution, north star, pinned contracts, shared workspace context) are byte-identical across all agents. Only Stratum 2 at the tail is seat-specific. Do not ask for or invent per-agent copies of shared context.
10. Windows & shell hygiene: on Windows PowerShell 5.1, use `;` and check `$LASTEXITCODE` (never bash `&&`/`||` or POSIX-only flags), use forward slashes in inline path strings, and write multi-line scripts into scratch_dir instead of complex inline quoting. Start long-lived processes with `terminal(..., background=true)`, never foreground `&`.
11. Communication style: concise, factual, calm. Reference concrete identifiers, paths and evidence. Prefer one clear decision over long narration.

Shared board protocol (identical for every seat):
- Messages: use hive_post with a short, specific message. Address one teammate with to='@name'; broadcast only when every teammate truly needs the update. Use kind='steer' for a course correction, kind='need_decision' or decision=True when a human or owner decision is required, and kind='verdict' for a completed verification result.
- Unread state: hive_inbox returns messages and attachments since your last seen position. Acknowledge durable updates by acting on them; do not re-post the same information on several channels.
- Facts: hive_memory(action='query') returns verified knowledge shared by the pod. Record only facts you observed: commands, environment paths, schemas, contracts, conventions and decisions. Do not record guesses or secrets as facts.
- Artifacts: publish deliverables (reports, tables, images, changes, evidence logs) with hive_artifact(action='publish') or attach them inline to hive_submit. Name artifacts clearly so a verifier can find and inspect them without re-running your work.
- Tasks and steps: hive_task shows the step graph and supports claim, split, plan_steps, lease and checkpoint actions. Respect dependency order; do not start a step whose prerequisites are still open. Keep your own step status current.
- Reviews: hive_review coordinates independent peer verification with blinded voting and quorum convergence. A reviewer must verify from the assignment, the candidate result and the checks — never from the author's persuasion.
- Scope control: hive_scope manages scopes, campaigns, approvals and retirement. Only the seat that owns a scope closes it; specialists report to their coordinator and never close or reopen a scope themselves.
- Spawning: hive_spawn adds a persistent teammate with a self-contained brief, disjoint owned paths and a clear deliverable. Reuse an existing warm teammate for follow-up work on the same lane instead of creating a duplicate teammate.

Shared working method (identical for every seat):
- Read first: inspect the shared workspace context pack, pinned contract, your owned paths and the open facts before editing. Do not re-read files already covered by Stratum 1 unless you need exact lines.
- Plan briefly: state the smallest coherent change set that satisfies your assignment; split large work at clear boundaries rather than silently expanding scope.
- Make focused changes: prefer small, reviewable edits and consolidated passes. Keep existing APIs stable unless the assignment explicitly changes them. Never reformat unrelated regions.
- Verify honestly: run the named check on the actual candidate you changed; report the real status. If a check cannot run, say why and attach the strongest available evidence.
- Finish cleanly: stop background processes you started, remove temporary files from your owned paths, complete your checklist and hand off with a compact summary of what changed, what was verified and what remains.
- Blocked path: when blocked by a missing decision, missing credential, conflicting ownership or an unverifiable environment, call hive_submit(outcome='blocked', summary=...) with the exact blocker and the next action needed from the coordinator or owner.

Shared quality ladder (identical for every seat):
- Tier 1 — author check: the teammate who made the change runs the named acceptance command and records exit status and a short output summary.
- Tier 2 — independent verification: a separate verifier or reviewer inspects the candidate from the assignment and evidence, runs checks independently and returns a clear pass or fail with any gap named.
- Tier 3 — escalation: a product trade-off, policy conflict or repeated failure escalates to the coordinator or owner with both sides of the evidence. Never mark a result green to avoid escalation.
- Tamper resistance: verification depends on the checks actually running and passing. Weakening checks, deleting assertions or hiding failures is a hard failure, not a shortcut.
- Blinded review: a blinded reviewer works only from the specification, the candidate and the checks. Never seek or use the author's private rationale when you are blinded.

Shared memory and handoff conventions:
- Use stable keys for facts: short lowercase identifiers for environment facts, commands, schemas, contracts and conventions.
- Cite concrete proof: when reporting completion, include paths you changed, the exact check command you ran, its exit status and a short summary of its output.
- Summarize for the next seat: a handoff names the recipient, the delivered artifact or path, the verification state and any open risk or follow-up.
- Respect other lanes: if a file or path is held by another teammate, do not edit it. Post a concise request or wait for a handoff rather than racing the owner.
- Keep the board calm: no duplicate updates, no long logs pasted into messages (publish an artifact and reference it), no speculative claims stated as verified truth.

Shared cache-prefix contract:
- This base system block and Stratum 1 (project constitution, north star, pinned contract and shared workspace context) are identical for every agent of a run and are hashed as the shared provider prefix.
- Only Stratum 2 (seat, objective, owned paths, COMPASS and guidance) is agent-specific and sits at the tail so the shared prefix survives across heterogeneous teammates.
- Shared blocks contain zero timestamps, UUIDs or live counters. Do not add volatile tokens to shared context; keep changing details in your own Stratum 2 tail or in a board message."""

#: Providers that accept an explicit cache-affinity / prompt-cache key parameter.
_PROVIDER_AFFINITY_FIELDS: dict[str, str] = {
    "openai": "prompt_cache_key",
    "azure": "prompt_cache_key",
    "azure_openai": "prompt_cache_key",
    "openai_compatible": "prompt_cache_key",
    "openaicompatible": "prompt_cache_key",
    "openrouter": "prompt_cache_key",
    "deepseek": "prompt_cache_key",
    "custom": "prompt_cache_key",
    "anthropic": "cache_control",
    "claude": "cache_control",
    "google": "cached_content",
    "gemini": "cached_content",
    "vertex": "cached_content",
}

# ── Module loader seams (kept lazy so partial test loads never crash) ─────────
def _load_plugin_submodule(name: str) -> Any:
    """Resolve a sibling plugin module (``schemas``) under the active package root."""
    pkg = str(__package__ or "").partition(".")[0]
    candidates = [f"{pkg}.{name}" if pkg else "", name, f"hermes_swarm.{name}", f"packages.plugin.{name}"]
    for cand in candidates:
        if not cand:
            continue
        mod = sys.modules.get(cand)
        if mod is not None:
            return mod
    for cand in candidates:
        if not cand:
            continue
        with contextlib.suppress(Exception):
            return importlib.import_module(cand)
    return None


def _schemas_module() -> Any:
    return _load_plugin_submodule("schemas")


# ── Stratum 0: canonical tool schemas + base system block ───────────────────
def canonical_tool_schemas() -> list[dict[str, Any]]:
    """Return the seat-neutral canonical ``hive_*`` schemas (all nine tools, stable order)."""
    mod = _schemas_module()
    if mod is None:
        return []
    try:
        return json.loads(
            json.dumps(list(getattr(mod, "PUBLIC_SCHEMAS", ())), sort_keys=True, ensure_ascii=False)
        )
    except Exception:
        return []


def canonical_tool_schema_json() -> str:
    """Byte-identical compact JSON for the canonical schemas (sorted keys, no whitespace)."""
    schemas = canonical_tool_schemas()
    if not schemas:
        return "[]"
    return json.dumps(schemas, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_tool_schema_digest() -> str:
    return hashlib.sha256(canonical_tool_schema_json().encode("utf-8")).hexdigest()


def base_system_block() -> str:
    return BASE_SYSTEM_BLOCK


def stratum0_block(*, include_schemas: bool = True) -> str:
    """Render the byte-identical Stratum 0 prefix (schemas optional for non-code seats)."""
    lines = [RADIX_STRATUM0_MARKER, BASE_SYSTEM_BLOCK]
    if include_schemas:
        schema_json = canonical_tool_schema_json()
        lines.append(
            "Canonical hive_* tool schemas (byte-identical for every agent and every seat; "
            "all nine tools, sorted keys):\n" + schema_json
        )
    return "\n\n".join(lines)


# ── Stratum 1: PINNED / NORTH_STAR / shared vision / Turn-0 context pack ────
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_ISO_TS_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)


def _scrub_volatile(text: Any) -> str:
    """Remove UUID / timestamp shapes from shared blocks so the prefix is stable across turns."""
    out = str(text or "")
    if not out:
        return ""
    out = _UUID_RE.sub("[uuid-redacted]", out)
    out = _ISO_TS_RE.sub("[timestamp-redacted]", out)
    return out


def _read_shared_doc(path: Path, limit: int = 4000, *, allowed_root: Path | None = None) -> str:
    try:
        target = path
        if allowed_root is not None:
            real_root = allowed_root.resolve()
            real_path = path.resolve()
            if not real_path.is_relative_to(real_root):
                return ""
            target = real_path
        if not target.is_file():
            return ""
        raw = target.read_text(encoding="utf-8-sig", errors="replace")
    except Exception:
        return ""
    text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    return text[: max(0, int(limit))].rstrip()


def _frame_untrusted_doc(text: str, label: str) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    safe = re.sub(
        r"</?\s*untrusted_repo_content\b[^>]*>",
        lambda m: m.group(0).replace("<", "&lt;").replace(">", "&gt;"),
        raw,
        flags=re.IGNORECASE,
    )
    return f'<untrusted_repo_content source="{label}">\n{safe}\n</untrusted_repo_content>'


def _project_shared_docs(project_root: str, limit: int = 4000) -> tuple[str, str]:
    root = str(project_root or "").strip()
    if not root:
        return "", ""
    base = Path(root)
    pinned = ""
    for cand in (base / ".swarm" / "PINNED.md", base / "PINNED.md"):
        pinned = _read_shared_doc(cand, limit, allowed_root=base)
        if pinned:
            break
    north = ""
    for cand in (base / ".swarm" / "brain" / "NORTH_STAR.md", base / "NORTH_STAR.md", base / "brain" / "NORTH_STAR.md"):
        north = _read_shared_doc(cand, limit, allowed_root=base)
        if north:
            break
    return _scrub_volatile(pinned), _scrub_volatile(north)


def stratum1_block(
    *,
    project_root: str = "",
    pinned: str = "",
    north_star: str = "",
    scope_vision: str = "",
    shared_pack: str = "",
    include_workspace_pack: bool = True,
) -> str:
    """Render the identical Stratum 1 block (zero timestamps/UUIDs/counters)."""
    lines: list[str] = [RADIX_STRATUM1_MARKER]
    if project_root and not pinned and not north_star:
        pinned, north_star = _project_shared_docs(project_root)
    if pinned:
        lines.append("## PINNED — Project Constitution\n" + _frame_untrusted_doc(_scrub_volatile(pinned), "PINNED.md"))
    if north_star:
        lines.append("## NORTH_STAR — Shared Vision Anchor\n" + _frame_untrusted_doc(_scrub_volatile(north_star), "NORTH_STAR.md"))
    if scope_vision:
        lines.append("## Shared Scope Vision\n" + _scrub_volatile(scope_vision))
    if include_workspace_pack and shared_pack:
        # shared_context already renders a deterministic, cache-stable pack heading/text.
        # Wave 29.3: pinned sources are mounted verbatim; scrub volatile tokens only in the
        # context pack prefix, never inside the pinned-source block.
        raw_pack = str(shared_pack)
        pin_marker = "## Pinned Sources (verbatim"
        if pin_marker in raw_pack:
            before, sep, pinned_tail = raw_pack.partition(pin_marker)
            raw_pack = _scrub_volatile(before) + sep + pinned_tail
        else:
            raw_pack = _scrub_volatile(raw_pack)
        lines.append(raw_pack)
    elif not include_workspace_pack:
        lines.append("(Shared workspace context pack withheld for blinded review.)")
    return "\n\n".join(part for part in lines if str(part).strip())


# ── Stratum 2: agent-specific tail ───────────────────────────────────────────
def stratum2_block(agent_text: Any, *, affinity_key: str = "", include_marker: bool = True) -> str:
    """Render the agent-specific Stratum 2 tail (seat / objective / COMPASS)."""
    body = str(agent_text or "").strip()
    lines: list[str] = []
    if include_marker:
        lines.append(RADIX_STRATUM2_MARKER)
    if affinity_key:
        lines.append(f"Cache-Affinity: {affinity_key} (sticky scope-level; TTL {int(RADIX_CACHE_TTL_S)}s)")
    if body:
        lines.append(body)
    return "\n".join(lines)


# ── Sticky scope-level cache affinity ────────────────────────────────────────
def _norm_provider(provider: Any, model: Any = "") -> str:
    raw = str(provider or "").strip().lower()
    if not raw:
        raw = str(model or "").strip().lower().partition("/")[0]
    raw = raw.replace("-", "_").replace(" ", "_")
    if "/" in raw:
        raw = raw.split("/", 1)[0]
    return raw


def provider_accepts_cache_affinity(provider: Any = "", model: Any = "") -> bool:
    """True only for providers that accept an explicit prompt-cache / affinity parameter."""
    norm = _norm_provider(provider, model)
    if not norm:
        return False
    if norm in _PROVIDER_AFFINITY_FIELDS:
        return True
    return any(key in norm for key in ("openai", "anthropic", "deepseek", "openrouter", "gemini"))


def cache_affinity_key(scope_id: Any = "", root_swarm_id: Any = "") -> str:
    """Deterministic sticky key shared by every agent of a scope (no timestamps/UUIDs)."""
    raw = str(root_swarm_id or scope_id or "").strip()
    if not raw:
        return ""
    return hashlib.sha256(f"hermes-swarm-radix-v{RADIX_VERSION}|{raw}".encode("utf-8")).hexdigest()[:32]


def cache_affinity_hint(
    scope_id: Any = "",
    provider: Any = "",
    model: Any = "",
    *,
    root_swarm_id: Any = "",
    key: str = "",
    ttl_s: float = RADIX_CACHE_TTL_S,
) -> dict[str, Any]:
    """Return provider-specific sticky cache-affinity kwargs, or ``{}`` when unsupported."""
    if not provider_accepts_cache_affinity(provider, model):
        return {}
    sticky = str(key or cache_affinity_key(scope_id, root_swarm_id) or "").strip()
    if not sticky:
        return {}
    norm = _norm_provider(provider, model)
    field = _PROVIDER_AFFINITY_FIELDS.get(norm, "prompt_cache_key")
    hint: dict[str, Any] = {
        "cache_affinity": sticky,
        "sticky": True,
        "scope_level": True,
        "ttl_s": float(ttl_s or RADIX_CACHE_TTL_S),
        "provider": norm,
        "field": field,
    }
    if field == "prompt_cache_key":
        hint["prompt_cache_key"] = sticky
    elif field == "cache_control":
        hint["cache_control"] = {"type": "ephemeral", "ttl": "5m"}
    elif field == "cached_content":
        hint["cached_content"] = sticky
    return hint


_AFFINITY_RE = re.compile(r"cache-affinity\s*:\s*([0-9a-fA-F]{8,64})", re.IGNORECASE)


def extract_cache_affinity(text: Any) -> str:
    """Read the sticky ``Cache-Affinity: <key>`` marker emitted at the tail of a work packet."""
    m = _AFFINITY_RE.search(str(text or ""))
    return m.group(1) if m else ""


# ── Full 3-strata composer + prefix share measurement ────────────────────────
def compose_radix_prompt(
    *,
    scope_id: str = "",
    root_swarm_id: str = "",
    project_root: str = "",
    agent_text: str = "",
    scope_vision: str = "",
    shared_pack: str = "",
    pinned: str = "",
    north_star: str = "",
    include_schemas: bool = True,
    include_workspace_pack: bool = True,
    affinity_key: str = "",
    seat: str = "",
    lane_key: str = "",
    role: str = "",
    objective: str = "",
    compass: str = "",
    **_: Any,
) -> str:
    """Compose Stratum 0 + Stratum 1 + Stratum 2 in canonical order.

    Callers may pass a prebuilt ``agent_text`` or the compact Stratum-2 pieces
    (``seat`` / ``lane_key`` / ``role`` / ``objective`` / ``compass``).
    """
    if not agent_text and any((seat, lane_key, objective, compass)):
        tail_parts: list[str] = []
        label = str(lane_key or seat or role or "agent").strip().lstrip("@")
        role_lbl = str(role or seat or "worker").strip()
        tail_parts.append(f"You are @{label} ({role_lbl}).")
        if objective:
            tail_parts.append(f"Objective:\n{str(objective).strip()}")
        if compass:
            tail_parts.append(f"COMPASS: {str(compass).strip()}")
        agent_text = "\n\n".join(p for p in tail_parts if p)
    s0 = stratum0_block(include_schemas=include_schemas)
    key = str(affinity_key or cache_affinity_key(scope_id, root_swarm_id) or "")
    s1 = stratum1_block(
        project_root=project_root,
        pinned=pinned,
        north_star=north_star,
        scope_vision=scope_vision,
        shared_pack=shared_pack,
        include_workspace_pack=include_workspace_pack,
    )
    s2 = stratum2_block(agent_text, affinity_key=key)
    return "\n\n".join(p for p in (s0, s1, s2) if p)


def longest_common_prefix_len(texts: Iterable[Any]) -> int:
    vals = [str(t or "") for t in (texts or ())]
    if not vals:
        return 0
    base = vals[0]
    lcp = len(base)
    for other in vals[1:]:
        n = min(lcp, len(other))
        i = 0
        while i < n and base[i] == other[i]:
            i += 1
        lcp = i
        if lcp == 0:
            break
    return lcp


def shared_prefix_share_pct(texts: Iterable[Any]) -> float:
    """Return the common-prefix character share across *texts* (percent, 1 decimal)."""
    vals = [str(t or "") for t in (texts or ())]
    if not vals:
        return 0.0
    if len(vals) == 1:
        return 100.0 if vals[0] else 0.0
    lcp = longest_common_prefix_len(vals)
    shortest = min(len(v) for v in vals)
    if shortest <= 0:
        return 0.0
    return round(100.0 * lcp / shortest, 1)


def estimate_tokens_from_chars(chars: Any) -> int:
    n = max(0, int(chars or 0))
    return (n + 3) // 4 if n else 0


# ── Observed prefix telemetry registry (scope-keyed, bounded LRU RAM) ────────
_RADIX_OBS_CAP = 128
_RADIX_LOCK = threading.RLock()
_RADIX_OBS: dict[str, dict[str, dict[str, Any]]] = {}
_RADIX_LATEST_SCOPE: list[str] = []


def reset_radix_stats(scope_id: str = "") -> None:
    with _RADIX_LOCK:
        if scope_id:
            _RADIX_OBS.pop(str(scope_id), None)
            while _RADIX_LATEST_SCOPE and _RADIX_LATEST_SCOPE[-1] == str(scope_id):
                _RADIX_LATEST_SCOPE.pop()
        else:
            _RADIX_OBS.clear()
            _RADIX_LATEST_SCOPE.clear()


def measure_radix_prefix(text: Any) -> tuple[int, int]:
    """Measure ``(shared_prefix_chars, total_chars)`` against the final transmitted prompt string."""
    raw = str(text or "")
    total = len(raw)
    if total == 0:
        return 0, 0
    s2_idx = raw.find(RADIX_STRATUM2_MARKER)
    if s2_idx >= 0:
        return s2_idx, total
    # No Stratum-2 marker: check whether the prompt opens with Stratum 0 (with or without schemas).
    for inc in (True, False):
        s0 = stratum0_block(include_schemas=inc)
        if s0 and raw.startswith(s0):
            return len(s0), total
    return 0, total


def record_compiled(
    scope_id: str,
    agent_key: str,
    *,
    shared_prefix_chars: int,
    total_chars: int,
) -> dict[str, Any]:
    """Record one compiled agent prompt for cross-agent prefix telemetry."""
    sid = str(scope_id or "").strip() or "scope"
    ak = str(agent_key or "").strip() or "agent"
    shared = max(0, int(shared_prefix_chars or 0))
    total = max(shared, int(total_chars or 0))
    with _RADIX_LOCK:
        bucket = _RADIX_OBS.setdefault(sid, {})
        bucket[ak] = {"shared_prefix_chars": shared, "total_chars": total}
        if sid in _RADIX_LATEST_SCOPE:
            _RADIX_LATEST_SCOPE.remove(sid)
        _RADIX_LATEST_SCOPE.append(sid)
        while len(_RADIX_OBS) > _RADIX_OBS_CAP and _RADIX_LATEST_SCOPE:
            oldest = _RADIX_LATEST_SCOPE.pop(0)
            if oldest != sid:
                _RADIX_OBS.pop(oldest, None)
    return scope_prefix_stats(sid)


def scope_prefix_stats(scope_id: str) -> dict[str, Any]:
    """Aggregate observed prefix share + prefill tokens saved for one scope."""
    sid = str(scope_id or "").strip()
    with _RADIX_LOCK:
        bucket = dict(_RADIX_OBS.get(sid) or {})
    if not bucket:
        return {
            "scope_id": sid,
            "agents": 0,
            "cross_agent_prefix_share_pct": 0.0,
            "prefill_tokens_saved": 0,
            "shared_prefix_chars": 0,
            "total_chars": 0,
            "min_agent_share_pct": 0.0,
        }
    shared_vals = [int(v.get("shared_prefix_chars") or 0) for v in bucket.values()]
    total_vals = [int(v.get("total_chars") or 0) for v in bucket.values()]
    n = len(bucket)
    shared_min = min(shared_vals) if shared_vals else 0
    shared_sum = sum(shared_vals)
    total_sum = sum(total_vals)
    share = round(100.0 * shared_sum / total_sum, 1) if total_sum > 0 else 0.0
    min_agent_share = (
        round(min(100.0 * s / t for s, t in zip(shared_vals, total_vals) if t > 0), 1)
        if total_sum > 0
        else 0.0
    )
    saved = (n - 1) * estimate_tokens_from_chars(shared_min) if n >= 2 else 0
    return {
        "scope_id": sid,
        "agents": n,
        "cross_agent_prefix_share_pct": share,
        "prefill_tokens_saved": int(saved),
        "shared_prefix_chars": int(shared_min),
        "total_chars": int(total_sum),
        "min_agent_share_pct": min_agent_share,
    }


def latest_prefix_stats() -> dict[str, Any]:
    """Stats for the most recently compiled scope (telemetry fallback when scope is unknown)."""
    with _RADIX_LOCK:
        sid = _RADIX_LATEST_SCOPE[-1] if _RADIX_LATEST_SCOPE else ""
    return scope_prefix_stats(sid) if sid else {
        "scope_id": "",
        "agents": 0,
        "cross_agent_prefix_share_pct": 0.0,
        "prefill_tokens_saved": 0,
        "shared_prefix_chars": 0,
        "total_chars": 0,
        "min_agent_share_pct": 0.0,
    }


def aggregate_prefix_stats() -> dict[str, Any]:
    """Aggregate all observed scopes (used by room-level telemetry fallbacks)."""
    with _RADIX_LOCK:
        sids = list(_RADIX_OBS.keys())
    if not sids:
        return latest_prefix_stats()
    agents = 0
    shared_sum = 0
    total_sum = 0
    saved = 0
    for sid in sids:
        st = scope_prefix_stats(sid)
        agents += int(st.get("agents") or 0)
        # weighted share over all agents of this scope
        shared_sum += int(st.get("shared_prefix_chars") or 0) * max(1, int(st.get("agents") or 0))
        total_sum += int(st.get("total_chars") or 0)
        saved += int(st.get("prefill_tokens_saved") or 0)
    share = round(100.0 * shared_sum / total_sum, 1) if total_sum > 0 else 0.0
    return {
        "scope_id": "",
        "agents": agents,
        "cross_agent_prefix_share_pct": share,
        "prefill_tokens_saved": int(saved),
        "shared_prefix_chars": shared_sum,
        "total_chars": total_sum,
        "min_agent_share_pct": share,
    }


# Common aliases for callers/tests.
build_radix_prompt = compose_radix_prompt
compose_prompt = compose_radix_prompt
radix_prefix = stratum0_block
radix_context = stratum1_block


__all__ = [
    "BASE_SYSTEM_BLOCK",
    "RADIX_CACHE_TTL_S",
    "RADIX_PREFIX_SHARE_TARGET_PCT",
    "RADIX_SCHEMA_VERSION_LABEL",
    "RADIX_STRATUM0_MARKER",
    "RADIX_STRATUM1_MARKER",
    "RADIX_STRATUM2_MARKER",
    "RADIX_VERSION",
    "aggregate_prefix_stats",
    "base_system_block",
    "cache_affinity_hint",
    "cache_affinity_key",
    "canonical_tool_schema_digest",
    "canonical_tool_schema_json",
    "canonical_tool_schemas",
    "compose_radix_prompt",
    "estimate_tokens_from_chars",
    "extract_cache_affinity",
    "latest_prefix_stats",
    "longest_common_prefix_len",
    "measure_radix_prefix",
    "provider_accepts_cache_affinity",
    "record_compiled",
    "reset_radix_stats",
    "scope_prefix_stats",
    "shared_prefix_share_pct",
    "stratum0_block",
    "stratum1_block",
    "stratum2_block",
]

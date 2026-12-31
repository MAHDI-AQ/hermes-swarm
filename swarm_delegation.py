"""Official advanced-delegation v1.3.0 interop without registering a competing DelegationProvider."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from hermes_sdk import BackendInfo, Services

# Verified from Hermes agent/delegation_provider.py.
RESERVED_TASK_PARAMETERS: frozenset[str] = frozenset(
    {
        "goal",
        "context",
        "index",
        "output_schema",
        "images",
        "group",
        "role",
        "toolsets",
        "acp_command",
        "acp_args",
        "provider",
        "model",
        "base_url",
        "api_key",
        "api_mode",
    }
)

# Official advanced-delegation v1.3.0 per-task parameter names by selected backend.
# Passing an undeclared key such as "route" or "key" is refused fail-closed by Hermes core.
BACKEND_PARAM_MAP: Mapping[str, str] = {
    "model_map": "option",
    "profile_routes": "profile",
}


@dataclass(frozen=True, slots=True)
class DelegationBackendState:
    """Observed Hermes delegation backend state via services.backends."""

    selected: str = "default"
    available_backends: tuple[BackendInfo, ...] = ()
    advanced_delegation_active: bool = False
    param_key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "selected": self.selected,
            "advanced_delegation_active": self.advanced_delegation_active,
            "param_key": self.param_key,
            "available_backends": [
                {
                    "name": b.name,
                    "label": b.label,
                    "summary": b.summary,
                    "available": b.available,
                    "reason": b.reason,
                    "route_keys": list(b.route_keys),
                }
                for b in self.available_backends
            ],
        }


def _coerce_backend_info(item: Any) -> BackendInfo:
    if isinstance(item, BackendInfo):
        return item
    if isinstance(item, Mapping):
        return BackendInfo(
            name=str(item.get("name") or ""),
            label=str(item.get("label") or item.get("name") or ""),
            summary=str(item.get("summary") or item.get("description") or ""),
            available=bool(item.get("available", True)),
            reason=str(item.get("reason") or ""),
            route_keys=tuple(str(k) for k in (item.get("route_keys") or ())),
        )
    return BackendInfo(name=str(item), label=str(item))


def inspect_delegation_backend(services: Services | None) -> DelegationBackendState:
    """Inspect active delegation backend cleanly via services.backends.list('delegation')."""
    if services is None:
        return DelegationBackendState()

    listed: list[BackendInfo] = []
    selected = "default"

    try:
        raw_list = services.backends.list("delegation")
        if raw_list:
            listed = [_coerce_backend_info(item) for item in raw_list]
    except (ValueError, RuntimeError, AttributeError, TypeError):
        listed = []

    try:
        raw_selected = services.backends.selected("delegation")
        if isinstance(raw_selected, str) and raw_selected.strip():
            selected = raw_selected.strip()
    except (ValueError, RuntimeError, AttributeError, TypeError):
        selected = "default"

    selected_entry = next((b for b in listed if b.name == selected), None)
    backend_available = True if selected_entry is None else selected_entry.available
    param_key = BACKEND_PARAM_MAP.get(selected) if backend_available else None
    active = param_key is not None

    return DelegationBackendState(
        selected=selected,
        available_backends=tuple(listed),
        advanced_delegation_active=active,
        param_key=param_key,
    )


def resolve_role_route(role: str, role_routes: Mapping[str, str]) -> str | None:
    """Look up a configured route/option/profile name for a worker role."""
    clean = (role or "").strip().lower()
    if not clean or not role_routes:
        return None
    if clean in role_routes:
        return role_routes[clean]
    if "default" in role_routes:
        return role_routes["default"]
    return None


def build_delegate_task_payload(
    tasks: Sequence[Mapping[str, Any]],
    *,
    role_routes: Mapping[str, str],
    backend_state: DelegationBackendState,
    strip_routing: bool = False,
) -> dict[str, Any]:
    """Build native Hermes delegate_task payload cleanly respecting active backend schema."""
    allowed_keys = set(RESERVED_TASK_PARAMETERS)
    if not strip_routing and backend_state.param_key is not None:
        allowed_keys.add(backend_state.param_key)

    built_tasks: list[dict[str, Any]] = []
    for raw in tasks:
        goal = str(raw.get("goal") or "").strip()
        if not goal:
            raise ValueError("Every delegated task requires a non-empty 'goal'")
        entry: dict[str, Any] = {"goal": goal}
        if raw.get("context"):
            entry["context"] = str(raw["context"])
        if raw.get("output_schema") is not None:
            entry["output_schema"] = dict(raw["output_schema"])
        if raw.get("images"):
            entry["images"] = list(raw["images"])
        if raw.get("group"):
            entry["group"] = str(raw["group"])

        # Only inject option (model_map) or profile (profile_routes) when that backend is active.
        # Omit completely when standalone (default backend) or during fallback retry.
        if not strip_routing and backend_state.param_key is not None:
            role = str(raw.get("role") or "").strip().lower()
            explicit_route = str(raw.get("route_target") or "").strip()
            target = explicit_route or resolve_role_route(role, role_routes) or ""
            if target:
                entry[backend_state.param_key] = target

        unexpected = sorted(k for k in entry if k not in allowed_keys)
        if unexpected:
            raise ValueError(
                f"delegate_task payload contains undeclared key(s): {', '.join(unexpected)}"
            )
        built_tasks.append(entry)

    return {
        "tasks": built_tasks,
        "backend": backend_state.selected,
        "param_key": backend_state.param_key,
    }


@dataclass(frozen=True, slots=True)
class DelegatedEntryTelemetry:
    """Parsed per-task result or refusal extracted from delegate_task ToolFinished output."""

    task_index: int
    key: str = ""
    status: str = ""
    subagent_id: str = ""
    route_backend: str = ""
    route_label: str = ""
    provider: str = ""
    model: str = ""
    reasoning_effort: str = ""
    service_tier: str = ""
    fallback_activated: bool = False
    refused: bool = False
    error: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_index": self.task_index,
            "key": self.key,
            "status": self.status,
            "subagent_id": self.subagent_id,
            "route_backend": self.route_backend,
            "route_label": self.route_label,
            "provider": self.provider,
            "model": self.model,
            "reasoning_effort": self.reasoning_effort,
            "service_tier": self.service_tier,
            "fallback_activated": self.fallback_activated,
            "refused": self.refused,
            "error": self.error,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": self.cost_usd,
            "duration_ms": self.duration_ms,
        }


@dataclass(frozen=True, slots=True)
class DelegationBatchOutcome:
    """Normalized outcome parsed from any upstream delegate_task JSON result shape."""

    mode: Literal["sync", "background", "all_refused", "rejected", "unknown"]
    entries: tuple[DelegatedEntryTelemetry, ...] = ()
    refused: tuple[DelegatedEntryTelemetry, ...] = ()
    subagent_ids: tuple[str, ...] = ()
    error: str = ""

    @property
    def has_refusals(self) -> bool:
        return bool(self.refused) or self.mode in {"all_refused", "rejected"}

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "entries": [e.to_dict() for e in self.entries],
            "refused": [r.to_dict() for r in self.refused],
            "subagent_ids": list(self.subagent_ids),
            "error": self.error,
        }


def _parse_entry(raw: Mapping[str, Any], default_index: int) -> DelegatedEntryTelemetry:
    route = raw.get("route") if isinstance(raw.get("route"), Mapping) else {}
    tokens = raw.get("tokens") if isinstance(raw.get("tokens"), Mapping) else {}
    duration_s = raw.get("duration_seconds")
    duration_ms = 0
    try:
        if duration_s is not None:
            duration_ms = max(0, int(round(float(duration_s) * 1000.0)))
    except (TypeError, ValueError):
        duration_ms = 0

    try:
        cost = float(raw.get("cost_usd") or 0.0)
    except (TypeError, ValueError):
        cost = 0.0

    try:
        idx = int(raw.get("task_index", default_index))
    except (TypeError, ValueError):
        idx = default_index

    return DelegatedEntryTelemetry(
        task_index=idx,
        key=str(raw.get("key") or ""),
        status=str(raw.get("status") or ("error" if route.get("refused") else "")),
        subagent_id=str(raw.get("subagent_id") or ""),
        route_backend=str(route.get("backend") or ""),
        route_label=str(route.get("label") or ""),
        provider=str(route.get("provider") or raw.get("provider") or ""),
        model=str(route.get("model") or raw.get("model") or ""),
        reasoning_effort=str(route.get("reasoning_effort") or ""),
        service_tier=str(route.get("service_tier") or ""),
        fallback_activated=bool(route.get("fallback_activated", False)),
        refused=bool(route.get("refused", False)),
        error=str(raw.get("error") or ""),
        input_tokens=int(tokens.get("input") or 0),
        output_tokens=int(tokens.get("output") or 0),
        cost_usd=cost,
        duration_ms=duration_ms,
    )


def parse_delegate_tool_result(raw_result: Any) -> DelegationBatchOutcome:
    """Parse all 4 upstream delegate_task response shapes cleanly."""
    payload = raw_result
    if isinstance(raw_result, str):
        try:
            payload = json.loads(raw_result)
        except json.JSONDecodeError:
            return DelegationBatchOutcome(mode="unknown", error=raw_result[:300])

    if not isinstance(payload, Mapping):
        return DelegationBatchOutcome(mode="unknown")

    # Shape 1: Background / detached dispatch with optional partial refused[] array
    if payload.get("status") == "dispatched" or payload.get("mode") == "background":
        refused_list = tuple(
            _parse_entry(item, idx)
            for idx, item in enumerate(payload.get("refused") or ())
            if isinstance(item, Mapping)
        )
        sub_ids = tuple(str(sid) for sid in (payload.get("subagent_ids") or ()) if sid)
        return DelegationBatchOutcome(
            mode="background",
            entries=(),
            refused=refused_list,
            subagent_ids=sub_ids,
        )

    # Shape 2: Admission rejection with refused[]
    if payload.get("status") == "rejected":
        refused_list = tuple(
            _parse_entry(item, idx)
            for idx, item in enumerate(payload.get("refused") or ())
            if isinstance(item, Mapping)
        )
        return DelegationBatchOutcome(
            mode="rejected",
            refused=refused_list,
            error=str(payload.get("error") or payload.get("reason") or "admission rejected"),
        )

    # Shape 3: Synchronous / joined mode with results[] (may mix completed + refused: true)
    if isinstance(payload.get("results"), list):
        parsed = tuple(
            _parse_entry(item, idx)
            for idx, item in enumerate(payload["results"])
            if isinstance(item, Mapping)
        )
        refused_list = tuple(entry for entry in parsed if entry.refused)
        sub_ids = tuple(entry.subagent_id for entry in parsed if entry.subagent_id)
        return DelegationBatchOutcome(
            mode="sync",
            entries=parsed,
            refused=refused_list,
            subagent_ids=sub_ids,
        )

    # Shape 4: All tasks refused (plain tool error)
    if payload.get("error"):
        return DelegationBatchOutcome(
            mode="all_refused",
            error=str(payload["error"]),
        )

    return DelegationBatchOutcome(mode="unknown")


@dataclass(frozen=True, slots=True)
class RefusalResolution:
    """Actionable plan for handling refused delegate_task entries."""

    action: Literal["none", "retry_default_route", "error"]
    refused_indices: tuple[int, ...] = ()
    retry_tasks: tuple[dict[str, Any], ...] = ()
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "refused_indices": list(self.refused_indices),
            "retry_tasks": [dict(t) for t in self.retry_tasks],
            "message": self.message,
        }


def handle_partial_batch_refusals(
    original_tasks: Sequence[Mapping[str, Any]],
    outcome: DelegationBatchOutcome,
    *,
    fallback_to_default_route: bool,
) -> RefusalResolution:
    """Handle partial or full route refusals via default-route retry or actionable error."""
    if not outcome.has_refusals:
        return RefusalResolution(action="none")

    if outcome.refused:
        refused_indices = tuple(entry.task_index for entry in outcome.refused)
        reasons = [
            f"task[{entry.task_index}]: {entry.error or 'route refused'}"
            for entry in outcome.refused
        ]
    else:
        refused_indices = tuple(range(len(original_tasks)))
        reasons = [outcome.error or "all tasks refused by delegation backend"]

    if fallback_to_default_route:
        retry_tasks: list[dict[str, Any]] = []
        for idx in refused_indices:
            if 0 <= idx < len(original_tasks):
                clean = {
                    k: v
                    for k, v in original_tasks[idx].items()
                    if k in RESERVED_TASK_PARAMETERS
                }
                retry_tasks.append(clean)
        return RefusalResolution(
            action="retry_default_route",
            refused_indices=refused_indices,
            retry_tasks=tuple(retry_tasks),
            message=(
                f"Retrying {len(retry_tasks)} refused task(s) on host default delegation route "
                f"(fallback_to_default_route=true). Original refusals: {'; '.join(reasons)}"
            ),
        )

    return RefusalResolution(
        action="error",
        refused_indices=refused_indices,
        retry_tasks=(),
        message=(
            "Delegation route refusal (fallback_to_default_route=false): "
            f"{'; '.join(reasons)}. Verify role_routes matches your active /delegation "
            "backend options/profiles, or set fallback_to_default_route=true."
        ),
    )


def merge_api_received_telemetry(
    worker_record: Mapping[str, Any],
    api_event: Any,
) -> dict[str, Any]:
    """Enrich worker telemetry with model/provider/usage from hooks.model.request.finished (ApiReceived).

    Cost provenance: Hermes hosts price calls via ``UsageCost.amount_usd`` (``None`` when the
    price is unknown or the route is subscription-included); legacy ``total_usd``/``usd`` shapes
    are still accepted. ``cost_usd`` stays 0.0 when the host reports no price — never fabricated.
    """
    updated = dict(worker_record)
    model = getattr(api_event, "response_model", None) or getattr(api_event, "model", None)
    provider = getattr(api_event, "provider", None)
    if model:
        updated["model"] = str(model)
    if provider:
        updated["provider"] = str(provider)

    usage = getattr(api_event, "usage", None)
    if isinstance(usage, Mapping):
        prompt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        cached = int(
            usage.get("cache_read_tokens")
            or usage.get("cached_tokens")
            or usage.get("prompt_tokens_details", {}).get("cached_tokens", 0)
            if isinstance(usage.get("prompt_tokens_details"), Mapping)
            else usage.get("cache_read_tokens") or usage.get("cached_tokens") or 0
        )
        completion = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
        updated["prompt_tokens"] = int(updated.get("prompt_tokens") or 0) + prompt
        updated["cached_tokens"] = int(updated.get("cached_tokens") or 0) + cached
        updated["completion_tokens"] = int(updated.get("completion_tokens") or 0) + completion

    cost = getattr(api_event, "cost", None)
    if cost is not None:
        total_cost = getattr(cost, "amount_usd", None)
        if total_cost is None and isinstance(cost, Mapping):
            total_cost = cost.get("amount_usd")
        if total_cost is None and isinstance(cost, Mapping):
            total_cost = cost.get("total_usd") or cost.get("usd")
        if total_cost is not None:
            try:
                updated["cost_usd"] = round(float(updated.get("cost_usd") or 0.0) + float(total_cost), 6)
            except (TypeError, ValueError):
                pass
    return updated

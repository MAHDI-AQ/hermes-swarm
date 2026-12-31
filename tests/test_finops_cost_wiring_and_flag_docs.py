"""FinOps cost wiring from host ApiReceived UsageCost and documented refusal flags.

Stress friction #11: refused/fallback_activated flags were undocumented and
cost_usd stayed 0.0 despite real usage because the host SDK prices calls via
``UsageCost.amount_usd`` while the telemetry merge only read ``total_usd``/``usd``.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from hermes_swarm import swarm_delegation, swarm_tools

REPO_ROOT = Path(__file__).resolve().parents[1]


def _api_event(cost, usage=None, model: str = "test-model", provider: str = "test-provider"):
    return SimpleNamespace(
        response_model=model,
        provider=provider,
        usage=usage,
        cost=cost,
    )


def test_usage_cost_amount_usd_wired_into_worker_telemetry() -> None:
    """Host-reported UsageCost.amount_usd must flow into merged worker telemetry."""
    event = _api_event(
        cost={"amount_usd": 0.0046, "status": "actual", "label": "~$0.0046"},
        usage={"prompt_tokens": 1200, "cached_tokens": 800, "completion_tokens": 150},
    )
    merged = swarm_delegation.merge_api_received_telemetry({}, event)
    assert merged["cost_usd"] == 0.0046
    assert merged["prompt_tokens"] == 1200
    assert merged["cached_tokens"] == 800
    assert merged["completion_tokens"] == 150


def test_unknown_price_stays_zero_without_fabrication() -> None:
    """When the host reports no price (amount_usd None), cost stays 0.0 — never invented."""
    event = _api_event(cost={"amount_usd": None, "status": "unknown", "label": "n/a"})
    merged = swarm_delegation.merge_api_received_telemetry({}, event)
    assert merged.get("cost_usd", 0.0) == 0.0


def test_legacy_total_usd_key_still_supported() -> None:
    """Additive fallback: legacy total_usd/usd shapes keep working alongside amount_usd."""
    event = _api_event(cost={"total_usd": 0.01})
    merged = swarm_delegation.merge_api_received_telemetry({}, event)
    assert merged["cost_usd"] == 0.01


def test_cost_accumulates_across_api_events() -> None:
    """Per-call prices accumulate across multiple ApiReceived events for one worker."""
    record = {"cost_usd": 0.0046}
    event = _api_event(cost={"amount_usd": 0.0021, "status": "actual", "label": "~$0.0021"})
    merged = swarm_delegation.merge_api_received_telemetry(record, event)
    assert merged["cost_usd"] == 0.0067


def test_skill_documents_refused_and_fallback_flags() -> None:
    """Consumers see refused/fallback_activated in swarm_status workers[]; SKILL.md must document them."""
    text = (REPO_ROOT / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    assert "refused" in text
    assert "fallback_activated" in text


def test_cost_provenance_documented_in_owning_docstrings() -> None:
    """The owning functions must state cost provenance: host UsageCost.amount_usd, 0.0 default."""
    merge_doc = swarm_delegation.merge_api_received_telemetry.__doc__ or ""
    assert "amount_usd" in merge_doc
    status_doc = swarm_tools.swarm_status.__doc__ or ""
    assert "refused" in status_doc and "fallback_activated" in status_doc

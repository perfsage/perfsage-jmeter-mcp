from __future__ import annotations

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics.jtl import Sample
from perfsage_jmeter_mcp.runner import guardrails


def _sample(index: int, *, elapsed: int = 100, code: str = "200") -> Sample:
    return Sample(
        timestamp_ms=1_000 * index,
        elapsed_ms=elapsed,
        label="x",
        response_code=code,
        success=code.startswith("2"),
        thread_count=1,
        latency_ms=elapsed - 10,
        bytes_received=100,
    )


def test_healthy_traffic_never_trips() -> None:
    monitor = guardrails.GuardrailMonitor(guardrails.GuardrailConfig())

    for index in range(100):
        assert monitor.observe(_sample(index)) is None

    assert monitor.tripped is False


def test_rate_rules_wait_for_the_minimum_sample_count() -> None:
    monitor = guardrails.GuardrailMonitor(
        guardrails.GuardrailConfig(minimum_samples=20, window_seconds=600)
    )

    for index in range(10):
        assert monitor.observe(_sample(index, code="500")) is None


def test_error_rate_breach_names_the_observed_value_and_threshold() -> None:
    monitor = guardrails.GuardrailMonitor(
        guardrails.GuardrailConfig(minimum_samples=10, window_seconds=600, gateway_error_streak=999)
    )

    breach = None
    for index in range(40):
        breach = monitor.observe(_sample(index, code="500" if index % 4 == 0 else "200")) or breach

    assert breach is not None
    assert breach.rule == "error_rate"
    assert breach.observed == pytest.approx(0.25, abs=0.05)
    assert "5.0%" in breach.message


def test_p95_ceiling_breach_is_reported() -> None:
    monitor = guardrails.GuardrailMonitor(
        guardrails.GuardrailConfig(minimum_samples=10, window_seconds=600, p95_ceiling_ms=1000)
    )

    breach = None
    for index in range(40):
        breach = monitor.observe(_sample(index, elapsed=9000)) or breach

    assert breach is not None
    assert breach.rule == "p95_ceiling"
    assert breach.threshold == 1000


def test_gateway_error_streak_trips_before_the_minimum_sample_count() -> None:
    monitor = guardrails.GuardrailMonitor(
        guardrails.GuardrailConfig(minimum_samples=1000, gateway_error_streak=3)
    )

    breaches = [monitor.observe(_sample(index, code="503")) for index in range(5)]

    assert any(b is not None and b.rule == "gateway_errors" for b in breaches)


def test_only_the_first_breach_is_reported() -> None:
    monitor = guardrails.GuardrailMonitor(
        guardrails.GuardrailConfig(minimum_samples=1, gateway_error_streak=2)
    )

    results = [monitor.observe(_sample(index, code="503")) for index in range(10)]

    assert sum(1 for result in results if result is not None) == 1
    assert monitor.tripped is True


def test_dangerously_loose_thresholds_require_acknowledgement() -> None:
    with pytest.raises(errors.GuardrailAbort):
        guardrails.GuardrailConfig(error_rate_threshold=0.9).validate()

    with pytest.raises(errors.GuardrailAbort):
        guardrails.GuardrailConfig(p95_ceiling_ms=200_000).validate()


def test_acknowledged_risk_allows_loose_thresholds() -> None:
    guardrails.GuardrailConfig(error_rate_threshold=0.9, acknowledged_risk=True).validate()


def test_config_round_trips_through_a_dict() -> None:
    original = guardrails.GuardrailConfig(error_rate_threshold=0.02, window_seconds=15)

    assert guardrails.GuardrailConfig.from_dict(original.to_dict()) == original

from __future__ import annotations

from pathlib import Path

from perfsage_jmeter_mcp.analytics import bottlenecks, jtl

FIXTURE = Path(__file__).parent / "fixtures" / "sample_results.jtl"


def _metrics(label: str, **overrides: float) -> jtl.Metrics:
    defaults: dict[str, float] = {
        "count": 100,
        "errors": 0,
        "error_rate": 0.0,
        "avg_ms": 100.0,
        "min_ms": 10,
        "max_ms": 300,
        "p50_ms": 100.0,
        "p90_ms": 180.0,
        "p95_ms": 200.0,
        "p99_ms": 280.0,
        "throughput_rps": 50.0,
        "tail_ratio": 2.8,
        "duration_seconds": 60.0,
    }
    defaults.update(overrides)
    return jtl.Metrics(label=label, **defaults)  # type: ignore[arg-type]


def _summary(*labels: jtl.Metrics) -> jtl.ResultSummary:
    return jtl.ResultSummary(
        overall=_metrics("overall"), by_label=labels, start_ms=0, end_ms=60_000, error_codes={}
    )


def test_dominant_unknown_host_emits_connectivity_finding() -> None:
    summary = jtl.ResultSummary(
        overall=_metrics("overall", error_rate=1.0, errors=10, count=10, p95_ms=0.0, p99_ms=0.0),
        by_label=(_metrics("GET /", error_rate=1.0, errors=10, count=10, p95_ms=0.0, p99_ms=0.0),),
        start_ms=0,
        end_ms=1000,
        error_codes={"Non HTTP response code: java.net.UnknownHostException": 10},
    )

    findings = bottlenecks.analyze(summary)
    connectivity = [f for f in findings if f.category == "connectivity"]

    assert connectivity
    assert "UnknownHost" in connectivity[0].message or "DNS" in connectivity[0].message


def test_error_prone_endpoint_is_reported_as_critical() -> None:
    findings = bottlenecks.analyze(_summary(_metrics("POST /pay", error_rate=0.2, errors=20)))

    error_findings = [f for f in findings if f.category == "error_endpoint"]
    assert error_findings and error_findings[0].severity == "critical"
    assert error_findings[0].label == "POST /pay"


def test_slow_endpoint_severity_scales_with_how_slow_it_is() -> None:
    mild = bottlenecks.analyze(
        _summary(_metrics("GET /a", p95_ms=1500.0, p50_ms=1200.0, p99_ms=1800.0))
    )
    severe = bottlenecks.analyze(
        _summary(_metrics("GET /b", p95_ms=6000.0, p50_ms=5000.0, p99_ms=7000.0))
    )

    assert next(f for f in mild if f.category == "slow_endpoint").severity == "medium"
    assert next(f for f in severe if f.category == "slow_endpoint").severity == "high"


def test_tail_latency_finding_states_p50_p95_and_p99() -> None:
    findings = bottlenecks.analyze(
        _summary(_metrics("GET /c", p50_ms=50.0, p95_ms=400.0, p99_ms=900.0, tail_ratio=18.0))
    )

    tail = next(f for f in findings if f.category == "tail_latency")
    assert "p50" in tail.message and "p95" in tail.message and "p99" in tail.message


def test_tail_ratio_ignored_when_p50_is_below_noise_floor() -> None:
    """Sub-10ms p50 makes p99/p50 explode from scheduler noise, not a real bottleneck."""
    findings = bottlenecks.analyze(
        _summary(
            _metrics(
                "GET /health",
                p50_ms=1.0,
                p90_ms=5.0,
                p95_ms=60.0,
                p99_ms=98.0,
                max_ms=120,
                tail_ratio=98.0,
            )
        )
    )

    assert not any(f.category == "tail_latency" for f in findings)


def test_extreme_outliers_are_flagged() -> None:
    findings = bottlenecks.analyze(_summary(_metrics("GET /d", p95_ms=200.0, max_ms=9000)))

    assert any(f.category == "outlier" for f in findings)


def test_a_clean_run_produces_a_single_informational_finding() -> None:
    findings = bottlenecks.analyze(_summary(_metrics("GET /ok")))

    assert len(findings) == 1
    assert findings[0].severity == "info"
    assert "p95" in findings[0].message and "p99" in findings[0].message


def test_findings_are_sorted_most_severe_first() -> None:
    findings = bottlenecks.analyze(
        _summary(
            _metrics("GET /slow", p95_ms=1500.0),
            _metrics("POST /broken", error_rate=0.5, errors=50),
        )
    )

    assert findings[0].severity == "critical"


def test_real_fixture_flags_the_failing_cart_endpoint() -> None:
    findings = bottlenecks.analyze(jtl.summarize(FIXTURE))

    assert any(f.label == "GET /api/cart" and f.category == "error_endpoint" for f in findings)


def test_findings_are_json_serialisable() -> None:
    import json

    assert json.dumps([f.to_dict() for f in bottlenecks.analyze(jtl.summarize(FIXTURE))])


def test_messages_and_evidence_show_rounded_numbers_not_float_noise() -> None:
    findings = bottlenecks.analyze(
        _summary(
            _metrics(
                "GET /",
                p50_ms=2421.0,
                p95_ms=7564.999999999999,
                p99_ms=9599.720000000001,
                max_ms=80_001,
                tail_ratio=3.9652000000000003,
                error_rate=0.0123456,
                errors=1,
            )
        )
    )

    for finding in findings:
        assert "99999" not in finding.message and "00000" not in finding.message, finding.message
    slow = next(f for f in findings if f.category == "slow_endpoint")
    assert "p95=7565.0 ms" in slow.message
    assert slow.evidence["p95_ms"] == 7565.0
    assert slow.evidence["error_rate"] == 0.0123

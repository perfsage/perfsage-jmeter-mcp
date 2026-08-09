from __future__ import annotations

from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics import jtl

FIXTURE = Path(__file__).parent / "fixtures" / "sample_results.jtl"


def test_streams_every_sample_with_typed_fields() -> None:
    samples = list(jtl.iter_samples(FIXTURE))

    assert len(samples) == 10
    assert samples[0].label == "GET /login"
    assert samples[0].elapsed_ms == 100
    assert samples[0].success is True
    assert isinstance(samples[0].timestamp_ms, int)


def test_failed_samples_are_marked_unsuccessful() -> None:
    failures = [s for s in jtl.iter_samples(FIXTURE) if not s.success]

    assert len(failures) == 1
    assert failures[0].response_code == "503"


def test_missing_file_raises_an_analysis_error(tmp_path: Path) -> None:
    with pytest.raises(errors.AnalysisError):
        list(jtl.iter_samples(tmp_path / "absent.jtl"))


def test_header_without_required_columns_raises(tmp_path: Path) -> None:
    broken = tmp_path / "broken.jtl"
    broken.write_text("a,b,c\n1,2,3\n")

    with pytest.raises(errors.AnalysisError) as excinfo:
        list(jtl.iter_samples(broken))

    assert "timeStamp" in str(excinfo.value)


@pytest.mark.parametrize(
    ("fraction", "expected"),
    [(0.5, 5.5), (0.9, 9.1), (0.95, 9.55), (0.99, 9.91), (1.0, 10.0)],
)
def test_percentile_interpolates_between_ranks(fraction: float, expected: float) -> None:
    values = [float(v) for v in range(1, 11)]

    assert jtl.percentile(values, fraction) == pytest.approx(expected)


def test_percentile_of_a_single_value_is_that_value() -> None:
    assert jtl.percentile([42.0], 0.99) == 42.0


def test_overall_metrics_cover_count_errors_and_tail_latency() -> None:
    summary = jtl.summarize(FIXTURE)

    assert summary.overall.count == 10
    assert summary.overall.errors == 1
    assert summary.overall.error_rate == pytest.approx(0.1)
    assert summary.overall.max_ms == 5000
    assert summary.overall.p99_ms > summary.overall.p50_ms
    assert summary.overall.tail_ratio > 1.0


def test_per_label_metrics_are_reported_for_every_label() -> None:
    summary = jtl.summarize(FIXTURE)
    labels = {metrics.label for metrics in summary.by_label}

    assert labels == {"GET /login", "POST /api/auth/login", "GET /api/cart"}
    login = next(m for m in summary.by_label if m.label == "GET /login")
    assert login.count == 4
    assert login.max_ms == 5000


def test_error_codes_are_tallied() -> None:
    summary = jtl.summarize(FIXTURE)

    assert summary.error_codes == {"503": 1}


def test_throughput_uses_the_measured_window() -> None:
    summary = jtl.summarize(FIXTURE)

    assert summary.overall.duration_seconds == pytest.approx(9.0)
    assert summary.overall.throughput_rps == pytest.approx(10 / 9.0)


def test_summary_is_json_serialisable() -> None:
    import json

    assert json.dumps(jtl.summarize(FIXTURE).to_dict())


def test_rolling_window_evicts_samples_outside_the_window() -> None:
    window = jtl.RollingWindow(window_seconds=10)
    for index in range(20):
        window.add(
            jtl.Sample(
                timestamp_ms=1_000 * index,
                elapsed_ms=100,
                label="x",
                response_code="200",
                success=True,
                thread_count=1,
                latency_ms=90,
                bytes_received=10,
            )
        )

    assert window.count == 11


def test_rolling_window_reports_error_rate_and_p95() -> None:
    window = jtl.RollingWindow(window_seconds=60)
    for index in range(10):
        window.add(
            jtl.Sample(
                timestamp_ms=1_000 * index,
                elapsed_ms=100 * (index + 1),
                label="x",
                response_code="200" if index < 8 else "500",
                success=index < 8,
                thread_count=1,
                latency_ms=90,
                bytes_received=10,
            )
        )

    assert window.error_rate == pytest.approx(0.2)
    assert window.p95_ms == pytest.approx(955.0)


def test_rolling_window_counts_consecutive_gateway_errors() -> None:
    window = jtl.RollingWindow(window_seconds=60)
    codes = ["200", "503", "200", "502", "503", "504"]
    for index, code in enumerate(codes):
        window.add(
            jtl.Sample(
                timestamp_ms=1_000 * index,
                elapsed_ms=100,
                label="x",
                response_code=code,
                success=code == "200",
                thread_count=1,
                latency_ms=90,
                bytes_received=10,
            )
        )

    assert window.gateway_error_streak == 3

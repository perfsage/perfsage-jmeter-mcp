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


_HEADER = (
    "timeStamp,elapsed,label,responseCode,responseMessage,threadName,dataType,"
    "success,failureMessage,bytes,sentBytes,grpThreads,allThreads,URL,Latency,"
    "IdleTime,Connect\n"
)


def test_assertion_failure_rows_with_messy_messages_do_not_raise(tmp_path: Path) -> None:
    """Assertion failures must not crash poll/summary with raw ValueError."""
    messy = (
        '1735689600000,100,GET /error,500,"Assertion failure",TG 1-1,text,false,'
        '"Test failed: code expected to equal /\\n\\n****** received  : [[[5]]]00\\n\\n'
        '****** comparison: [[[200]]]  ",1024,256,1,1,http://x/error,90,0,5\n'
    )
    # Unquoted failureMessage commas shift later columns into int fields (beta crash).
    misaligned = (
        "1735689601000,120,GET /error,500,Assertion failure,TG 1-1,text,false,"
        "Test failed,****** received  : [[[5]]]00,comparison text,1,1,"
        "http://x/error,90,0,5\n"
    )
    good = (
        "1735689602000,80,GET /ok,200,OK,TG 1-1,text,true,,100,50,1,1,http://x/ok,70,0,5\n"
    )
    path = tmp_path / "assert_fail.jtl"
    path.write_text(_HEADER + messy + misaligned + good)

    samples = list(jtl.iter_samples(path))

    assert len(samples) >= 1
    assert all(isinstance(s.elapsed_ms, int) for s in samples)
    summary = jtl.summarize(path)
    assert summary.overall.count >= 1


def test_truncated_labels_from_partial_jtl_rows_are_skipped(tmp_path: Path) -> None:
    truncated = (
        "1735689600000,100,GE,200,OK,TG 1-1,text,true,,100,50,1,1,http://x/,90,0,5\n"
    )
    empty_code = (
        "1735689601000,80,POS,,OK,TG 1-1,text,true,,100,50,1,1,http://x/,70,0,5\n"
    )
    good = (
        "1735689602000,80,GET /ok,200,OK,TG 1-1,text,true,,100,50,1,1,http://x/ok,70,0,5\n"
    )
    path = tmp_path / "truncated.jtl"
    path.write_text(_HEADER + truncated + empty_code + good)

    samples = list(jtl.iter_samples(path))

    assert len(samples) == 1
    assert samples[0].label == "GET /ok"


def test_tail_samples_skips_truncated_labels(tmp_path: Path) -> None:
    from perfsage_jmeter_mcp.runner import executor

    truncated = (
        "1735689600000,100,GE,,,TG 1-1,,true,,,,,,,90,0,5\n"
    )
    good = (
        "1735689602000,80,GET /ok,200,OK,TG 1-1,text,true,,100,50,1,1,http://x/ok,70,0,5\n"
    )
    path = tmp_path / "truncated_tail.jtl"
    path.write_text(_HEADER + truncated + good)

    samples, _ = executor.tail_samples(path, 0)

    assert len(samples) == 1
    assert samples[0].label == "GET /ok"


def test_transaction_controller_parent_rows_are_excluded_from_counts(tmp_path: Path) -> None:
    """parent=false TC samples share the child label; analytics must count HTTP only."""
    child = (
        "1735689600000,100,GET /slow,200,OK,TG 1-1,text,true,,145,148,1,1,"
        "http://host/slow,90,0,5\n"
    )
    parent = (
        '1735689600000,100,GET /slow,200,'
        '"Number of samples in transaction : 1, number of failing samples : 0",'
        "TG 1-1,,true,,145,148,1,1,null,90,0,5\n"
    )
    path = tmp_path / "tc_parent.jtl"
    path.write_text(_HEADER + child + parent)

    # Without filtering, both rows parse as samples with the same label.
    raw_rows = path.read_text().strip().splitlines()
    assert len(raw_rows) == 3  # header + child + parent

    samples = list(jtl.iter_samples(path))
    summary = jtl.summarize(path)

    assert len(samples) == 1
    assert summary.overall.count == 1
    assert summary.by_label[0].count == 1


def test_request_samples_copy_drops_transaction_controller_rows(tmp_path: Path) -> None:
    child = (
        "1735689600000,100,GET /slow,200,OK,TG 1-1,text,true,,145,148,1,1,"
        "http://host/slow,90,0,5\n"
    )
    parent = (
        '1735689600000,100,GET /slow,200,'
        '"Number of samples in transaction : 1, number of failing samples : 0",'
        "TG 1-1,,true,,145,148,1,1,null,90,0,5\n"
    )
    source = tmp_path / "results.jtl"
    source.write_text(_HEADER + child + parent + child)

    written = jtl.write_request_samples(source, tmp_path / "out" / "results.jtl")

    assert written == tmp_path / "out" / "results.jtl"
    assert written.read_text() == _HEADER + child + child
    assert jtl.summarize(written).overall.count == jtl.summarize(source).overall.count == 2


def test_request_samples_copy_reports_an_unwritable_destination(tmp_path: Path) -> None:
    source = tmp_path / "results.jtl"
    source.write_text(_HEADER)
    blocked = tmp_path / "blocked"
    blocked.write_text("a file, not a directory")

    with pytest.raises(errors.AnalysisError) as excinfo:
        jtl.write_request_samples(source, blocked / "results.jtl")

    assert "without transaction controller rows" in excinfo.value.attempted
    assert excinfo.value.values["path"] == str(blocked)


def test_real_docker_loadgen_jtl_matches_http_sample_count() -> None:
    docker_jtl = (
        Path(__file__).parents[2]
        / ".beta-test"
        / "perf"
        / "artifacts"
        / "docker-loadgen-run"
        / "results.jtl"
    )
    if not docker_jtl.is_file():
        pytest.skip("beta docker-loadgen JTL not present")

    summary = jtl.summarize(docker_jtl)
    assert summary.overall.count == 375


def test_tail_samples_skips_misaligned_assertion_rows(tmp_path: Path) -> None:
    from perfsage_jmeter_mcp.runner import executor

    misaligned = (
        "1735689601000,120,GET /error,500,Assertion failure,TG 1-1,text,false,"
        "Test failed,****** received  : [[[5]]]00,comparison text,1,1,"
        "http://x/error,90,0,5\n"
    )
    good = (
        "1735689602000,80,GET /ok,200,OK,TG 1-1,text,true,,100,50,1,1,http://x/ok,70,0,5\n"
    )
    path = tmp_path / "assert_fail.jtl"
    path.write_text(_HEADER + misaligned + good)

    samples, _offset = executor.tail_samples(path, 0)

    assert len(samples) == 1
    assert samples[0].label == "GET /ok"

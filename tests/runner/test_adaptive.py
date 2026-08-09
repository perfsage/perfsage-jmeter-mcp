from __future__ import annotations

from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics import jtl
from perfsage_jmeter_mcp.runner import adaptive, executor


def _step(
    step: int,
    threads: int,
    throughput: float,
    p95: float,
    error_rate: float = 0.0,
) -> adaptive.StepResult:
    return adaptive.StepResult(
        step=step,
        threads=threads,
        throughput_rps=throughput,
        p95_ms=p95,
        p99_ms=p95 * 1.4,
        error_rate=error_rate,
        status="completed",
    )


def test_knee_is_the_step_before_throughput_stops_scaling() -> None:
    steps = [
        _step(0, 5, 50.0, 100.0),
        _step(1, 10, 98.0, 120.0),
        _step(2, 15, 145.0, 160.0),
        _step(3, 20, 148.0, 900.0),
    ]

    knee = adaptive.detect_knee(steps, adaptive.DiscoveryConfig())

    assert knee is not None
    assert knee.threads == 15


def test_no_knee_while_throughput_keeps_scaling_linearly() -> None:
    steps = [_step(index, 5 * (index + 1), 50.0 * (index + 1), 100.0) for index in range(5)]

    assert adaptive.detect_knee(steps, adaptive.DiscoveryConfig()) is None


def test_no_knee_when_throughput_plateaus_without_a_latency_rise() -> None:
    steps = [_step(0, 5, 50.0, 100.0), _step(1, 10, 51.0, 105.0), _step(2, 15, 51.5, 108.0)]

    assert adaptive.detect_knee(steps, adaptive.DiscoveryConfig()) is None


def test_fewer_than_three_steps_cannot_establish_a_knee() -> None:
    steps = [_step(0, 5, 50.0, 100.0), _step(1, 10, 50.5, 900.0)]
    assert adaptive.detect_knee(steps, adaptive.DiscoveryConfig()) is None


def test_recommended_profile_is_eighty_percent_of_knee_concurrency() -> None:
    profile = adaptive.recommend_profile(_step(2, 40, 180.0, 600.0), hold_seconds=300)

    assert profile.threads == 32
    assert profile.strategy == "fixed"
    assert profile.duration_seconds == 300


def test_discovery_walks_the_ladder_until_the_knee() -> None:
    throughput = {5: 50.0, 10: 98.0, 15: 145.0, 20: 148.0, 25: 149.0}
    p95 = {5: 100.0, 10: 120.0, 15: 160.0, 20: 900.0, 25: 1500.0}
    observed: list[int] = []

    def step_runner(step: int, threads: int) -> executor.RunResult:
        observed.append(threads)
        return _run_result(threads, throughput[threads], p95[threads])

    outcome = adaptive.discover_workload(
        adaptive.DiscoveryConfig(start_threads=5, step_threads=5, max_threads=25, max_steps=6),
        step_runner,
    )

    assert observed == [5, 10, 15, 20]
    assert outcome.stop_reason == "throughput_plateau"
    assert outcome.knee is not None and outcome.knee.threads == 15
    assert outcome.recommended is not None and outcome.recommended.threads == 12


def test_discovery_stops_when_a_step_is_aborted_by_a_guardrail() -> None:
    def step_runner(step: int, threads: int) -> executor.RunResult:
        if threads >= 10:
            return _run_result(threads, 40.0, 9000.0, status="aborted_by_guardrail")
        return _run_result(threads, 50.0, 100.0)

    config = adaptive.DiscoveryConfig(start_threads=5, step_threads=5)
    outcome = adaptive.discover_workload(config, step_runner)

    assert outcome.stop_reason == "guardrail"
    assert len(outcome.steps) == 2


def test_guardrail_abort_still_detects_knee_from_collected_steps() -> None:
    throughput = {5: 50.0, 10: 98.0, 15: 145.0, 20: 148.0}
    p95 = {5: 100.0, 10: 120.0, 15: 160.0, 20: 900.0}

    def step_runner(step: int, threads: int) -> executor.RunResult:
        status = "aborted_by_guardrail" if threads == 20 else "completed"
        return _run_result(threads, throughput[threads], p95[threads], status=status)

    outcome = adaptive.discover_workload(
        adaptive.DiscoveryConfig(start_threads=5, step_threads=5, max_threads=25, max_steps=6),
        step_runner,
    )

    assert outcome.stop_reason == "guardrail"
    assert outcome.knee is not None and outcome.knee.threads == 15
    assert outcome.recommended is not None and outcome.recommended.threads == 12


def test_discovery_stops_when_error_rate_exceeds_half() -> None:
    def step_runner(step: int, threads: int) -> executor.RunResult:
        if threads >= 10:
            return _run_result(threads, 40.0, 200.0, error_rate=0.51)
        return _run_result(threads, 50.0, 100.0)

    outcome = adaptive.discover_workload(
        adaptive.DiscoveryConfig(start_threads=5, step_threads=5),
        step_runner,
    )

    assert outcome.stop_reason == "error_rate"
    assert len(outcome.steps) == 2
    assert outcome.steps[-1].error_rate == pytest.approx(0.51)
    assert outcome.knee is None
    assert outcome.recommended is None


def test_missing_summary_zeros_step_metrics() -> None:
    def step_runner(step: int, threads: int) -> executor.RunResult:
        if threads >= 10:
            return _run_result(
                threads, 40.0, 9000.0, status="aborted_by_guardrail", include_summary=False
            )
        return _run_result(threads, 50.0, 100.0)

    outcome = adaptive.discover_workload(
        adaptive.DiscoveryConfig(start_threads=5, step_threads=5),
        step_runner,
    )

    aborted = outcome.steps[-1]
    assert outcome.stop_reason == "guardrail"
    assert aborted.status == "aborted_by_guardrail"
    assert aborted.throughput_rps == 0.0
    assert aborted.p95_ms == 0.0
    assert aborted.p99_ms == 0.0
    assert aborted.error_rate == 0.0


def test_discovery_stops_at_the_thread_ceiling() -> None:
    def step_runner(step: int, threads: int) -> executor.RunResult:
        return _run_result(threads, 10.0 * threads, 100.0)

    outcome = adaptive.discover_workload(
        adaptive.DiscoveryConfig(
            start_threads=5, step_threads=5, max_threads=15, max_steps=99
        ),
        step_runner,
    )

    assert [s.threads for s in outcome.steps] == [5, 10, 15]
    assert outcome.stop_reason == "max_threads"


def test_discovery_stops_at_the_step_ceiling() -> None:
    def step_runner(step: int, threads: int) -> executor.RunResult:
        return _run_result(threads, 10.0 * threads, 100.0)

    outcome = adaptive.discover_workload(
        adaptive.DiscoveryConfig(
            start_threads=5, step_threads=5, max_threads=1000, max_steps=3
        ),
        step_runner,
    )

    assert len(outcome.steps) == 3
    assert outcome.stop_reason == "max_steps"


def test_saturation_throughput_is_the_highest_observed() -> None:
    def step_runner(step: int, threads: int) -> executor.RunResult:
        return _run_result(threads, {5: 50.0, 10: 90.0, 15: 80.0}[threads], 100.0)

    outcome = adaptive.discover_workload(
        adaptive.DiscoveryConfig(
            start_threads=5, step_threads=5, max_threads=15, max_steps=9
        ),
        step_runner,
    )

    assert outcome.saturation_throughput_rps == pytest.approx(90.0)


def test_verdict_states_p95_and_p99() -> None:
    outcome = adaptive.DiscoveryOutcome(
        steps=(_step(0, 5, 50.0, 100.0),),
        knee=_step(0, 40, 182.4, 620.0),
        stop_reason="throughput_plateau",
        saturation_throughput_rps=182.4,
        recommended=adaptive.recommend_profile(_step(0, 40, 182.4, 620.0), 300),
        verdict="",
    )

    line = adaptive.verdict_line(outcome)

    assert "p95" in line and "p99" in line
    assert "32" in line


def test_invalid_config_is_rejected() -> None:
    with pytest.raises(errors.ExecutionError):
        adaptive.DiscoveryConfig(step_threads=0).validate()
    with pytest.raises(errors.ExecutionError):
        adaptive.DiscoveryConfig(hold_seconds=10, warmup_seconds=10).validate()


def _run_result(
    threads: int,
    throughput: float,
    p95: float,
    status: str = "completed",
    *,
    error_rate: float = 0.0,
    include_summary: bool = True,
) -> executor.RunResult:
    summary: jtl.ResultSummary | None = None
    if include_summary:
        errors = round(error_rate * 100)
        metrics = jtl.Metrics(
            label="overall",
            count=100,
            errors=errors,
            error_rate=error_rate,
            avg_ms=p95 / 2,
            min_ms=1,
            max_ms=int(p95 * 2),
            p50_ms=p95 / 2,
            p90_ms=p95 * 0.9,
            p95_ms=p95,
            p99_ms=p95 * 1.4,
            throughput_rps=throughput,
            tail_ratio=2.8,
            duration_seconds=60.0,
        )
        summary = jtl.ResultSummary(
            overall=metrics, by_label=(metrics,), start_ms=0, end_ms=60_000, error_codes={}
        )
    return executor.RunResult(
        run_id=f"step-{threads}",
        status=status,
        exit_code=0,
        plan=Path("/tmp/p.jmx"),
        results_path=Path("/tmp/r.jtl"),
        html_report=None,
        summary=summary,
        breach=None,
        execution_mode="native",
        argv=(),
        stdout_tail="",
        stderr_tail="",
        started_at=0.0,
        finished_at=60.0,
    )

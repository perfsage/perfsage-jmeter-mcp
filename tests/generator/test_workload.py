from __future__ import annotations

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile, parse_workload


def test_fixed_profile_holds_threads_for_the_duration() -> None:
    profile = WorkloadProfile.fixed(threads=50, duration_seconds=300)

    assert profile.strategy == "fixed"
    assert profile.threads == 50
    assert profile.duration_seconds == 300
    assert profile.loops == -1


def test_ramp_profile_records_the_ramp_window() -> None:
    profile = WorkloadProfile.ramp(threads=100, ramp_up_seconds=60, duration_seconds=600)

    assert profile.strategy == "ramp"
    assert profile.ramp_up_seconds == 60


def test_non_positive_threads_are_rejected() -> None:
    with pytest.raises(errors.ScriptGenerationError):
        WorkloadProfile.fixed(threads=0, duration_seconds=60).validate()


def test_non_positive_duration_is_rejected() -> None:
    with pytest.raises(errors.ScriptGenerationError):
        WorkloadProfile.fixed(threads=5, duration_seconds=0).validate()


def test_profile_round_trips_through_a_dict() -> None:
    profile = WorkloadProfile.ramp(
        threads=10, ramp_up_seconds=5, duration_seconds=60, think_time_ms=250
    )

    assert WorkloadProfile.from_dict(profile.to_dict()) == profile


def test_burst_profile_records_spike_window() -> None:
    profile = WorkloadProfile.burst(
        threads=20,
        duration_seconds=1200,
        burst_threads=100,
        burst_duration_seconds=300,
        burst_start_seconds=600,
    )

    assert profile.strategy == "burst"
    assert profile.burst_threads == 100
    assert profile.burst_duration_seconds == 300
    assert profile.burst_start_seconds == 600


def test_burst_rejects_spike_not_exceeding_baseline() -> None:
    with pytest.raises(errors.ScriptGenerationError, match="burst_threads"):
        WorkloadProfile.burst(
            threads=50,
            duration_seconds=600,
            burst_threads=50,
            burst_duration_seconds=60,
            burst_start_seconds=0,
        ).validate()


def test_burst_rejects_window_past_duration() -> None:
    with pytest.raises(errors.ScriptGenerationError, match="burst"):
        WorkloadProfile.burst(
            threads=10,
            duration_seconds=100,
            burst_threads=50,
            burst_duration_seconds=60,
            burst_start_seconds=80,
        ).validate()


def test_burst_round_trips_through_a_dict() -> None:
    profile = WorkloadProfile.burst(
        threads=10,
        duration_seconds=600,
        burst_threads=40,
        burst_duration_seconds=120,
        burst_start_seconds=200,
    )

    assert WorkloadProfile.from_dict(profile.to_dict()) == profile


def test_parse_workload_rejects_an_unknown_strategy() -> None:
    with pytest.raises(errors.ScriptGenerationError) as caught:
        parse_workload({"strategy": "spike", "threads": 1, "duration_seconds": 5})

    assert "strategy" in caught.value.failure
    assert caught.value.values == {"strategy": "spike", "allowed": "burst,fixed,ramp,stress"}


def test_profile_alias_with_an_unknown_strategy_is_rejected() -> None:
    with pytest.raises(errors.ScriptGenerationError, match="unknown strategy"):
        parse_workload({"profile": "soak", "threads": 1, "duration_seconds": 5})

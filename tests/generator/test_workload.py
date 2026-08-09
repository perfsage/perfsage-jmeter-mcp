from __future__ import annotations

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile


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

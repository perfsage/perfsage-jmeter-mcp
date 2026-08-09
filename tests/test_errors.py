from __future__ import annotations

import pytest

from perfsage_jmeter_mcp import errors


def test_error_message_states_attempt_failure_and_values() -> None:
    error = errors.ProvisioningError(
        attempted="install Apache JMeter 5.6.3",
        failure="SHA-512 checksum mismatch",
        values={"expected": "abc", "actual": "def"},
    )

    assert str(error) == (
        "install Apache JMeter 5.6.3: SHA-512 checksum mismatch (expected=abc, actual=def)"
    )


def test_error_without_values_omits_the_parenthetical() -> None:
    error = errors.ExecutionError(attempted="run jmeter", failure="binary not found")

    assert str(error) == "run jmeter: binary not found"


def test_error_exposes_structured_fields() -> None:
    error = errors.AnalysisError(
        attempted="parse jtl", failure="empty file", values={"path": "/x.jtl"}
    )

    assert error.attempted == "parse jtl"
    assert error.failure == "empty file"
    assert error.values == {"path": "/x.jtl"}


@pytest.mark.parametrize(
    "error_type",
    [
        errors.PerfSageEnvironmentError,
        errors.ProvisioningError,
        errors.RecordingError,
        errors.CorrelationError,
        errors.ScriptGenerationError,
        errors.ExecutionError,
        errors.GuardrailAbort,
        errors.AnalysisError,
    ],
)
def test_every_error_subclasses_the_base(error_type: type[errors.PerfSageError]) -> None:
    assert issubclass(error_type, errors.PerfSageError)

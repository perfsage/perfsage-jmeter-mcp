from __future__ import annotations


class PerfSageError(Exception):
    """Base exception for all PerfSage errors."""

    def __init__(
        self,
        attempted: str,
        failure: str,
        values: dict[str, object] | None = None,
    ) -> None:
        self.attempted = attempted
        self.failure = failure
        self.values: dict[str, object] = values if values is not None else {}
        if self.values:
            kv = ", ".join(f"{k}={v}" for k, v in self.values.items())
            message = f"{attempted}: {failure} ({kv})"
        else:
            message = f"{attempted}: {failure}"
        super().__init__(message)


class PerfSageEnvironmentError(PerfSageError):
    """Raised when the execution environment is unsuitable."""


class ProvisioningError(PerfSageError):
    """Raised when JMeter or JDK provisioning fails."""


class RecordingError(PerfSageError):
    """Raised when traffic recording fails."""


class CorrelationError(PerfSageError):
    """Raised when correlation of dynamic values fails."""


class ScriptGenerationError(PerfSageError):
    """Raised when JMX script generation fails."""


class ExecutionError(PerfSageError):
    """Raised when a JMeter test execution fails."""


class GuardrailAbort(PerfSageError):
    """Raised when a SLO guardrail threshold is exceeded."""


class AnalysisError(PerfSageError):
    """Raised when JTL result analysis fails."""

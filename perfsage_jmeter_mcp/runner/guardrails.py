from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from perfsage_jmeter_mcp import config, errors
from perfsage_jmeter_mcp.analytics.jtl import RollingWindow, Sample


@dataclass(frozen=True)
class GuardrailConfig:
    error_rate_threshold: float = config.DEFAULT_ERROR_RATE_THRESHOLD
    p95_ceiling_ms: float = config.DEFAULT_P95_CEILING_MS
    gateway_error_streak: int = config.DEFAULT_GATEWAY_ERROR_STREAK
    window_seconds: float = 30.0
    minimum_samples: int = 20
    acknowledged_risk: bool = False

    def validate(self) -> None:
        if self.acknowledged_risk:
            return
        if self.error_rate_threshold > 0.5:
            raise errors.GuardrailAbort(
                attempted="validate guardrail config",
                failure="error_rate_threshold exceeds safe bound without acknowledged risk",
                values={
                    "error_rate_threshold": self.error_rate_threshold,
                    "safe_bound": 0.5,
                    "acknowledged_risk": self.acknowledged_risk,
                },
            )
        if self.p95_ceiling_ms > 120_000:
            raise errors.GuardrailAbort(
                attempted="validate guardrail config",
                failure="p95_ceiling_ms exceeds safe bound without acknowledged risk",
                values={
                    "p95_ceiling_ms": self.p95_ceiling_ms,
                    "safe_bound": 120_000,
                    "acknowledged_risk": self.acknowledged_risk,
                },
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_rate_threshold": self.error_rate_threshold,
            "p95_ceiling_ms": self.p95_ceiling_ms,
            "gateway_error_streak": self.gateway_error_streak,
            "window_seconds": self.window_seconds,
            "minimum_samples": self.minimum_samples,
            "acknowledged_risk": self.acknowledged_risk,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> GuardrailConfig:
        return cls(
            error_rate_threshold=float(
                payload.get("error_rate_threshold", config.DEFAULT_ERROR_RATE_THRESHOLD)
            ),
            p95_ceiling_ms=float(payload.get("p95_ceiling_ms", config.DEFAULT_P95_CEILING_MS)),
            gateway_error_streak=int(
                payload.get("gateway_error_streak", config.DEFAULT_GATEWAY_ERROR_STREAK)
            ),
            window_seconds=float(payload.get("window_seconds", 30.0)),
            minimum_samples=int(payload.get("minimum_samples", 20)),
            acknowledged_risk=bool(payload.get("acknowledged_risk", False)),
        )


@dataclass(frozen=True)
class GuardrailBreach:
    rule: str
    observed: float
    threshold: float
    message: str


class GuardrailMonitor:
    def __init__(self, config: GuardrailConfig) -> None:
        self._config = config
        self._window = RollingWindow(config.window_seconds)
        self._breach: GuardrailBreach | None = None

    @property
    def breach(self) -> GuardrailBreach | None:
        return self._breach

    @property
    def tripped(self) -> bool:
        return self._breach is not None

    def observe(self, sample: Sample) -> GuardrailBreach | None:
        if self._breach is not None:
            return None

        self._window.add(sample)

        streak = self._window.gateway_error_streak
        if streak > self._config.gateway_error_streak:
            return self._trip(
                GuardrailBreach(
                    rule="gateway_errors",
                    observed=float(streak),
                    threshold=float(self._config.gateway_error_streak),
                    message=(
                        f"gateway error streak {streak} exceeds the "
                        f"{self._config.gateway_error_streak} guardrail"
                    ),
                )
            )

        if self._window.count < self._config.minimum_samples:
            return None

        error_rate = self._window.error_rate
        if error_rate > self._config.error_rate_threshold:
            window_label = _format_window_seconds(self._config.window_seconds)
            return self._trip(
                GuardrailBreach(
                    rule="error_rate",
                    observed=error_rate,
                    threshold=self._config.error_rate_threshold,
                    message=(
                        f"error rate {error_rate * 100:.1f}% over the last {window_label} "
                        f"exceeds the {self._config.error_rate_threshold * 100:.1f}% guardrail"
                    ),
                )
            )

        p95_ms = self._window.p95_ms
        if p95_ms > self._config.p95_ceiling_ms:
            window_label = _format_window_seconds(self._config.window_seconds)
            return self._trip(
                GuardrailBreach(
                    rule="p95_ceiling",
                    observed=p95_ms,
                    threshold=self._config.p95_ceiling_ms,
                    message=(
                        f"p95 {p95_ms:.1f}ms over the last {window_label} "
                        f"exceeds the {self._config.p95_ceiling_ms:.1f}ms guardrail"
                    ),
                )
            )

        return None

    def _trip(self, breach: GuardrailBreach) -> GuardrailBreach:
        self._breach = breach
        return breach


def _format_window_seconds(window_seconds: float) -> str:
    if window_seconds == int(window_seconds):
        return f"{int(window_seconds)}s"
    return f"{window_seconds}s"

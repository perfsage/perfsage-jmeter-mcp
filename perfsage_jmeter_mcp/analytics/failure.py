from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from perfsage_jmeter_mcp import errors


@dataclass(frozen=True)
class IntegrationFailure:
    """An optional integration that failed without invalidating the report."""

    attempted: str
    failure: str
    values: dict[str, Any]

    @classmethod
    def from_error(cls, error: errors.PerfSageError) -> IntegrationFailure:
        return cls(attempted=error.attempted, failure=error.failure, values=dict(error.values))

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempted": self.attempted,
            "failure": self.failure,
            "values": dict(self.values),
        }

    def describe(self) -> str:
        """One line in the error format ``attempted: failure (k=v, ...)``."""
        text = f"{self.attempted}: {self.failure}"
        if self.values:
            text += f" ({', '.join(f'{key}={value}' for key, value in self.values.items())})"
        return " ".join(text.split())

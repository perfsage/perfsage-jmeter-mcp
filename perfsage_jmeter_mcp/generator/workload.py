from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from perfsage_jmeter_mcp import errors


@dataclass(frozen=True)
class WorkloadProfile:
    strategy: str
    threads: int
    ramp_up_seconds: int
    duration_seconds: int
    loops: int = -1
    throughput_rpm: float | None = None
    think_time_ms: int = 0

    def validate(self) -> None:
        if self.threads <= 0:
            raise errors.ScriptGenerationError(
                attempted="validate workload profile",
                failure="threads must be positive",
                values={"threads": self.threads},
            )
        if self.duration_seconds <= 0:
            raise errors.ScriptGenerationError(
                attempted="validate workload profile",
                failure="duration_seconds must be positive",
                values={"duration_seconds": self.duration_seconds},
            )

    @classmethod
    def fixed(cls, threads: int, duration_seconds: int, **kw: Any) -> WorkloadProfile:
        return cls(
            strategy="fixed",
            threads=threads,
            ramp_up_seconds=int(kw.pop("ramp_up_seconds", 0)),
            duration_seconds=duration_seconds,
            **kw,
        )

    @classmethod
    def ramp(
        cls,
        threads: int,
        ramp_up_seconds: int,
        duration_seconds: int,
        **kw: Any,
    ) -> WorkloadProfile:
        return cls(
            strategy="ramp",
            threads=threads,
            ramp_up_seconds=ramp_up_seconds,
            duration_seconds=duration_seconds,
            **kw,
        )

    @classmethod
    def stress(
        cls,
        threads: int,
        ramp_up_seconds: int,
        duration_seconds: int,
        **kw: Any,
    ) -> WorkloadProfile:
        return cls(
            strategy="stress",
            threads=threads,
            ramp_up_seconds=ramp_up_seconds,
            duration_seconds=duration_seconds,
            **kw,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "threads": self.threads,
            "ramp_up_seconds": self.ramp_up_seconds,
            "duration_seconds": self.duration_seconds,
            "loops": self.loops,
            "throughput_rpm": self.throughput_rpm,
            "think_time_ms": self.think_time_ms,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> WorkloadProfile:
        return cls(
            strategy=payload["strategy"],
            threads=payload["threads"],
            ramp_up_seconds=payload["ramp_up_seconds"],
            duration_seconds=payload["duration_seconds"],
            loops=payload.get("loops", -1),
            throughput_rpm=payload.get("throughput_rpm"),
            think_time_ms=payload.get("think_time_ms", 0),
        )

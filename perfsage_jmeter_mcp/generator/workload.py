from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from perfsage_jmeter_mcp import errors

STRATEGIES = ("fixed", "ramp", "stress", "burst")


@dataclass(frozen=True)
class WorkloadProfile:
    strategy: str
    threads: int
    ramp_up_seconds: int
    duration_seconds: int
    loops: int = -1
    throughput_rpm: float | None = None
    think_time_ms: int = 0
    burst_threads: int | None = None
    burst_duration_seconds: int | None = None
    burst_start_seconds: int | None = None

    def validate(self) -> None:
        if self.strategy not in STRATEGIES:
            raise errors.ScriptGenerationError(
                attempted="validate workload profile",
                failure="unknown strategy",
                values={"strategy": self.strategy, "allowed": ",".join(sorted(STRATEGIES))},
            )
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
        if self.strategy == "burst":
            self._validate_burst()

    def _validate_burst(self) -> None:
        if self.burst_threads is None or self.burst_duration_seconds is None:
            raise errors.ScriptGenerationError(
                attempted="validate workload profile",
                failure="burst requires burst_threads and burst_duration_seconds",
                values={
                    "burst_threads": self.burst_threads,
                    "burst_duration_seconds": self.burst_duration_seconds,
                },
            )
        start = 0 if self.burst_start_seconds is None else self.burst_start_seconds
        if self.burst_threads <= self.threads:
            raise errors.ScriptGenerationError(
                attempted="validate workload profile",
                failure="burst_threads must exceed baseline threads",
                values={
                    "threads": self.threads,
                    "burst_threads": self.burst_threads,
                },
            )
        if self.burst_duration_seconds <= 0:
            raise errors.ScriptGenerationError(
                attempted="validate workload profile",
                failure="burst_duration_seconds must be positive",
                values={"burst_duration_seconds": self.burst_duration_seconds},
            )
        if start < 0:
            raise errors.ScriptGenerationError(
                attempted="validate workload profile",
                failure="burst_start_seconds must be non-negative",
                values={"burst_start_seconds": start},
            )
        if start + self.burst_duration_seconds > self.duration_seconds:
            raise errors.ScriptGenerationError(
                attempted="validate workload profile",
                failure="burst window exceeds duration_seconds",
                values={
                    "burst_start_seconds": start,
                    "burst_duration_seconds": self.burst_duration_seconds,
                    "duration_seconds": self.duration_seconds,
                },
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

    @classmethod
    def burst(
        cls,
        threads: int,
        duration_seconds: int,
        *,
        burst_threads: int,
        burst_duration_seconds: int,
        burst_start_seconds: int = 0,
        **kw: Any,
    ) -> WorkloadProfile:
        return cls(
            strategy="burst",
            threads=threads,
            ramp_up_seconds=int(kw.pop("ramp_up_seconds", 0)),
            duration_seconds=duration_seconds,
            burst_threads=burst_threads,
            burst_duration_seconds=burst_duration_seconds,
            burst_start_seconds=burst_start_seconds,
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
            "burst_threads": self.burst_threads,
            "burst_duration_seconds": self.burst_duration_seconds,
            "burst_start_seconds": self.burst_start_seconds,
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
            burst_threads=payload.get("burst_threads"),
            burst_duration_seconds=payload.get("burst_duration_seconds"),
            burst_start_seconds=payload.get("burst_start_seconds"),
        )


_ALIASES = {
    "profile": "strategy",
    "ramp_seconds": "ramp_up_seconds",
    "duration": "duration_seconds",
}
_KEYS = frozenset(
    {
        "strategy",
        "threads",
        "ramp_up_seconds",
        "duration_seconds",
        "loops",
        "throughput_rpm",
        "think_time_ms",
        "burst_threads",
        "burst_duration_seconds",
        "burst_start_seconds",
        *_ALIASES,
    }
)


def parse_workload(payload: dict[str, Any]) -> WorkloadProfile:
    """Parse a workload dict with aliases; reject unknown keys."""
    unknown = sorted(set(payload) - _KEYS)
    if unknown:
        raise errors.ScriptGenerationError(
            attempted="parse workload profile",
            failure="unknown keys",
            values={
                "unknown": ",".join(unknown),
                "allowed": ",".join(sorted(_KEYS)),
            },
        )
    data = dict(payload)
    for alias, canonical in _ALIASES.items():
        if alias not in data:
            continue
        if canonical in data and data[canonical] != data[alias]:
            raise errors.ScriptGenerationError(
                attempted="parse workload profile",
                failure="conflicting alias and canonical key",
                values={"alias": alias, "canonical": canonical},
            )
        data[canonical] = data.pop(alias)
    missing = [key for key in ("threads", "duration_seconds") if key not in data]
    if missing:
        raise errors.ScriptGenerationError(
            attempted="parse workload profile",
            failure="missing required keys",
            values={"missing": ",".join(missing)},
        )
    profile = WorkloadProfile.from_dict(
        {
            "strategy": data.get("strategy", "fixed"),
            "threads": int(data["threads"]),
            "ramp_up_seconds": int(data.get("ramp_up_seconds", 0)),
            "duration_seconds": int(data["duration_seconds"]),
            "loops": int(data.get("loops", -1)),
            "throughput_rpm": data.get("throughput_rpm"),
            "think_time_ms": int(data.get("think_time_ms", 0)),
            "burst_threads": (
                None if data.get("burst_threads") is None else int(data["burst_threads"])
            ),
            "burst_duration_seconds": (
                None
                if data.get("burst_duration_seconds") is None
                else int(data["burst_duration_seconds"])
            ),
            "burst_start_seconds": (
                None
                if data.get("burst_start_seconds") is None
                else int(data["burst_start_seconds"])
            ),
        }
    )
    profile.validate()
    return profile

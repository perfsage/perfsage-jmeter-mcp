from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile
from perfsage_jmeter_mcp.runner.executor import RunResult

StepRunner = Callable[[int, int], RunResult]


@dataclass(frozen=True)
class DiscoveryConfig:
    start_threads: int = 5
    step_threads: int = 5
    max_threads: int = 200
    max_steps: int = 12
    hold_seconds: int = 60
    warmup_seconds: int = 15
    throughput_gain_floor: float = 0.05
    latency_multiplier: float = 1.5

    def validate(self) -> None:
        if self.step_threads <= 0:
            raise errors.ExecutionError(
                attempted="validate discovery config",
                failure="step_threads must be positive",
                values={"step_threads": self.step_threads},
            )
        if self.max_steps <= 1:
            raise errors.ExecutionError(
                attempted="validate discovery config",
                failure="max_steps must be greater than 1",
                values={"max_steps": self.max_steps},
            )
        if self.hold_seconds <= self.warmup_seconds:
            raise errors.ExecutionError(
                attempted="validate discovery config",
                failure="hold_seconds must exceed warmup_seconds",
                values={
                    "hold_seconds": self.hold_seconds,
                    "warmup_seconds": self.warmup_seconds,
                },
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_threads": self.start_threads,
            "step_threads": self.step_threads,
            "max_threads": self.max_threads,
            "max_steps": self.max_steps,
            "hold_seconds": self.hold_seconds,
            "warmup_seconds": self.warmup_seconds,
            "throughput_gain_floor": self.throughput_gain_floor,
            "latency_multiplier": self.latency_multiplier,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> DiscoveryConfig:
        return cls(
            start_threads=int(payload.get("start_threads", 5)),
            step_threads=int(payload.get("step_threads", 5)),
            max_threads=int(payload.get("max_threads", 200)),
            max_steps=int(payload.get("max_steps", 12)),
            hold_seconds=int(payload.get("hold_seconds", 60)),
            warmup_seconds=int(payload.get("warmup_seconds", 15)),
            throughput_gain_floor=float(payload.get("throughput_gain_floor", 0.05)),
            latency_multiplier=float(payload.get("latency_multiplier", 1.5)),
        )


@dataclass(frozen=True)
class StepResult:
    step: int
    threads: int
    throughput_rps: float
    p95_ms: float
    p99_ms: float
    error_rate: float
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "threads": self.threads,
            "throughput_rps": self.throughput_rps,
            "p95_ms": self.p95_ms,
            "p99_ms": self.p99_ms,
            "error_rate": self.error_rate,
            "status": self.status,
        }


@dataclass(frozen=True)
class DiscoveryOutcome:
    steps: tuple[StepResult, ...]
    knee: StepResult | None
    stop_reason: str
    saturation_throughput_rps: float
    recommended: WorkloadProfile | None
    verdict: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "steps": [step.to_dict() for step in self.steps],
            "knee": self.knee.to_dict() if self.knee is not None else None,
            "stop_reason": self.stop_reason,
            "saturation_throughput_rps": self.saturation_throughput_rps,
            "recommended": self.recommended.to_dict() if self.recommended is not None else None,
            "verdict": self.verdict,
        }


def detect_knee(steps: Sequence[StepResult], config: DiscoveryConfig) -> StepResult | None:
    if len(steps) < 3:
        return None
    baseline_p95 = steps[0].p95_ms
    latency_ceiling = config.latency_multiplier * baseline_p95
    for index in range(1, len(steps)):
        previous = steps[index - 1]
        current = steps[index]
        if previous.throughput_rps <= 0.0:
            gain = float("inf") if current.throughput_rps > 0.0 else 0.0
        else:
            gain = (current.throughput_rps - previous.throughput_rps) / previous.throughput_rps
        if gain < config.throughput_gain_floor and current.p95_ms > latency_ceiling:
            return previous
    return None


def recommend_profile(knee: StepResult, hold_seconds: int) -> WorkloadProfile:
    return WorkloadProfile.fixed(
        threads=max(1, int(knee.threads * 0.8)),
        duration_seconds=hold_seconds,
    )


def verdict_line(outcome: DiscoveryOutcome) -> str:
    if outcome.knee is not None:
        knee = outcome.knee
        recommended_threads = (
            outcome.recommended.threads
            if outcome.recommended is not None
            else max(1, int(knee.threads * 0.8))
        )
        return (
            f"Saturation at {knee.threads} threads: {knee.throughput_rps} req/s "
            f"with p95 {knee.p95_ms} ms and p99 {knee.p99_ms} ms; "
            f"recommended sustained load is {recommended_threads} threads."
        )
    reference = outcome.steps[-1] if outcome.steps else None
    if reference is None:
        return "No discovery steps completed; no p95 or p99 available."
    return (
        f"No saturation knee found; peak throughput {outcome.saturation_throughput_rps} req/s "
        f"with p95 {reference.p95_ms} ms and p99 {reference.p99_ms} ms "
        f"(stop_reason={outcome.stop_reason})."
    )


def _step_from_run(step_index: int, threads: int, run: RunResult) -> StepResult:
    if run.summary is None:
        return StepResult(
            step=step_index,
            threads=threads,
            throughput_rps=0.0,
            p95_ms=0.0,
            p99_ms=0.0,
            error_rate=0.0,
            status=run.status,
        )
    overall = run.summary.overall
    return StepResult(
        step=step_index,
        threads=threads,
        throughput_rps=overall.throughput_rps,
        p95_ms=overall.p95_ms,
        p99_ms=overall.p99_ms,
        error_rate=overall.error_rate,
        status=run.status,
    )


def _build_outcome(
    steps: list[StepResult],
    knee: StepResult | None,
    stop_reason: str,
    config: DiscoveryConfig,
) -> DiscoveryOutcome:
    saturation = max((step.throughput_rps for step in steps), default=0.0)
    recommended = recommend_profile(knee, config.hold_seconds) if knee is not None else None
    partial = DiscoveryOutcome(
        steps=tuple(steps),
        knee=knee,
        stop_reason=stop_reason,
        saturation_throughput_rps=saturation,
        recommended=recommended,
        verdict="",
    )
    return DiscoveryOutcome(
        steps=partial.steps,
        knee=partial.knee,
        stop_reason=partial.stop_reason,
        saturation_throughput_rps=partial.saturation_throughput_rps,
        recommended=partial.recommended,
        verdict=verdict_line(partial),
    )


def discover_workload(config: DiscoveryConfig, step_runner: StepRunner) -> DiscoveryOutcome:
    config.validate()
    steps: list[StepResult] = []
    for step_index in range(config.max_steps):
        threads = min(config.start_threads + step_index * config.step_threads, config.max_threads)
        run = step_runner(step_index, threads)
        step = _step_from_run(step_index, threads, run)
        steps.append(step)

        if run.status == "aborted_by_guardrail":
            knee = detect_knee(steps, config)
            return _build_outcome(steps, knee=knee, stop_reason="guardrail", config=config)

        if step.error_rate > 0.5:
            return _build_outcome(steps, knee=None, stop_reason="error_rate", config=config)

        knee = detect_knee(steps, config)
        if knee is not None:
            return _build_outcome(steps, knee=knee, stop_reason="throughput_plateau", config=config)

        if threads >= config.max_threads:
            return _build_outcome(steps, knee=None, stop_reason="max_threads", config=config)

    return _build_outcome(steps, knee=None, stop_reason="max_steps", config=config)

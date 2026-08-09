from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics.bottlenecks import is_unknown_host_dominant
from perfsage_jmeter_mcp.analytics.jtl import Metrics, ResultSummary

_KNOWN_METRICS = frozenset({"p95", "p99", "error_rate", "throughput", "avg"})
_LE_METRICS = frozenset({"p95", "p99", "error_rate", "avg"})
_LATENCY_METRICS = frozenset({"p95", "p99", "avg"})
_METRIC_ATTR = {
    "p95": "p95_ms",
    "p99": "p99_ms",
    "avg": "avg_ms",
    "error_rate": "error_rate",
    "throughput": "throughput_rps",
}


@dataclass(frozen=True)
class SLODefinition:
    scope: str
    metric: str
    comparator: str
    threshold: float


@dataclass(frozen=True)
class SLOResult:
    definition: SLODefinition
    observed: float
    passed: bool
    message: str


@dataclass(frozen=True)
class SLOVerdict:
    results: tuple[SLOResult, ...]
    passed: bool
    compliance_pct: float
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "results": [
                {
                    "definition": {
                        "scope": result.definition.scope,
                        "metric": result.definition.metric,
                        "comparator": result.definition.comparator,
                        "threshold": result.definition.threshold,
                    },
                    "observed": result.observed,
                    "passed": result.passed,
                    "message": result.message,
                }
                for result in self.results
            ],
            "passed": self.passed,
            "compliance_pct": self.compliance_pct,
            "summary": self.summary,
        }


def _comparator_for(metric: str) -> str:
    if metric == "throughput":
        return ">="
    if metric in _LE_METRICS:
        return "<="
    raise errors.AnalysisError(
        attempted="parse SLO properties",
        failure="unknown metric",
        values={"metric": metric},
    )


def parse_slo_properties(text: str) -> tuple[SLODefinition, ...]:
    definitions: list[SLODefinition] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise errors.AnalysisError(
                attempted="parse SLO properties",
                failure="malformed line missing '='",
                values={"line": raw_line},
            )
        key, _, value = line.partition("=")
        key = key.strip()
        threshold = float(value.strip())

        if key.startswith("slo.global."):
            metric = key[len("slo.global.") :]
            scope = "global"
        elif key.startswith("slo.label."):
            remainder = key[len("slo.label.") :]
            scope, sep, metric = remainder.rpartition(".")
            if not sep or not scope:
                raise errors.AnalysisError(
                    attempted="parse SLO properties",
                    failure="malformed label SLO key",
                    values={"key": key},
                )
        else:
            raise errors.AnalysisError(
                attempted="parse SLO properties",
                failure="unknown SLO key prefix",
                values={"key": key},
            )

        if metric not in _KNOWN_METRICS:
            raise errors.AnalysisError(
                attempted="parse SLO properties",
                failure="unknown metric",
                values={"key": key, "metric": metric},
            )

        definitions.append(
            SLODefinition(
                scope=scope,
                metric=metric,
                comparator=_comparator_for(metric),
                threshold=threshold,
            )
        )
    return tuple(definitions)


def load_slo_properties(path: Path) -> tuple[SLODefinition, ...]:
    return parse_slo_properties(path.read_text(encoding="utf-8"))


def _metrics_for_scope(summary: ResultSummary, scope: str) -> Metrics | None:
    if scope == "global":
        return summary.overall
    for metrics in summary.by_label:
        if metrics.label == scope:
            return metrics
    return None


def _observe(metrics: Metrics, metric: str) -> float:
    return float(getattr(metrics, _METRIC_ATTR[metric]))


def _passes(observed: float, comparator: str, threshold: float) -> bool:
    if comparator == "<=":
        return observed <= threshold
    if comparator == ">=":
        return observed >= threshold
    raise errors.AnalysisError(
        attempted="evaluate SLO",
        failure="unknown comparator",
        values={"comparator": comparator},
    )


def _result_message(
    definition: SLODefinition,
    *,
    observed: float | None,
    passed: bool,
    absent: bool = False,
) -> str:
    if absent:
        return (
            f"Sampler '{definition.scope}' never ran; cannot evaluate "
            f"{definition.metric} {definition.comparator} {definition.threshold}"
        )
    assert observed is not None
    status = "passed" if passed else "failed"
    return (
        f"{definition.scope} {definition.metric}={observed} "
        f"{definition.comparator} {definition.threshold} ({status})"
    )


def evaluate(summary: ResultSummary, definitions: Sequence[SLODefinition]) -> SLOVerdict:
    if not definitions:
        return SLOVerdict(
            results=(),
            passed=True,
            compliance_pct=100.0,
            summary="No SLOs were defined.",
        )

    skip_latency = is_unknown_host_dominant(summary)
    results: list[SLOResult] = []
    for definition in definitions:
        metrics = _metrics_for_scope(summary, definition.scope)
        if metrics is None:
            results.append(
                SLOResult(
                    definition=definition,
                    observed=0.0,
                    passed=False,
                    message=_result_message(definition, observed=None, passed=False, absent=True),
                )
            )
            continue

        if skip_latency and definition.metric in _LATENCY_METRICS:
            results.append(
                SLOResult(
                    definition=definition,
                    observed=_observe(metrics, definition.metric),
                    passed=True,
                    message=(
                        f"{definition.scope} {definition.metric} skipped due to dominant "
                        "DNS/UnknownHost connectivity failures"
                    ),
                )
            )
            continue

        observed = _observe(metrics, definition.metric)
        passed = _passes(observed, definition.comparator, definition.threshold)
        results.append(
            SLOResult(
                definition=definition,
                observed=observed,
                passed=passed,
                message=_result_message(definition, observed=observed, passed=passed),
            )
        )

    passed_count = sum(1 for result in results if result.passed)
    compliance_pct = round(passed_count / len(results) * 100.0, 1)
    all_passed = passed_count == len(results)
    summary_text = (
        f"SLO compliance {compliance_pct}% ({passed_count}/{len(results)} passed)"
        if all_passed
        else f"SLO gate failed: compliance {compliance_pct}% ({passed_count}/{len(results)} passed)"
    )
    return SLOVerdict(
        results=tuple(results),
        passed=all_passed,
        compliance_pct=compliance_pct,
        summary=summary_text,
    )

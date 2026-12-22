from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from perfsage_jmeter_mcp.analytics.jtl import Metrics, ResultSummary

_SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "info": 3}
# Below this p50, p99/p50 is dominated by timer granularity / scheduler noise.
_TAIL_RATIO_P50_FLOOR_MS = 10.0


@dataclass(frozen=True)
class Finding:
    severity: str
    category: str
    label: str
    message: str
    evidence: dict[str, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "category": self.category,
            "label": self.label,
            "message": self.message,
            "evidence": dict(self.evidence),
        }


def _shown(metrics: Metrics) -> Metrics:
    """The metrics as reported: interpolated percentiles carry float noise (7564.999999999999)."""
    return replace(
        metrics,
        error_rate=round(metrics.error_rate, 4),
        p50_ms=round(metrics.p50_ms, 2),
        p95_ms=round(metrics.p95_ms, 2),
        p99_ms=round(metrics.p99_ms, 2),
        tail_ratio=round(metrics.tail_ratio, 2),
        throughput_rps=round(metrics.throughput_rps, 2),
    )


def _evidence(metrics: Metrics, **extra: float) -> dict[str, float]:
    metrics = _shown(metrics)
    payload = {
        "p50_ms": metrics.p50_ms,
        "p95_ms": metrics.p95_ms,
        "p99_ms": metrics.p99_ms,
        "error_rate": metrics.error_rate,
        "max_ms": float(metrics.max_ms),
        "tail_ratio": metrics.tail_ratio,
        "throughput_rps": metrics.throughput_rps,
    }
    payload.update(extra)
    return payload


def _unknown_host_count(summary: ResultSummary) -> int:
    return sum(
        count
        for code, count in summary.error_codes.items()
        if "UnknownHost" in code
    )


def is_unknown_host_dominant(summary: ResultSummary) -> bool:
    if summary.overall.count <= 0:
        return False
    return _unknown_host_count(summary) / summary.overall.count >= 0.5


def analyze(
    summary: ResultSummary,
    *,
    slow_p95_ms: float = 1000.0,
    error_rate_threshold: float = 0.01,
    tail_ratio_threshold: float = 4.0,
) -> tuple[Finding, ...]:
    findings: list[Finding] = []

    if is_unknown_host_dominant(summary):
        unknown = _unknown_host_count(summary)
        findings.append(
            Finding(
                severity="critical",
                category="connectivity",
                label=summary.overall.label,
                message=(
                    f"Dominant DNS/UnknownHost failures "
                    f"({unknown}/{summary.overall.count} samples); "
                    "check hostname, VPN/DNS, and that the target is reachable "
                    "before trusting latency"
                ),
                evidence=_evidence(summary.overall, unknown_host_samples=float(unknown)),
            )
        )

    for metrics in summary.by_label:
        findings.extend(
            _findings_for_label(
                metrics,
                slow_p95_ms=slow_p95_ms,
                error_rate_threshold=error_rate_threshold,
                tail_ratio_threshold=tail_ratio_threshold,
            )
        )

    if not findings:
        overall = _shown(summary.overall)
        findings.append(
            Finding(
                severity="info",
                category="slow_endpoint",
                label=overall.label,
                message=(
                    f"No bottlenecks detected; overall p95={overall.p95_ms} ms, "
                    f"p99={overall.p99_ms} ms"
                ),
                evidence=_evidence(overall),
            )
        )

    findings.sort(
        key=lambda finding: (
            _SEVERITY_ORDER.get(finding.severity, 99),
            -finding.evidence.get("p95_ms", 0.0),
        )
    )
    return tuple(findings)


def _findings_for_label(
    metrics: Metrics,
    *,
    slow_p95_ms: float,
    error_rate_threshold: float,
    tail_ratio_threshold: float,
) -> list[Finding]:
    findings: list[Finding] = []
    shown = _shown(metrics)

    if metrics.error_rate > error_rate_threshold:
        severity = "critical" if metrics.error_rate > 0.05 else "high"
        findings.append(
            Finding(
                severity=severity,
                category="error_endpoint",
                label=metrics.label,
                message=(
                    f"{metrics.label} error_rate={shown.error_rate} "
                    f"exceeds threshold {error_rate_threshold}"
                ),
                evidence=_evidence(metrics),
            )
        )

    if metrics.p95_ms > slow_p95_ms:
        severity = "high" if metrics.p95_ms > 3.0 * slow_p95_ms else "medium"
        findings.append(
            Finding(
                severity=severity,
                category="slow_endpoint",
                label=metrics.label,
                message=(
                    f"{metrics.label} p95={shown.p95_ms} ms "
                    f"(p99={shown.p99_ms} ms) exceeds slow threshold {slow_p95_ms} ms"
                ),
                evidence=_evidence(metrics),
            )
        )

    if (
        metrics.p50_ms >= _TAIL_RATIO_P50_FLOOR_MS
        and metrics.tail_ratio > tail_ratio_threshold
    ):
        findings.append(
            Finding(
                severity="high",
                category="tail_latency",
                label=metrics.label,
                message=(
                    f"{metrics.label} tail_ratio={shown.tail_ratio} "
                    f"(p50={shown.p50_ms}, p95={shown.p95_ms}, p99={shown.p99_ms})"
                ),
                evidence=_evidence(metrics),
            )
        )

    if metrics.p95_ms > 0 and metrics.max_ms > 10 * metrics.p95_ms:
        findings.append(
            Finding(
                severity="medium",
                category="outlier",
                label=metrics.label,
                message=(
                    f"{metrics.label} max={metrics.max_ms} ms is an outlier "
                    f"versus p95={shown.p95_ms} ms (p99={shown.p99_ms} ms)"
                ),
                evidence=_evidence(metrics),
            )
        )

    return findings

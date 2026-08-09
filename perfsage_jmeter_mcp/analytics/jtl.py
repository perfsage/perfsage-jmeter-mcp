from __future__ import annotations

import csv
import math
from collections import deque
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from perfsage_jmeter_mcp import errors

_REQUIRED_COLUMNS = ("timeStamp", "elapsed", "label", "success")
_GATEWAY_CODES = frozenset({"502", "503", "504"})


@dataclass(frozen=True)
class Sample:
    timestamp_ms: int
    elapsed_ms: int
    label: str
    response_code: str
    success: bool
    thread_count: int
    latency_ms: int
    bytes_received: int


@dataclass(frozen=True)
class Metrics:
    label: str
    count: int
    errors: int
    error_rate: float
    avg_ms: float
    min_ms: int
    max_ms: int
    p50_ms: float
    p90_ms: float
    p95_ms: float
    p99_ms: float
    throughput_rps: float
    tail_ratio: float
    duration_seconds: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "count": self.count,
            "errors": self.errors,
            "error_rate": self.error_rate,
            "avg_ms": self.avg_ms,
            "min_ms": self.min_ms,
            "max_ms": self.max_ms,
            "p50_ms": self.p50_ms,
            "p90_ms": self.p90_ms,
            "p95_ms": self.p95_ms,
            "p99_ms": self.p99_ms,
            "throughput_rps": self.throughput_rps,
            "tail_ratio": self.tail_ratio,
            "duration_seconds": self.duration_seconds,
        }


@dataclass(frozen=True)
class ResultSummary:
    overall: Metrics
    by_label: tuple[Metrics, ...]
    start_ms: int
    end_ms: int
    error_codes: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "overall": self.overall.to_dict(),
            "by_label": [metrics.to_dict() for metrics in self.by_label],
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "error_codes": dict(self.error_codes),
        }


def percentile(sorted_values: Sequence[float], fraction: float) -> float:
    if not sorted_values:
        raise errors.AnalysisError(
            attempted="compute percentile",
            failure="empty value sequence",
        )
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    rank = fraction * (len(sorted_values) - 1)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return float(sorted_values[lower])
    weight = rank - lower
    low_value = float(sorted_values[lower])
    high_value = float(sorted_values[upper])
    return low_value + weight * (high_value - low_value)


def iter_samples(path: Path) -> Iterator[Sample]:
    if not path.is_file():
        raise errors.AnalysisError(
            attempted="read JTL samples",
            failure="file not found",
            values={"path": str(path)},
        )
    if path.stat().st_size == 0:
        raise errors.AnalysisError(
            attempted="read JTL samples",
            failure="empty file",
            values={"path": str(path)},
        )

    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames
        if fieldnames is None:
            raise errors.AnalysisError(
                attempted="read JTL samples",
                failure="missing header row",
                values={"path": str(path)},
            )
        missing = [column for column in _REQUIRED_COLUMNS if column not in fieldnames]
        if missing:
            raise errors.AnalysisError(
                attempted="read JTL samples",
                failure="header missing required columns",
                values={"missing": ",".join(missing), "path": str(path)},
            )
        for row in reader:
            yield _sample_from_row(row)


def summarize(path: Path) -> ResultSummary:
    return summarize_samples(iter_samples(path))


def summarize_samples(samples: Iterable[Sample]) -> ResultSummary:
    collected = list(samples)
    if not collected:
        raise errors.AnalysisError(
            attempted="summarize JTL samples",
            failure="no samples available",
        )

    start_ms = min(sample.timestamp_ms for sample in collected)
    end_ms = max(sample.timestamp_ms for sample in collected)
    duration_seconds = (end_ms - start_ms) / 1000.0
    if duration_seconds == 0.0:
        duration_seconds = 1.0

    error_codes: dict[str, int] = {}
    for sample in collected:
        if not sample.success:
            error_codes[sample.response_code] = error_codes.get(sample.response_code, 0) + 1

    by_label_order: list[str] = []
    by_label_samples: dict[str, list[Sample]] = {}
    for sample in collected:
        if sample.label not in by_label_samples:
            by_label_order.append(sample.label)
            by_label_samples[sample.label] = []
        by_label_samples[sample.label].append(sample)

    overall = _metrics_for("overall", collected, duration_seconds)
    by_label = tuple(
        _metrics_for(label, by_label_samples[label], duration_seconds) for label in by_label_order
    )
    return ResultSummary(
        overall=overall,
        by_label=by_label,
        start_ms=start_ms,
        end_ms=end_ms,
        error_codes=error_codes,
    )


class RollingWindow:
    def __init__(self, window_seconds: float) -> None:
        self._window_ms = int(window_seconds * 1000)
        self._samples: deque[Sample] = deque()

    def add(self, sample: Sample) -> None:
        self._samples.append(sample)
        cutoff = sample.timestamp_ms - self._window_ms
        while self._samples and self._samples[0].timestamp_ms < cutoff:
            self._samples.popleft()

    @property
    def count(self) -> int:
        return len(self._samples)

    @property
    def error_rate(self) -> float:
        if not self._samples:
            return 0.0
        errors_count = sum(1 for sample in self._samples if not sample.success)
        return errors_count / len(self._samples)

    @property
    def p95_ms(self) -> float:
        if not self._samples:
            return 0.0
        elapsed = sorted(float(sample.elapsed_ms) for sample in self._samples)
        return percentile(elapsed, 0.95)

    @property
    def gateway_error_streak(self) -> int:
        streak = 0
        for sample in reversed(self._samples):
            if sample.response_code in _GATEWAY_CODES:
                streak += 1
            else:
                break
        return streak


def _sample_from_row(row: dict[str, str | None]) -> Sample:
    success_raw = (row.get("success") or "").strip().lower()
    return Sample(
        timestamp_ms=int(row["timeStamp"] or 0),
        elapsed_ms=int(row["elapsed"] or 0),
        label=row.get("label") or "",
        response_code=row.get("responseCode") or "",
        success=success_raw == "true",
        thread_count=int(row.get("allThreads") or 0),
        latency_ms=int(row.get("Latency") or 0),
        bytes_received=int(row.get("bytes") or 0),
    )


def _metrics_for(label: str, samples: Sequence[Sample], duration_seconds: float) -> Metrics:
    count = len(samples)
    errors_count = sum(1 for sample in samples if not sample.success)
    elapsed = [sample.elapsed_ms for sample in samples]
    sorted_elapsed = sorted(float(value) for value in elapsed)
    p50_ms = percentile(sorted_elapsed, 0.50)
    p90_ms = percentile(sorted_elapsed, 0.90)
    p95_ms = percentile(sorted_elapsed, 0.95)
    p99_ms = percentile(sorted_elapsed, 0.99)
    tail_ratio = 0.0 if p50_ms == 0.0 else p99_ms / p50_ms
    return Metrics(
        label=label,
        count=count,
        errors=errors_count,
        error_rate=errors_count / count if count else 0.0,
        avg_ms=sum(elapsed) / count if count else 0.0,
        min_ms=min(elapsed) if elapsed else 0,
        max_ms=max(elapsed) if elapsed else 0,
        p50_ms=p50_ms,
        p90_ms=p90_ms,
        p95_ms=p95_ms,
        p99_ms=p99_ms,
        throughput_rps=count / duration_seconds,
        tail_ratio=tail_ratio,
        duration_seconds=duration_seconds,
    )

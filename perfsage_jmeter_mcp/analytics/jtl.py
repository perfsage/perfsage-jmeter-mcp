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
            "error_rate": round(self.error_rate, 2),
            "avg_ms": round(self.avg_ms, 2),
            "min_ms": self.min_ms,
            "max_ms": self.max_ms,
            "p50_ms": round(self.p50_ms, 2),
            "p90_ms": round(self.p90_ms, 2),
            "p95_ms": round(self.p95_ms, 2),
            "p99_ms": round(self.p99_ms, 2),
            "throughput_rps": round(self.throughput_rps, 2),
            "tail_ratio": round(self.tail_ratio, 2),
            "duration_seconds": round(self.duration_seconds, 2),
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
            sample = _sample_from_row(row)
            if sample is not None:
                yield sample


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


def _parse_int(value: str | None, *, default: int = 0) -> int:
    text = (value or "").strip()
    if not text:
        return default
    return int(text)


def write_request_samples(source: Path, dest: Path) -> Path:
    """Copy *source* to *dest* without TransactionController rows.

    Generated plans wrap each request in a TransactionController, which writes a
    second row with the request's label. Tools that read the raw JTL, such as
    Reveal, would count every request twice. Kept rows are copied byte for byte.
    """
    consumed: list[str] = []
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise errors.AnalysisError(
            attempted="create the directory for the JTL without transaction controller rows",
            failure=exc.strerror or type(exc).__name__,
            values={"path": str(dest.parent)},
        ) from exc
    try:
        with source.open(newline="", encoding="utf-8") as handle, dest.open(
            "w", newline="", encoding="utf-8"
        ) as out:

            def _lines() -> Iterator[str]:
                for line in handle:
                    consumed.append(line)
                    yield line

            reader = csv.reader(_lines())
            header = next(reader, None)
            out.write("".join(consumed))
            consumed.clear()
            for record in reader:
                raw = "".join(consumed)
                consumed.clear()
                # Rows with unquoted commas are longer than the header; zip keeps the prefix.
                row: dict[str, str | None] = dict(zip(header or [], record, strict=False))
                if not _is_transaction_parent_row(row):
                    out.write(raw)
    except OSError as exc:
        raise errors.AnalysisError(
            attempted="write the JTL without transaction controller rows",
            failure=exc.strerror or type(exc).__name__,
            values={"path": str(dest), "source": str(source)},
        ) from exc
    return dest


def _is_transaction_parent_row(row: dict[str, str | None]) -> bool:
    """Detect TransactionController parent samples (parent=false dual-write)."""
    message = row.get("responseMessage") or ""
    if message.startswith("Number of samples in transaction"):
        return True
    url = (row.get("URL") or "").strip()
    data_type = (row.get("dataType") or "").strip()
    return url in {"", "null"} and data_type == ""


_TRUNCATED_LABELS = frozenset(
    {
        "g",
        "ge",
        "po",
        "pos",
        "pu",
        "de",
        "del",
        "dele",
        "delet",
        "pa",
        "pat",
        "patc",
        "he",
        "hea",
        "op",
        "opt",
        "opti",
        "optio",
        "option",
    }
)


def _is_truncated_sample_row(row: dict[str, str | None]) -> bool:
    """Detect mid-write abort rows (e.g. label ``GE``, empty responseCode)."""
    label = (row.get("label") or "").strip()
    if not label:
        return True
    if label.lower() in _TRUNCATED_LABELS:
        return True
    # Incomplete sampler names like "GE" / "POS" without a path separator.
    methods = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}
    bare_method = " " not in label and label.upper() in methods
    empty_code = not (row.get("responseCode") or "").strip()
    return bool(bare_method and empty_code)


def _sample_from_row(row: dict[str, str | None]) -> Sample | None:
    """Build a Sample from a CSV row, or None when unusable / TC parent.

    Assertion-failure JTLs can emit unquoted commas inside failureMessage,
    shifting numeric columns. Skip those rows instead of raising ValueError.
    TransactionController parent=false rows share the child label and would
    double-count vs JMeter's summariser — exclude them from analytics.
    Partial/truncated abort rows (label ``GE``) are skipped.
    """
    if _is_transaction_parent_row(row):
        return None
    if _is_truncated_sample_row(row):
        return None
    try:
        success_raw = (row.get("success") or "").strip().lower()
        return Sample(
            timestamp_ms=_parse_int(row.get("timeStamp")),
            elapsed_ms=_parse_int(row.get("elapsed")),
            label=row.get("label") or "",
            response_code=row.get("responseCode") or "",
            success=success_raw == "true",
            thread_count=_parse_int(row.get("allThreads")),
            latency_ms=_parse_int(row.get("Latency")),
            bytes_received=_parse_int(row.get("bytes")),
        )
    except (TypeError, ValueError):
        return None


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

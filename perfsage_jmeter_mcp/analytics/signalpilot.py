from __future__ import annotations

import json
import math
import os
import shutil
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NoReturn, TypeVar

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics.excerpt import sanitized_excerpt, strip_ansi
from perfsage_jmeter_mcp.analytics.failure import IntegrationFailure
from perfsage_jmeter_mcp.env.detect import CommandRunner

_SIGNALPILOT_REPO = "https://github.com/perfsage/signalpilot"
_SCHEMA_PREFIX = "perfsage.signalpilot.analysis/1."
_UPGRADE_HINT = (
    "SignalPilot >= 1.1 required, upgrade with pipx install 'perfsage-signalpilot>=1.1' "
    "or brew install perfsage/tap/signalpilot"
)
_SEVERITIES = ("critical", "high", "medium", "low", "info")
_COVERAGE_STATUSES = ("ok", "partial", "skipped", "failed")
_EXCERPT_CHARS = 200

_T = TypeVar("_T")


def _ms_to_iso(ms: int) -> str:
    return (
        datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


@dataclass(frozen=True)
class KubernetesFinding:
    id: str
    rule_id: str | None
    severity: str
    title: str
    confidence: float
    blast_radius: float
    resource: str
    namespace: str
    container: str | None
    explanation: str
    evidence: tuple[str, ...]
    remediation: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "evidence": list(self.evidence),
            "remediation": list(self.remediation),
        }


@dataclass(frozen=True)
class Regression:
    metric: str
    before_mean: float
    after_mean: float
    pct_change: float | None
    z_score: float | None
    is_regression: bool


@dataclass(frozen=True)
class SourceCoverage:
    source: str
    status: str
    detail: str


@dataclass(frozen=True)
class AnalysisWindow:
    start: str
    end: str
    baseline_start: str
    baseline_end: str
    step_s: int


@dataclass(frozen=True)
class SignalPilotReport:
    available: bool
    namespace: str
    window_start_ms: int
    window_end_ms: int
    findings: tuple[KubernetesFinding, ...]
    detail: str
    schema: str | None = None
    signalpilot_version: str | None = None
    run_id: str | None = None
    window: AnalysisWindow | None = None
    regressions: tuple[Regression, ...] = ()
    source_coverage: tuple[SourceCoverage, ...] = ()
    degraded: bool = False
    collection_errors: tuple[str, ...] = ()
    failure: IntegrationFailure | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "namespace": self.namespace,
            "window_start_ms": self.window_start_ms,
            "window_end_ms": self.window_end_ms,
            "findings": [finding.to_dict() for finding in self.findings],
            "detail": self.detail,
            "schema": self.schema,
            "signalpilot_version": self.signalpilot_version,
            "run_id": self.run_id,
            "window": asdict(self.window) if self.window is not None else None,
            "regressions": [asdict(item) for item in self.regressions],
            "source_coverage": [asdict(item) for item in self.source_coverage],
            "degraded": self.degraded,
            "collection_errors": list(self.collection_errors),
            "failure": self.failure.to_dict() if self.failure is not None else None,
        }


def _candidate_bins() -> Sequence[Path]:
    return (
        Path.home() / ".local" / "bin" / "signalpilot",
        Path("/usr/local/bin/signalpilot"),
        Path("/opt/homebrew/bin/signalpilot"),
    )


def resolve_signalpilot_bin() -> str:
    env_bin = os.environ.get("SIGNALPILOT_BIN", "").strip()
    if env_bin:
        return env_bin
    which = shutil.which("signalpilot")
    if which:
        return which
    for candidate in _candidate_bins():
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return "signalpilot"


def build_env(context: str | None) -> dict[str, str]:
    """Environment overrides for the SignalPilot process (it has no --context flag)."""
    env = {"PYTHONIOENCODING": "utf-8"}
    if context is not None:
        env["SIGNALPILOT_KUBE_CONTEXT"] = context
    return env


def build_argv(
    namespace: str,
    start_ms: int,
    end_ms: int,
    *,
    deployment: str | None = None,
    run_id: str | None = None,
) -> list[str]:
    if not namespace or namespace.startswith("-"):
        raise errors.AnalysisError(
            attempted="correlate with SignalPilot",
            failure="namespace must be a Kubernetes namespace name",
            values={"namespace": repr(namespace)},
        )
    argv = [
        resolve_signalpilot_bin(),
        "analyze",
        namespace,
        "--window",
        f"{_ms_to_iso(start_ms)}..{_ms_to_iso(end_ms)}",
        "--format",
        "json",
    ]
    if deployment is not None:
        argv.extend(["--deployment", deployment])
    if run_id is not None:
        argv.extend(["--run-id", run_id])
    return argv


def _mismatch(field: str, expected: str, got: object) -> NoReturn:
    raise errors.AnalysisError(
        attempted="parse SignalPilot JSON",
        failure="response does not match the analysis/1.x contract",
        values={"field": field, "expected": expected, "got": repr(got)[:_EXCERPT_CHARS]},
    )


def _typed(value: object, expected: type[_T], field: str) -> _T:
    if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
        _mismatch(field, expected.__name__, value)
    return value


def _get(obj: dict[str, Any], key: str, expected: type[_T], path: str) -> _T:
    field = f"{path}.{key}"
    if key not in obj:
        _mismatch(field, expected.__name__, "<missing>")
    return _typed(obj[key], expected, field)


def _get_optional(obj: dict[str, Any], key: str, expected: type[_T], path: str) -> _T | None:
    return None if obj.get(key) is None else _get(obj, key, expected, path)


def _number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _mismatch(field, "number", value)
    return float(value)


def _get_number(obj: dict[str, Any], key: str, path: str) -> float:
    return _number(obj.get(key, "<missing>"), f"{path}.{key}")


def _get_optional_number(obj: dict[str, Any], key: str, path: str) -> float | None:
    """A nullable statistic; non-finite values (a flat baseline) also read as None."""
    if obj.get(key) is None:
        return None
    value = _get_number(obj, key, path)
    return value if math.isfinite(value) else None


def _get_unit_interval(obj: dict[str, Any], key: str, path: str) -> float:
    value = _get_number(obj, key, path)
    if not 0.0 <= value <= 1.0:
        _mismatch(f"{path}.{key}", "number between 0 and 1", value)
    return value


def _get_choice(obj: dict[str, Any], key: str, choices: tuple[str, ...], path: str) -> str:
    value = _get(obj, key, str, path)
    if value not in choices:
        _mismatch(f"{path}.{key}", "|".join(choices), value)
    return value


def _get_objects(obj: dict[str, Any], key: str, path: str) -> list[tuple[dict[str, Any], str]]:
    field = f"{path}.{key}"
    items: list[Any] = _get(obj, key, list, path)
    return [
        (_typed(item, dict, f"{field}[{index}]"), f"{field}[{index}]")
        for index, item in enumerate(items)
    ]


def _get_strings(obj: dict[str, Any], key: str, path: str) -> tuple[str, ...]:
    items: list[Any] = _get(obj, key, list, path)
    return tuple(_typed(item, str, f"{path}.{key}[{index}]") for index, item in enumerate(items))


def _resource(obj: dict[str, Any], path: str) -> str:
    target: dict[str, Any] = _get(obj, "target", dict, path)
    target_path = f"{path}.target"
    return f"{_get(target, 'kind', str, target_path)}/{_get(target, 'name', str, target_path)}"


def _signal_summary(item: dict[str, Any], path: str) -> str:
    value = _get_optional_number(item, "value", path)
    suffix = "" if value is None else f" (value={value:g})"
    return (
        f"{_get(item, 'source', str, path)}/{_get(item, 'kind', str, path)} "
        f"[{_get_choice(item, 'severity', _SEVERITIES, path)}] {_resource(item, path)} "
        f"at {_get(item, 'ts', str, path)}: {_get(item, 'message', str, path)}{suffix}"
    )


def _log_cluster_summary(item: dict[str, Any], path: str) -> str:
    new = " (new)" if _get(item, "is_new", bool, path) else ""
    return (
        f"log cluster '{_get(item, 'template', str, path)}' "
        f"{_get(item, 'count_before', int, path)} -> {_get(item, 'count_after', int, path)}{new}"
    )


def _git_change_summary(item: dict[str, Any], path: str) -> str:
    from_sha = _get_optional(item, "from_sha", str, path) or "(none)"
    summary = (
        f"git {_get(item, 'repo', str, path)} {from_sha}..{_get(item, 'to_sha', str, path)}"
    )
    commits = [
        f"{_get(commit, 'sha', str, commit_path)} {_get(commit, 'message', str, commit_path)}"
        for commit, commit_path in (
            _get_objects(item, "suspect_commits", path) if "suspect_commits" in item else []
        )
    ]
    if commits:
        summary += f"; suspect commits: {', '.join(commits)}"
    files = _get_strings(item, "suspect_files", path) if "suspect_files" in item else ()
    if files:
        summary += f"; suspect files: {', '.join(files)}"
    return summary


_EVIDENCE_SUMMARIES = {
    "signal": _signal_summary,
    "log_cluster": _log_cluster_summary,
    "git_change": _git_change_summary,
}


def _evidence_summary(item: dict[str, Any], path: str) -> str:
    kind = _get_choice(item, "type", tuple(_EVIDENCE_SUMMARIES), path)
    return _EVIDENCE_SUMMARIES[kind](item, path)


def _fix_summary(item: dict[str, Any], path: str) -> str:
    summary = _get(item, "description", str, path)
    snippet = _get_optional(item, "kubectl_snippet", str, path)
    if snippet:
        summary += f": {snippet}"
    improvement = _get_optional(item, "expected_improvement", str, path)
    if improvement:
        summary += f" (expected: {improvement})"
    return summary


def _finding(item: dict[str, Any], path: str) -> KubernetesFinding:
    resource = _resource(item, path)
    target: dict[str, Any] = item["target"]
    return KubernetesFinding(
        id=_get(item, "id", str, path),
        rule_id=_get_optional(item, "rule_id", str, path),
        severity=_get_choice(item, "severity", _SEVERITIES, path),
        title=_get(item, "title", str, path),
        confidence=_get_unit_interval(item, "confidence", path),
        blast_radius=_get_unit_interval(item, "blast_radius", path),
        resource=resource,
        namespace=_get(target, "namespace", str, f"{path}.target"),
        container=_get_optional(target, "container", str, f"{path}.target"),
        explanation=_get(item, "explanation", str, path),
        evidence=tuple(
            _evidence_summary(evidence, evidence_path)
            for evidence, evidence_path in _get_objects(item, "evidence", path)
        ),
        remediation=tuple(
            _fix_summary(fix, fix_path) for fix, fix_path in _get_objects(item, "fixes", path)
        ),
    )


def _regression(item: dict[str, Any], path: str) -> Regression:
    return Regression(
        metric=_get(item, "metric", str, path),
        before_mean=_get_number(item, "before_mean", path),
        after_mean=_get_number(item, "after_mean", path),
        pct_change=_get_optional_number(item, "pct_change", path),
        z_score=_get_optional_number(item, "z_score", path),
        is_regression=_get(item, "is_regression", bool, path),
    )


def _window(analysis: dict[str, Any]) -> AnalysisWindow | None:
    window: dict[str, Any] | None = _get_optional(analysis, "window", dict, "analysis")
    if window is None:
        return None
    path = "analysis.window"
    return AnalysisWindow(
        start=_get(window, "start", str, path),
        end=_get(window, "end", str, path),
        baseline_start=_get(window, "baseline_start", str, path),
        baseline_end=_get(window, "baseline_end", str, path),
        step_s=_get(window, "step_s", int, path),
    )


def parse_signalpilot_json(
    payload: str,
    *,
    namespace: str,
    window_start_ms: int,
    window_end_ms: int,
) -> SignalPilotReport:
    """Map a ``perfsage.signalpilot.analysis/1.x`` envelope into a report."""
    try:
        envelope = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise errors.AnalysisError(
            attempted="parse SignalPilot JSON",
            failure="stdout is not a single JSON document",
            values={"error": str(exc), "stdout": repr(payload[:_EXCERPT_CHARS])},
        ) from exc
    envelope = _typed(envelope, dict, "envelope")

    schema = envelope.get("schema")
    if not isinstance(schema, str) or not schema.startswith(_SCHEMA_PREFIX):
        raise errors.AnalysisError(
            attempted="parse SignalPilot JSON",
            failure="unsupported response schema",
            values={"schema": repr(schema), "supported": f"{_SCHEMA_PREFIX}x"},
        )

    analysis: dict[str, Any] = _get(envelope, "analysis", dict, "envelope")
    report = SignalPilotReport(
        available=True,
        namespace=namespace,
        window_start_ms=window_start_ms,
        window_end_ms=window_end_ms,
        findings=tuple(
            _finding(item, path)
            for item, path in _get_objects(analysis, "findings", "analysis")
        ),
        detail="",
        schema=schema,
        signalpilot_version=_get(envelope, "signalpilot_version", str, "envelope"),
        run_id=_get_optional(analysis, "run_id", str, "analysis"),
        window=_window(analysis),
        regressions=tuple(
            _regression(item, path)
            for item, path in _get_objects(analysis, "regressions", "analysis")
        ),
        source_coverage=tuple(
            SourceCoverage(
                source=_get(item, "source", str, path),
                status=_get_choice(item, "status", _COVERAGE_STATUSES, path),
                detail=_get(item, "detail", str, path) if "detail" in item else "",
            )
            for item, path in _get_objects(analysis, "source_coverage", "analysis")
        ),
        degraded=_get(analysis, "degraded", bool, "analysis"),
        collection_errors=_get_strings(analysis, "collection_errors", "analysis"),
    )
    if report.degraded and not report.findings:
        return replace(report, detail=incomplete_analysis_note(report))
    return report


def incomplete_analysis_note(report: SignalPilotReport) -> str:
    """Why a degraded analysis without findings must not be read as a clean result."""
    failed = ", ".join(
        f"{item.source} ({item.detail})" if item.detail else item.source
        for item in report.source_coverage
        if item.status == "failed"
    )
    return (
        "Analysis incomplete: SignalPilot was degraded and reported no findings, so "
        "problems cannot be ruled out. "
        f"Collection errors: {'; '.join(report.collection_errors) or 'none listed'}. "
        f"Failed sources: {failed or 'none listed'}."
    )


def _failure_reason(code: int, stderr: str) -> str:
    if code == 2 and "no such option" in strip_ansi(stderr).lower():
        return _UPGRADE_HINT
    reason = sanitized_excerpt(stderr)
    if code == 2:
        return f"usage error: {reason}"
    return reason or f"signalpilot exited with code {code}"


def correlate(
    namespace: str,
    start_ms: int,
    end_ms: int,
    *,
    runner: CommandRunner,
    deployment: str | None = None,
    run_id: str | None = None,
) -> SignalPilotReport:
    """Run SignalPilot for a test window.

    The kube context is carried by the runner's environment (see :func:`build_env`).
    """
    if start_ms <= 0 or end_ms <= start_ms:
        raise errors.AnalysisError(
            attempted="correlate with SignalPilot",
            failure="run has no usable time window; re-run it with run_test or discover_workload",
            values={"window_start_ms": start_ms, "window_end_ms": end_ms},
        )
    argv = build_argv(namespace, start_ms, end_ms, deployment=deployment, run_id=run_id)
    code, stdout, stderr = runner(argv)

    if code == 127:
        return SignalPilotReport(
            available=False,
            namespace=namespace,
            window_start_ms=start_ms,
            window_end_ms=end_ms,
            findings=(),
            detail=(
                "SignalPilot is not installed; install from "
                f"{_SIGNALPILOT_REPO} to enable Kubernetes RCA correlation "
                "(or set SIGNALPILOT_BIN to the absolute CLI path)"
            ),
        )

    if code == 126:
        raise errors.AnalysisError(
            attempted="correlate with SignalPilot",
            failure=f"command could not be executed: {sanitized_excerpt(stderr)}",
            values={"exit_code": code, "binary": argv[0]},
        )

    if code != 0:
        raise errors.AnalysisError(
            attempted="correlate with SignalPilot",
            failure=_failure_reason(code, stderr),
            values={"exit_code": code},
        )

    return parse_signalpilot_json(
        stdout, namespace=namespace, window_start_ms=start_ms, window_end_ms=end_ms
    )

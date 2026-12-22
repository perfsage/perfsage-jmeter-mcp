from __future__ import annotations

import json
import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Any, NoReturn, TypeVar
from uuid import uuid4

import httpx

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics.excerpt import sanitized_excerpt
from perfsage_jmeter_mcp.analytics.failure import IntegrationFailure
from perfsage_jmeter_mcp.analytics.slo import SLODefinition
from perfsage_jmeter_mcp.env.detect import CommandRunner

REVEAL_IMAGE = "aashu3201/reveal:latest"
_INSTALL_HINT = (
    "install the reveal binary from https://github.com/perfsage/reveal/releases "
    "(or set REVEAL_BIN), or run `docker pull aashu3201/reveal`"
)
_DOCKER_DAEMON_ERRORS = ("cannot connect to the docker daemon", "failed to connect to the docker")
_UPLOAD_TIMEOUT_SECONDS = 300.0
_EXCERPT_CHARS = 200
_REQUIRED_OBJECTIVES = ("p90_ms", "p99_ms", "error_rate_pct")
_KPI_FIELDS = {
    "samples": "rows",
    "duration_s": "duration_s",
    "throughput_rps": "throughput_rps",
    "error_rate_pct": "error_rate_pct",
    "p50_ms": "p50",
    "p90_ms": "p90",
    "p95_ms": "p95",
    "p99_ms": "p99",
}

_T = TypeVar("_T")


@dataclass(frozen=True)
class RevealReport:
    available: bool
    detail: str
    engine: str | None = None
    verdict: str | None = None
    slo_pass: bool | None = None
    slo_config: dict[str, float] = field(default_factory=dict)
    breached_labels: tuple[str, ...] = ()
    kpis: dict[str, float] = field(default_factory=dict)
    warmup_seconds: float | None = None
    knee: dict[str, float] | None = None
    analysis_path: Path | None = None
    report_url: str | None = None
    failure: IntegrationFailure | None = None
    upload_error: IntegrationFailure | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "detail": self.detail,
            "engine": self.engine,
            "verdict": self.verdict,
            "slo_pass": self.slo_pass,
            "slo_config": dict(self.slo_config),
            "breached_labels": list(self.breached_labels),
            "kpis": dict(self.kpis),
            "warmup_seconds": self.warmup_seconds,
            "knee": dict(self.knee) if self.knee is not None else None,
            "analysis_path": (
                str(self.analysis_path) if self.analysis_path is not None else None
            ),
            "report_url": self.report_url,
            "failure": self.failure.to_dict() if self.failure is not None else None,
            "upload_error": (
                self.upload_error.to_dict() if self.upload_error is not None else None
            ),
        }


def _candidate_bins() -> Sequence[Path]:
    return (
        Path.home() / ".local" / "bin" / "reveal",
        Path("/usr/local/bin/reveal"),
        Path("/opt/homebrew/bin/reveal"),
    )


def resolve_reveal_bin() -> str | None:
    env_bin = os.environ.get("REVEAL_BIN", "").strip()
    if env_bin:
        return env_bin
    which = shutil.which("reveal")
    if which:
        return which
    for candidate in _candidate_bins():
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def resolve_reveal_url() -> str | None:
    return os.environ.get("REVEAL_URL", "").strip() or None


def resolve_reveal_token() -> str | None:
    return os.environ.get("REVEAL_TOKEN", "").strip() or None


def _objective_flags(definitions: Sequence[SLODefinition]) -> list[str]:
    """Translate global SLOs to Reveal flags; the MCP has no p90 objective to pass."""
    thresholds: dict[str, float] = {}
    for item in definitions:
        if item.scope == "global":
            current = thresholds.get(item.metric, item.threshold)
            thresholds[item.metric] = min(item.threshold, current)
    flags: list[str] = []
    if "p99" in thresholds:
        flags.extend(["--p99-ms", str(float(thresholds["p99"]))])
    if "error_rate" in thresholds:
        flags.extend(["--error-rate-pct", str(round(thresholds["error_rate"] * 100, 6))])
    return flags


def build_native_argv(
    binary: str, jtl: Path, output_dir: Path, flags: Sequence[str] = ()
) -> list[str]:
    return [
        binary,
        "analyze",
        str(jtl),
        "--json",
        "--out",
        str(output_dir / "report.rvl"),
        *flags,
    ]


def build_docker_argv(jtl: PurePath, flags: Sequence[str] = (), *, name: str) -> list[str]:
    """Argv for the container; *jtl* must be absolute.

    ``-v`` is used where it can be: Apple's container runtime cannot bind a single file
    with ``--mount``. Paths with a colon (Windows drive letters) need ``--mount``, which
    is comma-separated.
    """
    source = str(jtl)
    target = f"/data/{jtl.name}"
    if source.startswith("/") and ":" not in source:
        mount = ["-v", f"{source}:{target}:ro"]
    else:
        if "," in source or '"' in source:
            raise errors.AnalysisError(
                attempted="mount JTL into the Reveal container",
                failure="docker --mount cannot carry a path containing ',' or '\"'",
                values={"jtl": source},
            )
        mount = ["--mount", f"type=bind,source={source},target={target},readonly"]
    return [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        *mount,
        REVEAL_IMAGE,
        "analyze",
        target,
        "--json",
        "--out",
        "/tmp/report.rvl",
        *flags,
    ]


def _remove_timed_out_container(
    name: str, *, runner: CommandRunner, reason: str
) -> NoReturn:
    """Killing the docker CLI on timeout does not stop the container, so remove it."""
    code, _, stderr = runner(["docker", "rm", "-f", name])
    values: dict[str, Any] = {"exit_code": 124, "container": name, "container_removed": code == 0}
    if code != 0:
        values["remove_stderr"] = sanitized_excerpt(stderr)
    raise errors.AnalysisError(
        attempted="analyse JTL with Reveal in Docker",
        failure=reason or "docker run timed out",
        values=values,
    )


def _mismatch(path: str, expected: str, got: object) -> errors.AnalysisError:
    return errors.AnalysisError(
        attempted="parse Reveal analysis JSON",
        failure="output does not match the reveal analyze --json format",
        values={"field": path, "expected": expected, "got": repr(got)[:_EXCERPT_CHARS]},
    )


def _get(obj: dict[str, Any], key: str, expected: type[_T], path: str) -> _T:
    value = obj.get(key, "<missing>")
    if key not in obj or not isinstance(value, expected):
        raise _mismatch(f"{path}.{key}", expected.__name__, value)
    return value


def _number(obj: dict[str, Any], key: str, path: str) -> float:
    value = obj.get(key, "<missing>")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _mismatch(f"{path}.{key}", "number", value)
    return value


def _parse_analysis(stdout: str) -> dict[str, Any]:
    try:
        analysis = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise errors.AnalysisError(
            attempted="parse Reveal analysis JSON",
            failure="stdout is not a single JSON document",
            values={"error": str(exc), "stdout": repr(stdout[:_EXCERPT_CHARS])},
        ) from exc
    if not isinstance(analysis, dict):
        raise _mismatch("analysis", "object", analysis)
    return analysis


def _summarise(
    analysis: dict[str, Any], *, engine: str, analysis_path: Path
) -> RevealReport:
    verdict = _get(analysis, "verdict", str, "analysis")
    slo_pass = _get(analysis, "slo_pass", bool, "analysis")
    overall: dict[str, Any] = _get(analysis, "overall", dict, "analysis")
    config: dict[str, Any] = _get(analysis, "config", dict, "analysis")
    window: dict[str, Any] = _get(analysis, "window", dict, "analysis")
    anomalies: dict[str, Any] = _get(analysis, "anomalies", dict, "analysis")

    breached: list[str] = []
    rows: list[Any] = _get(analysis, "slo", list, "analysis")
    for index, row in enumerate(rows):
        path = f"analysis.slo[{index}]"
        if not isinstance(row, dict):
            raise _mismatch(path, "object", row)
        if not _get(row, "overall_compliant", bool, path):
            breached.append(_get(row, "label", str, path))

    knee = None
    if anomalies.get("knee") is not None:
        raw_knee: dict[str, Any] = _get(anomalies, "knee", dict, "analysis.anomalies")
        knee = {
            key: _number(raw_knee, key, "analysis.anomalies.knee")
            for key in ("knee_rps", "knee_p90_ms")
        }

    warmup_ms = _number(window, "warmup_end_ms", "analysis.window") - _number(
        window, "start_ms", "analysis.window"
    )
    return RevealReport(
        available=True,
        detail="",
        engine=engine,
        verdict=verdict,
        slo_pass=slo_pass,
        slo_config={
            **{
                key: value
                for key, value in config.items()
                if isinstance(value, (int, float)) and not isinstance(value, bool)
            },
            **{key: _number(config, key, "analysis.config") for key in _REQUIRED_OBJECTIVES},
        },
        breached_labels=tuple(breached),
        kpis={
            name: _number(overall, source, "analysis.overall")
            for name, source in _KPI_FIELDS.items()
        },
        warmup_seconds=warmup_ms / 1000,
        knee=knee,
        analysis_path=analysis_path,
    )


def _unavailable(reason: str) -> RevealReport:
    return RevealReport(
        available=False,
        detail=f"Reveal is unavailable ({reason}); {_INSTALL_HINT}",
    )


def _write_failed(attempted: str, path: Path, error: OSError) -> errors.AnalysisError:
    return errors.AnalysisError(
        attempted=attempted,
        failure=error.strerror or type(error).__name__,
        values={"path": str(path)},
    )


def _analyze(
    jtl: Path,
    output_dir: Path,
    *,
    runner: CommandRunner,
    flags: Sequence[str],
) -> RevealReport:
    binary = resolve_reveal_bin()
    container = f"perfsage-reveal-{uuid4().hex}"
    if binary is None:
        engine = "docker"
        argv = build_docker_argv(jtl.resolve(), flags, name=container)
    else:
        engine = "native"
        argv = build_native_argv(binary, jtl, output_dir, flags)
    code, stdout, stderr = runner(argv)
    reason = " ".join(sanitized_excerpt(stderr).split())

    if engine == "docker":
        if code == 124:
            _remove_timed_out_container(container, runner=runner, reason=reason)
        if code == 127:
            return _unavailable(f"no reveal binary and docker could not be run: {reason}")
        daemon_down = any(text in reason.lower() for text in _DOCKER_DAEMON_ERRORS)
        if code == 125 or (code != 0 and daemon_down):
            return _unavailable(
                f"no reveal binary and the docker daemon or image is unavailable: {reason}"
            )

    if code == 126:
        raise errors.AnalysisError(
            attempted="analyse JTL with Reveal",
            failure=f"command could not be executed: {reason}",
            values={"exit_code": code, "binary": argv[0]},
        )

    # Exit 2 is an SLO breach when an analysis was printed, else a usage error.
    if code != 0 and not (code == 2 and stdout.strip()):
        raise errors.AnalysisError(
            attempted="analyse JTL with Reveal",
            failure=reason or f"reveal exited with code {code}",
            values={"exit_code": code, "command": argv[0]},
        )

    analysis = _parse_analysis(stdout)
    analysis_path = output_dir / "analysis.json"
    report = _summarise(analysis, engine=engine, analysis_path=analysis_path)
    try:
        analysis_path.write_text(stdout, encoding="utf-8")
    except OSError as exc:
        raise _write_failed("write the Reveal analysis", analysis_path, exc) from exc
    return report


def upload(
    jtl: Path,
    reveal_url: str,
    *,
    name: str,
    token: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """Upload *jtl* to a Reveal server and return the report's web URL.

    *token* is sent as a bearer credential and never appears in errors or the URL.
    """
    host = "<invalid REVEAL_URL>"

    def _redact(text: str) -> str:
        return text.replace(token, "[REDACTED]") if token else text

    def _failed(failure: str, **extra: int) -> errors.AnalysisError:
        return errors.AnalysisError(
            attempted="upload JTL to Reveal",
            failure=failure,
            values={"host": host, "jtl": str(jtl), **extra},
        )

    def _excerpt(text: str) -> str:
        return _redact(text)[:_EXCERPT_CHARS]

    try:
        base = httpx.URL(reveal_url.rstrip("/"))
        if base.scheme not in ("http", "https") or not base.host:
            raise _failed("REVEAL_URL must be an http(s) URL")
        host = base.host
        headers: dict[str, str] = {}
        if token is not None:
            if not (token.isascii() and token.isprintable() and " " not in token):
                raise _failed("REVEAL_TOKEN contains characters a token cannot have")
            if base.userinfo:
                raise _failed("use either REVEAL_TOKEN or credentials in REVEAL_URL, not both")
            headers["Authorization"] = f"Bearer {token}"
        with (
            httpx.Client(timeout=_UPLOAD_TIMEOUT_SECONDS, transport=transport) as client,
            jtl.open("rb") as handle,
        ):
            response = client.post(
                f"{base}/api/uploads/upload",
                headers=headers,
                data={"name": name},
                files={"file": (jtl.name, handle, "text/csv")},
            )
    except (httpx.HTTPError, httpx.InvalidURL, OSError) as exc:
        raise _failed(_redact(str(exc) or type(exc).__name__)) from None

    status = response.status_code
    if status in (401, 403):
        raise _failed(
            f"HTTP {status}: token missing or lacks ingest scope "
            "(set REVEAL_TOKEN to an API token with the ingest scope)",
            status=status,
        )
    if not response.is_success:
        raise _failed(f"HTTP {status}: {_excerpt(response.text)}", status=status)
    try:
        report_id = response.json()["report_id"]
    except (ValueError, KeyError, TypeError):
        raise _failed(f"response has no report_id: {_excerpt(response.text)}") from None
    return f"{base.copy_with(userinfo=b'')}".rstrip("/") + f"/reports/{report_id}"


def generate(
    jtl: Path,
    output_dir: Path,
    *,
    runner: CommandRunner,
    slo_definitions: Sequence[SLODefinition] = (),
) -> RevealReport:
    """Analyse *jtl* locally with Reveal."""
    if not jtl.is_file():
        raise errors.AnalysisError(
            attempted="analyse JTL with Reveal",
            failure="JTL file does not exist",
            values={"jtl": str(jtl)},
        )
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _write_failed("create the Reveal output directory", output_dir, exc) from exc
    return _analyze(jtl, output_dir, runner=runner, flags=_objective_flags(slo_definitions))

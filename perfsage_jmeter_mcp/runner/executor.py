from __future__ import annotations

import contextlib
import csv
import io
import os
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from perfsage_jmeter_mcp import config, errors
from perfsage_jmeter_mcp.analytics import jtl
from perfsage_jmeter_mcp.analytics.jtl import ResultSummary, Sample
from perfsage_jmeter_mcp.env.provision import ProvisionResult
from perfsage_jmeter_mcp.runner import command, guardrails

_STDOUT_TAIL_CHARS = 4000
_TERMINATE_WAIT_SECONDS = 30.0


@runtime_checkable
class ProcessHandle(Protocol):
    stdout: Any
    stderr: Any

    def poll(self) -> int | None: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...

    def wait(self, timeout: float | None = None) -> int: ...


ProcessLauncher = Callable[[list[str], Path, Mapping[str, str]], ProcessHandle]


@dataclass(frozen=True)
class RunRequest:
    plan: Path
    run_id: str
    workdir: Path
    guardrails: guardrails.GuardrailConfig
    properties: dict[str, str]
    generate_html_report: bool
    timeout_seconds: float | None


@dataclass(frozen=True)
class RunResult:
    run_id: str
    status: str
    exit_code: int | None
    plan: Path
    results_path: Path
    html_report: Path | None
    summary: ResultSummary | None
    breach: guardrails.GuardrailBreach | None
    execution_mode: str
    argv: tuple[str, ...]
    stdout_tail: str
    stderr_tail: str
    started_at: float
    finished_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "exit_code": self.exit_code,
            "plan": str(self.plan),
            "results_path": str(self.results_path),
            "html_report": str(self.html_report) if self.html_report is not None else None,
            "summary": self.summary.to_dict() if self.summary is not None else None,
            "breach": (
                {
                    "rule": self.breach.rule,
                    "observed": self.breach.observed,
                    "threshold": self.breach.threshold,
                    "message": self.breach.message,
                }
                if self.breach is not None
                else None
            ),
            "execution_mode": self.execution_mode,
            "argv": list(self.argv),
            "stdout_tail": self.stdout_tail,
            "stderr_tail": self.stderr_tail,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


def tail_samples(path: Path, offset: int) -> tuple[list[Sample], int]:
    if not path.is_file():
        return [], offset

    text = path.read_text(encoding="utf-8")
    if offset < 0:
        offset = 0
    if offset > len(text):
        return [], offset

    header_newline = text.find("\n")
    if header_newline < 0:
        return [], offset

    header_line = text[:header_newline]
    fieldnames = next(csv.reader([header_line]))

    chunk = text[offset:]
    if not chunk:
        return [], offset

    if not chunk.endswith("\n"):
        last_newline = chunk.rfind("\n")
        if last_newline < 0:
            return [], offset
        chunk = chunk[: last_newline + 1]

    new_offset = offset + len(chunk)
    data_chunk = chunk
    if offset == 0:
        first_newline = chunk.find("\n")
        data_chunk = chunk[first_newline + 1 :] if first_newline >= 0 else ""

    if not data_chunk:
        return [], new_offset

    reader = csv.DictReader(io.StringIO(data_chunk), fieldnames=fieldnames)
    samples = [jtl._sample_from_row(row) for row in reader]
    return samples, new_offset


def run_test(
    request: RunRequest,
    *,
    provision: ProvisionResult,
    paths: config.PerfSagePaths,
    launcher: ProcessLauncher | None = None,
    poll_interval: float = 0.5,
    clock: Callable[[], float] = time.monotonic,
) -> RunResult:
    request.guardrails.validate()

    run_dir = paths.runs / request.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    results_path = run_dir / "results.jtl"
    if results_path.exists():
        results_path.unlink()
    html_report = run_dir / "html" if request.generate_html_report else None
    if html_report is not None and html_report.exists():
        shutil.rmtree(html_report)

    execution_mode = provision.execution_mode
    argv = _build_argv(
        request=request,
        provision=provision,
        results_path=results_path,
        html_report=html_report,
        execution_mode=execution_mode,
    )
    child_env = _child_environment(provision)
    launch = launcher if launcher is not None else _default_launcher

    started_at = clock()
    process = launch(argv, request.workdir, child_env)
    monitor = guardrails.GuardrailMonitor(request.guardrails)
    offset = 0
    exit_code: int | None = None
    timed_out = False
    breach: guardrails.GuardrailBreach | None = None

    while True:
        if (
            request.timeout_seconds is not None
            and (clock() - started_at) >= request.timeout_seconds
        ):
            timed_out = True
            exit_code = _stop_process(process)
            offset = _feed_new_samples(results_path, offset, monitor)
            breach = monitor.breach
            break

        polled = process.poll()
        if polled is None:
            offset = _feed_new_samples(results_path, offset, monitor)
            if monitor.tripped:
                breach = monitor.breach
                exit_code = _stop_process(process)
                offset = _feed_new_samples(results_path, offset, monitor)
                break
            if poll_interval:
                time.sleep(poll_interval)
            continue

        exit_code = polled
        offset = _feed_new_samples(results_path, offset, monitor)
        breach = monitor.breach
        break

    finished_at = clock()
    summary = _summarize_results(results_path)
    status = _status(breach=breach, timed_out=timed_out, exit_code=exit_code)

    return RunResult(
        run_id=request.run_id,
        status=status,
        exit_code=exit_code,
        plan=request.plan,
        results_path=results_path,
        html_report=html_report,
        summary=summary,
        breach=breach,
        execution_mode=execution_mode,
        argv=tuple(argv),
        stdout_tail=_stream_tail(process.stdout),
        stderr_tail=_stream_tail(process.stderr),
        started_at=started_at,
        finished_at=finished_at,
    )


def _build_argv(
    *,
    request: RunRequest,
    provision: ProvisionResult,
    results_path: Path,
    html_report: Path | None,
    execution_mode: str,
) -> list[str]:
    if execution_mode == "docker":
        return command.build_docker_argv(
            command.DEFAULT_DOCKER_IMAGE,
            request.plan,
            results_path,
            workdir=request.workdir,
            report_dir=html_report,
            properties=request.properties,
        )

    executable = provision.report.jmeter.executable
    if executable is None:
        raise errors.ExecutionError(
            attempted="build native jmeter argv",
            failure="jmeter executable is not available in the provisioned environment",
            values={"execution_mode": execution_mode},
        )
    return command.build_native_argv(
        executable,
        request.plan,
        results_path,
        report_dir=html_report,
        properties=request.properties,
    )


def _child_environment(provision: ProvisionResult) -> dict[str, str]:
    env = dict(os.environ)
    java_home = provision.report.java.home
    if java_home is not None:
        env["JAVA_HOME"] = str(java_home)
        bin_dir = str(java_home / "bin")
        existing_path = env.get("PATH", "")
        env["PATH"] = bin_dir if not existing_path else f"{bin_dir}{os.pathsep}{existing_path}"
    return env


def _default_launcher(argv: list[str], cwd: Path, env: Mapping[str, str]) -> ProcessHandle:
    return subprocess.Popen(
        argv,
        cwd=cwd,
        env=dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _feed_new_samples(
    results_path: Path,
    offset: int,
    monitor: guardrails.GuardrailMonitor,
) -> int:
    samples, new_offset = tail_samples(results_path, offset)
    for sample in samples:
        monitor.observe(sample)
        if monitor.tripped:
            break
    return new_offset


def _stop_process(process: ProcessHandle) -> int | None:
    process.terminate()
    try:
        return process.wait(timeout=_TERMINATE_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            return process.wait(timeout=_TERMINATE_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            return process.poll()


def _summarize_results(results_path: Path) -> ResultSummary | None:
    try:
        return jtl.summarize(results_path)
    except errors.AnalysisError:
        return None


def _status(
    *,
    breach: guardrails.GuardrailBreach | None,
    timed_out: bool,
    exit_code: int | None,
) -> str:
    if breach is not None:
        return "aborted_by_guardrail"
    if timed_out:
        return "timed_out"
    if exit_code is not None and exit_code != 0:
        return "failed"
    return "completed"


def _stream_tail(stream: object) -> str:
    if stream is None:
        return ""
    read = getattr(stream, "read", None)
    if not callable(read):
        return ""
    seek = getattr(stream, "seek", None)
    if callable(seek):
        with contextlib.suppress(OSError):
            seek(0)
    data = read()
    if isinstance(data, bytes):
        text = data.decode("utf-8", errors="replace")
    elif isinstance(data, str):
        text = data
    else:
        text = str(data)
    return text[-_STDOUT_TAIL_CHARS:]

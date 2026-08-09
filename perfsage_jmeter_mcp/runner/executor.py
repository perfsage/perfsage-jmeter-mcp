from __future__ import annotations

import contextlib
import csv
import io
import os
import shutil
import subprocess
import threading
import time
from collections import deque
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
_STREAM_BUFFER_CHARS = 65536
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


class _BoundedStream:
    """Thread-safe rolling text buffer exposed like a readable stream for tails."""

    def __init__(self, max_chars: int = _STREAM_BUFFER_CHARS) -> None:
        self._chunks: deque[str] = deque()
        self._size = 0
        self._max_chars = max_chars
        self._lock = threading.Lock()
        self._closed = False

    def write(self, data: str) -> None:
        if not data:
            return
        with self._lock:
            self._chunks.append(data)
            self._size += len(data)
            while self._size > self._max_chars and self._chunks:
                dropped = self._chunks.popleft()
                self._size -= len(dropped)
                if self._size < self._max_chars and self._size + len(dropped) > self._max_chars:
                    keep = self._max_chars - self._size
                    if keep > 0:
                        self._chunks.appendleft(dropped[-keep:])
                        self._size += keep

    def read(self, size: int = -1) -> str:
        with self._lock:
            text = "".join(self._chunks)
            if size is not None and size >= 0:
                return text[:size]
            return text

    def seek(self, offset: int, whence: int = 0) -> int:
        # Compatible with _stream_tail's seek(0) before read(); buffer is always full snapshot.
        del offset, whence
        return 0

    def close(self) -> None:
        self._closed = True


class _DrainingProcess:
    """Wraps Popen and drains stdout/stderr on background threads into bounded buffers."""

    def __init__(self, process: subprocess.Popen[str]) -> None:
        self._process = process
        self.stdout = _BoundedStream()
        self.stderr = _BoundedStream()
        self._threads = [
            threading.Thread(
                target=self._drain,
                args=(process.stdout, self.stdout),
                name="perfsage-stdout-drain",
                daemon=True,
            ),
            threading.Thread(
                target=self._drain,
                args=(process.stderr, self.stderr),
                name="perfsage-stderr-drain",
                daemon=True,
            ),
        ]
        for thread in self._threads:
            thread.start()

    @staticmethod
    def _drain(source: Any, sink: _BoundedStream) -> None:
        if source is None:
            sink.close()
            return
        try:
            while True:
                chunk = source.read(4096)
                if not chunk:
                    break
                sink.write(chunk if isinstance(chunk, str) else chunk.decode("utf-8", "replace"))
        finally:
            with contextlib.suppress(OSError):
                source.close()
            sink.close()

    def poll(self) -> int | None:
        return self._process.poll()

    def terminate(self) -> None:
        self._process.terminate()

    def kill(self) -> None:
        self._process.kill()

    def wait(self, timeout: float | None = None) -> int:
        code = self._process.wait(timeout=timeout)
        for thread in self._threads:
            thread.join(timeout=1.0)
        return code


def tail_samples(path: Path, offset: int) -> tuple[list[Sample], int]:
    if not path.is_file():
        return [], offset
    if offset < 0:
        offset = 0

    with path.open("rb") as handle:
        header_line = handle.readline()
        if not header_line.endswith(b"\n"):
            return [], offset
        try:
            header_text = header_line.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise errors.AnalysisError(
                attempted="tail jtl samples",
                failure="jtl header is not valid utf-8",
                values={"path": str(path)},
            ) from exc
        fieldnames = next(csv.reader([header_text.rstrip("\n")]))
        header_end = handle.tell()

        if offset == 0:
            read_from = 0
            handle.seek(header_end)
        elif offset > header_end:
            read_from = offset
            handle.seek(offset)
        else:
            # Offset lands inside the header; resume after header to avoid re-parsing it.
            read_from = header_end
            handle.seek(header_end)

        raw = handle.read()
        if not raw:
            return [], max(offset, header_end) if offset == 0 else offset

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise errors.AnalysisError(
                attempted="tail jtl samples",
                failure="jtl data is not valid utf-8",
                values={"path": str(path), "offset": offset},
            ) from exc

        if not text.endswith("\n"):
            last_newline = text.rfind("\n")
            if last_newline < 0:
                return [], offset if offset != 0 else header_end
            text = text[: last_newline + 1]

        consumed = len(text.encode("utf-8"))
        if offset == 0:
            new_offset = header_end + consumed
            data_chunk = text
        else:
            new_offset = read_from + consumed
            data_chunk = text

        if not data_chunk:
            return [], new_offset

        reader = csv.DictReader(io.StringIO(data_chunk), fieldnames=fieldnames)
        samples = [
            sample
            for sample in (jtl._sample_from_row(row) for row in reader)
            if sample is not None
        ]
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
    plan = request.plan
    if not plan.is_file():
        raise errors.ExecutionError(
            attempted="preflight run_test plan",
            failure="plan file not found or unreadable",
            values={"plan_path": str(plan)},
        )
    try:
        plan.open("rb").close()
    except OSError as exc:
        raise errors.ExecutionError(
            attempted="preflight run_test plan",
            failure="plan file not found or unreadable",
            values={"plan_path": str(plan), "error": str(exc)},
        ) from exc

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
        paths=paths,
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
    if html_report is not None and not html_report.is_dir():
        html_report = None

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
    paths: config.PerfSagePaths,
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
            runs_dir=paths.runs,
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
    process = subprocess.Popen(
        argv,
        cwd=cwd,
        env=dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    return _DrainingProcess(process)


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

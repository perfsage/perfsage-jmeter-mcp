from __future__ import annotations

import io
import sys
import time
from pathlib import Path

import pytest

from perfsage_jmeter_mcp import config, errors
from perfsage_jmeter_mcp.env import detect, provision
from perfsage_jmeter_mcp.runner import executor, guardrails

HEADER = (
    "timeStamp,elapsed,label,responseCode,responseMessage,threadName,dataType,"
    "success,failureMessage,bytes,sentBytes,grpThreads,allThreads,URL,Latency,IdleTime,Connect\n"
)


def _row(index: int, *, elapsed: int = 100, code: str = "200") -> str:
    success = "true" if code.startswith("2") else "false"
    return (
        f"{1735689600000 + index * 1000},{elapsed},GET /x,{code},OK,TG 1-1,text,"
        f"{success},,1024,256,1,1,https://x.test/x,{elapsed - 10},0,5\n"
    )


class FakeProcess:
    def __init__(self, results: Path, rows: list[str], exit_code: int = 0) -> None:
        self._results = results
        self._rows = rows
        self._exit_code = exit_code
        self._written = 0
        self.terminated = False
        self.stdout = io.StringIO("Starting standalone test\n")
        self.stderr = io.StringIO("")

    def poll(self) -> int | None:
        if self._written == 0:
            self._results.write_text(HEADER)
        if self._written < len(self._rows):
            with self._results.open("a") as handle:
                handle.write(self._rows[self._written])
            self._written += 1
            return None
        return self._exit_code

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        return self._exit_code


def _provision_result(tmp_path: Path, mode: str = "native") -> provision.ProvisionResult:
    jmeter_home = tmp_path / "jmeter" / config.JMETER_DIR_NAME
    (jmeter_home / "bin").mkdir(parents=True)
    executable = jmeter_home / "bin" / "jmeter"
    executable.write_text("#!/bin/sh\n")
    report = detect.EnvironmentReport(
        platform=detect.HostPlatform(system="linux", arch="x64"),
        java=detect.JavaStatus(
            present=True,
            home=tmp_path / "jdk" / "current",
            executable=tmp_path / "jdk" / "current" / "bin" / "java",
            major=21,
            supported=True,
            detail="managed",
        ),
        jmeter=detect.JMeterStatus(
            present=True,
            home=jmeter_home,
            executable=executable,
            version="5.6.3",
            supported=True,
            detail="managed",
        ),
        plugins=detect.PluginStatus(
            installed=tuple(config.REQUIRED_PLUGINS),
            missing=(),
            ext_dir=None,
        ),
        docker_available=True,
        ready=True,
        problems=(),
    )
    return provision.ProvisionResult(report=report, actions=(), ready=True, execution_mode=mode)


def _request(tmp_path: Path, **overrides: object) -> executor.RunRequest:
    defaults: dict[str, object] = {
        "plan": tmp_path / "plan.jmx",
        "run_id": "run-1",
        "workdir": tmp_path,
        "guardrails": guardrails.GuardrailConfig(minimum_samples=1, window_seconds=600),
        "properties": {},
        "generate_html_report": False,
        "timeout_seconds": None,
    }
    defaults.update(overrides)
    (tmp_path / "plan.jmx").write_text("<jmeterTestPlan/>")
    return executor.RunRequest(**defaults)  # type: ignore[arg-type]


def test_missing_plan_raises_execution_error_before_launch(tmp_path: Path) -> None:
    request = _request(tmp_path, plan=tmp_path / "missing.jmx")
    (tmp_path / "plan.jmx").unlink(missing_ok=True)

    launched = False

    def launcher(argv: list[str], cwd: Path, env: dict[str, str]) -> executor.ProcessHandle:
        nonlocal launched
        launched = True
        raise AssertionError("launcher must not run for missing plan")

    with pytest.raises(errors.ExecutionError) as excinfo:
        executor.run_test(
            request,
            provision=_provision_result(tmp_path),
            paths=config.PerfSagePaths.for_root(tmp_path),
            launcher=launcher,
            poll_interval=0,
        )

    assert launched is False
    assert "missing.jmx" in str(excinfo.value)


def test_successful_run_summarises_the_results(tmp_path: Path) -> None:
    request = _request(tmp_path)
    rows = [_row(index) for index in range(10)]
    captured: dict[str, object] = {}

    def launcher(argv: list[str], cwd: Path, env: dict[str, str]) -> executor.ProcessHandle:
        captured["argv"] = argv
        captured["env"] = env
        return FakeProcess(tmp_path / "runs" / "run-1" / "results.jtl", rows)

    result = executor.run_test(
        request,
        provision=_provision_result(tmp_path),
        paths=config.PerfSagePaths.for_root(tmp_path),
        launcher=launcher,
        poll_interval=0,
    )

    assert result.status == "completed"
    assert result.exit_code == 0
    assert result.summary is not None
    assert result.summary.overall.count == 10
    assert result.execution_mode == "native"
    assert "-n" in result.argv


def test_java_home_is_set_for_the_child_process_only(tmp_path: Path) -> None:
    request = _request(tmp_path)
    captured: dict[str, object] = {}

    def launcher(argv: list[str], cwd: Path, env: dict[str, str]) -> executor.ProcessHandle:
        captured["env"] = env
        return FakeProcess(tmp_path / "runs" / "run-1" / "results.jtl", [_row(0)])

    executor.run_test(
        request,
        provision=_provision_result(tmp_path),
        paths=config.PerfSagePaths.for_root(tmp_path),
        launcher=launcher,
        poll_interval=0,
    )

    env = captured["env"]
    assert isinstance(env, dict)
    assert env["JAVA_HOME"].endswith("jdk/current")
    import os

    assert os.environ.get("JAVA_HOME") != env["JAVA_HOME"] or "JAVA_HOME" not in os.environ


def test_html_report_is_null_when_directory_was_not_generated(tmp_path: Path) -> None:
    request = _request(tmp_path, generate_html_report=True)
    rows = [_row(0)]

    def launcher(argv: list[str], cwd: Path, env: dict[str, str]) -> executor.ProcessHandle:
        return FakeProcess(tmp_path / "runs" / "run-1" / "results.jtl", rows)

    result = executor.run_test(
        request,
        provision=_provision_result(tmp_path),
        paths=config.PerfSagePaths.for_root(tmp_path),
        launcher=launcher,
        poll_interval=0,
    )

    assert result.html_report is None
    assert result.to_dict()["html_report"] is None


def test_guardrail_breach_terminates_the_process_and_reports_the_rule(tmp_path: Path) -> None:
    request = _request(
        tmp_path,
        guardrails=guardrails.GuardrailConfig(
            minimum_samples=1,
            window_seconds=600,
            gateway_error_streak=3,
            # Keep rate rules from firing before the gateway streak can accumulate.
            error_rate_threshold=1.0,
            acknowledged_risk=True,
        ),
    )
    rows = [_row(index, code="503") for index in range(20)]
    processes: list[FakeProcess] = []

    def launcher(argv: list[str], cwd: Path, env: dict[str, str]) -> executor.ProcessHandle:
        process = FakeProcess(tmp_path / "runs" / "run-1" / "results.jtl", rows)
        processes.append(process)
        return process

    result = executor.run_test(
        request,
        provision=_provision_result(tmp_path),
        paths=config.PerfSagePaths.for_root(tmp_path),
        launcher=launcher,
        poll_interval=0,
    )

    assert result.status == "aborted_by_guardrail"
    assert result.breach is not None
    assert result.breach.rule == "gateway_errors"
    assert processes[0].terminated is True


def test_docker_mode_builds_a_docker_command(tmp_path: Path) -> None:
    request = _request(tmp_path)
    captured: dict[str, object] = {}

    def launcher(argv: list[str], cwd: Path, env: dict[str, str]) -> executor.ProcessHandle:
        captured["argv"] = argv
        return FakeProcess(tmp_path / "runs" / "run-1" / "results.jtl", [_row(0)])

    result = executor.run_test(
        request,
        provision=_provision_result(tmp_path, mode="docker"),
        paths=config.PerfSagePaths.for_root(tmp_path),
        launcher=launcher,
        poll_interval=0,
    )

    assert result.execution_mode == "docker"
    assert result.argv[0] == "docker"


def test_docker_mode_mounts_runs_when_outside_workdir(tmp_path: Path) -> None:
    workdir = tmp_path / "workdir"
    root = tmp_path / "perfsage"
    workdir.mkdir()
    request = _request(workdir)
    captured: dict[str, object] = {}

    def launcher(argv: list[str], cwd: Path, env: dict[str, str]) -> executor.ProcessHandle:
        captured["argv"] = argv
        return FakeProcess(root / "runs" / "run-1" / "results.jtl", [_row(0)])

    result = executor.run_test(
        request,
        provision=_provision_result(tmp_path, mode="docker"),
        paths=config.PerfSagePaths.for_root(root),
        launcher=launcher,
        poll_interval=0,
    )

    argv = result.argv
    assert isinstance(captured["argv"], list)
    runs_mount = f"{root / 'runs'}:/runs"
    assert "-v" in argv
    assert runs_mount in argv
    assert result.results_path == root / "runs" / "run-1" / "results.jtl"


def test_default_launcher_drains_large_stdout_without_deadlock(tmp_path: Path) -> None:
    flood = (
        "import sys\n"
        "chunk = b'x' * 65536\n"
        "for _ in range(64):\n"
        "    sys.stdout.buffer.write(chunk)\n"
        "    sys.stdout.buffer.flush()\n"
        "    sys.stderr.write('boom\\n')\n"
        "    sys.stderr.flush()\n"
    )
    process = executor._default_launcher([sys.executable, "-c", flood], tmp_path, {})
    try:
        deadline = time.monotonic() + 10.0
        while process.poll() is None:
            if time.monotonic() > deadline:
                process.kill()
                process.wait(timeout=5)
                raise AssertionError("default launcher deadlocked on large PIPE output")
            time.sleep(0.05)

        assert process.wait(timeout=1) == 0
        stderr_tail = executor._stream_tail(process.stderr)
        assert "boom" in stderr_tail
        stdout_tail = executor._stream_tail(process.stdout)
        assert stdout_tail  # drained buffer retained a tail
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_nonzero_exit_without_a_breach_is_a_failure(tmp_path: Path) -> None:
    request = _request(tmp_path)

    def launcher(argv: list[str], cwd: Path, env: dict[str, str]) -> executor.ProcessHandle:
        return FakeProcess(tmp_path / "runs" / "run-1" / "results.jtl", [_row(0)], exit_code=1)

    result = executor.run_test(
        request,
        provision=_provision_result(tmp_path),
        paths=config.PerfSagePaths.for_root(tmp_path),
        launcher=launcher,
        poll_interval=0,
    )

    assert result.status == "failed"
    assert result.exit_code == 1


def test_tail_samples_ignores_a_partially_written_final_line(tmp_path: Path) -> None:
    results = tmp_path / "r.jtl"
    results.write_text(HEADER + _row(0) + "1735689602000,100,GET /x,200")

    samples, offset = executor.tail_samples(results, 0)

    assert len(samples) == 1
    assert offset == len(HEADER) + len(_row(0))


def test_tail_samples_resumes_from_the_offset(tmp_path: Path) -> None:
    results = tmp_path / "r.jtl"
    results.write_text(HEADER + _row(0))
    _, offset = executor.tail_samples(results, 0)
    with results.open("a") as handle:
        handle.write(_row(1))

    samples, _ = executor.tail_samples(results, offset)

    assert len(samples) == 1
    assert samples[0].timestamp_ms == 1735689601000


def test_tail_samples_seeks_from_offset_without_rereading_prefix(tmp_path: Path) -> None:
    results = tmp_path / "r.jtl"
    prefix = HEADER + "".join(_row(i) for i in range(50))
    results.write_text(prefix)
    _, offset = executor.tail_samples(results, 0)
    with results.open("a") as handle:
        handle.write(_row(50))

    samples, new_offset = executor.tail_samples(results, offset)

    assert len(samples) == 1
    assert samples[0].timestamp_ms == 1735689600000 + 50 * 1000
    assert new_offset == offset + len(_row(50))

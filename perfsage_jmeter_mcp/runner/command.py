from __future__ import annotations

from pathlib import Path

from perfsage_jmeter_mcp import errors

DEFAULT_DOCKER_IMAGE = "justb4/jmeter:5.5"
_RUNS_MOUNT = "/runs"


def build_native_argv(
    jmeter_executable: Path,
    plan: Path,
    results: Path,
    report_dir: Path | None = None,
    properties: dict[str, str] | None = None,
) -> list[str]:
    argv = [
        str(jmeter_executable),
        "-n",
        "-t",
        str(plan),
        "-l",
        str(results),
    ]
    if report_dir is not None:
        argv.extend(["-e", "-o", str(report_dir)])
    if properties:
        for key in sorted(properties):
            argv.append(f"-J{key}={properties[key]}")
    return argv


def build_docker_argv(
    image: str,
    plan: Path,
    results: Path,
    workdir: Path,
    report_dir: Path | None = None,
    properties: dict[str, str] | None = None,
    runs_dir: Path | None = None,
) -> list[str]:
    plan_rel = _relative_to_workdir(plan, workdir, role="plan")
    results_container, mount_runs = _container_path(
        results, workdir=workdir, runs_dir=runs_dir, role="results"
    )
    report_container: str | None = None
    if report_dir is not None:
        report_container, report_needs_runs = _container_path(
            report_dir, workdir=workdir, runs_dir=runs_dir, role="report_dir"
        )
        mount_runs = mount_runs or report_needs_runs

    argv = ["docker", "run", "--rm", "-v", f"{workdir}:/work"]
    if mount_runs:
        if runs_dir is None:
            raise errors.ExecutionError(
                attempted="build docker jmeter argv",
                failure="results path is outside the mounted workdir and no runs_dir was provided",
                values={"path": str(results), "workdir": str(workdir)},
            )
        argv.extend(["-v", f"{runs_dir}:{_RUNS_MOUNT}"])
    argv.extend(["-w", "/work", image, "-n", "-t", plan_rel, "-l", results_container])
    if report_container is not None:
        argv.extend(["-e", "-o", report_container])
    if properties:
        for key in sorted(properties):
            argv.append(f"-J{key}={properties[key]}")
    return argv


def _container_path(
    path: Path,
    *,
    workdir: Path,
    runs_dir: Path | None,
    role: str,
) -> tuple[str, bool]:
    try:
        return path.relative_to(workdir).as_posix(), False
    except ValueError:
        pass
    if runs_dir is not None:
        try:
            rel = path.relative_to(runs_dir).as_posix()
            return f"{_RUNS_MOUNT}/{rel}", True
        except ValueError:
            pass
    raise errors.ExecutionError(
        attempted="build docker jmeter argv",
        failure=f"{role} path is outside the mounted workdir",
        values={"path": str(path), "workdir": str(workdir)},
    )


def _relative_to_workdir(path: Path, workdir: Path, *, role: str) -> str:
    try:
        return path.relative_to(workdir).as_posix()
    except ValueError as exc:
        raise errors.ExecutionError(
            attempted="build docker jmeter argv",
            failure=f"{role} path is outside the mounted workdir",
            values={"path": str(path), "workdir": str(workdir)},
        ) from exc

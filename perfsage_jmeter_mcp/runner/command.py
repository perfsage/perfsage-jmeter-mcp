from __future__ import annotations

from pathlib import Path

from perfsage_jmeter_mcp import errors

DEFAULT_DOCKER_IMAGE = "justb4/jmeter:5.5"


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
) -> list[str]:
    plan_rel = _relative_to_workdir(plan, workdir, role="plan")
    results_rel = _relative_to_workdir(results, workdir, role="results")
    argv = [
        "docker",
        "run",
        "--rm",
        "-v",
        f"{workdir}:/work",
        "-w",
        "/work",
        image,
        "-n",
        "-t",
        plan_rel,
        "-l",
        results_rel,
    ]
    if report_dir is not None:
        report_rel = _relative_to_workdir(report_dir, workdir, role="report_dir")
        argv.extend(["-e", "-o", report_rel])
    if properties:
        for key in sorted(properties):
            argv.append(f"-J{key}={properties[key]}")
    return argv


def _relative_to_workdir(path: Path, workdir: Path, *, role: str) -> str:
    try:
        return path.relative_to(workdir).as_posix()
    except ValueError as exc:
        raise errors.ExecutionError(
            attempted="build docker jmeter argv",
            failure=f"{role} path is outside the mounted workdir",
            values={"path": str(path), "workdir": str(workdir)},
        ) from exc

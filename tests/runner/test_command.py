from __future__ import annotations

from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.runner import command


def test_native_argv_runs_non_gui_with_plan_and_results() -> None:
    argv = command.build_native_argv(Path("/jm/bin/jmeter"), Path("/w/p.jmx"), Path("/w/r.jtl"))

    assert argv == ["/jm/bin/jmeter", "-n", "-t", "/w/p.jmx", "-l", "/w/r.jtl"]


def test_native_argv_adds_the_html_report_flags() -> None:
    argv = command.build_native_argv(
        Path("/jm/bin/jmeter"), Path("/w/p.jmx"), Path("/w/r.jtl"), report_dir=Path("/w/html")
    )

    assert argv[-3:] == ["-e", "-o", "/w/html"]


def test_native_argv_passes_properties_sorted_by_key() -> None:
    argv = command.build_native_argv(
        Path("/jm/bin/jmeter"),
        Path("/w/p.jmx"),
        Path("/w/r.jtl"),
        properties={"threads": "10", "duration": "60"},
    )

    assert "-Jduration=60" in argv
    assert argv.index("-Jduration=60") < argv.index("-Jthreads=10")


def test_docker_argv_mounts_the_workdir_and_uses_relative_paths() -> None:
    argv = command.build_docker_argv(
        command.DEFAULT_DOCKER_IMAGE, Path("/w/p.jmx"), Path("/w/out/r.jtl"), workdir=Path("/w")
    )

    assert argv[:8] == [
        "docker",
        "run",
        "--rm",
        "-v",
        "/w:/work",
        "-w",
        "/work",
        command.DEFAULT_DOCKER_IMAGE,
    ]
    assert "-t" in argv and "p.jmx" in argv
    assert "out/r.jtl" in argv


def test_docker_argv_rejects_paths_outside_the_mounted_workdir() -> None:
    with pytest.raises(errors.ExecutionError):
        command.build_docker_argv(
            command.DEFAULT_DOCKER_IMAGE,
            Path("/elsewhere/p.jmx"),
            Path("/w/r.jtl"),
            workdir=Path("/w"),
        )


def test_docker_argv_mounts_runs_dir_when_results_outside_workdir() -> None:
    argv = command.build_docker_argv(
        command.DEFAULT_DOCKER_IMAGE,
        Path("/w/p.jmx"),
        Path("/perfsage/runs/run-1/results.jtl"),
        workdir=Path("/w"),
        report_dir=Path("/perfsage/runs/run-1/html"),
        runs_dir=Path("/perfsage/runs"),
    )

    assert "-v" in argv
    assert f"{Path('/perfsage/runs')}:/runs" in argv or "/perfsage/runs:/runs" in argv
    assert "/runs/run-1/results.jtl" in argv
    assert "/runs/run-1/html" in argv
    assert argv.count("-v") == 2

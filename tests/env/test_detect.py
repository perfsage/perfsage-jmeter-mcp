from __future__ import annotations

import sys
from pathlib import Path

import pytest

from perfsage_jmeter_mcp import config
from perfsage_jmeter_mcp.env import detect

JAVA_21_OUTPUT = """openjdk version "21.0.4" 2024-07-16 LTS
OpenJDK Runtime Environment Temurin-21.0.4+7 (build 21.0.4+7-LTS)
OpenJDK 64-Bit Server VM Temurin-21.0.4+7 (build 21.0.4+7-LTS, mixed mode)"""

JAVA_8_OUTPUT = """java version "1.8.0_392"
Java(TM) SE Runtime Environment (build 1.8.0_392-b08)"""

JAVA_15_OUTPUT = """openjdk version "15.0.2" 2021-01-19
OpenJDK Runtime Environment Zulu15.29+15-CA (build 15.0.2+7)"""

JMETER_BANNER = """    _    ____   _    ____ _   _ _____       _ __  __ _____ _____ _____ ____
   / \\  |  _ \\ / \\  / ___| | | | ____|     | |  \\/  | ____|_   _| ____|  _ \\
 5.6.3
Copyright (c) 1999-2024 The Apache Software Foundation"""


def test_parses_modern_java_major_version() -> None:
    assert detect.parse_java_major(JAVA_21_OUTPUT) == 21


def test_parses_legacy_java_major_version() -> None:
    assert detect.parse_java_major(JAVA_8_OUTPUT) == 8


def test_returns_none_when_java_version_is_unreadable() -> None:
    assert detect.parse_java_major("command not found: java") is None


def test_parses_jmeter_version_from_banner() -> None:
    assert detect.parse_jmeter_version(JMETER_BANNER) == "5.6.3"


def test_returns_none_when_jmeter_banner_has_no_version() -> None:
    assert detect.parse_jmeter_version("zsh: command not found: jmeter") is None


def test_detects_installed_and_missing_plugins(tmp_path: Path) -> None:
    ext = tmp_path / "lib" / "ext"
    ext.mkdir(parents=True)
    (ext / "jmeter-plugins-casutg-2.10.jar").write_bytes(b"")
    (ext / "perfsage-slo-reporter-0.1.0.jar").write_bytes(b"")

    status = detect.detect_plugins(tmp_path)

    assert "jpgc-casutg" in status.installed
    assert "perfsage-slo-reporter" in status.installed
    assert "jpgc-tst" in status.missing
    assert status.ext_dir == ext


def test_detects_perfsage_slo_reporter_from_realistic_jar_name(tmp_path: Path) -> None:
    """perfsage-slo-reporter (no jpgc- prefix) must be detected from its real jar name."""
    ext = tmp_path / "lib" / "ext"
    ext.mkdir(parents=True)
    (ext / "perfsage-slo-reporter-0.1.0.jar").write_bytes(b"")

    status = detect.detect_plugins(tmp_path, required=("perfsage-slo-reporter",))

    assert status.installed == ("perfsage-slo-reporter",)
    assert status.missing == ()


def test_reports_missing_plugins_when_ext_dir_absent(tmp_path: Path) -> None:
    status = detect.detect_plugins(tmp_path)

    assert status.installed == ()
    assert set(status.missing) == set(config.REQUIRED_PLUGINS)


def test_environment_is_ready_when_java_jmeter_and_plugins_are_satisfied(tmp_path: Path) -> None:
    jmeter_home = tmp_path / "jmeter" / config.JMETER_DIR_NAME
    ext = jmeter_home / "lib" / "ext"
    ext.mkdir(parents=True)
    for jar in ("casutg", "tst", "json", "dummy"):
        (ext / f"jmeter-plugins-{jar}-1.0.jar").write_bytes(b"")
    (ext / "perfsage-slo-reporter-0.1.0.jar").write_bytes(b"")
    bin_dir = jmeter_home / "bin"
    bin_dir.mkdir()
    (bin_dir / "jmeter").write_text("#!/bin/sh\n")
    java_home = tmp_path / "jdk" / "current"
    (java_home / "bin").mkdir(parents=True)
    (java_home / "bin" / "java").write_text("#!/bin/sh\n")

    def runner(argv: list[str]) -> tuple[int, str, str]:
        if argv[0].endswith("java"):
            return 0, "", JAVA_21_OUTPUT
        if argv[0].endswith("jmeter"):
            return 0, JMETER_BANNER, ""
        if argv[0] == "docker":
            return 0, "Docker version 24.0.0", ""
        raise AssertionError(f"unexpected command {argv}")

    report = detect.detect_environment(
        config.PerfSagePaths.for_root(tmp_path), runner=runner, env={}
    )

    assert report.java.major == 21
    assert report.java.supported is True
    assert report.jmeter.version == "5.6.3"
    assert report.plugins.missing == ()
    assert report.docker_available is True
    assert report.ready is True
    assert report.problems == ()


def test_unsupported_java_version_makes_environment_not_ready(tmp_path: Path) -> None:
    def runner(argv: list[str]) -> tuple[int, str, str]:
        if argv[0].endswith("java"):
            return 0, "", JAVA_15_OUTPUT
        return 127, "", "not found"

    report = detect.detect_environment(
        config.PerfSagePaths.for_root(tmp_path),
        runner=runner,
        env={"JAVA_HOME": "/opt/java-15"},
    )

    assert report.java.major == 15
    assert report.java.supported is False
    assert report.ready is False
    assert any("java" in problem.lower() for problem in report.problems)


def test_report_serialises_to_a_json_safe_dict(tmp_path: Path) -> None:
    def runner(argv: list[str]) -> tuple[int, str, str]:
        return 127, "", "not found"

    report = detect.detect_environment(
        config.PerfSagePaths.for_root(tmp_path), runner=runner, env={}
    )
    payload = report.to_dict()

    import json

    assert json.dumps(payload)
    assert payload["ready"] is False
    assert payload["java"]["present"] is False


# ── _detect_java fallthrough ─────────────────────────────────────────────────


def test_java_home_broken_binary_falls_through_to_path(tmp_path: Path) -> None:
    """JAVA_HOME with a failing binary must fall through and resolve via PATH."""
    broken_home = tmp_path / "broken_java"
    (broken_home / "bin").mkdir(parents=True)
    (broken_home / "bin" / "java").write_text("#!/bin/sh\n")

    good_bin_dir = tmp_path / "good_java" / "bin"
    good_bin_dir.mkdir(parents=True)
    good_exe = good_bin_dir / "java"
    good_exe.write_text("#!/bin/sh\n")
    good_exe.chmod(0o755)

    def runner(argv: list[str]) -> tuple[int, str, str]:
        exe = argv[0]
        if exe == str(broken_home / "bin" / "java"):
            return 1, "", "broken: cannot start"
        if exe == str(good_exe):
            return 0, "", JAVA_21_OUTPUT
        if argv[0] == "docker":
            return 127, "", ""
        raise AssertionError(f"unexpected command: {argv}")

    report = detect.detect_environment(
        config.PerfSagePaths.for_root(tmp_path),
        runner=runner,
        env={"JAVA_HOME": str(broken_home), "PATH": str(good_bin_dir)},
    )

    assert report.java.major == 21
    assert report.java.supported is True
    assert report.java.home == tmp_path / "good_java"
    assert report.java.present is True


# ── Finding 1: _detect_jmeter fallthrough ────────────────────────────────────


def test_jmeter_home_broken_binary_falls_through_to_path(tmp_path: Path) -> None:
    """JMETER_HOME with a failing binary must fall through and resolve via PATH."""
    # A JMETER_HOME whose jmeter exits non-zero with no parseable version
    broken_home = tmp_path / "broken_jmeter"
    (broken_home / "bin").mkdir(parents=True)
    (broken_home / "bin" / "jmeter").write_text("#!/bin/sh\n")

    # A working jmeter reachable via PATH (must be executable for shutil.which)
    good_bin_dir = tmp_path / "good_jmeter" / "bin"
    good_bin_dir.mkdir(parents=True)
    good_exe = good_bin_dir / "jmeter"
    good_exe.write_text("#!/bin/sh\n")
    good_exe.chmod(0o755)

    def runner(argv: list[str]) -> tuple[int, str, str]:
        exe = argv[0]
        if exe == str(broken_home / "bin" / "jmeter"):
            return 1, "", "broken: cannot start"
        if exe == str(good_exe):
            return 0, JMETER_BANNER, ""
        if argv[0] == "docker":
            return 127, "", ""
        raise AssertionError(f"unexpected command: {argv}")

    report = detect.detect_environment(
        config.PerfSagePaths.for_root(tmp_path),
        runner=runner,
        env={"JMETER_HOME": str(broken_home), "PATH": str(good_bin_dir)},
    )

    assert report.jmeter.version == "5.6.3"
    assert report.jmeter.home == tmp_path / "good_jmeter"
    assert report.jmeter.present is True


def test_all_jmeter_candidates_fail_problem_has_no_literal_none(tmp_path: Path) -> None:
    """When every candidate fails, problems must not contain the literal string 'None'."""

    def runner(argv: list[str]) -> tuple[int, str, str]:
        return 1, "", "broken"

    report = detect.detect_environment(
        config.PerfSagePaths.for_root(tmp_path),
        runner=runner,
        env={"JMETER_HOME": str(tmp_path / "fake_jmeter")},
    )

    for problem in report.problems:
        assert "None" not in problem, f"Problem contains literal None: {problem!r}"


# ── Finding 2: HostPlatform.current() ────────────────────────────────────────


def test_host_platform_current_returns_valid_values() -> None:
    host = detect.HostPlatform.current()
    assert host.system in {"darwin", "linux", "windows"}
    assert host.arch in {"x64", "aarch64"}


def test_make_runner_passes_env_overrides_to_the_child(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PERFSAGE_INHERITED", "kept")
    runner = detect.make_runner(env={"PERFSAGE_OVERRIDE": "set"})

    code, stdout, _ = runner(
        [
            sys.executable,
            "-c",
            "import os; print(os.environ['PERFSAGE_INHERITED'], os.environ['PERFSAGE_OVERRIDE'])",
        ]
    )

    assert (code, stdout.strip()) == (0, "kept set")


def test_make_runner_reports_a_timeout_as_124_not_missing_command() -> None:
    runner = detect.make_runner(timeout=1)

    code, _, stderr = runner([sys.executable, "-c", "import time; time.sleep(5)"])

    assert code == 124
    assert "timed out" in stderr


@pytest.mark.parametrize("kind", ["not_executable", "directory", "wrong_format"])
def test_make_runner_reports_an_unrunnable_command_as_126(tmp_path: Path, kind: str) -> None:
    target = tmp_path / "tool"
    if kind == "directory":
        target.mkdir()
    else:
        target.write_bytes(b"\x00\x01\x02 not a program")
        target.chmod(0o755 if kind == "wrong_format" else 0o644)

    code, stdout, stderr = detect.make_runner()([str(target)])

    assert (code, stdout) == (126, "")
    assert str(target) in stderr


def test_make_runner_decodes_utf8_and_replaces_bad_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}
    real_run = detect.subprocess.run

    def spy(argv: list[str], **kwargs: object) -> object:
        seen.update(kwargs)
        return real_run(argv, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(detect.subprocess, "run", spy)

    code, stdout, _ = detect.make_runner()(
        [sys.executable, "-c", r"import sys; sys.stdout.buffer.write(b'caf\xc3\xa9 \xff')"]
    )

    assert (code, stdout) == (0, "café \ufffd")
    assert (seen["encoding"], seen["errors"]) == ("utf-8", "replace")

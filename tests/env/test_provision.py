from __future__ import annotations

from pathlib import Path

import pytest

from perfsage_jmeter_mcp import config
from perfsage_jmeter_mcp.env import detect, provision

JAVA_21 = 'openjdk version "21.0.4" 2024-07-16 LTS'
JAVA_15 = 'openjdk version "15.0.2" 2021-01-19'
JMETER_563 = "Copyright\n 5.6.3\n"


def _healthy_runner(argv: list[str]) -> tuple[int, str, str]:
    if argv[0].endswith("java"):
        return 0, "", JAVA_21
    if argv[0].endswith("jmeter"):
        return 0, JMETER_563, ""
    if argv[0] == "docker":
        return 0, "Docker version 24.0.0", ""
    return 0, "", ""


def _seed_managed_install(paths: config.PerfSagePaths) -> None:
    jmeter_home = paths.jmeter / config.JMETER_DIR_NAME
    ext = jmeter_home / "lib" / "ext"
    ext.mkdir(parents=True)
    for plugin in ("casutg", "tst", "json", "dummy"):
        (ext / f"jmeter-plugins-{plugin}-1.0.jar").write_bytes(b"")
    (ext / "perfsage-slo-reporter-0.1.0.jar").write_bytes(b"")
    (jmeter_home / "bin").mkdir()
    (jmeter_home / "bin" / "jmeter").write_text("#!/bin/sh\n")
    java_bin = paths.jdk / "current" / "bin"
    java_bin.mkdir(parents=True)
    (java_bin / "java").write_text("#!/bin/sh\n")


def test_healthy_environment_reports_already_satisfied_and_downloads_nothing(tmp_path: Path) -> None:  # noqa: E501
    paths = config.PerfSagePaths.for_root(tmp_path)
    paths.ensure()
    _seed_managed_install(paths)
    fetched: list[str] = []

    def fetcher(url: str, destination: Path) -> None:
        fetched.append(url)

    result = provision.ensure_environment(paths, runner=_healthy_runner, fetcher=fetcher, env={})

    assert result.ready is True
    assert result.execution_mode == "native"
    assert fetched == []
    assert {action.action for action in result.actions} == {"already_satisfied"}


def test_force_docker_selects_docker_when_available_even_if_native_ready(tmp_path: Path) -> None:
    paths = config.PerfSagePaths.for_root(tmp_path)
    paths.ensure()
    _seed_managed_install(paths)

    result = provision.ensure_environment(
        paths, runner=_healthy_runner, fetcher=lambda u, d: None, env={}, force_docker=True
    )

    assert result.ready is True
    assert result.execution_mode == "docker"
    assert any(a.action == "forced" for a in result.actions)


def test_force_docker_fails_when_docker_unavailable(tmp_path: Path) -> None:
    paths = config.PerfSagePaths.for_root(tmp_path)
    paths.ensure()
    _seed_managed_install(paths)

    def runner(argv: list[str]) -> tuple[int, str, str]:
        if argv[0] == "docker":
            return 127, "", "not found"
        return _healthy_runner(argv)

    result = provision.ensure_environment(
        paths, runner=runner, fetcher=lambda u, d: None, env={}, force_docker=True
    )

    assert result.ready is False
    assert result.execution_mode == "docker"


def test_unsupported_java_triggers_a_managed_jdk_install(tmp_path: Path) -> None:
    paths = config.PerfSagePaths.for_root(tmp_path)
    paths.ensure()
    jmeter_home = paths.jmeter / config.JMETER_DIR_NAME
    ext = jmeter_home / "lib" / "ext"
    ext.mkdir(parents=True)
    for plugin in ("casutg", "tst", "json", "dummy"):
        (ext / f"jmeter-plugins-{plugin}-1.0.jar").write_bytes(b"")
    (ext / "perfsage-slo-reporter-0.1.0.jar").write_bytes(b"")
    (jmeter_home / "bin").mkdir()
    (jmeter_home / "bin" / "jmeter").write_text("#!/bin/sh\n")
    fetched: list[str] = []

    def fetcher(url: str, destination: Path) -> None:
        fetched.append(url)
        _write_fake_jdk_archive(destination)

    def runner(argv: list[str]) -> tuple[int, str, str]:
        if argv[0].endswith("java"):
            managed = str(paths.jdk)
            return (0, "", JAVA_21) if managed in argv[0] else (0, "", JAVA_15)
        if argv[0].endswith("jmeter"):
            return 0, JMETER_563, ""
        return 0, "", ""

    result = provision.ensure_environment(
        paths, runner=runner, fetcher=fetcher, env={"JAVA_HOME": "/opt/java-15"}
    )

    assert any("adoptium" in url for url in fetched)
    assert any(a.component == "java" and a.action == "installed" for a in result.actions)
    assert result.ready is True


def test_downloads_disabled_falls_back_to_docker_and_says_so(tmp_path: Path) -> None:
    paths = config.PerfSagePaths.for_root(tmp_path)
    paths.ensure()

    def runner(argv: list[str]) -> tuple[int, str, str]:
        if argv[0] == "docker":
            return 0, "Docker version 24.0.0", ""
        return 127, "", "not found"

    result = provision.ensure_environment(paths, runner=runner, env={}, allow_download=False)

    assert result.execution_mode == "docker"
    assert any(action.action == "fallback" for action in result.actions)
    assert result.ready is True


def test_no_java_no_downloads_no_docker_is_not_ready(tmp_path: Path) -> None:
    paths = config.PerfSagePaths.for_root(tmp_path)
    paths.ensure()

    def runner(argv: list[str]) -> tuple[int, str, str]:
        return 127, "", "not found"

    result = provision.ensure_environment(paths, runner=runner, env={}, allow_download=False)

    assert result.ready is False
    assert any(action.action == "failed" for action in result.actions)
    assert "docker" in result.to_dict()["actions"].__str__().lower()


def _write_fake_jdk_archive(destination: Path) -> None:
    import tarfile
    import tempfile

    with tempfile.TemporaryDirectory() as staging:
        root = Path(staging) / "jdk-21.0.4+7"
        (root / "bin").mkdir(parents=True)
        (root / "bin" / "java").write_text("#!/bin/sh\n")
        with tarfile.open(destination, "w:gz") as tar:
            tar.add(root, arcname="jdk-21.0.4+7")


def test_plugin_install_runner_uses_600s_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ensure_environment must construct a 600 s runner for plugin install when runner=None."""
    paths = config.PerfSagePaths.for_root(tmp_path)
    paths.ensure()
    # No managed install; detection falls through to "not found" for everything.

    captured_timeouts: list[int] = []
    original_make_runner = detect.make_runner

    def spy_make_runner(timeout: int = 30) -> detect.CommandRunner:
        captured_timeouts.append(timeout)
        # Return the real runner — but since no managed binaries exist and env={},
        # subprocess calls simply return 127 for missing executables.
        return original_make_runner(timeout)

    monkeypatch.setattr(detect, "make_runner", spy_make_runner)
    monkeypatch.setattr(provision, "make_runner", spy_make_runner)

    provision.ensure_environment(
        paths, runner=None, fetcher=lambda u, d: None, env={}, allow_download=False
    )

    assert 600 in captured_timeouts, (
        f"Expected a 600 s install runner to be constructed, got timeouts: {captured_timeouts}"
    )


def test_windows_temurin_archive_uses_zip_extension(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Temurin archive cached for Windows must be named .zip, not .tar.gz."""
    paths = config.PerfSagePaths.for_root(tmp_path)
    paths.ensure()

    # Managed JMeter + all plugins present — only Java needs provisioning.
    jmeter_home = paths.jmeter / config.JMETER_DIR_NAME
    ext = jmeter_home / "lib" / "ext"
    ext.mkdir(parents=True)
    for plugin in ("casutg", "tst", "json", "dummy"):
        (ext / f"jmeter-plugins-{plugin}-1.0.jar").write_bytes(b"")
    (ext / "perfsage-slo-reporter-0.1.0.jar").write_bytes(b"")
    (jmeter_home / "bin").mkdir()
    (jmeter_home / "bin" / "jmeter").write_text("#!/bin/sh\n")

    monkeypatch.setattr(
        detect.HostPlatform,
        "current",
        lambda: detect.HostPlatform("windows", "x64"),
    )

    fetched: list[Path] = []

    def fetcher(url: str, destination: Path) -> None:
        fetched.append(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"stub")

    def runner(argv: list[str]) -> tuple[int, str, str]:
        # No Java on the system; valid JMeter on managed path; no Docker.
        if "jmeter" in str(argv[0]):
            return 0, "5.6.3\n", ""
        if argv[0] == "docker":
            return 127, "", ""
        return 127, "", "not found"

    provision.ensure_environment(paths, runner=runner, fetcher=fetcher, env={})

    temurin_archives = [p for p in fetched if "temurin" in p.name.lower()]
    assert temurin_archives, "Expected a Temurin archive to be fetched"
    assert temurin_archives[0].suffix == ".zip", (
        f"Expected .zip for Windows Temurin archive, got {temurin_archives[0].suffix}"
    )

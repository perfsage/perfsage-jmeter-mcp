from __future__ import annotations

import dataclasses
import os
import shutil
from collections.abc import Mapping
from typing import Any

from perfsage_jmeter_mcp import config, errors
from perfsage_jmeter_mcp.env import detect
from perfsage_jmeter_mcp.env.detect import (
    CommandRunner,
    EnvironmentReport,
    HostPlatform,
    make_runner,
)
from perfsage_jmeter_mcp.env.downloader import (
    Fetcher,
    download,
    extract,
    java_home_of,
    jmeter_archive_url,
    jmeter_checksum_url,
    temurin_url,
    verify_checksum,
)
from perfsage_jmeter_mcp.env.plugins import install_plugins, repair_ext_jar_manifests

_PLUGIN_INSTALL_TIMEOUT = 600  # seconds; plugin jars download from Maven Central


@dataclasses.dataclass(frozen=True)
class ProvisionAction:
    component: str
    action: str  # "already_satisfied" | "installed" | "repaired" | "fallback" | "failed"
    detail: str


@dataclasses.dataclass(frozen=True)
class ProvisionResult:
    report: EnvironmentReport
    actions: tuple[ProvisionAction, ...]
    ready: bool
    execution_mode: str  # "native" | "docker"

    def to_dict(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "execution_mode": self.execution_mode,
            "actions": [
                {"component": a.component, "action": a.action, "detail": a.detail}
                for a in self.actions
            ],
            "report": self.report.to_dict(),
        }


def _provision_java(
    paths: config.PerfSagePaths,
    report: detect.EnvironmentReport,
    runner: CommandRunner,
    fetcher: Fetcher | None,
    host_platform: HostPlatform,
    allow_download: bool,
) -> ProvisionAction:
    if report.java.supported:
        return ProvisionAction(
            component="java",
            action="already_satisfied",
            detail=f"Java {report.java.major} at {report.java.home}",
        )

    managed_current = paths.jdk / "current"
    if (managed_current / "bin" / "java").exists():
        return ProvisionAction(
            component="java",
            action="repaired",
            detail=f"Using existing managed JDK at {managed_current}",
        )

    if not allow_download:
        return ProvisionAction(
            component="java",
            action="failed",
            detail="Java not available and downloads are disabled",
        )

    feature = config.JDK_FEATURE_VERSION
    url = temurin_url(host_platform, feature)
    archive_ext = ".zip" if host_platform.system == "windows" else ".tar.gz"
    archive_path = paths.cache / f"temurin-{feature}{archive_ext}"
    try:
        download(url, archive_path, fetcher=fetcher)
        extract_root = paths.jdk / f"temurin-{feature}"
        extracted = extract(archive_path, extract_root)
        jdk_home = java_home_of(extracted)
        current_link = paths.jdk / "current"
        if current_link.is_symlink():
            current_link.unlink()
        elif current_link.exists():
            shutil.rmtree(current_link)
        try:
            current_link.symlink_to(jdk_home)
        except OSError:
            shutil.copytree(str(jdk_home), str(current_link))
        return ProvisionAction(
            component="java",
            action="installed",
            detail=f"Temurin JDK {feature} installed to {current_link}",
        )
    except errors.ProvisioningError as exc:
        return ProvisionAction(component="java", action="failed", detail=str(exc))
    except Exception as exc:
        return ProvisionAction(component="java", action="failed", detail=str(exc))


def _provision_jmeter(
    paths: config.PerfSagePaths,
    report: detect.EnvironmentReport,
    fetcher: Fetcher | None,
    allow_download: bool,
) -> ProvisionAction:
    if report.jmeter.supported:
        return ProvisionAction(
            component="jmeter",
            action="already_satisfied",
            detail=f"JMeter {report.jmeter.version} at {report.jmeter.home}",
        )

    managed_jmeter = paths.jmeter / config.JMETER_DIR_NAME / "bin" / "jmeter"
    if managed_jmeter.exists():
        return ProvisionAction(
            component="jmeter",
            action="repaired",
            detail=f"Using existing managed JMeter at {paths.jmeter / config.JMETER_DIR_NAME}",
        )

    if not allow_download:
        return ProvisionAction(
            component="jmeter",
            action="failed",
            detail="JMeter not available and downloads are disabled",
        )

    version = config.JMETER_VERSION
    archive_path = paths.cache / f"apache-jmeter-{version}.tgz"
    checksum_path = paths.cache / f"apache-jmeter-{version}.tgz.sha512"
    try:
        download(jmeter_archive_url(version), archive_path, fetcher=fetcher)
        download(jmeter_checksum_url(version), checksum_path, fetcher=fetcher)
        verify_checksum(archive_path, checksum_path.read_text().strip())
        extract(archive_path, paths.jmeter)
        return ProvisionAction(
            component="jmeter",
            action="installed",
            detail=f"JMeter {version} installed to {paths.jmeter}",
        )
    except errors.ProvisioningError as exc:
        return ProvisionAction(component="jmeter", action="failed", detail=str(exc))
    except Exception as exc:
        return ProvisionAction(component="jmeter", action="failed", detail=str(exc))


def _provision_plugins(
    paths: config.PerfSagePaths,
    report: detect.EnvironmentReport,
    runner: CommandRunner,
    fetcher: Fetcher | None,
) -> ProvisionAction:
    if not report.plugins.missing:
        return ProvisionAction(
            component="plugins",
            action="already_satisfied",
            detail=f"All plugins present: {', '.join(report.plugins.installed)}",
        )

    if report.jmeter.home is None:
        return ProvisionAction(
            component="plugins",
            action="failed",
            detail="JMeter not available; cannot install plugins",
        )

    managed_java = paths.jdk / "current" / "bin" / "java"
    java_exec = managed_java if managed_java.exists() else None

    try:
        install_plugins(
            report.jmeter.home,
            list(report.plugins.missing),
            runner=runner,
            fetcher=fetcher,
            java_executable=java_exec,
        )
        return ProvisionAction(
            component="plugins",
            action="installed",
            detail=f"Installed: {', '.join(report.plugins.missing)}",
        )
    except errors.ProvisioningError as exc:
        return ProvisionAction(component="plugins", action="failed", detail=str(exc))
    except Exception as exc:
        return ProvisionAction(component="plugins", action="failed", detail=str(exc))


def ensure_environment(
    paths: config.PerfSagePaths,
    *,
    runner: CommandRunner | None = None,
    fetcher: Fetcher | None = None,
    env: Mapping[str, str] | None = None,
    allow_download: bool = True,
    force_docker: bool = False,
) -> ProvisionResult:
    """Detect and heal the JMeter runtime environment.

    Never raises for an unprovisionable host — returns a ``ProvisionResult`` whose
    ``actions`` explain any failure.  Only raises on programmer error (e.g. paths
    that cannot be created).

    When ``force_docker`` is true and Docker is available, ``execution_mode`` is
    ``docker`` even if the native runtime is ready. When Docker is unavailable,
    returns ``ready=False``.
    """
    effective_runner: CommandRunner = runner if runner is not None else make_runner(30)
    install_runner: CommandRunner = (
        runner if runner is not None else make_runner(_PLUGIN_INSTALL_TIMEOUT)
    )
    effective_env: Mapping[str, str] = env if env is not None else os.environ
    host_platform = HostPlatform.current()

    report = detect.detect_environment(paths, runner=effective_runner, env=effective_env)

    java_action = _provision_java(
        paths, report, effective_runner, fetcher, host_platform, allow_download
    )
    jmeter_action = _provision_jmeter(paths, report, fetcher, allow_download)

    report2 = detect.detect_environment(paths, runner=effective_runner, env=effective_env)
    plugins_action = _provision_plugins(paths, report2, install_runner, fetcher)

    actions: list[ProvisionAction] = [java_action, jmeter_action, plugins_action]

    # Repair broken plugin jars (e.g. perfsage-slo-reporter 0.1.0 ships without MANIFEST.MF).
    jmeter_home = report2.jmeter.home
    if jmeter_home is None:
        refreshed = detect.detect_environment(paths, runner=effective_runner, env=effective_env)
        jmeter_home = refreshed.jmeter.home
    if jmeter_home is not None:
        repaired_jars = repair_ext_jar_manifests(jmeter_home)
        if repaired_jars:
            actions.append(
                ProvisionAction(
                    component="plugins",
                    action="repaired",
                    detail=(
                        "Injected MANIFEST.MF into: "
                        + ", ".join(path.name for path in repaired_jars)
                    ),
                )
            )

    final_report = detect.detect_environment(paths, runner=effective_runner, env=effective_env)

    if force_docker:
        if final_report.docker_available:
            actions.append(
                ProvisionAction(
                    component="runtime",
                    action="forced",
                    detail="force_docker=true; using docker execution_mode",
                )
            )
            return ProvisionResult(
                report=final_report,
                actions=tuple(actions),
                ready=True,
                execution_mode="docker",
            )
        actions.append(
            ProvisionAction(
                component="runtime",
                action="failed",
                detail="force_docker=true but docker is not available",
            )
        )
        return ProvisionResult(
            report=final_report,
            actions=tuple(actions),
            ready=False,
            execution_mode="docker",
        )

    if final_report.ready:
        return ProvisionResult(
            report=final_report,
            actions=tuple(actions),
            ready=True,
            execution_mode="native",
        )

    if final_report.docker_available:
        failed = [a.component for a in actions if a.action == "failed"]
        actions.append(
            ProvisionAction(
                component="runtime",
                action="fallback",
                detail=f"Native provisioning incomplete for {failed}; using docker fallback",
            )
        )
        return ProvisionResult(
            report=final_report,
            actions=tuple(actions),
            ready=True,
            execution_mode="docker",
        )

    actions.append(
        ProvisionAction(
            component="runtime",
            action="failed",
            detail="Cannot provision natively and docker is not available",
        )
    )
    return ProvisionResult(
        report=final_report,
        actions=tuple(actions),
        ready=False,
        execution_mode="native",
    )

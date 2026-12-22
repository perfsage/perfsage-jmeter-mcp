from __future__ import annotations

import dataclasses
import os
import platform
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TypeAlias

from perfsage_jmeter_mcp import config

CommandRunner: TypeAlias = Callable[[list[str]], tuple[int, str, str]]


def make_runner(timeout: int = 30, env: Mapping[str, str] | None = None) -> CommandRunner:
    """Return a :data:`CommandRunner` with *timeout* and *env* overrides baked in.

    As in a POSIX shell, a missing executable exits 127, one that cannot be executed
    exits 126 and a timeout exits 124. Output is decoded as UTF-8 on every platform.
    """

    def _runner(argv: list[str]) -> tuple[int, str, str]:
        child_env = {**os.environ, **env} if env else None
        try:
            result = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=child_env,
            )
            return result.returncode, result.stdout, result.stderr
        except FileNotFoundError as exc:
            return 127, "", str(exc)
        except OSError as exc:
            return 126, "", str(exc)
        except subprocess.TimeoutExpired as exc:
            return 124, "", str(exc)

    return _runner


_default_runner: CommandRunner = make_runner(30)


@dataclasses.dataclass(frozen=True)
class HostPlatform:
    system: str  # "darwin" | "linux" | "windows"
    arch: str  # "x64" | "aarch64"

    @classmethod
    def current(cls) -> HostPlatform:
        sys_name = platform.system().lower()
        if sys_name == "darwin":
            system = "darwin"
        elif sys_name == "linux":
            system = "linux"
        else:
            system = "windows"

        machine = platform.machine().lower()
        arch = "x64" if machine in ("x86_64", "amd64") else "aarch64"

        return cls(system=system, arch=arch)


def parse_java_major(version_output: str) -> int | None:
    """Parse the major Java version from the output of `java -version`.

    Handles both legacy (1.8.0_392) and modern (21.0.4) version strings.
    """
    m = re.search(r'version "(\d+)(?:\.(\d+))?', version_output)
    if not m:
        return None
    first = int(m.group(1))
    if first == 1 and m.group(2) is not None:
        return int(m.group(2))
    return first


def parse_jmeter_version(version_output: str) -> str | None:
    """Parse the JMeter version from the ASCII-art banner output of `jmeter --version`."""
    for line in version_output.splitlines():
        if "Copyright" in line:
            continue
        m = re.search(r"\b(\d+\.\d+(?:\.\d+)?)\b", line)
        if m:
            return m.group(1)
    return None


@dataclasses.dataclass(frozen=True)
class JavaStatus:
    present: bool
    home: Path | None
    executable: Path | None
    major: int | None
    supported: bool
    detail: str


@dataclasses.dataclass(frozen=True)
class JMeterStatus:
    present: bool
    home: Path | None
    executable: Path | None
    version: str | None
    supported: bool
    detail: str


@dataclasses.dataclass(frozen=True)
class PluginStatus:
    installed: tuple[str, ...]
    missing: tuple[str, ...]
    ext_dir: Path | None


@dataclasses.dataclass(frozen=True)
class EnvironmentReport:
    platform: HostPlatform
    java: JavaStatus
    jmeter: JMeterStatus
    plugins: PluginStatus
    docker_available: bool
    ready: bool
    problems: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict (all Path values converted to strings)."""

        def _p(path: Path | None) -> str | None:
            return str(path) if path is not None else None

        return {
            "platform": {
                "system": self.platform.system,
                "arch": self.platform.arch,
            },
            "java": {
                "present": self.java.present,
                "home": _p(self.java.home),
                "executable": _p(self.java.executable),
                "major": self.java.major,
                "supported": self.java.supported,
                "detail": self.java.detail,
            },
            "jmeter": {
                "present": self.jmeter.present,
                "home": _p(self.jmeter.home),
                "executable": _p(self.jmeter.executable),
                "version": self.jmeter.version,
                "supported": self.jmeter.supported,
                "detail": self.jmeter.detail,
            },
            "plugins": {
                "installed": list(self.plugins.installed),
                "missing": list(self.plugins.missing),
                "ext_dir": _p(self.plugins.ext_dir),
            },
            "docker_available": self.docker_available,
            "ready": self.ready,
            "problems": list(self.problems),
        }


def detect_plugins(
    jmeter_home: Path,
    required: Sequence[str] = config.REQUIRED_PLUGINS,
) -> PluginStatus:
    """Inspect <jmeter_home>/lib/ext/*.jar to determine installed and missing plugins."""
    ext_dir = jmeter_home / "lib" / "ext"
    if not ext_dir.is_dir():
        return PluginStatus(installed=(), missing=tuple(required), ext_dir=None)

    jar_names = [jar.name.lower() for jar in ext_dir.glob("*.jar")]
    installed: list[str] = []
    missing: list[str] = []

    for plugin_id in required:
        stem = plugin_id.removeprefix("jpgc-")
        if any(stem in jar_name for jar_name in jar_names):
            installed.append(plugin_id)
        else:
            missing.append(plugin_id)

    return PluginStatus(installed=tuple(installed), missing=tuple(missing), ext_dir=ext_dir)


def _probe_java(executable: Path, runner: CommandRunner) -> tuple[int | None, str]:
    """Run `<executable> -version` and return (major_version, detail_line).

    Returns (None, detail) when the version cannot be determined.
    """
    rc, stdout, stderr = runner([str(executable), "-version"])
    output = stdout + "\n" + stderr
    major = parse_java_major(output)
    if major is None:
        return None, f"java -version exited {rc}: {output.strip()[:120]!r}"
    first_line = output.strip().splitlines()[0] if output.strip() else str(executable)
    return major, first_line


def _detect_java(
    paths: config.PerfSagePaths,
    runner: CommandRunner,
    env: Mapping[str, str],
) -> JavaStatus:
    """Detect Java following the preference order: managed → JAVA_HOME → PATH."""

    def _make_status(
        executable: Path,
        home: Path,
        major: int,
        detail: str,
    ) -> JavaStatus:
        supported = major in config.SUPPORTED_JAVA_RANGE
        return JavaStatus(
            present=True,
            home=home,
            executable=executable,
            major=major,
            supported=supported,
            detail=detail,
        )

    # 1. Managed install
    managed_java = paths.jdk / "current" / "bin" / "java"
    if managed_java.exists():
        major, detail = _probe_java(managed_java, runner)
        if major is not None:
            return _make_status(managed_java, paths.jdk / "current", major, detail)

    # 2. JAVA_HOME env var
    java_home_str = env.get("JAVA_HOME")
    if java_home_str:
        java_home = Path(java_home_str)
        executable = java_home / "bin" / "java"
        major, detail = _probe_java(executable, runner)
        if major is not None:
            return _make_status(executable, java_home, major, detail)

    # 3. PATH
    path_val = env.get("PATH")
    java_on_path = shutil.which("java", path=path_val)
    if java_on_path:
        executable = Path(java_on_path)
        home = executable.parent.parent
        major, detail = _probe_java(executable, runner)
        if major is not None:
            return _make_status(executable, home, major, detail)

    return JavaStatus(
        present=False,
        home=None,
        executable=None,
        major=None,
        supported=False,
        detail="Java not found",
    )


def _detect_jmeter(
    paths: config.PerfSagePaths,
    runner: CommandRunner,
    env: Mapping[str, str],
) -> tuple[JMeterStatus, Path | None]:
    """Detect JMeter following the preference order: managed → JMETER_HOME → PATH.

    Returns (JMeterStatus, jmeter_home_or_None).
    A candidate is only accepted when its binary produces a parseable version string;
    otherwise detection continues to the next candidate (mirrors _detect_java).
    """

    def _try_jmeter(
        executable: Path, home: Path, source: str
    ) -> tuple[JMeterStatus, Path] | None:
        """Probe one candidate.  Returns None when no parseable version is obtained."""
        rc, stdout, stderr = runner([str(executable), "--version"])
        version = parse_jmeter_version(stdout + "\n" + stderr)
        if version is None:
            return None
        supported = version == config.JMETER_VERSION
        detail = f"{source}: {executable} (rc={rc})"
        return (
            JMeterStatus(
                present=True,
                home=home,
                executable=executable,
                version=version,
                supported=supported,
                detail=detail,
            ),
            home,
        )

    # 1. Managed install
    managed_jmeter = paths.jmeter / config.JMETER_DIR_NAME / "bin" / "jmeter"
    if managed_jmeter.exists():
        result = _try_jmeter(managed_jmeter, paths.jmeter / config.JMETER_DIR_NAME, "managed")
        if result is not None:
            return result

    # 2. JMETER_HOME env var
    jmeter_home_str = env.get("JMETER_HOME")
    if jmeter_home_str:
        jmeter_home = Path(jmeter_home_str)
        result = _try_jmeter(jmeter_home / "bin" / "jmeter", jmeter_home, "JMETER_HOME")
        if result is not None:
            return result

    # 3. PATH
    path_val = env.get("PATH")
    jmeter_on_path = shutil.which("jmeter", path=path_val)
    if jmeter_on_path:
        executable = Path(jmeter_on_path)
        home = executable.parent.parent
        result = _try_jmeter(executable, home, "PATH")
        if result is not None:
            return result

    return (
        JMeterStatus(
            present=False,
            home=None,
            executable=None,
            version=None,
            supported=False,
            detail="JMeter not found",
        ),
        None,
    )


def detect_environment(
    paths: config.PerfSagePaths,
    runner: CommandRunner | None = None,
    env: Mapping[str, str] | None = None,
) -> EnvironmentReport:
    """Detect the full environment state: Java, JMeter, plugins, and Docker.

    This function is read-only — it never installs or modifies anything.
    """
    effective_runner: CommandRunner = runner if runner is not None else _default_runner
    effective_env: Mapping[str, str] = env if env is not None else os.environ

    host_platform = HostPlatform.current()
    java = _detect_java(paths, effective_runner, effective_env)
    jmeter, jmeter_home = _detect_jmeter(paths, effective_runner, effective_env)

    plugins = (
        detect_plugins(jmeter_home)
        if jmeter_home is not None
        else PluginStatus(installed=(), missing=tuple(config.REQUIRED_PLUGINS), ext_dir=None)
    )

    rc_docker, _, _ = effective_runner(["docker", "version"])
    docker_available = rc_docker == 0

    problems: list[str] = []
    if not java.present:
        problems.append("Java not found; install Java 17-21")
    elif not java.supported:
        problems.append(
            f"Java {java.major} detected at {java.home}; JMeter requires Java 17-21"
        )

    if not jmeter.present:
        problems.append(f"JMeter not found; install JMeter {config.JMETER_VERSION}")
    elif not jmeter.supported:
        problems.append(
            f"JMeter {jmeter.version} found; expected {config.JMETER_VERSION}"
        )

    if plugins.missing:
        problems.append(f"Missing JMeter plugins: {', '.join(plugins.missing)}")

    ready = java.supported and jmeter.supported and not bool(plugins.missing)

    return EnvironmentReport(
        platform=host_platform,
        java=java,
        jmeter=jmeter,
        plugins=plugins,
        docker_available=docker_available,
        ready=ready,
        problems=tuple(problems),
    )

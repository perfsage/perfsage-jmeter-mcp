# PerfSage JMeter MCP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `perfsage-jmeter-mcp`, a Python MCP server that self-heals a JMeter environment, records and correlates traffic into JMX scripts, runs adaptive workload discovery with guardrails, and compiles SLO + Kubernetes-aware performance reports.

**Architecture:** A FastMCP server over a layered pure-Python core. Every layer is importable and unit-testable without JMeter installed: `env` (diagnose/heal), `recorder` (traffic to flow model), `correlator` (dynamic value detection), `generator` (flow to JMX XML), `runner` (execute, guard, discover), `analytics` (JTL, SLO, RCA, report), `server` (MCP surface). Side effects (network, subprocess, filesystem) are confined to thin adapter modules so the logic modules are tested with real data fixtures and no mocks.

**Tech Stack:** Python 3.10+, `mcp[cli]` (FastMCP), `httpx`, `pytest`, `pytest-cov`, `ruff`, `mypy`. Standard library only for XML (`xml.etree.ElementTree`), CSV, archives (`zipfile`/`tarfile`), and hashing.

## Global Constraints

- Python 3.10 is the minimum supported version. Type hints on every public function; `from __future__ import annotations` at the top of every module.
- Package name `perfsage-jmeter-mcp`, import name `perfsage_jmeter_mcp`, CLI entry point `perfsage-jmeter-mcp`.
- Apache JMeter target version is exactly `5.6.3`. Java target is Temurin JDK `21`; an existing Java is accepted only when its major version is in the inclusive range 17-21.
- All managed artifacts live under `~/.perfsage/` (`jdk/`, `jmeter/`, `plugins/`, `runs/`, `cache/`). Never write outside this directory or the caller-supplied working directory. Never modify shell profiles, `JAVA_HOME`, or system package state.
- Required JMeter plugin set: `jpgc-casutg`, `jpgc-tst`, `jpgc-json`, `jpgc-dummy`, `perfsage-slo-reporter`. Verified against the live JMeter Plugins Manager 1.10 repository: `jpgc-cmn` is NOT an installable plugin id (the common library jar arrives transitively with `jpgc-casutg`), and `perfsage-slo-reporter` 0.1.0 is published there, so the PerfSage SLO Reporter is provisioned by default and the generator's Backend Listener can rely on it.
- Default guardrails: error rate `0.05`, p95 ceiling `5000` ms, consecutive gateway-error threshold `20`.
- Every latency figure reported anywhere must include p95 and p99. An average alone is never a valid report field.
- Errors raise `PerfSageError` subclasses whose message states what was attempted, what failed, and the relevant values. No silent fallbacks: a fallback (for example Docker execution) must be recorded in the returned payload.
- Every module gets tests written test-first. Tests use real fixture data, not mocks, except for network downloads and subprocess launches, which are exercised through injected callables.
- Apache JMeter is a trademark of the Apache Software Foundation; the attribution line appears in the README and the MCP server instructions string.
- Commit after each task with a Conventional Commits subject.

---

### Task 1: Project scaffold, configuration, and error hierarchy

**Files:**
- Create: `pyproject.toml`
- Create: `.gitignore`
- Create: `perfsage_jmeter_mcp/__init__.py`
- Create: `perfsage_jmeter_mcp/config.py`
- Create: `perfsage_jmeter_mcp/errors.py`
- Create: `tests/__init__.py`
- Create: `tests/test_config.py`
- Create: `tests/test_errors.py`

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `perfsage_jmeter_mcp.config.PerfSagePaths` — frozen dataclass with fields `root: Path`, `jdk: Path`, `jmeter: Path`, `plugins: Path`, `runs: Path`, `cache: Path`; classmethod `default() -> PerfSagePaths` using `Path.home() / ".perfsage"`; classmethod `for_root(root: Path) -> PerfSagePaths`; method `ensure() -> None` creating all directories.
  - `perfsage_jmeter_mcp.config` module constants: `JMETER_VERSION = "5.6.3"`, `JMETER_DIR_NAME = "apache-jmeter-5.6.3"`, `JDK_FEATURE_VERSION = 21`, `SUPPORTED_JAVA_RANGE = range(17, 22)`, `REQUIRED_PLUGINS = ("jpgc-casutg", "jpgc-tst", "jpgc-json", "jpgc-dummy", "perfsage-slo-reporter")`, `DEFAULT_ERROR_RATE_THRESHOLD = 0.05`, `DEFAULT_P95_CEILING_MS = 5000.0`, `DEFAULT_GATEWAY_ERROR_STREAK = 20`.
  - `perfsage_jmeter_mcp.errors.PerfSageError(Exception)` base, with subclasses `EnvironmentError_` (exported as `PerfSageEnvironmentError`), `ProvisioningError`, `RecordingError`, `CorrelationError`, `ScriptGenerationError`, `ExecutionError`, `GuardrailAbort`, `AnalysisError`. Base `__init__(self, attempted: str, failure: str, values: dict[str, object] | None = None)` builds `str(exc)` as `"{attempted}: {failure} (values: k=v, k=v)"`, omitting the parenthetical when `values` is empty, and stores `.attempted`, `.failure`, `.values`.

- [ ] **Step 1: Write the failing tests**

`tests/test_config.py`:

```python
from __future__ import annotations

from pathlib import Path

from perfsage_jmeter_mcp import config


def test_default_paths_live_under_dot_perfsage_in_home() -> None:
    paths = config.PerfSagePaths.default()

    assert paths.root == Path.home() / ".perfsage"
    assert paths.jdk == paths.root / "jdk"
    assert paths.jmeter == paths.root / "jmeter"
    assert paths.plugins == paths.root / "plugins"
    assert paths.runs == paths.root / "runs"
    assert paths.cache == paths.root / "cache"


def test_ensure_creates_every_managed_directory(tmp_path: Path) -> None:
    paths = config.PerfSagePaths.for_root(tmp_path / "managed")

    paths.ensure()

    for directory in (paths.root, paths.jdk, paths.jmeter, paths.plugins, paths.runs, paths.cache):
        assert directory.is_dir()


def test_ensure_is_idempotent(tmp_path: Path) -> None:
    paths = config.PerfSagePaths.for_root(tmp_path / "managed")
    paths.ensure()

    paths.ensure()

    assert paths.root.is_dir()


def test_pinned_versions_match_the_spec() -> None:
    assert config.JMETER_VERSION == "5.6.3"
    assert config.JMETER_DIR_NAME == "apache-jmeter-5.6.3"
    assert config.JDK_FEATURE_VERSION == 21
    assert list(config.SUPPORTED_JAVA_RANGE) == [17, 18, 19, 20, 21]
    assert config.REQUIRED_PLUGINS == (
        "jpgc-casutg",
        "jpgc-tst",
        "jpgc-json",
        "jpgc-dummy",
        "perfsage-slo-reporter",
    )
```

`tests/test_errors.py`:

```python
from __future__ import annotations

import pytest

from perfsage_jmeter_mcp import errors


def test_error_message_states_attempt_failure_and_values() -> None:
    error = errors.ProvisioningError(
        attempted="install Apache JMeter 5.6.3",
        failure="SHA-512 checksum mismatch",
        values={"expected": "abc", "actual": "def"},
    )

    assert str(error) == (
        "install Apache JMeter 5.6.3: SHA-512 checksum mismatch (expected=abc, actual=def)"
    )


def test_error_without_values_omits_the_parenthetical() -> None:
    error = errors.ExecutionError(attempted="run jmeter", failure="binary not found")

    assert str(error) == "run jmeter: binary not found"


def test_error_exposes_structured_fields() -> None:
    error = errors.AnalysisError(attempted="parse jtl", failure="empty file", values={"path": "/x.jtl"})

    assert error.attempted == "parse jtl"
    assert error.failure == "empty file"
    assert error.values == {"path": "/x.jtl"}


@pytest.mark.parametrize(
    "error_type",
    [
        errors.PerfSageEnvironmentError,
        errors.ProvisioningError,
        errors.RecordingError,
        errors.CorrelationError,
        errors.ScriptGenerationError,
        errors.ExecutionError,
        errors.GuardrailAbort,
        errors.AnalysisError,
    ],
)
def test_every_error_subclasses_the_base(error_type: type[errors.PerfSageError]) -> None:
    assert issubclass(error_type, errors.PerfSageError)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --python 3.12 pytest tests/ -v`
Expected: collection error, `ModuleNotFoundError: No module named 'perfsage_jmeter_mcp'`.

- [ ] **Step 3: Write `pyproject.toml`**

```toml
[project]
name = "perfsage-jmeter-mcp"
version = "0.1.0"
description = "PerfSage JMeter MCP - self-healing JMeter environments, auto-correlated scripts, adaptive workload discovery, and SLO-aware analysis for LLM agents"
readme = "README.md"
requires-python = ">=3.10"
license = { text = "MIT" }
authors = [{ name = "Aashish Bajpai", email = "hello@perfsage.com" }]
keywords = ["jmeter", "performance-testing", "mcp", "model-context-protocol", "slo", "sre", "load-testing"]
dependencies = [
    "mcp[cli]>=1.2.0",
    "httpx>=0.27",
]

[project.optional-dependencies]
dev = [
    "pytest>=8.0",
    "pytest-cov>=5.0",
    "ruff>=0.6",
    "mypy>=1.11",
]

[project.scripts]
perfsage-jmeter-mcp = "perfsage_jmeter_mcp.__main__:main"

[project.urls]
Homepage = "https://perfsage.com"
Source = "https://github.com/perfsage/perfsage-jmeter-mcp"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["perfsage_jmeter_mcp"]

[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-q --strict-markers --strict-config"
filterwarnings = ["error"]

[tool.ruff]
line-length = 100
target-version = "py310"

[tool.ruff.lint]
select = ["E", "F", "I", "UP", "B", "SIM", "RUF"]

[tool.mypy]
python_version = "3.10"
strict = true
warn_unreachable = true
```

- [ ] **Step 4: Write `.gitignore`**

```gitignore
__pycache__/
*.py[cod]
.venv/
venv/
*.egg-info/
dist/
build/
.pytest_cache/
.mypy_cache/
.ruff_cache/
.coverage
htmlcov/
jmeter.log
*.jtl
/runs/
.superpowers/
.playwright-mcp/
.DS_Store
```

- [ ] **Step 5: Write `perfsage_jmeter_mcp/errors.py`**

Implement the base class exactly as the tests require: `__init__` stores `attempted`, `failure`, `values` (defaulting to `{}`), formats the message, and calls `super().__init__(message)`. Define the eight subclasses as empty bodies. Export `PerfSageEnvironmentError` as the public name (avoid shadowing the builtin `EnvironmentError`).

- [ ] **Step 6: Write `perfsage_jmeter_mcp/config.py`**

Implement `PerfSagePaths` as a `@dataclass(frozen=True)` holding only `root`, with `jdk`/`jmeter`/`plugins`/`runs`/`cache` as `@property` values derived from `root`, so `for_root` and `default` stay one-liners and the paths cannot drift. `ensure()` calls `mkdir(parents=True, exist_ok=True)` on each. Add the pinned constants.

- [ ] **Step 7: Write `perfsage_jmeter_mcp/__init__.py`**

```python
from __future__ import annotations

__version__ = "0.1.0"
```

- [ ] **Step 8: Create `tests/__init__.py` (empty) and run the tests**

Run: `uv run --python 3.12 --extra dev pytest tests/ -v`
Expected: all tests pass, no warnings.

- [ ] **Step 9: Verify lint and types are clean**

Run: `uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp`
Expected: no findings. Fix anything reported.

- [ ] **Step 10: Commit**

```bash
git add pyproject.toml .gitignore perfsage_jmeter_mcp tests
git commit -m "feat: scaffold perfsage-jmeter-mcp package with config and error hierarchy"
```

---

### Task 2: Environment detection

**Files:**
- Create: `perfsage_jmeter_mcp/env/__init__.py`
- Create: `perfsage_jmeter_mcp/env/detect.py`
- Create: `tests/env/__init__.py`
- Create: `tests/env/test_detect.py`

**Interfaces:**
- Consumes: `config.PerfSagePaths`, `config.SUPPORTED_JAVA_RANGE`, `config.JMETER_VERSION`, `config.REQUIRED_PLUGINS`. Detection is read-only and reports unmet conditions through `EnvironmentReport.problems`; it raises nothing. Provisioning failures are Task 3's `ProvisioningError`.
- Produces (all in `env.detect`):
  - `@dataclass(frozen=True) HostPlatform` with `system: str` (`"darwin"|"linux"|"windows"`), `arch: str` (`"x64"|"aarch64"`); `HostPlatform.current() -> HostPlatform`.
  - `parse_java_major(version_output: str) -> int | None` — parses the stderr text of `java -version` for both `1.8.0_392` and `21.0.4` forms.
  - `parse_jmeter_version(version_output: str) -> str | None` — parses the ASCII-art banner of `jmeter --version` for e.g. `5.6.3`.
  - `@dataclass(frozen=True) JavaStatus`: `present: bool`, `home: Path | None`, `executable: Path | None`, `major: int | None`, `supported: bool`, `detail: str`.
  - `@dataclass(frozen=True) JMeterStatus`: `present: bool`, `home: Path | None`, `executable: Path | None`, `version: str | None`, `supported: bool`, `detail: str`.
  - `@dataclass(frozen=True) PluginStatus`: `installed: tuple[str, ...]`, `missing: tuple[str, ...]`, `ext_dir: Path | None`.
  - `@dataclass(frozen=True) EnvironmentReport`: `platform: HostPlatform`, `java: JavaStatus`, `jmeter: JMeterStatus`, `plugins: PluginStatus`, `docker_available: bool`, `ready: bool`, `problems: tuple[str, ...]`; method `to_dict() -> dict[str, object]`.
  - `detect_plugins(jmeter_home: Path, required: Sequence[str] = config.REQUIRED_PLUGINS) -> PluginStatus` — inspects `<home>/lib/ext/*.jar`, matching a plugin id when any jar filename contains the id or the id's `jpgc-`-stripped stem (`jpgc-casutg` matches `jmeter-plugins-casutg-2.10.jar`).
  - `CommandRunner = Callable[[list[str]], tuple[int, str, str]]` type alias (returns exit code, stdout, stderr).
  - `detect_environment(paths: PerfSagePaths, runner: CommandRunner | None = None, env: Mapping[str, str] | None = None) -> EnvironmentReport` — pure orchestration; `runner` defaults to a real subprocess adapter, `env` defaults to `os.environ`. Preference order for Java and JMeter: PerfSage-managed install under `paths`, then `JAVA_HOME`/`JMETER_HOME`, then `PATH`.

- [ ] **Step 1: Write the failing tests**

`tests/env/test_detect.py`:

```python
from __future__ import annotations

from pathlib import Path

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
    (ext / "jmeter-plugins-cmn-jmeter-0.6.jar").write_bytes(b"")

    status = detect.detect_plugins(tmp_path)

    assert "jpgc-casutg" in status.installed
    assert "jpgc-cmn" in status.installed
    assert "jpgc-tst" in status.missing
    assert status.ext_dir == ext


def test_reports_missing_plugins_when_ext_dir_absent(tmp_path: Path) -> None:
    status = detect.detect_plugins(tmp_path)

    assert status.installed == ()
    assert set(status.missing) == set(config.REQUIRED_PLUGINS)


def test_environment_is_ready_when_java_jmeter_and_plugins_are_satisfied(tmp_path: Path) -> None:
    jmeter_home = tmp_path / "jmeter" / config.JMETER_DIR_NAME
    ext = jmeter_home / "lib" / "ext"
    ext.mkdir(parents=True)
    for jar in ("casutg", "tst", "json", "cmn", "dummy"):
        (ext / f"jmeter-plugins-{jar}-1.0.jar").write_bytes(b"")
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

    report = detect.detect_environment(config.PerfSagePaths.for_root(tmp_path), runner=runner, env={})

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

    report = detect.detect_environment(config.PerfSagePaths.for_root(tmp_path), runner=runner, env={})
    payload = report.to_dict()

    import json

    assert json.dumps(payload)
    assert payload["ready"] is False
    assert payload["java"]["present"] is False
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --python 3.12 --extra dev pytest tests/env/test_detect.py -v`
Expected: `ModuleNotFoundError: No module named 'perfsage_jmeter_mcp.env'`.

- [ ] **Step 3: Implement `env/detect.py`**

Notes for the implementer:
- `parse_java_major`: match `r'version "(\d+)(?:\.(\d+))?'`; when the first group is `1`, the major is the second group; otherwise it is the first group.
- `parse_jmeter_version`: match `r'\b(\d+\.\d+(?:\.\d+)?)\b'` on lines that are not part of the ASCII art. The banner's art contains no digit-dot-digit sequences, so a plain search over the whole text is sufficient — but skip lines containing `Copyright`.
- Plugin id matching: strip a leading `jpgc-` from the id and check `stem in jar_name` case-insensitively over `ext_dir.glob("*.jar")`.
- Default `CommandRunner` uses `subprocess.run(argv, capture_output=True, text=True, timeout=30)` and returns `(returncode, stdout, stderr)`; a `FileNotFoundError` or `TimeoutExpired` becomes `(127, "", str(exc))`.
- `java -version` writes to stderr on most JDKs and to stdout on some; parse `stdout + "\n" + stderr`.
- `problems` is a tuple of human-readable strings, one per unmet condition, phrased as an action: `"Java 15 detected at /opt/java-15; JMeter requires Java 17-21"`.
- `ready` is `java.supported and jmeter.supported and not plugins.missing`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --python 3.12 --extra dev pytest tests/env/ -v`
Expected: all pass.

- [ ] **Step 5: Sanity-check against this real machine**

Run: `uv run --python 3.12 --extra dev python -c "from perfsage_jmeter_mcp import config; from perfsage_jmeter_mcp.env import detect; import json; print(json.dumps(detect.detect_environment(config.PerfSagePaths.default()).to_dict(), indent=2, default=str))"`
Expected: valid JSON. This host has Java 15 and a JMeter install, so `java.supported` must be `false` and `ready` must be `false`. Paste the output into your report.

- [ ] **Step 6: Verify lint and types, then commit**

```bash
uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
git add perfsage_jmeter_mcp/env tests/env
git commit -m "feat(env): detect java, jmeter, plugin, and docker readiness"
```

---

### Task 3: Environment provisioning and self-healing

**Files:**
- Create: `perfsage_jmeter_mcp/env/downloader.py`
- Create: `perfsage_jmeter_mcp/env/plugins.py`
- Create: `perfsage_jmeter_mcp/env/provision.py`
- Create: `tests/env/test_downloader.py`
- Create: `tests/env/test_plugins.py`
- Create: `tests/env/test_provision.py`

**Interfaces:**
- Consumes: `config`, `errors.ProvisioningError`, `env.detect.{EnvironmentReport, HostPlatform, detect_environment, CommandRunner}`.
- Produces:
  - `env.downloader.Fetcher = Callable[[str, Path], None]` type alias — downloads a URL to a path.
  - `env.downloader.download(url: str, destination: Path, fetcher: Fetcher | None = None) -> Path` — skips the download when `destination` already exists and is non-empty; default fetcher streams with `httpx`.
  - `env.downloader.sha512(path: Path) -> str`.
  - `env.downloader.verify_checksum(path: Path, expected: str) -> None` — raises `ProvisioningError` on mismatch, comparing case-insensitively and accepting an ASF-style `"<hash>  <filename>"` string.
  - `env.downloader.extract(archive: Path, destination: Path) -> Path` — handles `.zip`, `.tar.gz`, `.tgz`; rejects entries whose resolved path escapes `destination` with `ProvisioningError`; returns the single top-level directory that was extracted.
  - `env.downloader.jmeter_archive_url(version: str) -> str` -> `f"https://archive.apache.org/dist/jmeter/binaries/apache-jmeter-{version}.tgz"`.
  - `env.downloader.jmeter_checksum_url(version: str) -> str` -> the same URL plus `".sha512"`.
  - `env.downloader.temurin_url(platform: HostPlatform, feature_version: int) -> str` -> `f"https://api.adoptium.net/v3/binary/latest/{feature_version}/ga/{os}/{arch}/jdk/hotspot/normal/eclipse"` where `os` is the platform system name (`mac` for darwin) and `arch` is `x64` or `aarch64`.
  - `env.plugins.PLUGIN_MANAGER_URL` constant (Maven Central `jmeter-plugins-manager-1.10.jar`) and `CMDRUNNER_URL` (`cmdrunner-2.3.jar`).
  - `env.plugins.install_plugins(jmeter_home: Path, plugin_ids: Sequence[str], runner: CommandRunner, fetcher: Fetcher | None = None) -> tuple[str, ...]` — ensures the manager and cmdrunner jars are in `lib/ext` and `lib`, runs `java -cp <ext>/jmeter-plugins-manager.jar org.jmeterplugins.repository.PluginManagerCMDInstaller` once, then `<bin>/PluginsManagerCMD.sh install <comma-separated ids>`; returns the ids it installed. Raises `ProvisioningError` with the runner's stderr when the install command exits non-zero.
  - `env.provision.ProvisionAction` — `@dataclass(frozen=True)` with `component: str`, `action: str` (`"already_satisfied"|"installed"|"repaired"|"fallback"|"failed"`), `detail: str`.
  - `env.provision.ProvisionResult` — `@dataclass(frozen=True)` with `report: EnvironmentReport` (post-heal), `actions: tuple[ProvisionAction, ...]`, `ready: bool`, `execution_mode: str` (`"native"|"docker"`); `to_dict()`.
  - `env.provision.ensure_environment(paths, *, runner=None, fetcher=None, env=None, allow_download=True) -> ProvisionResult`.

- [ ] **Step 1: Write the failing tests**

`tests/env/test_downloader.py`:

```python
from __future__ import annotations

import hashlib
import tarfile
import zipfile
from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.env import detect, downloader


def test_download_writes_the_file_using_the_injected_fetcher(tmp_path: Path) -> None:
    target = tmp_path / "artifact.bin"

    def fetcher(url: str, destination: Path) -> None:
        destination.write_bytes(b"payload")

    result = downloader.download("https://example.test/artifact.bin", target, fetcher=fetcher)

    assert result == target
    assert target.read_bytes() == b"payload"


def test_download_skips_when_the_artifact_is_already_cached(tmp_path: Path) -> None:
    target = tmp_path / "artifact.bin"
    target.write_bytes(b"cached")
    calls: list[str] = []

    def fetcher(url: str, destination: Path) -> None:
        calls.append(url)

    downloader.download("https://example.test/artifact.bin", target, fetcher=fetcher)

    assert calls == []
    assert target.read_bytes() == b"cached"


def test_verify_checksum_accepts_the_asf_hash_and_filename_format(tmp_path: Path) -> None:
    artifact = tmp_path / "apache-jmeter-5.6.3.tgz"
    artifact.write_bytes(b"jmeter")
    digest = hashlib.sha512(b"jmeter").hexdigest()

    downloader.verify_checksum(artifact, f"{digest.upper()}  apache-jmeter-5.6.3.tgz")


def test_verify_checksum_raises_with_both_hashes_on_mismatch(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact.tgz"
    artifact.write_bytes(b"jmeter")

    with pytest.raises(errors.ProvisioningError) as excinfo:
        downloader.verify_checksum(artifact, "0" * 128)

    assert "expected" in str(excinfo.value)
    assert hashlib.sha512(b"jmeter").hexdigest() in str(excinfo.value)


def test_extract_tar_gz_returns_the_top_level_directory(tmp_path: Path) -> None:
    payload_dir = tmp_path / "apache-jmeter-5.6.3"
    (payload_dir / "bin").mkdir(parents=True)
    (payload_dir / "bin" / "jmeter").write_text("#!/bin/sh\n")
    archive = tmp_path / "jmeter.tgz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(payload_dir, arcname="apache-jmeter-5.6.3")
    destination = tmp_path / "out"

    extracted = downloader.extract(archive, destination)

    assert extracted == destination / "apache-jmeter-5.6.3"
    assert (extracted / "bin" / "jmeter").is_file()


def test_extract_zip_returns_the_top_level_directory(tmp_path: Path) -> None:
    archive = tmp_path / "jdk.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("jdk-21/bin/java", "#!/bin/sh\n")
    destination = tmp_path / "out"

    extracted = downloader.extract(archive, destination)

    assert extracted == destination / "jdk-21"


def test_extract_rejects_path_traversal_entries(tmp_path: Path) -> None:
    archive = tmp_path / "evil.tgz"
    victim = tmp_path / "payload"
    victim.write_text("x")
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(victim, arcname="../escaped")

    with pytest.raises(errors.ProvisioningError):
        downloader.extract(archive, tmp_path / "out")


def test_jmeter_urls_point_at_the_pinned_version() -> None:
    assert downloader.jmeter_archive_url("5.6.3").endswith("apache-jmeter-5.6.3.tgz")
    assert downloader.jmeter_checksum_url("5.6.3").endswith("apache-jmeter-5.6.3.tgz.sha512")


@pytest.mark.parametrize(
    ("system", "arch", "expected_os", "expected_arch"),
    [
        ("darwin", "aarch64", "mac", "aarch64"),
        ("darwin", "x64", "mac", "x64"),
        ("linux", "x64", "linux", "x64"),
        ("windows", "x64", "windows", "x64"),
    ],
)
def test_temurin_url_maps_platform_to_adoptium_naming(
    system: str, arch: str, expected_os: str, expected_arch: str
) -> None:
    url = downloader.temurin_url(detect.HostPlatform(system=system, arch=arch), 21)

    assert f"/21/ga/{expected_os}/{expected_arch}/jdk/hotspot/normal/eclipse" in url
```

`tests/env/test_plugins.py`:

```python
from __future__ import annotations

from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.env import plugins


def _make_jmeter_home(tmp_path: Path) -> Path:
    home = tmp_path / "apache-jmeter-5.6.3"
    (home / "lib" / "ext").mkdir(parents=True)
    (home / "bin").mkdir(parents=True)
    return home


def test_install_downloads_the_manager_and_runs_the_installer(tmp_path: Path) -> None:
    home = _make_jmeter_home(tmp_path)
    fetched: list[str] = []
    commands: list[list[str]] = []

    def fetcher(url: str, destination: Path) -> None:
        fetched.append(url)
        destination.write_bytes(b"jar")

    def runner(argv: list[str]) -> tuple[int, str, str]:
        commands.append(argv)
        if "PluginsManagerCMD" in argv[0]:
            (home / "lib" / "ext" / "jmeter-plugins-casutg-2.10.jar").write_bytes(b"")
        return 0, "installed", ""

    installed = plugins.install_plugins(home, ["jpgc-casutg"], runner=runner, fetcher=fetcher)

    assert installed == ("jpgc-casutg",)
    assert any("jmeter-plugins-manager" in url for url in fetched)
    assert any("jpgc-casutg" in " ".join(argv) for argv in commands)


def test_install_raises_with_stderr_when_the_installer_fails(tmp_path: Path) -> None:
    home = _make_jmeter_home(tmp_path)

    def fetcher(url: str, destination: Path) -> None:
        destination.write_bytes(b"jar")

    def runner(argv: list[str]) -> tuple[int, str, str]:
        return 1, "", "repository unreachable"

    with pytest.raises(errors.ProvisioningError) as excinfo:
        plugins.install_plugins(home, ["jpgc-casutg"], runner=runner, fetcher=fetcher)

    assert "repository unreachable" in str(excinfo.value)
```

`tests/env/test_provision.py`:

```python
from __future__ import annotations

from pathlib import Path

from perfsage_jmeter_mcp import config
from perfsage_jmeter_mcp.env import provision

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
    for plugin in ("casutg", "tst", "json", "cmn", "dummy"):
        (ext / f"jmeter-plugins-{plugin}-1.0.jar").write_bytes(b"")
    (jmeter_home / "bin").mkdir()
    (jmeter_home / "bin" / "jmeter").write_text("#!/bin/sh\n")
    java_bin = paths.jdk / "current" / "bin"
    java_bin.mkdir(parents=True)
    (java_bin / "java").write_text("#!/bin/sh\n")


def test_healthy_environment_reports_already_satisfied_and_downloads_nothing(tmp_path: Path) -> None:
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


def test_unsupported_java_triggers_a_managed_jdk_install(tmp_path: Path) -> None:
    paths = config.PerfSagePaths.for_root(tmp_path)
    paths.ensure()
    jmeter_home = paths.jmeter / config.JMETER_DIR_NAME
    ext = jmeter_home / "lib" / "ext"
    ext.mkdir(parents=True)
    for plugin in ("casutg", "tst", "json", "cmn", "dummy"):
        (ext / f"jmeter-plugins-{plugin}-1.0.jar").write_bytes(b"")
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --python 3.12 --extra dev pytest tests/env/test_downloader.py tests/env/test_plugins.py tests/env/test_provision.py -v`
Expected: `ModuleNotFoundError` for `downloader`, `plugins`, `provision`.

- [ ] **Step 3: Implement `env/downloader.py`**

Notes:
- `extract` for tar: iterate members, resolve `destination / member.name`, and compare against `destination.resolve()` using `Path.is_relative_to`; raise `ProvisioningError(attempted="extract archive", failure="archive entry escapes the destination directory", values={"entry": member.name})` on violation. Do the same for zip entries.
- The extracted top-level directory is the common first path segment across members; if members share no single root, raise `ProvisioningError`.
- Default fetcher: `httpx.stream("GET", url, follow_redirects=True, timeout=120)`, write chunks to a `.part` file, then `rename`. On HTTP error status raise `ProvisioningError` with the status code and URL.
- macOS Temurin archives unpack to `jdk-21.x/Contents/Home`; expose `java_home_of(extracted: Path) -> Path` returning `extracted / "Contents" / "Home"` when that directory exists, else `extracted`. Add a test for it alongside the extract tests.

- [ ] **Step 4: Implement `env/plugins.py`**

Notes:
- Download `jmeter-plugins-manager-1.10.jar` into `lib/ext/` and `cmdrunner-2.3.jar` into `lib/` if absent.
- Run the installer class to generate `bin/PluginsManagerCMD.sh`, then invoke it with `install <ids joined by ",">`.
- Determine the java binary from the `runner`'s perspective: accept an optional `java_executable: Path | None = None` parameter and default to `"java"`.
- On Windows use `PluginsManagerCMD.bat`.

- [ ] **Step 5: Implement `env/provision.py`**

Order of operations, each recorded as a `ProvisionAction`:
1. `detect_environment`.
2. Java: satisfied -> `already_satisfied`. Otherwise, if a managed JDK already exists under `paths.jdk / "current"`, re-detect with it; else if `allow_download`, download Temurin, extract to `paths.jdk / f"temurin-{feature}"`, symlink or copy to `paths.jdk / "current"`, record `installed`; else record `failed`.
3. JMeter: same shape — managed install, then download `.tgz` plus `.sha512`, `verify_checksum`, `extract` into `paths.jmeter`, record `installed`.
4. Plugins: if missing and JMeter is present, call `install_plugins`, record `installed`; if it raises, record `failed` with the error message rather than propagating.
5. Re-run `detect_environment` to produce the post-heal report.
6. If the post-heal report is not ready and `docker_available`, set `execution_mode="docker"`, `ready=True`, and record a `fallback` action naming what could not be provisioned natively. If Docker is also unavailable, `ready=False` with a `failed` action that names Docker as the missing last resort.
- `ensure_environment` must never raise for an unprovisionable host; it returns a result whose `actions` explain the failure. It raises only on programmer error (for example a `paths` that cannot be created).

- [ ] **Step 6: Run the tests to verify they pass**

Run: `uv run --python 3.12 --extra dev pytest tests/env/ -v`
Expected: all pass.

- [ ] **Step 7: Real provisioning smoke test on this host**

This host has Java 15 (unsupported) and Docker. Run the real thing with downloads enabled and a scratch root so the user's `~/.perfsage` is untouched:

Run: `uv run --python 3.12 --extra dev python -c "
from pathlib import Path
from perfsage_jmeter_mcp import config
from perfsage_jmeter_mcp.env import provision
import json
paths = config.PerfSagePaths.for_root(Path('/tmp/perfsage-smoke'))
paths.ensure()
print(json.dumps(provision.ensure_environment(paths).to_dict(), indent=2, default=str))
"`
Expected: a real Temurin 21 JDK and Apache JMeter 5.6.3 are downloaded into `/tmp/perfsage-smoke`, plugins install, and `ready` is `true` with `execution_mode": "native"`. This takes several minutes. Then verify the provisioned JMeter actually runs:

Run: `JAVA_HOME=/tmp/perfsage-smoke/jdk/current /tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3/bin/jmeter --version`
Expected: the JMeter banner with `5.6.3` and no Java errors.

Paste both outputs into your report. If the download is blocked by the network, report that explicitly as a concern rather than marking the step passed.

- [ ] **Step 8: Verify lint and types, then commit**

```bash
uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
git add perfsage_jmeter_mcp/env tests/env
git commit -m "feat(env): self-heal java, jmeter, and plugins with docker fallback"
```

---

### Task 4: Traffic recorder — flow model and HAR import

**Files:**
- Create: `perfsage_jmeter_mcp/recorder/__init__.py`
- Create: `perfsage_jmeter_mcp/recorder/models.py`
- Create: `perfsage_jmeter_mcp/recorder/filters.py`
- Create: `perfsage_jmeter_mcp/recorder/har.py`
- Create: `tests/recorder/__init__.py`
- Create: `tests/recorder/fixtures/login_flow.har`
- Create: `tests/recorder/test_models.py`
- Create: `tests/recorder/test_filters.py`
- Create: `tests/recorder/test_har.py`

**Interfaces:**
- Consumes: `errors.RecordingError`.
- Produces (in `recorder.models`):
  - `@dataclass(frozen=True) CapturedResponse`: `status: int`, `headers: dict[str, str]`, `body: str`, `mime_type: str`.
  - `@dataclass(frozen=True) CapturedRequest`: `index: int`, `method: str`, `url: str`, `headers: dict[str, str]`, `query: dict[str, str]`, `body: str | None`, `mime_type: str | None`, `response: CapturedResponse | None`, `started_at: float`; properties `host`, `scheme`, `port`, `path`, `name` (a stable sampler name: `f"{method} {path}"`).
  - `@dataclass(frozen=True) Flow`: `name: str`, `source: str`, `requests: tuple[CapturedRequest, ...]`; methods `to_dict()`, `from_dict(payload)`, `filtered(predicate)`, and `__len__`.
  - In `recorder.filters`: `STATIC_EXTENSIONS` and `ANALYTICS_HOST_FRAGMENTS` constants; `is_static_asset(request) -> bool`; `drop_static_assets(flow: Flow) -> Flow`.
  - In `recorder.har`: `load_har(path: Path, *, name: str | None = None, include_static: bool = False) -> Flow`; `parse_har(payload: dict, *, name: str, include_static: bool = False) -> Flow`.

- [ ] **Step 1: Create the HAR fixture**

`tests/recorder/fixtures/login_flow.har` — a HAR 1.2 document with exactly five entries, in this order, using host `https://shop.perfsage.test`:
1. `GET /login` -> 200 `text/html`, body contains `<input type="hidden" name="csrf_token" value="8f14e45fceea167a5a36dedd4bea2543">`.
2. `POST /api/auth/login` -> 200 `application/json`, request body `{"user":"demo","pass":"demo","csrf_token":"8f14e45fceea167a5a36dedd4bea2543"}`, response body `{"token":"eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.7Hn3","session_id":"550e8400-e29b-41d4-a716-446655440000"}`, response header `Set-Cookie: SESSION=abc123; Path=/`.
3. `GET /static/app.css` -> 200 `text/css` (static noise).
4. `GET /api/cart?session_id=550e8400-e29b-41d4-a716-446655440000` -> 200 `application/json`, request header `Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.7Hn3`, response body `{"cart_id":"c-9931","items":[]}`.
5. `POST /api/cart/c-9931/checkout` -> 201 `application/json`, request header `Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.7Hn3`, request body `{"cart_id":"c-9931"}`, response body `{"order_id":"o-5512"}`.

Each entry needs `startedDateTime` (increasing, ISO 8601), `time`, `request` (`method`, `url`, `httpVersion`, `headers` list of `{name,value}`, `queryString`, `postData` where applicable, `headersSize: -1`, `bodySize: -1`), `response` (`status`, `statusText`, `httpVersion`, `headers`, `content` with `size`, `mimeType`, `text`, `redirectURL: ""`, `headersSize: -1`, `bodySize: -1`), `cache: {}`, `timings: {"send": 0, "wait": 10, "receive": 1}`. Wrap in `{"log": {"version": "1.2", "creator": {"name": "PerfSage", "version": "1.0"}, "entries": [...]}}`.

This fixture is reused by Tasks 5, 6, 7, and 8 — it must contain exactly the values listed above.

- [ ] **Step 2: Write the failing tests**

`tests/recorder/test_models.py`:

```python
from __future__ import annotations

from perfsage_jmeter_mcp.recorder.models import CapturedRequest, CapturedResponse, Flow


def _request(**overrides: object) -> CapturedRequest:
    defaults: dict[str, object] = {
        "index": 0,
        "method": "GET",
        "url": "https://shop.perfsage.test:8443/api/cart?session_id=1",
        "headers": {"Accept": "application/json"},
        "query": {"session_id": "1"},
        "body": None,
        "mime_type": None,
        "response": None,
        "started_at": 1.0,
    }
    defaults.update(overrides)
    return CapturedRequest(**defaults)  # type: ignore[arg-type]


def test_request_splits_the_url_into_addressable_parts() -> None:
    request = _request()

    assert request.scheme == "https"
    assert request.host == "shop.perfsage.test"
    assert request.port == 8443
    assert request.path == "/api/cart"


def test_request_port_defaults_by_scheme() -> None:
    assert _request(url="http://a.test/x").port == 80
    assert _request(url="https://a.test/x").port == 443


def test_sampler_name_is_method_and_path() -> None:
    assert _request().name == "GET /api/cart"


def test_flow_round_trips_through_a_dict() -> None:
    flow = Flow(
        name="checkout",
        source="har",
        requests=(
            _request(response=CapturedResponse(status=200, headers={}, body="{}", mime_type="application/json")),
        ),
    )

    restored = Flow.from_dict(flow.to_dict())

    assert restored == flow


def test_flow_length_is_the_request_count() -> None:
    assert len(Flow(name="f", source="har", requests=(_request(), _request(index=1)))) == 2
```

`tests/recorder/test_filters.py`:

```python
from __future__ import annotations

import pytest

from perfsage_jmeter_mcp.recorder import filters
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, Flow


def _request(url: str, index: int = 0) -> CapturedRequest:
    return CapturedRequest(
        index=index,
        method="GET",
        url=url,
        headers={},
        query={},
        body=None,
        mime_type=None,
        response=None,
        started_at=float(index),
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://a.test/static/app.css",
        "https://a.test/bundle.js",
        "https://a.test/logo.png",
        "https://a.test/font.woff2",
        "https://www.google-analytics.com/collect",
    ],
)
def test_static_and_analytics_traffic_is_recognised(url: str) -> None:
    assert filters.is_static_asset(_request(url)) is True


@pytest.mark.parametrize(
    "url",
    ["https://a.test/api/cart", "https://a.test/login", "https://a.test/api/v1/orders.json"],
)
def test_application_traffic_is_kept(url: str) -> None:
    assert filters.is_static_asset(_request(url)) is False


def test_drop_static_assets_reindexes_the_remaining_requests() -> None:
    flow = Flow(
        name="f",
        source="har",
        requests=(
            _request("https://a.test/login", 0),
            _request("https://a.test/static/app.css", 1),
            _request("https://a.test/api/cart", 2),
        ),
    )

    trimmed = filters.drop_static_assets(flow)

    assert [r.url for r in trimmed.requests] == ["https://a.test/login", "https://a.test/api/cart"]
    assert [r.index for r in trimmed.requests] == [0, 1]
```

`tests/recorder/test_har.py`:

```python
from __future__ import annotations

import json
from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.recorder import har

FIXTURE = Path(__file__).parent / "fixtures" / "login_flow.har"


def test_har_import_drops_static_assets_by_default() -> None:
    flow = har.load_har(FIXTURE)

    assert [request.name for request in flow.requests] == [
        "GET /login",
        "POST /api/auth/login",
        "GET /api/cart",
        "POST /api/cart/c-9931/checkout",
    ]
    assert flow.source == "har"


def test_har_import_can_keep_static_assets() -> None:
    flow = har.load_har(FIXTURE, include_static=True)

    assert len(flow) == 5


def test_har_import_captures_request_bodies_headers_and_query() -> None:
    flow = har.load_har(FIXTURE)
    login = flow.requests[1]
    cart = flow.requests[2]

    assert login.method == "POST"
    assert login.body is not None and "csrf_token" in login.body
    assert cart.query == {"session_id": "550e8400-e29b-41d4-a716-446655440000"}
    assert cart.headers["Authorization"].startswith("Bearer ")


def test_har_import_captures_responses_with_headers_and_body() -> None:
    flow = har.load_har(FIXTURE)
    login_response = flow.requests[1].response

    assert login_response is not None
    assert login_response.status == 200
    assert "token" in login_response.body
    assert login_response.headers["Set-Cookie"].startswith("SESSION=")


def test_requests_are_ordered_by_start_time_and_indexed_from_zero() -> None:
    flow = har.load_har(FIXTURE)

    assert [request.index for request in flow.requests] == [0, 1, 2, 3]
    started = [request.started_at for request in flow.requests]
    assert started == sorted(started)


def test_missing_file_raises_a_recording_error(tmp_path: Path) -> None:
    with pytest.raises(errors.RecordingError):
        har.load_har(tmp_path / "absent.har")


def test_malformed_har_raises_a_recording_error_naming_the_problem(tmp_path: Path) -> None:
    broken = tmp_path / "broken.har"
    broken.write_text(json.dumps({"notlog": {}}))

    with pytest.raises(errors.RecordingError) as excinfo:
        har.load_har(broken)

    assert "log" in str(excinfo.value)
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run --python 3.12 --extra dev pytest tests/recorder/ -v`
Expected: `ModuleNotFoundError: No module named 'perfsage_jmeter_mcp.recorder'`.

- [ ] **Step 4: Implement `recorder/models.py`, `recorder/filters.py`, `recorder/har.py`**

Notes:
- `CapturedRequest` derived properties use `urllib.parse.urlsplit`; `port` falls back to 443 for https and 80 for http.
- `to_dict`/`from_dict` must be plain JSON structures (no tuples in the output; convert back to tuples on load) so flows can cross the MCP boundary.
- `STATIC_EXTENSIONS` covers `.css .js .mjs .png .jpg .jpeg .gif .svg .ico .woff .woff2 .ttf .eot .map .webp .avif`; a path segment `/static/` also counts. `ANALYTICS_HOST_FRAGMENTS` covers `google-analytics`, `googletagmanager`, `doubleclick`, `segment.io`, `hotjar`, `sentry.io`, `newrelic`, `datadoghq`, `facebook.net`.
- `parse_har` reads `log.entries`, sorts by parsed `startedDateTime` (`datetime.fromisoformat` after normalising a trailing `Z` to `+00:00`), converts `queryString` and header lists into dicts (last value wins), reads `postData.text`, and builds responses from `content.text`. A missing `log` key raises `RecordingError(attempted="parse HAR document", failure="missing 'log' key", values={"top_level_keys": ...})`.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run --python 3.12 --extra dev pytest tests/recorder/ -v`
Expected: all pass.

- [ ] **Step 6: Verify lint and types, then commit**

```bash
uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
git add perfsage_jmeter_mcp/recorder tests/recorder
git commit -m "feat(recorder): normalise HAR traffic into a filtered flow model"
```

---

### Task 5: Recorder — OpenAPI and Postman import

**Files:**
- Create: `perfsage_jmeter_mcp/recorder/openapi.py`
- Create: `perfsage_jmeter_mcp/recorder/postman.py`
- Create: `tests/recorder/fixtures/petstore_openapi.json`
- Create: `tests/recorder/fixtures/shop_postman.json`
- Create: `tests/recorder/test_openapi.py`
- Create: `tests/recorder/test_postman.py`

**Interfaces:**
- Consumes: `recorder.models.{Flow, CapturedRequest}`, `errors.RecordingError`.
- Produces:
  - `recorder.openapi.load_openapi(path: Path, *, base_url: str | None = None, name: str | None = None) -> Flow` and `parse_openapi(document: dict, *, base_url: str | None, name: str) -> Flow`. Synthesises one `CapturedRequest` per operation, ordered by path then by HTTP method rank (`GET, POST, PUT, PATCH, DELETE`). The server URL's base path is part of the endpoint and must be preserved: a `servers[].url` of `https://api.perfsage.test/v1` and a path of `/pets` produce the request URL `https://api.perfsage.test/v1/pets`, so the sampler name is `GET /v1/pets`. Dropping the base path would generate a script that requests a non-existent endpoint. Path parameters become JMeter variables: `/pets/{petId}` becomes `/pets/${petId}`. Required query parameters are filled from `example`/`default`, else `${paramName}`. A request body with an `application/json` example or schema produces a JSON body built from the example when present, else from schema defaults and `${field}` placeholders. `base_url` overrides the document's first `servers[].url`; when neither exists, raise `RecordingError`.
  - `recorder.postman.load_postman(path: Path, *, name: str | None = None) -> Flow` and `parse_postman(document: dict, *, name: str) -> Flow`. Walks nested `item` folders depth-first, preserving order. Postman variables `{{token}}` are rewritten to JMeter `${token}`.

- [ ] **Step 1: Create the fixtures**

`tests/recorder/fixtures/petstore_openapi.json` — OpenAPI 3.0.3 with `servers: [{"url": "https://api.perfsage.test/v1"}]` and paths:
- `/pets` with `get` (query param `limit`, `schema.default: 20`) and `post` (requestBody `application/json` with `example: {"name": "fido", "tag": "dog"}`).
- `/pets/{petId}` with `get` (path param `petId`, required) and `delete`.

`tests/recorder/fixtures/shop_postman.json` — Postman Collection v2.1 with `info.name: "Shop"` and items: a folder `Auth` containing `Login` (`POST {{base_url}}/api/auth/login`, raw JSON body `{"user":"demo"}`), then a top-level `Get Cart` (`GET {{base_url}}/api/cart` with header `Authorization: Bearer {{token}}`).

- [ ] **Step 2: Write the failing tests**

`tests/recorder/test_openapi.py`:

```python
from __future__ import annotations

import json
from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.recorder import openapi

FIXTURE = Path(__file__).parent / "fixtures" / "petstore_openapi.json"


def test_every_operation_becomes_a_request_in_deterministic_order() -> None:
    flow = openapi.load_openapi(FIXTURE)

    assert [request.name for request in flow.requests] == [
        "GET /v1/pets",
        "POST /v1/pets",
        "GET /v1/pets/${petId}",
        "DELETE /v1/pets/${petId}",
    ]
    assert flow.source == "openapi"


def test_server_url_is_used_as_the_request_base() -> None:
    flow = openapi.load_openapi(FIXTURE)

    assert flow.requests[0].url.startswith("https://api.perfsage.test/v1/pets")


def test_base_url_argument_overrides_the_document_server() -> None:
    flow = openapi.load_openapi(FIXTURE, base_url="https://staging.perfsage.test")

    assert flow.requests[0].host == "staging.perfsage.test"


def test_path_parameters_become_jmeter_variables() -> None:
    flow = openapi.load_openapi(FIXTURE)

    assert "/v1/pets/${petId}" in flow.requests[2].url


def test_server_base_path_is_preserved_in_the_request_url() -> None:
    flow = openapi.load_openapi(FIXTURE)

    assert flow.requests[0].path == "/v1/pets"


def test_query_parameter_defaults_are_applied() -> None:
    flow = openapi.load_openapi(FIXTURE)

    assert flow.requests[0].query == {"limit": "20"}


def test_request_body_example_becomes_the_json_body() -> None:
    flow = openapi.load_openapi(FIXTURE)
    create = flow.requests[1]

    assert create.mime_type == "application/json"
    assert json.loads(create.body or "") == {"name": "fido", "tag": "dog"}


def test_document_without_a_server_or_base_url_raises(tmp_path: Path) -> None:
    document = tmp_path / "noserver.json"
    document.write_text(json.dumps({"openapi": "3.0.3", "paths": {"/x": {"get": {}}}}))

    with pytest.raises(errors.RecordingError) as excinfo:
        openapi.load_openapi(document)

    assert "base url" in str(excinfo.value).lower()
```

`tests/recorder/test_postman.py`:

```python
from __future__ import annotations

from pathlib import Path

from perfsage_jmeter_mcp.recorder import postman

FIXTURE = Path(__file__).parent / "fixtures" / "shop_postman.json"


def test_nested_folders_are_flattened_depth_first_in_order() -> None:
    flow = postman.load_postman(FIXTURE)

    assert [request.method for request in flow.requests] == ["POST", "GET"]
    assert flow.source == "postman"
    assert flow.name == "Shop"


def test_postman_variables_are_rewritten_as_jmeter_variables() -> None:
    flow = postman.load_postman(FIXTURE)

    assert "${base_url}" in flow.requests[0].url
    assert flow.requests[1].headers["Authorization"] == "Bearer ${token}"


def test_raw_json_body_is_preserved() -> None:
    flow = postman.load_postman(FIXTURE)

    assert flow.requests[0].body == '{"user":"demo"}'
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run --python 3.12 --extra dev pytest tests/recorder/test_openapi.py tests/recorder/test_postman.py -v`
Expected: `ModuleNotFoundError` for `openapi` and `postman`.

- [ ] **Step 4: Implement `recorder/openapi.py` and `recorder/postman.py`**

Notes:
- Method rank ordering: `{"get": 0, "post": 1, "put": 2, "patch": 3, "delete": 4, "head": 5, "options": 6}`; unknown keys are skipped (`parameters`, `summary`, `$ref` siblings).
- `started_at` is the synthetic index as a float, so `Flow` ordering invariants hold.
- Postman URL may be a string or an object with `raw`; use `raw` when present.
- Postman header entries with `"disabled": true` are skipped.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run --python 3.12 --extra dev pytest tests/recorder/ -v`
Expected: all pass.

- [ ] **Step 6: Verify lint and types, then commit**

```bash
uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
git add perfsage_jmeter_mcp/recorder tests/recorder
git commit -m "feat(recorder): synthesise flows from OpenAPI and Postman collections"
```

---

### Task 6: Dynamic value signatures

**Files:**
- Create: `perfsage_jmeter_mcp/correlator/__init__.py`
- Create: `perfsage_jmeter_mcp/correlator/signatures.py`
- Create: `tests/correlator/__init__.py`
- Create: `tests/correlator/test_signatures.py`

**Interfaces:**
- Consumes: nothing outside the standard library.
- Produces (in `correlator.signatures`):
  - `@dataclass(frozen=True) ValueSignature`: `kind: str`, `confidence: float`.
  - `KIND_UUID = "uuid"`, `KIND_JWT = "jwt"`, `KIND_HEX = "hex"`, `KIND_BASE64 = "base64"`, `KIND_OPAQUE = "opaque"`, `KIND_NUMERIC_ID = "numeric_id"`, `KIND_STATIC = "static"`.
  - `classify(value: str) -> ValueSignature` — returns `KIND_STATIC` with confidence `0.0` for values that are not plausibly dynamic.
  - `is_dynamic(value: str, floor: float = 0.6) -> bool`.
  - `CONFIDENCE_FLOOR = 0.6`.

Confidence table the implementation must produce exactly:
| Shape | Kind | Confidence |
|---|---|---|
| RFC 4122 UUID (any case, with hyphens) | `uuid` | `0.99` |
| Three dot-separated base64url segments starting `ey` | `jwt` | `0.99` |
| Hex string, length >= 32 | `hex` | `0.95` |
| Hex string, length 16-31 | `hex` | `0.8` |
| Base64/base64url, length >= 20, mixed case or contains digits | `base64` | `0.75` |
| Length >= 12, contains both letters and digits, no whitespace | `opaque` | `0.65` |
| All digits, length >= 4 | `numeric_id` | `0.5` |
| Anything else | `static` | `0.0` |

Classification is first match in the order listed.

- [ ] **Step 1: Write the failing tests**

`tests/correlator/test_signatures.py`:

```python
from __future__ import annotations

import pytest

from perfsage_jmeter_mcp.correlator import signatures


@pytest.mark.parametrize(
    ("value", "kind", "confidence"),
    [
        ("550e8400-e29b-41d4-a716-446655440000", signatures.KIND_UUID, 0.99),
        ("550E8400-E29B-41D4-A716-446655440000", signatures.KIND_UUID, 0.99),
        ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.7Hn3", signatures.KIND_JWT, 0.99),
        ("8f14e45fceea167a5a36dedd4bea2543", signatures.KIND_HEX, 0.95),
        ("8f14e45fceea167a", signatures.KIND_HEX, 0.8),
        ("c2Vzc2lvbi10b2tlbi12YWx1ZTEyMw", signatures.KIND_BASE64, 0.75),
        ("sess-key-x9a2", signatures.KIND_OPAQUE, 0.65),
        ("99312", signatures.KIND_NUMERIC_ID, 0.5),
        ("demo", signatures.KIND_STATIC, 0.0),
        ("", signatures.KIND_STATIC, 0.0),
        ("application/json", signatures.KIND_STATIC, 0.0),
        ("hello world 12345", signatures.KIND_STATIC, 0.0),
    ],
)
def test_classification_and_confidence(value: str, kind: str, confidence: float) -> None:
    signature = signatures.classify(value)

    assert signature.kind == kind
    assert signature.confidence == pytest.approx(confidence)


def test_values_at_or_above_the_floor_are_dynamic() -> None:
    assert signatures.is_dynamic("550e8400-e29b-41d4-a716-446655440000") is True
    assert signatures.is_dynamic("sess-key-x9a2") is True


def test_values_below_the_floor_are_not_dynamic() -> None:
    assert signatures.is_dynamic("99312") is False
    assert signatures.is_dynamic("demo") is False


def test_the_floor_is_configurable() -> None:
    assert signatures.is_dynamic("99312", floor=0.4) is True
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --python 3.12 --extra dev pytest tests/correlator/test_signatures.py -v`
Expected: `ModuleNotFoundError: No module named 'perfsage_jmeter_mcp.correlator'`.

- [ ] **Step 3: Implement `correlator/signatures.py`**

Use precompiled module-level regexes. Guard the base64 branch so that pure-lowercase alphabetic strings do not match (require at least one digit or one uppercase character). Guard the opaque branch against values containing whitespace.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --python 3.12 --extra dev pytest tests/correlator/ -v`
Expected: all pass.

- [ ] **Step 5: Verify lint and types, then commit**

```bash
uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
git add perfsage_jmeter_mcp/correlator tests/correlator
git commit -m "feat(correlator): classify dynamic value shapes with confidence scores"
```

---

### Task 7: Correlation engine

**Files:**
- Create: `perfsage_jmeter_mcp/correlator/engine.py`
- Create: `tests/correlator/test_engine.py`

**Interfaces:**
- Consumes: `recorder.models.{Flow, CapturedRequest, CapturedResponse}`, `correlator.signatures`, `errors.CorrelationError`.
- Produces (in `correlator.engine`):
  - `@dataclass(frozen=True) Extractor`: `kind: str` (`"json"|"regex"|"boundary"|"cookie"`), `variable: str`, `expression: str`, `match_number: int = 1`, `default_value: str = "NOT_FOUND"`, `left_boundary: str = ""`, `right_boundary: str = ""`, `scope: str = "body"`.
  - `@dataclass(frozen=True) Correlation`: `variable: str`, `value: str`, `source_index: int`, `target_indexes: tuple[int, ...]`, `extractor: Extractor`, `confidence: float`, `kind: str`, `locations: tuple[str, ...]` (where the value was consumed, e.g. `"query:session_id"`, `"header:Authorization"`, `"body"`).
  - `@dataclass(frozen=True) CorrelationReport`: `correlations: tuple[Correlation, ...]`, `suggestions: tuple[Correlation, ...]` (below the floor), `cookie_managed: tuple[str, ...]` (cookie names covered by the Cookie Manager instead of an extractor), `to_dict()`.
  - `correlate(flow: Flow, *, floor: float = signatures.CONFIDENCE_FLOOR) -> CorrelationReport`.
  - `apply(flow: Flow, report: CorrelationReport) -> Flow` — returns a new flow with every correlated literal replaced by `${variable}` in URLs, query values, header values, and bodies.

Behaviour requirements:
- A candidate value must appear in a response at index `i` and in at least one request at index `j > i`. The earliest such response wins.
- Variable naming: derived from where the value was found in the response. A JSON field named `token` becomes `token`; nested `data.session.id` becomes `data_session_id`; a regex-extracted HTML input named `csrf_token` becomes `csrf_token`. Collisions get a numeric suffix (`token_2`).
- JSON responses use a JSON extractor with a JSONPath (`$.token`, `$.data.session.id`).
- HTML responses use a regex extractor whose expression captures the value: for `<input ... name="csrf_token" value="X">` emit `name="csrf_token"\s+value="([^"]+)"`. For any other HTML occurrence fall back to a boundary extractor using 20 characters of surrounding literal text.
- Values delivered via `Set-Cookie` are not extracted; their names go into `cookie_managed` and the JMX gets a Cookie Manager.
- Values shorter than 4 characters are never correlated.
- Substring safety: a value is only correlated into a target when it appears as a whole query value, a whole header value, a bearer token inside a header, a whole JSON string value, or a whole path segment — never as an arbitrary substring of a longer word.

- [ ] **Step 1: Write the failing tests**

`tests/correlator/test_engine.py`:

```python
from __future__ import annotations

from pathlib import Path

from perfsage_jmeter_mcp.correlator import engine
from perfsage_jmeter_mcp.recorder import har

FIXTURE = Path(__file__).parents[1] / "recorder" / "fixtures" / "login_flow.har"


def _report() -> engine.CorrelationReport:
    return engine.correlate(har.load_har(FIXTURE))


def test_csrf_token_from_html_is_correlated_with_a_regex_extractor() -> None:
    report = _report()
    csrf = next(c for c in report.correlations if c.variable == "csrf_token")

    assert csrf.source_index == 0
    assert csrf.target_indexes == (1,)
    assert csrf.extractor.kind == "regex"
    assert "csrf_token" in csrf.extractor.expression


def test_bearer_token_from_json_is_correlated_with_a_json_extractor() -> None:
    report = _report()
    token = next(c for c in report.correlations if c.variable == "token")

    assert token.source_index == 1
    assert token.target_indexes == (2, 3)
    assert token.extractor.kind == "json"
    assert token.extractor.expression == "$.token"
    assert "header:Authorization" in token.locations
    assert token.kind == "jwt"


def test_session_id_is_correlated_into_a_query_parameter() -> None:
    report = _report()
    session = next(c for c in report.correlations if c.variable == "session_id")

    assert session.extractor.expression == "$.session_id"
    assert "query:session_id" in session.locations


def test_cart_id_from_a_json_response_is_correlated_into_a_path_segment() -> None:
    report = _report()
    cart = next(c for c in report.correlations if c.variable == "cart_id")

    assert cart.source_index == 2
    assert cart.target_indexes == (3,)
    assert cart.extractor.expression == "$.cart_id"


def test_set_cookie_values_are_delegated_to_the_cookie_manager() -> None:
    report = _report()

    assert "SESSION" in report.cookie_managed
    assert all(c.variable != "SESSION" for c in report.correlations)


def test_static_credentials_are_not_correlated() -> None:
    report = _report()

    assert all(c.value != "demo" for c in report.correlations)


def test_apply_rewrites_every_occurrence_as_a_jmeter_variable() -> None:
    flow = har.load_har(FIXTURE)
    rewritten = engine.apply(flow, engine.correlate(flow))

    cart = rewritten.requests[2]
    checkout = rewritten.requests[3]
    login = rewritten.requests[1]

    assert cart.query["session_id"] == "${session_id}"
    assert cart.headers["Authorization"] == "Bearer ${token}"
    assert "${cart_id}" in checkout.url
    assert login.body is not None and "${csrf_token}" in login.body


def test_apply_leaves_static_values_untouched() -> None:
    flow = har.load_har(FIXTURE)
    rewritten = engine.apply(flow, engine.correlate(flow))

    assert rewritten.requests[1].body is not None
    assert '"user":"demo"' in rewritten.requests[1].body.replace(" ", "")


def test_low_confidence_candidates_are_reported_as_suggestions_not_correlations() -> None:
    report = _report()

    assert all(c.confidence >= 0.6 for c in report.correlations)
    for suggestion in report.suggestions:
        assert suggestion.confidence < 0.6


def test_report_is_json_serialisable() -> None:
    import json

    assert json.dumps(_report().to_dict())
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --python 3.12 --extra dev pytest tests/correlator/test_engine.py -v`
Expected: `ModuleNotFoundError: No module named 'perfsage_jmeter_mcp.correlator.engine'`.

- [ ] **Step 3: Implement `correlator/engine.py`**

Suggested internal shape, in this order:
1. `_index_response_values(response) -> list[_Candidate]` where `_Candidate` carries `value`, `json_path | None`, `html_hint | None`, `cookie_name | None`, `suggested_name`.
   - For `application/json` bodies, walk the parsed structure recursively producing dotted paths for string and number leaves.
   - For `text/html` bodies, find `name="X" value="Y"` pairs and `data-*` attributes.
   - For `Set-Cookie` headers, parse the cookie name.
2. `_find_consumers(value, requests, after_index) -> list[tuple[int, str]]` returning `(request_index, location)` using the substring-safety rules.
3. Build `Correlation` objects; assign variable names with collision suffixes; split into `correlations` and `suggestions` at `floor`.
4. `apply` does literal replacement of `value` with `"${" + variable + "}"` across url, query values, header values, and body, longest value first so that a value that contains another is replaced before its substring.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --python 3.12 --extra dev pytest tests/correlator/ -v`
Expected: all pass.

- [ ] **Step 5: Verify lint and types, then commit**

```bash
uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
git add perfsage_jmeter_mcp/correlator tests/correlator
git commit -m "feat(correlator): detect and rewrite dynamic values into jmeter variables"
```

---

### Task 8: JMX generator

**Files:**
- Create: `perfsage_jmeter_mcp/generator/__init__.py`
- Create: `perfsage_jmeter_mcp/generator/workload.py`
- Create: `perfsage_jmeter_mcp/generator/elements.py`
- Create: `perfsage_jmeter_mcp/generator/jmx.py`
- Create: `tests/generator/__init__.py`
- Create: `tests/generator/test_workload.py`
- Create: `tests/generator/test_jmx.py`

**Interfaces:**
- Consumes: `recorder.models.Flow`, `correlator.engine.{CorrelationReport, Extractor}`, `errors.ScriptGenerationError`.
- Produces:
  - `generator.workload.WorkloadProfile` — `@dataclass(frozen=True)` with `strategy: str` (`"fixed"|"ramp"|"stress"`), `threads: int`, `ramp_up_seconds: int`, `duration_seconds: int`, `loops: int = -1`, `throughput_rpm: float | None = None`, `think_time_ms: int = 0`; `validate()` raising `ScriptGenerationError` for non-positive threads or duration; classmethods `fixed(threads, duration_seconds, **kw)`, `ramp(threads, ramp_up_seconds, duration_seconds, **kw)`, `stress(...)`; `to_dict()`/`from_dict()`.
  - `generator.elements` — one function per JMeter element returning an `xml.etree.ElementTree.Element`: `test_plan(name)`, `thread_group(profile)`, `http_defaults(scheme, host, port)`, `header_manager(headers)`, `cookie_manager()`, `cache_manager()`, `http_sampler(request)`, `transaction_controller(name)`, `json_extractor(extractor)`, `regex_extractor(extractor)`, `boundary_extractor(extractor)`, `response_assertion(codes)`, `constant_timer(ms)`, `csv_data_set(filename, variable_names)`, `user_defined_variables(mapping)`, `backend_listener(implementation, properties)`, `simple_data_writer(filename)`.
  - `generator.jmx.build_jmx(flow, report, profile, *, name=None, assert_status=True, csv_variables=None, backend_listener=None) -> str` — returns the complete JMX document as a UTF-8 XML string starting with `<?xml version="1.0" encoding="UTF-8"?>` and `<jmeterTestPlan version="1.2" properties="5.0" jmeter="5.6.3">`.
  - `generator.jmx.write_jmx(...) -> Path`.

Structural requirements for the emitted document:
- Root `jmeterTestPlan` > `hashTree` > `TestPlan` + `hashTree` > `ThreadGroup` + `hashTree` > per-request `TransactionController` + `hashTree` > `HTTPSamplerProxy` + `hashTree` > extractors/assertions/timers.
- Every JMeter element carries `guiclass`, `testclass`, `testname`, and `enabled="true"`.
- Each extractor is attached under the sampler whose response produced it (source index), not the consumer.
- A `CookieManager` is added at thread-group level whenever `report.cookie_managed` is non-empty.
- The thread group is `ThreadGroup` for `fixed`, and `com.blazemeter.jmeter.threads.arrivals.ArrivalsThreadGroup`-free: use the stock `ThreadGroup` with `LoopController` for `fixed`/`ramp`, and `kg.apc.jmeter.threads.SteppingThreadGroup` for `stress`.

- [ ] **Step 1: Write the failing tests**

`tests/generator/test_workload.py`:

```python
from __future__ import annotations

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile


def test_fixed_profile_holds_threads_for_the_duration() -> None:
    profile = WorkloadProfile.fixed(threads=50, duration_seconds=300)

    assert profile.strategy == "fixed"
    assert profile.threads == 50
    assert profile.duration_seconds == 300
    assert profile.loops == -1


def test_ramp_profile_records_the_ramp_window() -> None:
    profile = WorkloadProfile.ramp(threads=100, ramp_up_seconds=60, duration_seconds=600)

    assert profile.strategy == "ramp"
    assert profile.ramp_up_seconds == 60


def test_non_positive_threads_are_rejected() -> None:
    with pytest.raises(errors.ScriptGenerationError):
        WorkloadProfile.fixed(threads=0, duration_seconds=60).validate()


def test_non_positive_duration_is_rejected() -> None:
    with pytest.raises(errors.ScriptGenerationError):
        WorkloadProfile.fixed(threads=5, duration_seconds=0).validate()


def test_profile_round_trips_through_a_dict() -> None:
    profile = WorkloadProfile.ramp(threads=10, ramp_up_seconds=5, duration_seconds=60, think_time_ms=250)

    assert WorkloadProfile.from_dict(profile.to_dict()) == profile
```

`tests/generator/test_jmx.py`:

```python
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from perfsage_jmeter_mcp.correlator import engine
from perfsage_jmeter_mcp.generator.jmx import build_jmx, write_jmx
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile
from perfsage_jmeter_mcp.recorder import har

FIXTURE = Path(__file__).parents[1] / "recorder" / "fixtures" / "login_flow.har"


def _document() -> ET.Element:
    flow = har.load_har(FIXTURE)
    report = engine.correlate(flow)
    xml = build_jmx(engine.apply(flow, report), report, WorkloadProfile.fixed(threads=10, duration_seconds=60))
    return ET.fromstring(xml)


def test_document_declares_the_pinned_jmeter_version() -> None:
    flow = har.load_har(FIXTURE)
    xml = build_jmx(flow, engine.correlate(flow), WorkloadProfile.fixed(threads=1, duration_seconds=10))

    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert 'jmeter="5.6.3"' in xml


def test_document_is_well_formed_xml_with_a_test_plan_and_thread_group() -> None:
    root = _document()

    assert root.tag == "jmeterTestPlan"
    assert root.find("./hashTree/TestPlan") is not None
    assert root.find("./hashTree/hashTree/ThreadGroup") is not None


def test_thread_group_carries_the_workload_profile() -> None:
    root = _document()
    group = root.find("./hashTree/hashTree/ThreadGroup")

    assert group is not None
    num_threads = group.find("./stringProp[@name='ThreadGroup.num_threads']")
    duration = group.find("./stringProp[@name='ThreadGroup.duration']")
    assert num_threads is not None and num_threads.text == "10"
    assert duration is not None and duration.text == "60"


def test_every_application_request_becomes_a_sampler() -> None:
    root = _document()
    samplers = root.findall(".//HTTPSamplerProxy")

    paths = [s.find("./stringProp[@name='HTTPSampler.path']") for s in samplers]
    values = [p.text for p in paths if p is not None]
    assert len(samplers) == 4
    assert "/login" in values
    assert any(value is not None and "${cart_id}" in value for value in values)


def test_correlated_extractors_are_attached_under_their_source_sampler() -> None:
    root = _document()
    json_extractors = root.findall(".//JSONPostProcessor")
    regex_extractors = root.findall(".//RegexExtractor")

    json_names = {
        e.find("./stringProp[@name='JSONPostProcessor.referenceNames']").text  # type: ignore[union-attr]
        for e in json_extractors
    }
    assert {"token", "session_id", "cart_id"} <= json_names
    assert len(regex_extractors) >= 1


def test_cookie_manager_is_present_when_the_flow_sets_cookies() -> None:
    root = _document()

    assert root.find(".//CookieManager") is not None


def test_response_assertions_are_added_by_default() -> None:
    root = _document()

    assert len(root.findall(".//ResponseAssertion")) == 4


def test_stress_strategy_emits_a_stepping_thread_group() -> None:
    flow = har.load_har(FIXTURE)
    report = engine.correlate(flow)
    xml = build_jmx(flow, report, WorkloadProfile.stress(threads=200, ramp_up_seconds=10, duration_seconds=600))

    assert "SteppingThreadGroup" in xml


def test_think_time_emits_a_constant_timer() -> None:
    flow = har.load_har(FIXTURE)
    report = engine.correlate(flow)
    xml = build_jmx(
        flow, report, WorkloadProfile.fixed(threads=1, duration_seconds=10, think_time_ms=750)
    )

    assert "ConstantTimer" in xml
    assert "750" in xml


def test_write_jmx_creates_a_file_that_parses(tmp_path: Path) -> None:
    flow = har.load_har(FIXTURE)
    report = engine.correlate(flow)
    target = tmp_path / "plan.jmx"

    written = write_jmx(flow, report, WorkloadProfile.fixed(threads=1, duration_seconds=10), path=target)

    assert written == target
    ET.parse(target)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --python 3.12 --extra dev pytest tests/generator/ -v`
Expected: `ModuleNotFoundError: No module named 'perfsage_jmeter_mcp.generator'`.

- [ ] **Step 3: Implement `generator/workload.py`, `generator/elements.py`, `generator/jmx.py`**

Notes:
- JMeter's XML uses a sibling-`hashTree` convention: every element is followed by its own `hashTree` containing its children. Build a small helper `def _append(parent_hash_tree, element, children=())` that appends the element and then its `hashTree`, recursing for children.
- `HTTPSamplerProxy` needs `HTTPSampler.domain`, `.port`, `.protocol`, `.path`, `.method`, `.follow_redirects` (`true`), `.auto_redirects` (`false`), `.use_keepalive` (`true`), and an `elementProp` named `HTTPsampler.Arguments` of type `Arguments`. A raw body is expressed with `HTTPSampler.postBodyRaw = true` and a single unnamed argument whose `Argument.value` is the body.
- Query parameters go into the `Arguments` collection with `HTTPArgument.always_encode = false` and `Argument.metadata = "="`.
- `JSONPostProcessor` fields: `JSONPostProcessor.referenceNames`, `.jsonPathExprs`, `.match_numbers`, `.defaultValues`.
- `RegexExtractor` fields: `RegexExtractor.useHeaders` (`false`), `.refname`, `.regex`, `.template` (`$1$`), `.default`, `.match_number`.
- `BoundaryExtractor` fields: `BoundaryExtractor.useHeaders`, `.refname`, `.lboundary`, `.rboundary`, `.default`, `.match_number`.
- Emit the XML with `ET.indent(tree, space="  ")` then `ET.tostring(root, encoding="unicode")`, prefixing the declaration manually.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --python 3.12 --extra dev pytest tests/generator/ -v`
Expected: all pass.

- [ ] **Step 5: Validate the generated plan against real JMeter**

If `/tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3` exists from Task 3, generate a plan against a local server and run it for a few seconds to prove JMeter can load the document. Otherwise generate the plan and confirm JMeter parses it:

Run:
```bash
uv run --python 3.12 --extra dev python -c "
from pathlib import Path
from perfsage_jmeter_mcp.recorder import har
from perfsage_jmeter_mcp.correlator import engine
from perfsage_jmeter_mcp.generator.jmx import write_jmx
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile
flow = har.load_har(Path('tests/recorder/fixtures/login_flow.har'))
report = engine.correlate(flow)
print(write_jmx(engine.apply(flow, report), report, WorkloadProfile.fixed(threads=1, duration_seconds=5), path=Path('/tmp/perfsage-plan.jmx')))
"
JAVA_HOME=/tmp/perfsage-smoke/jdk/current /tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3/bin/jmeter -n -t /tmp/perfsage-plan.jmx -l /tmp/perfsage-plan.jtl 2>&1 | tail -30
```
Expected: JMeter loads the plan and starts the test. The samplers will fail to connect because `shop.perfsage.test` does not resolve — that is fine and expected. What must NOT appear is any plan-loading error (`ClassNotFoundException`, `Error in NonGUIDriver`, `Cannot find class`). Paste the tail of the output into your report. If JMeter reports a plan-loading error, that is a real defect in the generator — fix it before finishing.

- [ ] **Step 6: Verify lint and types, then commit**

```bash
uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
git add perfsage_jmeter_mcp/generator tests/generator
git commit -m "feat(generator): emit jmeter 5.6.3 test plans from correlated flows"
```

---

### Task 9: JTL parsing and metrics

**Files:**
- Create: `perfsage_jmeter_mcp/analytics/__init__.py`
- Create: `perfsage_jmeter_mcp/analytics/jtl.py`
- Create: `tests/analytics/__init__.py`
- Create: `tests/analytics/fixtures/sample_results.jtl`
- Create: `tests/analytics/test_jtl.py`

**Interfaces:**
- Consumes: `errors.AnalysisError`.
- Produces (in `analytics.jtl`):
  - `@dataclass(frozen=True) Sample`: `timestamp_ms: int`, `elapsed_ms: int`, `label: str`, `response_code: str`, `success: bool`, `thread_count: int`, `latency_ms: int`, `bytes_received: int`.
  - `iter_samples(path: Path) -> Iterator[Sample]` — streams a CSV JTL with a header row; raises `AnalysisError` for a missing file, an empty file, or a header without `timeStamp`/`elapsed`/`label`/`success`.
  - `@dataclass(frozen=True) Metrics`: `label: str`, `count: int`, `errors: int`, `error_rate: float`, `avg_ms: float`, `min_ms: int`, `max_ms: int`, `p50_ms: float`, `p90_ms: float`, `p95_ms: float`, `p99_ms: float`, `throughput_rps: float`, `tail_ratio: float`, `duration_seconds: float`; `to_dict()`.
  - `@dataclass(frozen=True) ResultSummary`: `overall: Metrics`, `by_label: tuple[Metrics, ...]`, `start_ms: int`, `end_ms: int`, `error_codes: dict[str, int]`; `to_dict()`.
  - `percentile(sorted_values: Sequence[float], fraction: float) -> float` — linear interpolation between closest ranks, matching `numpy.percentile` default behaviour.
  - `summarize(path: Path) -> ResultSummary` and `summarize_samples(samples: Iterable[Sample]) -> ResultSummary`.
  - `RollingWindow` class: `__init__(self, window_seconds: float)`, `add(sample: Sample) -> None`, properties `error_rate`, `p95_ms`, `count`, `gateway_error_streak`. It evicts samples older than `window_seconds` relative to the newest sample. `gateway_error_streak` counts consecutive trailing samples whose response code is 502, 503, or 504.

- [ ] **Step 1: Create the JTL fixture**

`tests/analytics/fixtures/sample_results.jtl` — a CSV JTL with the standard header:

```
timeStamp,elapsed,label,responseCode,responseMessage,threadName,dataType,success,failureMessage,bytes,sentBytes,grpThreads,allThreads,URL,Latency,IdleTime,Connect
```

and exactly 10 rows spanning timestamps `1735689600000` to `1735689609000` (one per second):
- 4 rows labelled `GET /login` with elapsed `100, 120, 110, 5000`, all `responseCode=200`, `success=true`, `Latency` equal to elapsed minus 10.
- 4 rows labelled `POST /api/auth/login` with elapsed `200, 220, 210, 230`, `success=true`, `responseCode=200`.
- 2 rows labelled `GET /api/cart` with elapsed `300, 350`, one `responseCode=200 success=true`, one `responseCode=503 success=false failureMessage=Service Unavailable`.

Fill `bytes=1024`, `sentBytes=256`, `grpThreads=10`, `allThreads=10`, `threadName=TG 1-1`, `dataType=text`, `IdleTime=0`, `Connect=5`, `URL=https://shop.perfsage.test<path>`.

- [ ] **Step 2: Write the failing tests**

`tests/analytics/test_jtl.py`:

```python
from __future__ import annotations

from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics import jtl

FIXTURE = Path(__file__).parent / "fixtures" / "sample_results.jtl"


def test_streams_every_sample_with_typed_fields() -> None:
    samples = list(jtl.iter_samples(FIXTURE))

    assert len(samples) == 10
    assert samples[0].label == "GET /login"
    assert samples[0].elapsed_ms == 100
    assert samples[0].success is True
    assert isinstance(samples[0].timestamp_ms, int)


def test_failed_samples_are_marked_unsuccessful() -> None:
    failures = [s for s in jtl.iter_samples(FIXTURE) if not s.success]

    assert len(failures) == 1
    assert failures[0].response_code == "503"


def test_missing_file_raises_an_analysis_error(tmp_path: Path) -> None:
    with pytest.raises(errors.AnalysisError):
        list(jtl.iter_samples(tmp_path / "absent.jtl"))


def test_header_without_required_columns_raises(tmp_path: Path) -> None:
    broken = tmp_path / "broken.jtl"
    broken.write_text("a,b,c\n1,2,3\n")

    with pytest.raises(errors.AnalysisError) as excinfo:
        list(jtl.iter_samples(broken))

    assert "timeStamp" in str(excinfo.value)


@pytest.mark.parametrize(
    ("fraction", "expected"),
    [(0.5, 5.5), (0.9, 9.1), (0.95, 9.55), (0.99, 9.91), (1.0, 10.0)],
)
def test_percentile_interpolates_between_ranks(fraction: float, expected: float) -> None:
    values = [float(v) for v in range(1, 11)]

    assert jtl.percentile(values, fraction) == pytest.approx(expected)


def test_percentile_of_a_single_value_is_that_value() -> None:
    assert jtl.percentile([42.0], 0.99) == 42.0


def test_overall_metrics_cover_count_errors_and_tail_latency() -> None:
    summary = jtl.summarize(FIXTURE)

    assert summary.overall.count == 10
    assert summary.overall.errors == 1
    assert summary.overall.error_rate == pytest.approx(0.1)
    assert summary.overall.max_ms == 5000
    assert summary.overall.p99_ms > summary.overall.p50_ms
    assert summary.overall.tail_ratio > 1.0


def test_per_label_metrics_are_reported_for_every_label() -> None:
    summary = jtl.summarize(FIXTURE)
    labels = {metrics.label for metrics in summary.by_label}

    assert labels == {"GET /login", "POST /api/auth/login", "GET /api/cart"}
    login = next(m for m in summary.by_label if m.label == "GET /login")
    assert login.count == 4
    assert login.max_ms == 5000


def test_error_codes_are_tallied() -> None:
    summary = jtl.summarize(FIXTURE)

    assert summary.error_codes == {"503": 1}


def test_throughput_uses_the_measured_window() -> None:
    summary = jtl.summarize(FIXTURE)

    assert summary.overall.duration_seconds == pytest.approx(9.0)
    assert summary.overall.throughput_rps == pytest.approx(10 / 9.0)


def test_summary_is_json_serialisable() -> None:
    import json

    assert json.dumps(jtl.summarize(FIXTURE).to_dict())


def test_rolling_window_evicts_samples_outside_the_window() -> None:
    window = jtl.RollingWindow(window_seconds=10)
    for index in range(20):
        window.add(
            jtl.Sample(
                timestamp_ms=1_000 * index,
                elapsed_ms=100,
                label="x",
                response_code="200",
                success=True,
                thread_count=1,
                latency_ms=90,
                bytes_received=10,
            )
        )

    assert window.count == 11


def test_rolling_window_reports_error_rate_and_p95() -> None:
    window = jtl.RollingWindow(window_seconds=60)
    for index in range(10):
        window.add(
            jtl.Sample(
                timestamp_ms=1_000 * index,
                elapsed_ms=100 * (index + 1),
                label="x",
                response_code="200" if index < 8 else "500",
                success=index < 8,
                thread_count=1,
                latency_ms=90,
                bytes_received=10,
            )
        )

    assert window.error_rate == pytest.approx(0.2)
    assert window.p95_ms == pytest.approx(955.0)


def test_rolling_window_counts_consecutive_gateway_errors() -> None:
    window = jtl.RollingWindow(window_seconds=60)
    codes = ["200", "503", "200", "502", "503", "504"]
    for index, code in enumerate(codes):
        window.add(
            jtl.Sample(
                timestamp_ms=1_000 * index,
                elapsed_ms=100,
                label="x",
                response_code=code,
                success=code == "200",
                thread_count=1,
                latency_ms=90,
                bytes_received=10,
            )
        )

    assert window.gateway_error_streak == 3
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run --python 3.12 --extra dev pytest tests/analytics/ -v`
Expected: `ModuleNotFoundError: No module named 'perfsage_jmeter_mcp.analytics'`.

- [ ] **Step 4: Implement `analytics/jtl.py`**

Notes:
- `percentile` with linear interpolation: `rank = fraction * (n - 1)`; `lower = floor(rank)`; `upper = ceil(rank)`; interpolate. This is what the parametrised test expects.
- `duration_seconds` is `(end_ms - start_ms) / 1000`, and when that is zero, fall back to `1.0` so throughput never divides by zero.
- `tail_ratio` is `p99_ms / p50_ms`, `0.0` when `p50_ms` is zero.
- Use `csv.DictReader`; coerce `success` from the strings `"true"`/`"false"` case-insensitively.
- `RollingWindow` uses a `collections.deque`.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run --python 3.12 --extra dev pytest tests/analytics/ -v`
Expected: all pass.

- [ ] **Step 6: Verify lint and types, then commit**

```bash
uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
git add perfsage_jmeter_mcp/analytics tests/analytics
git commit -m "feat(analytics): stream JTL samples into tail-latency metrics"
```

---

### Task 10: Guardrails

**Files:**
- Create: `perfsage_jmeter_mcp/runner/__init__.py`
- Create: `perfsage_jmeter_mcp/runner/guardrails.py`
- Create: `tests/runner/__init__.py`
- Create: `tests/runner/test_guardrails.py`

**Interfaces:**
- Consumes: `analytics.jtl.{Sample, RollingWindow}`, `config` defaults, `errors.GuardrailAbort`.
- Produces (in `runner.guardrails`):
  - `@dataclass(frozen=True) GuardrailConfig`: `error_rate_threshold: float = config.DEFAULT_ERROR_RATE_THRESHOLD`, `p95_ceiling_ms: float = config.DEFAULT_P95_CEILING_MS`, `gateway_error_streak: int = config.DEFAULT_GATEWAY_ERROR_STREAK`, `window_seconds: float = 30.0`, `minimum_samples: int = 20`, `acknowledged_risk: bool = False`; `validate()` raising `GuardrailAbort` when a threshold is loosened past a safe bound (`error_rate_threshold > 0.5`, `p95_ceiling_ms > 120_000`) without `acknowledged_risk`; `to_dict()`/`from_dict()`.
  - `@dataclass(frozen=True) GuardrailBreach`: `rule: str` (`"error_rate"|"p95_ceiling"|"gateway_errors"`), `observed: float`, `threshold: float`, `message: str`.
  - `GuardrailMonitor` class: `__init__(self, config: GuardrailConfig)`, `observe(sample: Sample) -> GuardrailBreach | None`, property `breach: GuardrailBreach | None`, property `tripped: bool`. It returns a breach at most once (the first). It never evaluates the rate rules until `minimum_samples` samples have been seen in the window; the gateway-error streak rule applies immediately.

Breach messages must name the observed value and the threshold, e.g. `"error rate 12.5% over the last 30s exceeds the 5.0% guardrail"`.

- [ ] **Step 1: Write the failing tests**

`tests/runner/test_guardrails.py`:

```python
from __future__ import annotations

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics.jtl import Sample
from perfsage_jmeter_mcp.runner import guardrails


def _sample(index: int, *, elapsed: int = 100, code: str = "200") -> Sample:
    return Sample(
        timestamp_ms=1_000 * index,
        elapsed_ms=elapsed,
        label="x",
        response_code=code,
        success=code.startswith("2"),
        thread_count=1,
        latency_ms=elapsed - 10,
        bytes_received=100,
    )


def test_healthy_traffic_never_trips() -> None:
    monitor = guardrails.GuardrailMonitor(guardrails.GuardrailConfig())

    for index in range(100):
        assert monitor.observe(_sample(index)) is None

    assert monitor.tripped is False


def test_rate_rules_wait_for_the_minimum_sample_count() -> None:
    monitor = guardrails.GuardrailMonitor(
        guardrails.GuardrailConfig(minimum_samples=20, window_seconds=600)
    )

    for index in range(10):
        assert monitor.observe(_sample(index, code="500")) is None


def test_error_rate_breach_names_the_observed_value_and_threshold() -> None:
    monitor = guardrails.GuardrailMonitor(
        guardrails.GuardrailConfig(minimum_samples=10, window_seconds=600, gateway_error_streak=999)
    )

    breach = None
    for index in range(40):
        breach = monitor.observe(_sample(index, code="500" if index % 4 == 0 else "200")) or breach

    assert breach is not None
    assert breach.rule == "error_rate"
    assert breach.observed == pytest.approx(0.25, abs=0.05)
    assert "5.0%" in breach.message


def test_p95_ceiling_breach_is_reported() -> None:
    monitor = guardrails.GuardrailMonitor(
        guardrails.GuardrailConfig(minimum_samples=10, window_seconds=600, p95_ceiling_ms=1000)
    )

    breach = None
    for index in range(40):
        breach = monitor.observe(_sample(index, elapsed=9000)) or breach

    assert breach is not None
    assert breach.rule == "p95_ceiling"
    assert breach.threshold == 1000


def test_gateway_error_streak_trips_before_the_minimum_sample_count() -> None:
    monitor = guardrails.GuardrailMonitor(
        guardrails.GuardrailConfig(minimum_samples=1000, gateway_error_streak=3)
    )

    breaches = [monitor.observe(_sample(index, code="503")) for index in range(5)]

    assert any(b is not None and b.rule == "gateway_errors" for b in breaches)


def test_only_the_first_breach_is_reported() -> None:
    monitor = guardrails.GuardrailMonitor(guardrails.GuardrailConfig(minimum_samples=1, gateway_error_streak=2))

    results = [monitor.observe(_sample(index, code="503")) for index in range(10)]

    assert sum(1 for result in results if result is not None) == 1
    assert monitor.tripped is True


def test_dangerously_loose_thresholds_require_acknowledgement() -> None:
    with pytest.raises(errors.GuardrailAbort):
        guardrails.GuardrailConfig(error_rate_threshold=0.9).validate()

    with pytest.raises(errors.GuardrailAbort):
        guardrails.GuardrailConfig(p95_ceiling_ms=200_000).validate()


def test_acknowledged_risk_allows_loose_thresholds() -> None:
    guardrails.GuardrailConfig(error_rate_threshold=0.9, acknowledged_risk=True).validate()


def test_config_round_trips_through_a_dict() -> None:
    original = guardrails.GuardrailConfig(error_rate_threshold=0.02, window_seconds=15)

    assert guardrails.GuardrailConfig.from_dict(original.to_dict()) == original
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --python 3.12 --extra dev pytest tests/runner/test_guardrails.py -v`
Expected: `ModuleNotFoundError: No module named 'perfsage_jmeter_mcp.runner'`.

- [ ] **Step 3: Implement `runner/guardrails.py`**

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --python 3.12 --extra dev pytest tests/runner/ -v`
Expected: all pass.

- [ ] **Step 5: Verify lint and types, then commit**

```bash
uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
git add perfsage_jmeter_mcp/runner tests/runner
git commit -m "feat(runner): add always-on load test guardrails"
```

---

### Task 11: Execution engine

**Files:**
- Create: `perfsage_jmeter_mcp/runner/command.py`
- Create: `perfsage_jmeter_mcp/runner/executor.py`
- Create: `tests/runner/test_command.py`
- Create: `tests/runner/test_executor.py`

**Interfaces:**
- Consumes: `config.PerfSagePaths`, `env.provision.ProvisionResult`, `analytics.jtl.{iter_samples, summarize, Sample}`, `runner.guardrails.{GuardrailConfig, GuardrailMonitor, GuardrailBreach}`, `errors.ExecutionError`.
- Produces:
  - `runner.command.build_native_argv(jmeter_executable, plan, results, report_dir=None, properties=None) -> list[str]` — `[str(jmeter_executable), "-n", "-t", str(plan), "-l", str(results)]` plus `["-e", "-o", str(report_dir)]` when a report dir is given, plus `-J<key>=<value>` for each property, sorted by key.
  - `runner.command.build_docker_argv(image, plan, results, workdir, report_dir=None, properties=None) -> list[str]` — `["docker", "run", "--rm", "-v", f"{workdir}:/work", "-w", "/work", image, "-n", "-t", <plan relative to workdir>, "-l", <results relative to workdir>, ...]`; raises `ExecutionError` when `plan` or `results` is outside `workdir`.
  - `runner.command.DEFAULT_DOCKER_IMAGE = "justb4/jmeter:5.5"`.
  - `runner.executor.RunRequest` — `@dataclass(frozen=True)`: `plan: Path`, `run_id: str`, `workdir: Path`, `guardrails: GuardrailConfig`, `properties: dict[str, str]`, `generate_html_report: bool`, `timeout_seconds: float | None`.
  - `runner.executor.RunResult` — `@dataclass(frozen=True)`: `run_id: str`, `status: str` (`"completed"|"aborted_by_guardrail"|"failed"|"timed_out"`), `exit_code: int | None`, `plan: Path`, `results_path: Path`, `html_report: Path | None`, `summary: ResultSummary | None`, `breach: GuardrailBreach | None`, `execution_mode: str`, `argv: tuple[str, ...]`, `stdout_tail: str`, `stderr_tail: str`, `started_at: float`, `finished_at: float`; `to_dict()`.
  - `runner.executor.ProcessHandle` — `Protocol` with `poll() -> int | None`, `terminate() -> None`, `kill() -> None`, `wait(timeout: float | None = None) -> int`, and attributes `stdout`, `stderr`.
  - `runner.executor.ProcessLauncher = Callable[[list[str], Path, Mapping[str, str]], ProcessHandle]`.
  - `runner.executor.run_test(request, *, provision, paths, launcher=None, poll_interval=0.5, clock=time.monotonic) -> RunResult` — launches JMeter, tails the JTL as it is written, feeds each new sample to the `GuardrailMonitor`, terminates the process on a breach, and summarises the JTL at the end. Uses `provision.execution_mode` to pick native vs Docker argv, and passes `JAVA_HOME` from the provisioned JDK in the child environment only.
  - `runner.executor.tail_samples(path: Path, offset: int) -> tuple[list[Sample], int]` — reads new complete lines from `offset`, returns parsed samples and the new offset; a partially written final line is not consumed.

- [ ] **Step 1: Write the failing tests**

`tests/runner/test_command.py`:

```python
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

    assert argv[:8] == ["docker", "run", "--rm", "-v", "/w:/work", "-w", "/work", command.DEFAULT_DOCKER_IMAGE]
    assert "-t" in argv and "p.jmx" in argv
    assert "out/r.jtl" in argv


def test_docker_argv_rejects_paths_outside_the_mounted_workdir() -> None:
    with pytest.raises(errors.ExecutionError):
        command.build_docker_argv(
            command.DEFAULT_DOCKER_IMAGE, Path("/elsewhere/p.jmx"), Path("/w/r.jtl"), workdir=Path("/w")
        )
```

`tests/runner/test_executor.py`:

```python
from __future__ import annotations

import io
from pathlib import Path

from perfsage_jmeter_mcp import config
from perfsage_jmeter_mcp.analytics import jtl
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
        plugins=detect.PluginStatus(installed=tuple(config.REQUIRED_PLUGINS), missing=(), ext_dir=None),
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


def test_guardrail_breach_terminates_the_process_and_reports_the_rule(tmp_path: Path) -> None:
    request = _request(
        tmp_path,
        guardrails=guardrails.GuardrailConfig(minimum_samples=1, window_seconds=600, gateway_error_streak=3),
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --python 3.12 --extra dev pytest tests/runner/test_command.py tests/runner/test_executor.py -v`
Expected: `ModuleNotFoundError` for `command` and `executor`.

- [ ] **Step 3: Implement `runner/command.py` and `runner/executor.py`**

Notes:
- `run_test` creates `paths.runs / run_id`, writes `results.jtl` there, and puts the HTML report in `paths.runs / run_id / "html"`.
- The poll loop: call `process.poll()`; on `None`, tail new samples, feed the monitor, sleep `poll_interval`; on a breach, call `terminate()`, then `wait(timeout=30)` and `kill()` if it is still alive; on an integer exit code, do a final tail and break.
- `timeout_seconds` uses the injected `clock`; on expiry, terminate and return `status="timed_out"`.
- The child environment is `dict(os.environ)` plus `JAVA_HOME` and a `PATH` prefixed with the managed JDK's `bin`; never mutate `os.environ` itself.
- `stdout_tail`/`stderr_tail` keep the last 4000 characters.
- Summarise with `analytics.jtl.summarize`; when the JTL has no samples, `summary` is `None` and the status stays whatever the exit produced.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --python 3.12 --extra dev pytest tests/runner/ -v`
Expected: all pass.

- [ ] **Step 5: Run a real end-to-end test against a local server**

Start a throwaway HTTP server, generate a plan against it, and run it with the real JMeter provisioned in Task 3:

```bash
python3 -m http.server 8731 --directory /tmp >/tmp/httpserver.log 2>&1 &
uv run --python 3.12 --extra dev python -c "
from pathlib import Path
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, Flow
from perfsage_jmeter_mcp.correlator.engine import CorrelationReport
from perfsage_jmeter_mcp.generator.jmx import write_jmx
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile
flow = Flow(name='local', source='manual', requests=(
    CapturedRequest(index=0, method='GET', url='http://127.0.0.1:8731/', headers={}, query={},
                    body=None, mime_type=None, response=None, started_at=0.0),
))
write_jmx(flow, CorrelationReport(correlations=(), suggestions=(), cookie_managed=()),
          WorkloadProfile.fixed(threads=5, duration_seconds=10), path=Path('/tmp/perfsage-local.jmx'))
"
uv run --python 3.12 --extra dev python -c "
from pathlib import Path
import json
from perfsage_jmeter_mcp import config
from perfsage_jmeter_mcp.env import provision
from perfsage_jmeter_mcp.runner import executor, guardrails
paths = config.PerfSagePaths.for_root(Path('/tmp/perfsage-smoke'))
prov = provision.ensure_environment(paths)
request = executor.RunRequest(plan=Path('/tmp/perfsage-local.jmx'), run_id='local-1', workdir=Path('/tmp'),
                              guardrails=guardrails.GuardrailConfig(), properties={},
                              generate_html_report=True, timeout_seconds=180)
result = executor.run_test(request, provision=prov, paths=paths)
print(json.dumps(result.to_dict(), indent=2, default=str))
"
kill %1
```
Expected: `status: "completed"`, a non-zero sample count, an error rate of `0.0`, and a populated `html_report` path. Paste the summary block into your report. A non-zero error rate here means a real defect in the generator or executor — investigate before finishing.

- [ ] **Step 6: Verify lint and types, then commit**

```bash
uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
git add perfsage_jmeter_mcp/runner tests/runner
git commit -m "feat(runner): execute jmeter natively or in docker with live guardrails"
```

---

### Task 12: Adaptive workload discovery

**Files:**
- Create: `perfsage_jmeter_mcp/runner/adaptive.py`
- Create: `tests/runner/test_adaptive.py`

**Interfaces:**
- Consumes: `analytics.jtl.ResultSummary`, `generator.workload.WorkloadProfile`, `runner.executor.RunResult`, `errors.ExecutionError`.
- Produces (in `runner.adaptive`):
  - `@dataclass(frozen=True) DiscoveryConfig`: `start_threads: int = 5`, `step_threads: int = 5`, `max_threads: int = 200`, `max_steps: int = 12`, `hold_seconds: int = 60`, `warmup_seconds: int = 15`, `throughput_gain_floor: float = 0.05`, `latency_multiplier: float = 1.5`; `validate()` raising `ExecutionError` when `step_threads <= 0`, `max_steps <= 1`, or `hold_seconds <= warmup_seconds`; `to_dict()`/`from_dict()`.
  - `@dataclass(frozen=True) StepResult`: `step: int`, `threads: int`, `throughput_rps: float`, `p95_ms: float`, `p99_ms: float`, `error_rate: float`, `status: str`; `to_dict()`.
  - `@dataclass(frozen=True) DiscoveryOutcome`: `steps: tuple[StepResult, ...]`, `knee: StepResult | None`, `stop_reason: str` (`"throughput_plateau"|"guardrail"|"error_rate"|"max_steps"|"max_threads"`), `saturation_throughput_rps: float`, `recommended: WorkloadProfile | None`, `verdict: str`; `to_dict()`.
  - `detect_knee(steps: Sequence[StepResult], config: DiscoveryConfig) -> StepResult | None` — pure function. Returns the step *before* the first step where throughput gain over the previous step is below `throughput_gain_floor` AND p95 exceeds `latency_multiplier` times the first step's p95. Returns `None` when fewer than three steps exist or no plateau is found.
  - `recommend_profile(knee: StepResult, hold_seconds: int) -> WorkloadProfile` — `WorkloadProfile.fixed(threads=max(1, int(knee.threads * 0.8)), duration_seconds=hold_seconds)`.
  - `StepRunner = Callable[[int, int], RunResult]` — takes `(step_index, threads)` and returns the run result for that step.
  - `discover_workload(config: DiscoveryConfig, step_runner: StepRunner) -> DiscoveryOutcome` — orchestrates the ladder, stopping on knee detection, a guardrail abort, or the step/thread ceilings.
  - `verdict_line(outcome: DiscoveryOutcome) -> str` — a one-sentence, p95/p99-bearing verdict, e.g. `"Saturation at 40 threads: 182.4 req/s with p95 620 ms and p99 1150 ms; recommended sustained load is 32 threads."`

Discarding warm-up is the caller's job in the step runner (it trims the JTL window); `discover_workload` consumes only the summaries it is handed.

- [ ] **Step 1: Write the failing tests**

`tests/runner/test_adaptive.py`:

```python
from __future__ import annotations

from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics import jtl
from perfsage_jmeter_mcp.runner import adaptive, executor, guardrails


def _step(step: int, threads: int, throughput: float, p95: float, error_rate: float = 0.0) -> adaptive.StepResult:
    return adaptive.StepResult(
        step=step,
        threads=threads,
        throughput_rps=throughput,
        p95_ms=p95,
        p99_ms=p95 * 1.4,
        error_rate=error_rate,
        status="completed",
    )


def test_knee_is_the_step_before_throughput_stops_scaling() -> None:
    steps = [
        _step(0, 5, 50.0, 100.0),
        _step(1, 10, 98.0, 120.0),
        _step(2, 15, 145.0, 160.0),
        _step(3, 20, 148.0, 900.0),
    ]

    knee = adaptive.detect_knee(steps, adaptive.DiscoveryConfig())

    assert knee is not None
    assert knee.threads == 15


def test_no_knee_while_throughput_keeps_scaling_linearly() -> None:
    steps = [_step(index, 5 * (index + 1), 50.0 * (index + 1), 100.0) for index in range(5)]

    assert adaptive.detect_knee(steps, adaptive.DiscoveryConfig()) is None


def test_no_knee_when_throughput_plateaus_without_a_latency_rise() -> None:
    steps = [_step(0, 5, 50.0, 100.0), _step(1, 10, 51.0, 105.0), _step(2, 15, 51.5, 108.0)]

    assert adaptive.detect_knee(steps, adaptive.DiscoveryConfig()) is None


def test_fewer_than_three_steps_cannot_establish_a_knee() -> None:
    assert adaptive.detect_knee([_step(0, 5, 50.0, 100.0), _step(1, 10, 50.5, 900.0)], adaptive.DiscoveryConfig()) is None


def test_recommended_profile_is_eighty_percent_of_knee_concurrency() -> None:
    profile = adaptive.recommend_profile(_step(2, 40, 180.0, 600.0), hold_seconds=300)

    assert profile.threads == 32
    assert profile.strategy == "fixed"
    assert profile.duration_seconds == 300


def test_discovery_walks_the_ladder_until_the_knee(tmp_path: Path) -> None:
    throughput = {5: 50.0, 10: 98.0, 15: 145.0, 20: 148.0, 25: 149.0}
    p95 = {5: 100.0, 10: 120.0, 15: 160.0, 20: 900.0, 25: 1500.0}
    observed: list[int] = []

    def step_runner(step: int, threads: int) -> executor.RunResult:
        observed.append(threads)
        return _run_result(threads, throughput[threads], p95[threads])

    outcome = adaptive.discover_workload(
        adaptive.DiscoveryConfig(start_threads=5, step_threads=5, max_threads=25, max_steps=6),
        step_runner,
    )

    assert observed == [5, 10, 15, 20]
    assert outcome.stop_reason == "throughput_plateau"
    assert outcome.knee is not None and outcome.knee.threads == 15
    assert outcome.recommended is not None and outcome.recommended.threads == 12


def test_discovery_stops_when_a_step_is_aborted_by_a_guardrail() -> None:
    def step_runner(step: int, threads: int) -> executor.RunResult:
        if threads >= 10:
            return _run_result(threads, 40.0, 9000.0, status="aborted_by_guardrail")
        return _run_result(threads, 50.0, 100.0)

    outcome = adaptive.discover_workload(adaptive.DiscoveryConfig(start_threads=5, step_threads=5), step_runner)

    assert outcome.stop_reason == "guardrail"
    assert len(outcome.steps) == 2


def test_discovery_stops_at_the_thread_ceiling() -> None:
    def step_runner(step: int, threads: int) -> executor.RunResult:
        return _run_result(threads, 10.0 * threads, 100.0)

    outcome = adaptive.discover_workload(
        adaptive.DiscoveryConfig(start_threads=5, step_threads=5, max_threads=15, max_steps=99), step_runner
    )

    assert [s.threads for s in outcome.steps] == [5, 10, 15]
    assert outcome.stop_reason == "max_threads"


def test_discovery_stops_at_the_step_ceiling() -> None:
    def step_runner(step: int, threads: int) -> executor.RunResult:
        return _run_result(threads, 10.0 * threads, 100.0)

    outcome = adaptive.discover_workload(
        adaptive.DiscoveryConfig(start_threads=5, step_threads=5, max_threads=1000, max_steps=3), step_runner
    )

    assert len(outcome.steps) == 3
    assert outcome.stop_reason == "max_steps"


def test_saturation_throughput_is_the_highest_observed() -> None:
    def step_runner(step: int, threads: int) -> executor.RunResult:
        return _run_result(threads, {5: 50.0, 10: 90.0, 15: 80.0}[threads], 100.0)

    outcome = adaptive.discover_workload(
        adaptive.DiscoveryConfig(start_threads=5, step_threads=5, max_threads=15, max_steps=9), step_runner
    )

    assert outcome.saturation_throughput_rps == pytest.approx(90.0)


def test_verdict_states_p95_and_p99() -> None:
    outcome = adaptive.DiscoveryOutcome(
        steps=(_step(0, 5, 50.0, 100.0),),
        knee=_step(0, 40, 182.4, 620.0),
        stop_reason="throughput_plateau",
        saturation_throughput_rps=182.4,
        recommended=adaptive.recommend_profile(_step(0, 40, 182.4, 620.0), 300),
        verdict="",
    )

    line = adaptive.verdict_line(outcome)

    assert "p95" in line and "p99" in line
    assert "32" in line


def test_invalid_config_is_rejected() -> None:
    with pytest.raises(errors.ExecutionError):
        adaptive.DiscoveryConfig(step_threads=0).validate()
    with pytest.raises(errors.ExecutionError):
        adaptive.DiscoveryConfig(hold_seconds=10, warmup_seconds=10).validate()


def _run_result(threads: int, throughput: float, p95: float, status: str = "completed") -> executor.RunResult:
    metrics = jtl.Metrics(
        label="overall",
        count=100,
        errors=0,
        error_rate=0.0,
        avg_ms=p95 / 2,
        min_ms=1,
        max_ms=int(p95 * 2),
        p50_ms=p95 / 2,
        p90_ms=p95 * 0.9,
        p95_ms=p95,
        p99_ms=p95 * 1.4,
        throughput_rps=throughput,
        tail_ratio=2.8,
        duration_seconds=60.0,
    )
    summary = jtl.ResultSummary(
        overall=metrics, by_label=(metrics,), start_ms=0, end_ms=60_000, error_codes={}
    )
    return executor.RunResult(
        run_id=f"step-{threads}",
        status=status,
        exit_code=0,
        plan=Path("/tmp/p.jmx"),
        results_path=Path("/tmp/r.jtl"),
        html_report=None,
        summary=summary,
        breach=None,
        execution_mode="native",
        argv=(),
        stdout_tail="",
        stderr_tail="",
        started_at=0.0,
        finished_at=60.0,
    )
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --python 3.12 --extra dev pytest tests/runner/test_adaptive.py -v`
Expected: `ModuleNotFoundError: No module named 'perfsage_jmeter_mcp.runner.adaptive'`.

- [ ] **Step 3: Implement `runner/adaptive.py`**

Notes:
- A step whose `RunResult.summary` is `None` becomes a `StepResult` with zeroed metrics and the run's status; the ladder stops with `stop_reason="guardrail"` for `aborted_by_guardrail` and `"error_rate"` when the step's error rate exceeds 0.5.
- Threads for step `i` are `min(start_threads + i * step_threads, max_threads)`; the ladder stops once a step has already run at `max_threads`.
- Knee detection runs after each step; when it returns a step, stop with `"throughput_plateau"`.
- `verdict` on the outcome is populated by calling `verdict_line` at construction time in `discover_workload`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --python 3.12 --extra dev pytest tests/runner/ -v`
Expected: all pass.

- [ ] **Step 5: Verify lint and types, then commit**

```bash
uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
git add perfsage_jmeter_mcp/runner tests/runner
git commit -m "feat(runner): find the throughput knee with adaptive workload discovery"
```

---

### Task 13: SLO evaluation and bottleneck analysis

**Files:**
- Create: `perfsage_jmeter_mcp/analytics/slo.py`
- Create: `perfsage_jmeter_mcp/analytics/bottlenecks.py`
- Create: `tests/analytics/fixtures/slo.properties`
- Create: `tests/analytics/test_slo.py`
- Create: `tests/analytics/test_bottlenecks.py`

**Interfaces:**
- Consumes: `analytics.jtl.{ResultSummary, Metrics}`, `errors.AnalysisError`.
- Produces (in `analytics.slo`):
  - `@dataclass(frozen=True) SLODefinition`: `scope: str` (`"global"` or a sampler label), `metric: str` (`"p95"|"p99"|"error_rate"|"throughput"|"avg"`), `comparator: str` (`"<="` or `">="`), `threshold: float`.
  - `parse_slo_properties(text: str) -> tuple[SLODefinition, ...]` — reads the `perfsage-slo-reporter` format. Keys: `slo.global.p95=500`, `slo.global.p99=1200`, `slo.global.error_rate=0.01`, `slo.global.throughput=100`, and per-label `slo.label.<Sampler Name>.p95=800`. Comparators are implied: latency and error-rate metrics are `<=`, throughput is `>=`. Blank lines and `#` comments are ignored. An unknown metric raises `AnalysisError` naming the key.
  - `load_slo_properties(path: Path) -> tuple[SLODefinition, ...]`.
  - `@dataclass(frozen=True) SLOResult`: `definition: SLODefinition`, `observed: float`, `passed: bool`, `message: str`.
  - `@dataclass(frozen=True) SLOVerdict`: `results: tuple[SLOResult, ...]`, `passed: bool`, `compliance_pct: float`, `summary: str`; `to_dict()`.
  - `evaluate(summary: ResultSummary, definitions: Sequence[SLODefinition]) -> SLOVerdict` — a definition whose label is absent from the results produces a failing `SLOResult` explaining that the sampler never ran. `compliance_pct` is the share of passing definitions, rounded to one decimal. An empty definition list produces `passed=True`, `compliance_pct=100.0`, and a summary saying no SLOs were defined.

- Produces (in `analytics.bottlenecks`):
  - `@dataclass(frozen=True) Finding`: `severity: str` (`"critical"|"high"|"medium"|"info"`), `category: str` (`"slow_endpoint"|"error_endpoint"|"tail_latency"|"throughput_ceiling"|"outlier"`), `label: str`, `message: str`, `evidence: dict[str, float]`; `to_dict()`.
  - `analyze(summary: ResultSummary, *, slow_p95_ms: float = 1000.0, error_rate_threshold: float = 0.01, tail_ratio_threshold: float = 4.0) -> tuple[Finding, ...]` — findings sorted by severity then by p95 descending. Rules:
    - Any label with `error_rate > error_rate_threshold` -> `error_endpoint`, severity `critical` above 5%, else `high`.
    - Any label with `p95_ms > slow_p95_ms` -> `slow_endpoint`, severity `high` above 3x the threshold, else `medium`.
    - Any label with `tail_ratio > tail_ratio_threshold` -> `tail_latency`, severity `high`; the message must state p50, p95, and p99.
    - Any label whose `max_ms > 10 * p95_ms` -> `outlier`, severity `medium`.
    - A clean summary produces exactly one `info` finding stating the overall p95 and p99.

- [ ] **Step 1: Create the SLO fixture**

`tests/analytics/fixtures/slo.properties`:

```properties
# PerfSage SLO definitions
slo.global.p95=250
slo.global.p99=2000
slo.global.error_rate=0.05
slo.global.throughput=0.5

slo.label.GET /login.p95=200
slo.label.GET /api/cart.error_rate=0.0
```

- [ ] **Step 2: Write the failing tests**

`tests/analytics/test_slo.py`:

```python
from __future__ import annotations

from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics import jtl, slo

SLO_FIXTURE = Path(__file__).parent / "fixtures" / "slo.properties"
JTL_FIXTURE = Path(__file__).parent / "fixtures" / "sample_results.jtl"


def test_parses_global_and_per_label_definitions() -> None:
    definitions = slo.load_slo_properties(SLO_FIXTURE)

    scopes = {(d.scope, d.metric) for d in definitions}
    assert ("global", "p95") in scopes
    assert ("GET /login", "p95") in scopes
    assert ("GET /api/cart", "error_rate") in scopes


def test_comparators_are_implied_by_the_metric() -> None:
    definitions = {(d.scope, d.metric): d for d in slo.load_slo_properties(SLO_FIXTURE)}

    assert definitions[("global", "p95")].comparator == "<="
    assert definitions[("global", "error_rate")].comparator == "<="
    assert definitions[("global", "throughput")].comparator == ">="


def test_comments_and_blank_lines_are_ignored() -> None:
    definitions = slo.parse_slo_properties("# comment\n\nslo.global.p95=100\n")

    assert len(definitions) == 1


def test_unknown_metric_raises_naming_the_key() -> None:
    with pytest.raises(errors.AnalysisError) as excinfo:
        slo.parse_slo_properties("slo.global.median=100\n")

    assert "slo.global.median" in str(excinfo.value)


def test_evaluation_fails_the_gate_when_a_latency_slo_is_breached() -> None:
    verdict = slo.evaluate(jtl.summarize(JTL_FIXTURE), slo.load_slo_properties(SLO_FIXTURE))

    assert verdict.passed is False
    breached = [r for r in verdict.results if not r.passed]
    assert any(r.definition.metric == "p95" for r in breached)
    assert 0.0 <= verdict.compliance_pct <= 100.0


def test_every_result_message_names_the_observed_value_and_threshold() -> None:
    verdict = slo.evaluate(jtl.summarize(JTL_FIXTURE), slo.load_slo_properties(SLO_FIXTURE))

    for result in verdict.results:
        assert str(result.definition.threshold) in result.message or f"{result.definition.threshold:.1f}" in result.message


def test_a_definition_for_a_sampler_that_never_ran_fails_explicitly() -> None:
    definitions = slo.parse_slo_properties("slo.label.GET /absent.p95=100\n")

    verdict = slo.evaluate(jtl.summarize(JTL_FIXTURE), definitions)

    assert verdict.passed is False
    assert "never ran" in verdict.results[0].message.lower()


def test_no_definitions_passes_and_says_so() -> None:
    verdict = slo.evaluate(jtl.summarize(JTL_FIXTURE), [])

    assert verdict.passed is True
    assert verdict.compliance_pct == 100.0
    assert "no slo" in verdict.summary.lower()


def test_verdict_is_json_serialisable() -> None:
    import json

    assert json.dumps(slo.evaluate(jtl.summarize(JTL_FIXTURE), slo.load_slo_properties(SLO_FIXTURE)).to_dict())
```

`tests/analytics/test_bottlenecks.py`:

```python
from __future__ import annotations

from pathlib import Path

from perfsage_jmeter_mcp.analytics import bottlenecks, jtl

FIXTURE = Path(__file__).parent / "fixtures" / "sample_results.jtl"


def _metrics(label: str, **overrides: float) -> jtl.Metrics:
    defaults: dict[str, float] = {
        "count": 100,
        "errors": 0,
        "error_rate": 0.0,
        "avg_ms": 100.0,
        "min_ms": 10,
        "max_ms": 300,
        "p50_ms": 100.0,
        "p90_ms": 180.0,
        "p95_ms": 200.0,
        "p99_ms": 280.0,
        "throughput_rps": 50.0,
        "tail_ratio": 2.8,
        "duration_seconds": 60.0,
    }
    defaults.update(overrides)
    return jtl.Metrics(label=label, **defaults)  # type: ignore[arg-type]


def _summary(*labels: jtl.Metrics) -> jtl.ResultSummary:
    return jtl.ResultSummary(
        overall=_metrics("overall"), by_label=labels, start_ms=0, end_ms=60_000, error_codes={}
    )


def test_error_prone_endpoint_is_reported_as_critical() -> None:
    findings = bottlenecks.analyze(_summary(_metrics("POST /pay", error_rate=0.2, errors=20)))

    error_findings = [f for f in findings if f.category == "error_endpoint"]
    assert error_findings and error_findings[0].severity == "critical"
    assert "POST /pay" == error_findings[0].label


def test_slow_endpoint_severity_scales_with_how_slow_it_is() -> None:
    mild = bottlenecks.analyze(_summary(_metrics("GET /a", p95_ms=1500.0, p50_ms=1200.0, p99_ms=1800.0)))
    severe = bottlenecks.analyze(_summary(_metrics("GET /b", p95_ms=6000.0, p50_ms=5000.0, p99_ms=7000.0)))

    assert next(f for f in mild if f.category == "slow_endpoint").severity == "medium"
    assert next(f for f in severe if f.category == "slow_endpoint").severity == "high"


def test_tail_latency_finding_states_p50_p95_and_p99() -> None:
    findings = bottlenecks.analyze(
        _summary(_metrics("GET /c", p50_ms=50.0, p95_ms=400.0, p99_ms=900.0, tail_ratio=18.0))
    )

    tail = next(f for f in findings if f.category == "tail_latency")
    assert "p50" in tail.message and "p95" in tail.message and "p99" in tail.message


def test_extreme_outliers_are_flagged() -> None:
    findings = bottlenecks.analyze(_summary(_metrics("GET /d", p95_ms=200.0, max_ms=9000)))

    assert any(f.category == "outlier" for f in findings)


def test_a_clean_run_produces_a_single_informational_finding() -> None:
    findings = bottlenecks.analyze(_summary(_metrics("GET /ok")))

    assert len(findings) == 1
    assert findings[0].severity == "info"
    assert "p95" in findings[0].message and "p99" in findings[0].message


def test_findings_are_sorted_most_severe_first() -> None:
    findings = bottlenecks.analyze(
        _summary(
            _metrics("GET /slow", p95_ms=1500.0),
            _metrics("POST /broken", error_rate=0.5, errors=50),
        )
    )

    assert findings[0].severity == "critical"


def test_real_fixture_flags_the_failing_cart_endpoint() -> None:
    findings = bottlenecks.analyze(jtl.summarize(FIXTURE))

    assert any(f.label == "GET /api/cart" and f.category == "error_endpoint" for f in findings)


def test_findings_are_json_serialisable() -> None:
    import json

    assert json.dumps([f.to_dict() for f in bottlenecks.analyze(jtl.summarize(FIXTURE))])
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run --python 3.12 --extra dev pytest tests/analytics/test_slo.py tests/analytics/test_bottlenecks.py -v`
Expected: `ModuleNotFoundError` for `slo` and `bottlenecks`.

- [ ] **Step 4: Implement `analytics/slo.py` and `analytics/bottlenecks.py`**

Notes:
- Parsing per-label keys: the label itself may contain dots and spaces (`GET /api/v1.0/cart`). Split the key on `.` only for the `slo.label.` prefix and the final metric segment: `remainder = key[len("slo.label."):]`, then `label, _, metric = remainder.rpartition(".")`.
- Metric extraction from `Metrics`: `p95 -> p95_ms`, `p99 -> p99_ms`, `avg -> avg_ms`, `error_rate -> error_rate`, `throughput -> throughput_rps`.
- Severity ordering for sorting: `{"critical": 0, "high": 1, "medium": 2, "info": 3}`.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run --python 3.12 --extra dev pytest tests/analytics/ -v`
Expected: all pass.

- [ ] **Step 6: Verify lint and types, then commit**

```bash
uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
git add perfsage_jmeter_mcp/analytics tests/analytics
git commit -m "feat(analytics): gate results against SLOs and rank bottlenecks"
```

---

### Task 14: Ecosystem integration and report compilation

**Files:**
- Create: `perfsage_jmeter_mcp/analytics/signalpilot.py`
- Create: `perfsage_jmeter_mcp/analytics/reveal.py`
- Create: `perfsage_jmeter_mcp/analytics/report.py`
- Create: `tests/analytics/test_signalpilot.py`
- Create: `tests/analytics/test_reveal.py`
- Create: `tests/analytics/test_report.py`

**Interfaces:**
- Consumes: `analytics.jtl.ResultSummary`, `analytics.slo.SLOVerdict`, `analytics.bottlenecks.Finding`, `runner.executor.RunResult`, `runner.adaptive.DiscoveryOutcome`, `errors.AnalysisError`, `env.detect.CommandRunner`.
- Produces (in `analytics.signalpilot`):
  - `@dataclass(frozen=True) KubernetesFinding`: `title: str`, `confidence: float`, `resource: str`, `evidence: str`, `remediation: str`; `to_dict()`.
  - `@dataclass(frozen=True) SignalPilotReport`: `available: bool`, `namespace: str`, `window_start_ms: int`, `window_end_ms: int`, `findings: tuple[KubernetesFinding, ...]`, `detail: str`; `to_dict()`.
  - `build_argv(namespace: str, start_ms: int, end_ms: int, *, context: str | None = None) -> list[str]` — `["signalpilot", "analyze", "--namespace", namespace, "--since", <ISO8601 start>, "--until", <ISO8601 end>, "--output", "json"]` plus `["--context", context]` when given.
  - `parse_signalpilot_json(payload: str) -> tuple[KubernetesFinding, ...]` — accepts SignalPilot's `{"findings": [{"title", "confidence", "resource", "evidence", "remediation"}]}` shape; a payload that is not JSON raises `AnalysisError`; a JSON payload without `findings` yields an empty tuple.
  - `correlate(namespace, start_ms, end_ms, *, runner, context=None) -> SignalPilotReport` — when the runner reports exit code 127, returns `available=False` with a `detail` explaining that SignalPilot is not installed and pointing at `https://github.com/perfsage/signalpilot`. A non-zero, non-127 exit raises `AnalysisError` carrying stderr.
- Produces (in `analytics.reveal`):
  - `REVEAL_IMAGE = "perfsage/reveal:latest"`.
  - `build_argv(jtl: Path, output_dir: Path, image: str = REVEAL_IMAGE) -> list[str]` — `["docker", "run", "--rm", "-v", f"{jtl.parent}:/data", "-v", f"{output_dir}:/out", image, "--input", f"/data/{jtl.name}", "--output", "/out"]`.
  - `@dataclass(frozen=True) RevealReport`: `available: bool`, `output_dir: Path | None`, `index_html: Path | None`, `detail: str`; `to_dict()`.
  - `generate(jtl, output_dir, *, runner, image=REVEAL_IMAGE) -> RevealReport` — same 127 handling, pointing at `https://github.com/perfsage/reveal`.
- Produces (in `analytics.report`):
  - `@dataclass(frozen=True) PerformanceReport`: `run_id: str`, `summary: ResultSummary`, `slo: SLOVerdict | None`, `findings: tuple[Finding, ...]`, `kubernetes: SignalPilotReport | None`, `reveal: RevealReport | None`, `discovery: DiscoveryOutcome | None`, `verdict: str`; `to_dict()`.
  - `build_report(...) -> PerformanceReport` with the same parameters, computing `verdict`.
  - `render_markdown(report: PerformanceReport) -> str` — the first line after the H1 is the verdict; then a metrics table with p50/p90/p95/p99/error rate/throughput, then findings, then SLO results, then Kubernetes findings. Never prints an average without p95 and p99 beside it.
  - `render_html(report: PerformanceReport) -> str` — a self-contained HTML document (no external assets, no CDN) using the PerfSage palette `--primary: #7c6af7` and `--teal: #00d4aa`, with the verdict as a banner.
  - `write_report(report, directory: Path) -> dict[str, Path]` — writes `report.md`, `report.html`, and `report.json`, returning the three paths keyed `markdown`, `html`, `json`.

Verdict rules, in priority order: an SLO failure produces `"FAIL: <n> SLO(s) breached — <first breach message>"`; otherwise a critical finding produces `"FAIL: <finding message>"`; otherwise a high finding produces `"WARN: <finding message>"`; otherwise `"PASS: p95 <x> ms, p99 <y> ms at <t> req/s over <n> samples"`.

- [ ] **Step 1: Write the failing tests**

`tests/analytics/test_signalpilot.py`:

```python
from __future__ import annotations

import json

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics import signalpilot

PAYLOAD = json.dumps(
    {
        "findings": [
            {
                "title": "CPU throttling on checkout-api",
                "confidence": 0.92,
                "resource": "deployment/checkout-api",
                "evidence": "container_cpu_cfs_throttled_seconds_total rose 8x during the window",
                "remediation": "kubectl set resources deployment/checkout-api --limits=cpu=2",
            }
        ]
    }
)


def test_argv_includes_the_namespace_and_iso_window() -> None:
    argv = signalpilot.build_argv("shop", 1735689600000, 1735689660000)

    assert argv[0] == "signalpilot"
    assert "--namespace" in argv and "shop" in argv
    assert any(part.startswith("2025-01-01T") for part in argv)


def test_argv_includes_the_kube_context_when_given() -> None:
    argv = signalpilot.build_argv("shop", 0, 1000, context="staging")

    assert "--context" in argv and "staging" in argv


def test_findings_are_parsed_with_confidence_and_remediation() -> None:
    findings = signalpilot.parse_signalpilot_json(PAYLOAD)

    assert len(findings) == 1
    assert findings[0].confidence == pytest.approx(0.92)
    assert findings[0].remediation.startswith("kubectl")


def test_payload_without_findings_is_an_empty_result() -> None:
    assert signalpilot.parse_signalpilot_json('{"status": "ok"}') == ()


def test_non_json_payload_raises() -> None:
    with pytest.raises(errors.AnalysisError):
        signalpilot.parse_signalpilot_json("not json")


def test_missing_signalpilot_degrades_gracefully_with_a_pointer_to_the_repo() -> None:
    def runner(argv: list[str]) -> tuple[int, str, str]:
        return 127, "", "command not found"

    report = signalpilot.correlate("shop", 0, 1000, runner=runner)

    assert report.available is False
    assert "github.com/perfsage/signalpilot" in report.detail


def test_successful_correlation_returns_findings() -> None:
    def runner(argv: list[str]) -> tuple[int, str, str]:
        return 0, PAYLOAD, ""

    report = signalpilot.correlate("shop", 0, 1000, runner=runner)

    assert report.available is True
    assert report.findings[0].resource == "deployment/checkout-api"


def test_signalpilot_failure_raises_with_stderr() -> None:
    def runner(argv: list[str]) -> tuple[int, str, str]:
        return 2, "", "no kube context"

    with pytest.raises(errors.AnalysisError) as excinfo:
        signalpilot.correlate("shop", 0, 1000, runner=runner)

    assert "no kube context" in str(excinfo.value)
```

`tests/analytics/test_reveal.py`:

```python
from __future__ import annotations

from pathlib import Path

from perfsage_jmeter_mcp.analytics import reveal


def test_argv_mounts_the_jtl_directory_and_the_output_directory(tmp_path: Path) -> None:
    argv = reveal.build_argv(tmp_path / "results.jtl", tmp_path / "out")

    assert argv[:3] == ["docker", "run", "--rm"]
    assert f"{tmp_path}:/data" in argv
    assert "/data/results.jtl" in argv


def test_missing_docker_or_image_degrades_with_a_pointer_to_the_repo(tmp_path: Path) -> None:
    def runner(argv: list[str]) -> tuple[int, str, str]:
        return 127, "", "docker: command not found"

    report = reveal.generate(tmp_path / "r.jtl", tmp_path / "out", runner=runner)

    assert report.available is False
    assert "github.com/perfsage/reveal" in report.detail


def test_successful_generation_points_at_the_index_html(tmp_path: Path) -> None:
    output = tmp_path / "out"
    output.mkdir()

    def runner(argv: list[str]) -> tuple[int, str, str]:
        (output / "index.html").write_text("<html></html>")
        return 0, "done", ""

    report = reveal.generate(tmp_path / "r.jtl", output, runner=runner)

    assert report.available is True
    assert report.index_html == output / "index.html"
```

`tests/analytics/test_report.py`:

```python
from __future__ import annotations

import json
from pathlib import Path

from perfsage_jmeter_mcp.analytics import bottlenecks, jtl, report, signalpilot, slo

JTL_FIXTURE = Path(__file__).parent / "fixtures" / "sample_results.jtl"
SLO_FIXTURE = Path(__file__).parent / "fixtures" / "slo.properties"


def _report(**overrides: object) -> report.PerformanceReport:
    summary = jtl.summarize(JTL_FIXTURE)
    defaults: dict[str, object] = {
        "run_id": "run-1",
        "summary": summary,
        "slo": None,
        "findings": bottlenecks.analyze(summary),
        "kubernetes": None,
        "reveal": None,
        "discovery": None,
    }
    defaults.update(overrides)
    return report.build_report(**defaults)  # type: ignore[arg-type]


def test_slo_failure_dominates_the_verdict() -> None:
    verdict = _report(slo=slo.evaluate(jtl.summarize(JTL_FIXTURE), slo.load_slo_properties(SLO_FIXTURE))).verdict

    assert verdict.startswith("FAIL")
    assert "SLO" in verdict


def test_a_clean_run_passes_and_states_p95_and_p99() -> None:
    clean = jtl.ResultSummary(
        overall=jtl.Metrics(
            label="overall", count=100, errors=0, error_rate=0.0, avg_ms=100.0, min_ms=10, max_ms=300,
            p50_ms=100.0, p90_ms=180.0, p95_ms=200.0, p99_ms=280.0, throughput_rps=50.0,
            tail_ratio=2.8, duration_seconds=2.0,
        ),
        by_label=(),
        start_ms=0,
        end_ms=2000,
        error_codes={},
    )

    built = report.build_report(
        run_id="clean", summary=clean, slo=None, findings=(), kubernetes=None, reveal=None, discovery=None
    )

    assert built.verdict.startswith("PASS")
    assert "p95" in built.verdict and "p99" in built.verdict


def test_markdown_leads_with_the_verdict() -> None:
    markdown = report.render_markdown(_report())
    lines = [line for line in markdown.splitlines() if line.strip()]

    assert lines[0].startswith("# ")
    assert lines[1].startswith(("PASS", "WARN", "FAIL", "**PASS", "**WARN", "**FAIL"))


def test_markdown_reports_the_full_percentile_set() -> None:
    markdown = report.render_markdown(_report())

    for percentile in ("p50", "p90", "p95", "p99"):
        assert percentile in markdown


def test_markdown_includes_kubernetes_findings_when_present() -> None:
    kubernetes = signalpilot.SignalPilotReport(
        available=True,
        namespace="shop",
        window_start_ms=0,
        window_end_ms=1000,
        findings=(
            signalpilot.KubernetesFinding(
                title="CPU throttling on checkout-api",
                confidence=0.92,
                resource="deployment/checkout-api",
                evidence="throttled 8x",
                remediation="kubectl set resources ...",
            ),
        ),
        detail="",
    )

    markdown = report.render_markdown(_report(kubernetes=kubernetes))

    assert "CPU throttling on checkout-api" in markdown
    assert "kubectl set resources" in markdown


def test_html_is_self_contained_with_the_perfsage_palette() -> None:
    html = report.render_html(_report())

    assert html.startswith("<!DOCTYPE html>")
    assert "#7c6af7" in html
    assert "http://" not in html and "https://cdn" not in html


def test_write_report_emits_markdown_html_and_json(tmp_path: Path) -> None:
    paths = report.write_report(_report(), tmp_path)

    assert set(paths) == {"markdown", "html", "json"}
    for path in paths.values():
        assert path.is_file() and path.stat().st_size > 0
    payload = json.loads(paths["json"].read_text())
    assert payload["run_id"] == "run-1"
    assert payload["summary"]["overall"]["p99_ms"] > 0
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --python 3.12 --extra dev pytest tests/analytics/test_signalpilot.py tests/analytics/test_reveal.py tests/analytics/test_report.py -v`
Expected: `ModuleNotFoundError` for `signalpilot`, `reveal`, `report`.

- [ ] **Step 3: Implement `analytics/signalpilot.py`, `analytics/reveal.py`, `analytics/report.py`**

Notes:
- ISO timestamps: `datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")`.
- `render_html` embeds all CSS in a `<style>` block and escapes every interpolated value with `html.escape`.
- The HTML must render without JavaScript; use a table for metrics and coloured badges (`background: #7c6af7` for headers, `#00d4aa` for PASS, `#ff5c5c` for FAIL).

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --python 3.12 --extra dev pytest tests/analytics/ -v`
Expected: all pass.

- [ ] **Step 5: Eyeball the rendered report**

Run: `uv run --python 3.12 --extra dev python -c "
from pathlib import Path
from perfsage_jmeter_mcp.analytics import bottlenecks, jtl, report, slo
summary = jtl.summarize(Path('tests/analytics/fixtures/sample_results.jtl'))
built = report.build_report(run_id='demo', summary=summary,
                            slo=slo.evaluate(summary, slo.load_slo_properties(Path('tests/analytics/fixtures/slo.properties'))),
                            findings=bottlenecks.analyze(summary), kubernetes=None, reveal=None, discovery=None)
print(report.render_markdown(built))
print(report.write_report(built, Path('/tmp/perfsage-report')))
"`
Expected: readable Markdown whose first content line is the verdict, and three files under `/tmp/perfsage-report`. Paste the Markdown into your report.

- [ ] **Step 6: Verify lint and types, then commit**

```bash
uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
git add perfsage_jmeter_mcp/analytics tests/analytics
git commit -m "feat(analytics): merge SignalPilot and Reveal into one verdict-led report"
```

---

### Task 15: MCP server surface

**Files:**
- Create: `perfsage_jmeter_mcp/server/__init__.py`
- Create: `perfsage_jmeter_mcp/server/state.py`
- Create: `perfsage_jmeter_mcp/server/app.py`
- Create: `perfsage_jmeter_mcp/__main__.py`
- Create: `tests/server/__init__.py`
- Create: `tests/server/test_state.py`
- Create: `tests/server/test_app.py`

**Interfaces:**
- Consumes: every module built so far.
- Produces:
  - `server.state.RunStore` — persists run metadata under `paths.runs`. Methods: `__init__(paths)`, `new_run_id(prefix: str = "run") -> str` (format `f"{prefix}-{YYYYmmdd-HHMMSS}-{4 hex chars}"`), `record(run_id: str, payload: dict) -> Path` (writes `paths.runs/<run_id>/run.json`), `get(run_id: str) -> dict` (raises `AnalysisError` when absent), `list_runs() -> list[dict]` (newest first, each entry `{"run_id", "created_at", "status", "verdict"}`), `latest() -> dict | None`.
  - `server.app.create_server(paths: PerfSagePaths | None = None) -> FastMCP` — builds and returns the configured server with every tool, resource, and prompt registered.
  - `server.app.SERVER_INSTRUCTIONS` — the instruction string, which must mention that `ensure_environment` runs first automatically and must carry the ASF trademark line.
  - `__main__.main() -> None` — `create_server().run()`.

Tools to register (each returns a JSON-serialisable dict, each catches `PerfSageError` and returns `{"ok": False, "error": {...}}` rather than raising through the protocol):

| Tool | Parameters | Returns |
|---|---|---|
| `diagnose_environment` | none | `EnvironmentReport.to_dict()` |
| `ensure_environment` | `allow_download: bool = True` | `ProvisionResult.to_dict()` |
| `import_traffic` | `source_path: str`, `kind: str = "auto"`, `base_url: str \| None = None`, `include_static: bool = False` | `{"flow": Flow.to_dict(), "request_count": int}`; `kind="auto"` picks by extension and content (`.har`, OpenAPI when the document has `openapi`/`swagger`, Postman when it has `info.schema`) |
| `correlate_flow` | `flow: dict`, `confidence_floor: float = 0.6` | `{"report": CorrelationReport.to_dict(), "flow": <rewritten flow>}` |
| `generate_jmx` | `flow: dict`, `correlation_report: dict`, `workload: dict`, `output_path: str \| None = None` | `{"path": str, "jmx": str}` (the `jmx` field is omitted when longer than 200_000 characters, replaced by `"jmx_truncated": True`) |
| `run_test` | `plan_path: str`, `guardrails: dict \| None = None`, `properties: dict \| None = None`, `generate_html_report: bool = True`, `timeout_seconds: float \| None = 3600` | `RunResult.to_dict()` plus `"run_id"` |
| `discover_workload` | `plan_path: str`, `discovery: dict \| None = None`, `guardrails: dict \| None = None` | `DiscoveryOutcome.to_dict()` |
| `analyze_results` | `results_path: str` | `{"summary": ..., "findings": [...]}` |
| `evaluate_slo` | `results_path: str`, `slo_path: str` | `SLOVerdict.to_dict()` |
| `correlate_with_signalpilot` | `run_id: str`, `namespace: str`, `context: str \| None = None` | `SignalPilotReport.to_dict()` |
| `compile_report` | `run_id: str`, `slo_path: str \| None = None`, `namespace: str \| None = None`, `use_reveal: bool = False` | `{"verdict": str, "paths": {...}, "report": {...}}` |

Every tool that touches JMeter (`run_test`, `discover_workload`) calls `ensure_environment` first and includes the resulting `provisioning` block in its response. `discover_workload` builds each step's plan by overriding the thread count through JMeter properties (`-Jperfsage.threads=<n>`), which requires `generate_jmx` to emit `${__P(perfsage.threads,<default>)}` for the thread count and `${__P(perfsage.duration,<default>)}` for the duration — add these to Task 8's generator if they are not already present, and note it in your report.

Resources: `perfsage://env/status`, `perfsage://runs`, `perfsage://runs/{run_id}/summary`, `perfsage://runs/{run_id}/report`.

Prompts: `setup-perf-environment`, `record-and-script`, `find-capacity`, `explain-the-regression`.

- [ ] **Step 1: Write the failing tests**

`tests/server/test_state.py`:

```python
from __future__ import annotations

from pathlib import Path

import pytest

from perfsage_jmeter_mcp import config, errors
from perfsage_jmeter_mcp.server.state import RunStore


def _store(tmp_path: Path) -> RunStore:
    paths = config.PerfSagePaths.for_root(tmp_path)
    paths.ensure()
    return RunStore(paths)


def test_run_ids_are_unique_and_prefixed(tmp_path: Path) -> None:
    store = _store(tmp_path)

    first = store.new_run_id()
    second = store.new_run_id()

    assert first != second
    assert first.startswith("run-")


def test_recorded_runs_are_retrievable(tmp_path: Path) -> None:
    store = _store(tmp_path)

    store.record("run-1", {"status": "completed", "verdict": "PASS: p95 200 ms, p99 280 ms"})

    assert store.get("run-1")["status"] == "completed"


def test_unknown_run_raises(tmp_path: Path) -> None:
    with pytest.raises(errors.AnalysisError):
        _store(tmp_path).get("absent")


def test_runs_are_listed_newest_first(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.record("run-1", {"status": "completed", "created_at": 1.0, "verdict": "PASS"})
    store.record("run-2", {"status": "failed", "created_at": 2.0, "verdict": "FAIL"})

    listed = store.list_runs()

    assert [entry["run_id"] for entry in listed] == ["run-2", "run-1"]
    assert store.latest()["run_id"] == "run-2"  # type: ignore[index]


def test_latest_is_none_before_any_run(tmp_path: Path) -> None:
    assert _store(tmp_path).latest() is None
```

`tests/server/test_app.py`:

```python
from __future__ import annotations

import json
from pathlib import Path

import pytest

from perfsage_jmeter_mcp import config
from perfsage_jmeter_mcp.server import app

HAR = Path(__file__).parents[1] / "recorder" / "fixtures" / "login_flow.har"
JTL = Path(__file__).parents[1] / "analytics" / "fixtures" / "sample_results.jtl"
SLO = Path(__file__).parents[1] / "analytics" / "fixtures" / "slo.properties"


@pytest.fixture()
def server(tmp_path: Path):
    return app.create_server(config.PerfSagePaths.for_root(tmp_path))


async def _call(server, name: str, arguments: dict) -> dict:
    result = await server.call_tool(name, arguments)
    content = result[0] if isinstance(result, tuple) else result
    if isinstance(content, dict):
        return content
    text = content[0].text if isinstance(content, list) else content.text
    return json.loads(text)


def test_instructions_name_the_environment_gate_and_the_asf_trademark() -> None:
    assert "ensure_environment" in app.SERVER_INSTRUCTIONS
    assert "Apache Software Foundation" in app.SERVER_INSTRUCTIONS


@pytest.mark.anyio
async def test_every_planned_tool_is_registered(server) -> None:
    names = {tool.name for tool in await server.list_tools()}

    assert {
        "diagnose_environment",
        "ensure_environment",
        "import_traffic",
        "correlate_flow",
        "generate_jmx",
        "run_test",
        "discover_workload",
        "analyze_results",
        "evaluate_slo",
        "correlate_with_signalpilot",
        "compile_report",
    } <= names


@pytest.mark.anyio
async def test_every_planned_prompt_is_registered(server) -> None:
    names = {prompt.name for prompt in await server.list_prompts()}

    assert {
        "setup-perf-environment",
        "record-and-script",
        "find-capacity",
        "explain-the-regression",
    } <= names


@pytest.mark.anyio
async def test_diagnose_environment_returns_a_readiness_report(server) -> None:
    payload = await _call(server, "diagnose_environment", {})

    assert "ready" in payload
    assert "java" in payload


@pytest.mark.anyio
async def test_import_traffic_detects_a_har_file(server) -> None:
    payload = await _call(server, "import_traffic", {"source_path": str(HAR)})

    assert payload["request_count"] == 4
    assert payload["flow"]["source"] == "har"


@pytest.mark.anyio
async def test_import_traffic_reports_a_missing_file_without_raising(server) -> None:
    payload = await _call(server, "import_traffic", {"source_path": "/nope/absent.har"})

    assert payload["ok"] is False
    assert "absent.har" in json.dumps(payload["error"])


@pytest.mark.anyio
async def test_the_scripting_pipeline_produces_a_jmx_file(server, tmp_path: Path) -> None:
    imported = await _call(server, "import_traffic", {"source_path": str(HAR)})
    correlated = await _call(server, "correlate_flow", {"flow": imported["flow"]})
    generated = await _call(
        server,
        "generate_jmx",
        {
            "flow": correlated["flow"],
            "correlation_report": correlated["report"],
            "workload": {"strategy": "fixed", "threads": 5, "duration_seconds": 60},
            "output_path": str(tmp_path / "plan.jmx"),
        },
    )

    written = Path(generated["path"])
    assert written.is_file()
    assert "${token}" in written.read_text()


@pytest.mark.anyio
async def test_analyze_results_returns_percentiles_and_findings(server) -> None:
    payload = await _call(server, "analyze_results", {"results_path": str(JTL)})

    assert payload["summary"]["overall"]["p99_ms"] > 0
    assert isinstance(payload["findings"], list)


@pytest.mark.anyio
async def test_evaluate_slo_returns_a_gate_verdict(server) -> None:
    payload = await _call(server, "evaluate_slo", {"results_path": str(JTL), "slo_path": str(SLO)})

    assert payload["passed"] is False
    assert 0.0 <= payload["compliance_pct"] <= 100.0


@pytest.mark.anyio
async def test_resources_expose_environment_status_and_the_run_list(server) -> None:
    uris = {str(resource.uri) for resource in await server.list_resources()}

    assert "perfsage://env/status" in uris
    assert "perfsage://runs" in uris
```

Add to `pyproject.toml` dev extras: `anyio>=4.0`, and add to `[tool.pytest.ini_options]`:

```toml
markers = ["anyio: async tests"]
```

plus a `tests/conftest.py`:

```python
from __future__ import annotations

import pytest


@pytest.fixture()
def anyio_backend() -> str:
    return "asyncio"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --python 3.12 --extra dev pytest tests/server/ -v`
Expected: `ModuleNotFoundError: No module named 'perfsage_jmeter_mcp.server'`.

- [ ] **Step 3: Implement `server/state.py`, `server/app.py`, `__main__.py`**

Notes:
- Use `from mcp.server.fastmcp import FastMCP`. Register tools with the `@server.tool()` decorator inside `create_server` so each closure captures `paths` and the `RunStore`.
- Tool functions must have typed signatures and docstrings — FastMCP derives the schema and description from them, and the docstring is what the LLM reads. Write each docstring as an instruction to the agent, stating when to use the tool and what it returns.
- Wrap each tool body in a helper `_guard(fn)` that catches `PerfSageError` and returns `{"ok": False, "error": {"type": type(exc).__name__, "attempted": exc.attempted, "failure": exc.failure, "values": exc.values}}`. Successful returns get `{"ok": True, ...}` merged in.
- `run_test` and `discover_workload` record their outcome in the `RunStore` before returning.
- If `server.call_tool` in your installed `mcp` version returns a different shape than the test helper assumes, adapt the helper in the test — not the production code — and note the shape in your report.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --python 3.12 --extra dev pytest tests/ -v`
Expected: the whole suite passes.

- [ ] **Step 5: Start the server over stdio and confirm it speaks MCP**

Run:
```bash
uv run --python 3.12 --extra dev python - <<'PY'
import asyncio, json
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main() -> None:
    params = StdioServerParameters(command="uv", args=["run", "--python", "3.12", "--extra", "dev", "python", "-m", "perfsage_jmeter_mcp"])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print(json.dumps([t.name for t in tools.tools], indent=2))
            result = await session.call_tool("diagnose_environment", {})
            print(result.content[0].text[:800])

asyncio.run(main())
PY
```
Expected: the tool list prints all eleven tools and `diagnose_environment` returns a readiness report for this host. Paste both into your report.

- [ ] **Step 6: Verify lint and types, then commit**

```bash
uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
git add perfsage_jmeter_mcp/server perfsage_jmeter_mcp/__main__.py tests/server tests/conftest.py pyproject.toml
git commit -m "feat(server): expose the perfsage jmeter workflow over MCP"
```

---

### Task 16: End-to-end test, documentation, and packaging

**Files:**
- Create: `README.md`
- Create: `docs/ARCHITECTURE.md`
- Create: `docs/TOOLS.md`
- Create: `examples/slo.properties`
- Create: `examples/cursor-mcp.json`
- Create: `tests/test_end_to_end.py`
- Modify: `pyproject.toml` (add the `e2e` pytest marker)

**Interfaces:**
- Consumes: everything.
- Produces: no new runtime interfaces.

- [ ] **Step 1: Write the failing end-to-end test**

`tests/test_end_to_end.py` — this test runs the full pipeline against a real local HTTP server using the real provisioned JMeter. It is marked `e2e` and skipped when JMeter cannot be provisioned.

```python
from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path

import pytest

from perfsage_jmeter_mcp import config
from perfsage_jmeter_mcp.analytics import bottlenecks, jtl, report
from perfsage_jmeter_mcp.correlator.engine import CorrelationReport
from perfsage_jmeter_mcp.env import provision
from perfsage_jmeter_mcp.generator.jmx import write_jmx
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, Flow
from perfsage_jmeter_mcp.runner import executor, guardrails

pytestmark = pytest.mark.e2e


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        body = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


@pytest.fixture()
def local_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/health"
    server.shutdown()


def test_full_pipeline_produces_a_passing_verdict(local_server: str, tmp_path: Path) -> None:
    paths = config.PerfSagePaths.for_root(Path("/tmp/perfsage-smoke"))
    paths.ensure()
    provisioned = provision.ensure_environment(paths)
    if not provisioned.ready:
        pytest.skip(f"no usable JMeter runtime: {[a.detail for a in provisioned.actions]}")

    flow = Flow(
        name="health",
        source="manual",
        requests=(
            CapturedRequest(
                index=0,
                method="GET",
                url=local_server,
                headers={},
                query={},
                body=None,
                mime_type=None,
                response=None,
                started_at=0.0,
            ),
        ),
    )
    plan = write_jmx(
        flow,
        CorrelationReport(correlations=(), suggestions=(), cookie_managed=()),
        WorkloadProfile.fixed(threads=5, duration_seconds=15),
        path=tmp_path / "plan.jmx",
    )

    result = executor.run_test(
        executor.RunRequest(
            plan=plan,
            run_id="e2e-1",
            workdir=tmp_path,
            guardrails=guardrails.GuardrailConfig(),
            properties={},
            generate_html_report=True,
            timeout_seconds=180,
        ),
        provision=provisioned,
        paths=paths,
    )

    assert result.status == "completed", result.stderr_tail
    assert result.summary is not None
    assert result.summary.overall.count > 0
    assert result.summary.overall.error_rate == 0.0

    built = report.build_report(
        run_id=result.run_id,
        summary=result.summary,
        slo=None,
        findings=bottlenecks.analyze(result.summary),
        kubernetes=None,
        reveal=None,
        discovery=None,
    )

    assert built.verdict.startswith("PASS")
    written = report.write_report(built, tmp_path / "report")
    assert written["html"].is_file()
```

- [ ] **Step 2: Register the marker and run the test to see it fail or skip honestly**

Add to `[tool.pytest.ini_options]` in `pyproject.toml`:

```toml
markers = ["anyio: async tests", "e2e: end-to-end tests that need a real JMeter runtime"]
```

Run: `uv run --python 3.12 --extra dev pytest tests/test_end_to_end.py -v -m e2e`
Expected: it either fails (before the plumbing is right) or passes. A `skip` is acceptable ONLY if provisioning genuinely cannot download JMeter on this machine — if it skips, say so explicitly in your report and include the provisioning actions that caused it. Do not accept a skip you could have fixed.

- [ ] **Step 3: Make the end-to-end test pass**

Iterate on whatever the run exposes. Common real defects this test catches: a sampler path that JMeter cannot resolve, a missing `Content-Type`, a thread group that exits immediately because `LoopController.loops` and `ThreadGroup.scheduler` disagree, or the JTL never being written because `-l` pointed outside the working directory. Fix the production code, not the test.

Run: `uv run --python 3.12 --extra dev pytest tests/test_end_to_end.py -v -m e2e`
Expected: PASS, with a non-zero sample count and a zero error rate.

- [ ] **Step 4: Run the whole suite including e2e**

Run: `uv run --python 3.12 --extra dev pytest tests/ -v`
Expected: everything passes with no warnings.

- [ ] **Step 5: Write `README.md`**

Required sections, in this order:
1. Title `PerfSage JMeter MCP`, one-line description, and the PerfSage positioning line: performance analysis that ends in a verdict, not a dashboard.
2. `What it does` — the five capabilities as a short list: self-healing environment, record and auto-correlate, adaptive capacity discovery, always-on guardrails, SLO and Kubernetes-aware reporting.
3. `Install` — `uvx perfsage-jmeter-mcp` and `pip install perfsage-jmeter-mcp`.
4. `Connect it` — a Cursor/Claude Desktop JSON block matching `examples/cursor-mcp.json`.
5. `The first thing it does` — explain the environment gate with the real matrix of conditions from the spec (no Java, wrong Java, no JMeter, no plugins, nothing works so Docker), and state that nothing is installed outside `~/.perfsage` and no shell profile is touched.
6. `Tools` — the eleven tools in a table with one-line descriptions.
7. `Example session` — a realistic transcript of prompts an engineer would type: set up the environment, import a HAR, generate a script, find capacity, compile the report.
8. `Ecosystem` — links to [Reveal](https://github.com/perfsage/reveal), [SLO Reporter](https://github.com/perfsage/perfsage-slo-reporter), [SignalPilot](https://github.com/perfsage/signalpilot), and [perfsage.com](https://perfsage.com).
9. `Development` — `uv run --extra dev pytest`, `ruff`, `mypy`.
10. `License` MIT, and the trademark line: Apache JMeter is a trademark of the Apache Software Foundation; this project is independent and not endorsed by the ASF.

Voice: practitioner, direct, numbers attached. Never claim "AI-powered" without naming the concrete workflow. Every latency example uses p95/p99, never an average alone.

- [ ] **Step 6: Write `docs/ARCHITECTURE.md` and `docs/TOOLS.md`**

`docs/ARCHITECTURE.md`: the module map, the mermaid diagram from the spec, the data flow from HAR to verdict, and the rule that side effects live only in `env/downloader.py`, `env/plugins.py`, `runner/executor.py`, `analytics/signalpilot.py`, and `analytics/reveal.py`.

`docs/TOOLS.md`: one section per tool with its exact parameters, an example call, and an example response, generated from the real implementation — run each tool and paste real output, do not invent it.

- [ ] **Step 7: Write the examples**

`examples/slo.properties` — a commented, realistic SLO set for a checkout API using p95, p99, error rate, and throughput.

`examples/cursor-mcp.json`:

```json
{
  "mcpServers": {
    "perfsage-jmeter": {
      "command": "uvx",
      "args": ["perfsage-jmeter-mcp"]
    }
  }
}
```

- [ ] **Step 8: Verify the package builds and the console script resolves**

Run: `uv build && uv run --python 3.12 --with dist/*.whl perfsage-jmeter-mcp --help 2>&1 | head -5`
Expected: a wheel and sdist under `dist/`, and the console script starts without an import error. A server that waits on stdio instead of printing help is fine — confirm it did not crash on import and note that in your report.

- [ ] **Step 9: Final full verification**

Run: `uv run --python 3.12 --extra dev ruff check . && uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp && uv run --python 3.12 --extra dev pytest tests/ -v`
Expected: clean lint, clean types, all tests passing with no warnings. Paste the final counts into your report.

- [ ] **Step 10: Commit**

```bash
git add README.md docs examples tests/test_end_to_end.py pyproject.toml
git commit -m "docs: document the perfsage jmeter mcp workflow and prove it end to end"
```

---

## Plan Self-Review

**Spec coverage:** Module 1 -> Tasks 2-3. Module 2 -> Tasks 4-5. Module 3 -> Tasks 6-7. Module 4 -> Task 8. Module 5 -> Task 11. Module 6 -> Task 12. Module 7 -> Task 10. Module 8 -> Tasks 9, 13, 14. Module 9 -> Task 15. Success criteria 1 -> Task 3 Step 7. Criterion 2 -> Tasks 7-8. Criterion 3 -> Task 12. Criterion 4 -> Tasks 13-14. Criterion 5 -> Task 16. Trademark -> Tasks 15-16.

**Known cross-task dependency:** Task 15 requires the generator to emit `${__P(perfsage.threads,N)}` and `${__P(perfsage.duration,N)}` so that `discover_workload` can vary the load without regenerating the plan. Task 8 does not specify this; Task 15 states it explicitly and instructs the implementer to add it there. The Task 8 reviewer should not treat its absence as a defect, and the Task 15 implementer must not skip it.


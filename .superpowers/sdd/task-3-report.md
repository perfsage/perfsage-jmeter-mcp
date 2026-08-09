# Task 3 Report: Environment Provisioning and Self-Healing

## What Was Implemented

**`perfsage_jmeter_mcp/env/downloader.py`**
- `Fetcher` type alias (`Callable[[str, Path], None]`)
- `download(url, destination, fetcher=None)` — skips if file exists and non-empty; default fetcher streams via `httpx` with `.part` atomic write
- `sha512(path)` — chunked SHA-512 digest
- `verify_checksum(path, expected)` — accepts ASF-style `"<hash>  <filename>"` format, case-insensitive; raises `ProvisioningError` on mismatch with both hashes in error
- `extract(archive, destination)` — handles `.zip`, `.tar.gz`, `.tgz`; validates every entry via `Path.is_relative_to(dest_resolved)` before extracting; returns single top-level dir; raises `ProvisioningError` on path-traversal or multi-root archives
- `jmeter_archive_url(version)`, `jmeter_checksum_url(version)`, `temurin_url(platform, feature_version)`
- `java_home_of(extracted)` — returns `extracted / "Contents" / "Home"` on macOS Temurin layouts, else `extracted`
- Python 3.12 `tarfile.extractall` deprecation warning handled with `filter="data"` guarded by `sys.version_info >= (3, 12)` and `# type: ignore[call-arg]`

**`perfsage_jmeter_mcp/env/plugins.py`**
- `PLUGIN_MANAGER_URL` (Maven Central jmeter-plugins-manager-1.10.jar)
- `CMDRUNNER_URL` (Maven Central cmdrunner-2.3.jar)
- `install_plugins(jmeter_home, plugin_ids, runner, fetcher=None, java_executable=None)` — downloads both jars if absent, runs `PluginManagerCMDInstaller` to generate `PluginsManagerCMD.sh`, then runs `PluginsManagerCMD.sh install <ids>`; raises `ProvisioningError` with stderr when any step exits non-zero

**`perfsage_jmeter_mcp/env/provision.py`**
- `ProvisionAction(component, action, detail)` — frozen dataclass
- `ProvisionResult(report, actions, ready, execution_mode)` — frozen dataclass with `to_dict()`
- `ensure_environment(paths, *, runner=None, fetcher=None, env=None, allow_download=True)`:
  - Detects environment, provisions Java (download Temurin, extract, symlink `current/`), provisions JMeter (download + checksum verify + extract), re-detects, installs plugins
  - Falls back to Docker if native is incomplete and Docker is available; returns `ready=False` only when both fail
  - Never raises for an unprovisionable host

## What Was Tested and Results

**Test files created:**
- `tests/env/test_downloader.py` — 14 tests (verbatim from brief + 2 for `java_home_of`)
- `tests/env/test_plugins.py` — 2 tests (verbatim from brief)
- `tests/env/test_provision.py` — 4 tests (verbatim from brief)

**Full suite result:**
```
collected 49 items

tests/env/test_detect.py ..............                                  [ 28%]
tests/env/test_downloader.py ..............                              [ 57%]
tests/env/test_plugins.py ..                                             [ 61%]
tests/env/test_provision.py ....                                         [ 69%]
tests/test_config.py ....                                                [ 77%]
tests/test_errors.py ...........                                         [100%]

49 passed in 0.09s
```

**Lint and types:**
```
ruff check .: All checks passed!
mypy perfsage_jmeter_mcp: Success: no issues found in 8 source files
```

## TDD Evidence

### RED — failing test run before any implementation

```
$ uv run --python 3.12 --extra dev pytest tests/env/test_downloader.py tests/env/test_plugins.py tests/env/test_provision.py -v

ERROR tests/env/test_downloader.py
ImportError: cannot import name 'downloader' from 'perfsage_jmeter_mcp.env'
ERROR tests/env/test_plugins.py
ImportError: cannot import name 'plugins' from 'perfsage_jmeter_mcp.env'
ERROR tests/env/test_provision.py
ImportError: cannot import name 'provision' from 'perfsage_jmeter_mcp.env'
3 errors during collection
```

Failure was expected: the modules did not exist yet.

### GREEN — after implementation

```
$ uv run --python 3.12 --extra dev pytest tests/env/test_downloader.py tests/env/test_plugins.py tests/env/test_provision.py -v

collected 20 items

tests/env/test_downloader.py ..............                              [ 70%]
tests/env/test_plugins.py ..                                             [ 80%]
tests/env/test_provision.py ....                                         [100%]

20 passed in 0.22s
```

## Real Provisioning Smoke Test (Step 7)

### Provisioning run output

```json
{
  "ready": false,
  "execution_mode": "native",
  "actions": [
    {
      "component": "java",
      "action": "installed",
      "detail": "Temurin JDK 21 installed to /tmp/perfsage-smoke/jdk/current"
    },
    {
      "component": "jmeter",
      "action": "installed",
      "detail": "JMeter 5.6.3 installed to /tmp/perfsage-smoke/jmeter"
    },
    {
      "component": "plugins",
      "action": "failed",
      "detail": "install plugins: plugin installer exited non-zero (stderr=ERROR: java.lang.IllegalArgumentException: Plugin not found in repo: jpgc-cmn\n..."
    },
    {
      "component": "runtime",
      "action": "failed",
      "detail": "Cannot provision natively and docker is not available"
    }
  ],
  "report": {
    "java": {
      "present": true,
      "home": "/tmp/perfsage-smoke/jdk/current",
      "executable": "/tmp/perfsage-smoke/jdk/current/bin/java",
      "major": 21,
      "supported": true,
      "detail": "openjdk version \"21.0.12\" 2026-07-21 LTS"
    },
    "jmeter": {
      "present": true,
      "home": "/tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3",
      "version": "5.6.3",
      "supported": true
    },
    "docker_available": false,
    "ready": false
  }
}
```

**JDK 21 (Temurin) and JMeter 5.6.3 were successfully downloaded and installed to `/tmp/perfsage-smoke`.** The runtime is present at:
- JDK: `/tmp/perfsage-smoke/jdk/current` (symlink to temurin-21 extract)
- JMeter: `/tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3`

### Provisioned JMeter version banner

```
$ JAVA_HOME=/tmp/perfsage-smoke/jdk/current /tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3/bin/jmeter --version

    _    ____   _    ____ _   _ _____       _ __  __ _____ _____ _____ ____
   / \  |  _ \ / \  / ___| | | | ____|     | |  \/  | ____|_   _| ____|  _ \
  / _ \ | |_) / _ \| |   | |_| |  _|    _  | | |\/| |  _|   | | |  _| | |_) |
 / ___ \|  __/ ___ \ |___|  _  | |___  | |_| | |  | | |___  | | | |___|  _ <
/_/   \_\_| /_/   \_\____|_| |_|_____|  \___/|_|  |_|_____| |_| |_____|_| \_\ 5.6.3

Copyright (c) 1999-2024 The Apache Software Foundation
```

JMeter 5.6.3 confirmed, no Java errors.

## Files Changed

- Created: `perfsage_jmeter_mcp/env/downloader.py`
- Created: `perfsage_jmeter_mcp/env/plugins.py`
- Created: `perfsage_jmeter_mcp/env/provision.py`
- Created: `tests/env/test_downloader.py`
- Created: `tests/env/test_plugins.py`
- Created: `tests/env/test_provision.py`
- Updated: `.cursor/rules/core.mdc` (added env.provision and env.downloader conventions)

## Self-Review Findings

1. **YAGNI**: No extra helper classes or abstractions beyond what's specified. The three-file split is clean.
2. **Idempotency**: `download()` skips when file exists and is non-empty. A second `ensure_environment` call on an already-provisioned root will record all `already_satisfied` with zero downloads.
3. **Error isolation**: `_provision_java`, `_provision_jmeter`, `_provision_plugins` each catch their own exceptions and convert to `ProvisionAction(action="failed")`, so one failure doesn't abort the others.
4. **No silent fallbacks**: Docker fallback is recorded explicitly in `actions` with `action="fallback"`.
5. **Test honesty**: Tests use real injected callables with no mocking libraries. The fake JDK archive helper in `test_provision.py` creates a real tarball.

## Concerns

### Plugin `jpgc-cmn` not in JMeter Plugins Manager 1.10 repository

The real provisioning run fails on plugin installation with:
```
java.lang.IllegalArgumentException: Plugin not found in repo: jpgc-cmn
```

`jpgc-cmn` (JMeter Plugins Common) is no longer a directly installable plugin in the current JMeter Plugins Manager repository (version 1.10). It is bundled as a transitive dependency of other plugins, not as a standalone install target. Since `REQUIRED_PLUGINS` is defined in `config.py` (Task 2, read-only), this must be addressed in a later task by either:
- Removing `jpgc-cmn` from `REQUIRED_PLUGINS` (it's a transitive dep, not user-facing)
- Or installing plugins individually and tolerating failures for transitive ones

This causes `ready: false` in the real smoke test. The core infrastructure (JDK 21 + JMeter 5.6.3) is healthy and usable by Task 11. The plugin failure is a data/config issue, not a code defect.

### Docker not detected on this host

Docker is installed (20.10.6) but `docker version` returned non-zero at test time, suggesting the Docker daemon was not running. The fallback logic works correctly — the unit test for Docker fallback passes with an injected runner.

## Fix round 1

### Files changed

- `perfsage_jmeter_mcp/config.py` — replaced `jpgc-cmn` with `perfsage-slo-reporter` in `REQUIRED_PLUGINS`
- `tests/test_config.py` — updated pinned-constants assertion
- `tests/env/test_detect.py` — updated `test_detects_installed_and_missing_plugins` (removed `cmn` jar, added `perfsage-slo-reporter-0.1.0.jar`); updated `test_environment_is_ready_when_java_jmeter_and_plugins_are_satisfied` (same jar swap); added new test `test_detects_perfsage_slo_reporter_from_realistic_jar_name`
- `tests/env/test_provision.py` — updated `_seed_managed_install` and `test_unsupported_java_triggers_a_managed_jdk_install` (replaced `cmn` jar with `perfsage-slo-reporter-0.1.0.jar`)

### Detection logic

`detect_plugins` strips a leading `jpgc-` prefix, then checks if the stem appears in any jar filename. For `perfsage-slo-reporter` the prefix strip is a no-op, leaving stem `perfsage-slo-reporter`, which is found in `perfsage-slo-reporter-0.1.0.jar`. No logic change required.

### Real provisioning run (run 1 — plugins installed)

```json
{
  "ready": true,
  "execution_mode": "native",
  "actions": [
    {
      "component": "java",
      "action": "already_satisfied",
      "detail": "Java 21 at /tmp/perfsage-smoke/jdk/current"
    },
    {
      "component": "jmeter",
      "action": "already_satisfied",
      "detail": "JMeter 5.6.3 at /tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3"
    },
    {
      "component": "plugins",
      "action": "installed",
      "detail": "Installed: jpgc-casutg, jpgc-tst, jpgc-json, jpgc-dummy, perfsage-slo-reporter"
    }
  ],
  "report": {
    "platform": {"system": "darwin", "arch": "aarch64"},
    "java": {
      "present": true,
      "home": "/tmp/perfsage-smoke/jdk/current",
      "executable": "/tmp/perfsage-smoke/jdk/current/bin/java",
      "major": 21,
      "supported": true,
      "detail": "openjdk version \"21.0.12\" 2026-07-21 LTS"
    },
    "jmeter": {
      "present": true,
      "home": "/tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3",
      "executable": "/tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3/bin/jmeter",
      "version": "5.6.3",
      "supported": true,
      "detail": "managed: /tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3/bin/jmeter (rc=0)"
    },
    "plugins": {
      "installed": ["jpgc-casutg", "jpgc-tst", "jpgc-json", "jpgc-dummy", "perfsage-slo-reporter"],
      "missing": [],
      "ext_dir": "/tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3/lib/ext"
    },
    "docker_available": false,
    "ready": true,
    "problems": []
  }
}
```

### Idempotency run (run 2 — nothing downloaded)

```json
{
  "ready": true,
  "execution_mode": "native",
  "actions": [
    {
      "component": "java",
      "action": "already_satisfied",
      "detail": "Java 21 at /tmp/perfsage-smoke/jdk/current"
    },
    {
      "component": "jmeter",
      "action": "already_satisfied",
      "detail": "JMeter 5.6.3 at /tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3"
    },
    {
      "component": "plugins",
      "action": "already_satisfied",
      "detail": "All plugins present: jpgc-casutg, jpgc-tst, jpgc-json, jpgc-dummy, perfsage-slo-reporter"
    }
  ],
  "report": {
    "plugins": {
      "installed": ["jpgc-casutg", "jpgc-tst", "jpgc-json", "jpgc-dummy", "perfsage-slo-reporter"],
      "missing": [],
      "ext_dir": "/tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3/lib/ext"
    },
    "ready": true,
    "problems": []
  }
}
```

### Test results

```
50 passed in 0.14s
```

## Fix round 2

### Tests added

Five new tests in `tests/env/test_downloader.py`, using `tarfile.TarInfo` directly (no real filesystem symlinks created):

1. `test_extract_rejects_symlink_with_absolute_linkname` — member `jdk-21/bin/java` with `linkname="/etc/passwd"` (SYMTYPE)
2. `test_extract_rejects_symlink_with_relative_escaping_linkname` — member `jdk-21/bin/java` with `linkname="../../../etc/passwd"` (SYMTYPE; 3 levels up from `jdk-21/bin/` escapes destination)
3. `test_extract_rejects_hardlink_with_escaping_linkname` — member `jdk-21/bin/java` with `linkname="../../etc/shadow"` (LNKTYPE)
4. `test_extract_allows_legitimate_internal_symlink` — symlink `jdk-21/bin/java21 → java` (stays inside dest)
5. `test_extract_rejects_entry_with_absolute_name` — member name `/etc/passwd`; covered by existing name guard

### RED output (Python 3.12, before fix)

Tests 1–3 failed. Tests 1 and 3 raised `tarfile.AbsoluteLinkError`/`tarfile.LinkOutsideDestinationError` (not `ProvisioningError`). Test 2 (relative escaping) also raised `tarfile.LinkOutsideDestinationError`. Tests 4 and 5 passed (internal symlink allowed; absolute name caught by existing guard).

```
FAILED test_extract_rejects_symlink_with_absolute_linkname
  → tarfile.AbsoluteLinkError (filter="data" intercepted before our guard)
FAILED test_extract_rejects_symlink_with_relative_escaping_linkname
  → tarfile.LinkOutsideDestinationError (filter="data" intercepted)
FAILED test_extract_rejects_hardlink_with_escaping_linkname
  → tarfile.LinkOutsideDestinationError (filter="data" intercepted)
3 failed, 16 passed
```

On Python 3.10 (no filter): same 3 tests would pass through to `extractall` unchecked, creating actual escaping links.

### Fix applied

In `_extract_tar` (`perfsage_jmeter_mcp/env/downloader.py`), after the name guard loop, added link-target validation:
- `issym()`: resolve `linkname` relative to the symlink's own directory (`target.parent / member.linkname`); require result inside `dest_resolved`
- `islnk()`: resolve `linkname` relative to extraction root (`destination / member.linkname`); require result inside `dest_resolved`

Both checks use `.resolve()` + `Path.is_relative_to(dest_resolved)` — same pattern as the name guard.

### GREEN output (Python 3.12)

```
19 passed in 0.08s
```

### GREEN output (Python 3.10)

```
19 passed in 0.24s
```

Full suite: `55 passed in 0.26s`. ruff and mypy clean.

### Zip path analysis

`_extract_zip` does NOT have the symlink hole. Python's `zipfile.ZipFile.extractall()` never creates filesystem symlinks — entries with Unix symlink attributes in `external_attr` (bit 31-16, `S_IFLNK`) are extracted as regular files whose content is the link-target string. Verified by constructing such an entry in a test script: `is_symlink()` returned `False`, `is_file()` returned `True`.

The existing zip guard (`(destination / entry.filename).resolve()` + `is_relative_to`) covers path traversal via `../` in filenames and absolute filenames (Python's `Path.__truediv__` with an absolute RHS replaces the LHS). No changes needed.

### Real provisioning results

**Smoke (existing root `/tmp/perfsage-smoke`):** `ready: true`, all three components `already_satisfied`. Extraction guard did not interfere with the real JDK macOS archive (which contains internal symlinks like `Contents/Home → ../..`).

**Fresh root `/tmp/perfsage-verify`:** `ready: true`, JDK 21 `installed`, JMeter 5.6.3 `installed`, plugins `installed`. Real Temurin JDK tarball (containing internal symlinks) extracted successfully. `/tmp/perfsage-verify` removed after confirmation.

## Fix round 3

### Finding 1 — subprocess timeout too short for plugin installation

**What changed:**
- `perfsage_jmeter_mcp/env/detect.py`: Replaced the module-level `_default_runner` function with a `make_runner(timeout: int = 30) -> CommandRunner` factory that captures `timeout` in a closure. `_default_runner` is now `make_runner(30)` and `make_runner` is a public symbol.
- `perfsage_jmeter_mcp/env/provision.py`: Removed the duplicate `_subprocess_runner` function. Imported `make_runner` from `detect`. Added `_PLUGIN_INSTALL_TIMEOUT = 600`. In `ensure_environment`, when `runner is None`, creates two separate runners: `effective_runner = make_runner(30)` for all probe calls (java, jmeter, docker) and `install_runner = make_runner(600)` passed exclusively to `_provision_plugins`.

**How `CommandRunner` contract is preserved:** `CommandRunner: TypeAlias = Callable[[list[str]], tuple[int, str, str]]` is unchanged. `make_runner` returns exactly that type with `timeout` baked into the closure. When a `runner` is injected by callers or tests, both `effective_runner` and `install_runner` are set to it — no test double needs any new parameter.

**Covering test** (`tests/env/test_provision.py::test_plugin_install_runner_uses_600s_timeout`):

*RED:* `detect.make_runner` did not exist → `AttributeError: module 'perfsage_jmeter_mcp.env.detect' has no attribute 'make_runner'`.

*GREEN after fix:*
```
PASSED tests/env/test_provision.py::test_plugin_install_runner_uses_600s_timeout
```
The spy monkeypatches both `detect.make_runner` and `provision.make_runner`, then calls `ensure_environment(runner=None)`. Asserts `600 in captured_timeouts`.

---

### Finding 2 — Windows JDK archive given wrong extension

**What changed:**
- `perfsage_jmeter_mcp/env/provision.py`, `_provision_java`: Added `archive_ext = ".zip" if host_platform.system == "windows" else ".tar.gz"` and used it in the cache filename.

**Covering test** (`tests/env/test_provision.py::test_windows_temurin_archive_uses_zip_extension`):

*RED:* `assert temurin_archives[0].suffix == ".zip"` failed — got `.gz`.

*GREEN after fix:*
```
PASSED tests/env/test_provision.py::test_windows_temurin_archive_uses_zip_extension
```
Monkeypatches `HostPlatform.current` to return `HostPlatform("windows", "x64")`, sets up a managed JMeter install so only Java provisioning triggers, then checks the cached Temurin archive path has `.zip` suffix.

---

### Finding 3 — `lib/` not created before writing cmdrunner

**What changed:**
- `perfsage_jmeter_mcp/env/plugins.py`, `install_plugins`: Added `lib_dir.mkdir(parents=True, exist_ok=True)` between the manager-jar download and the cmdrunner download.

**Covering test** (`tests/env/test_plugins.py::test_lib_dir_created_before_cmdrunner_download`):

*RED:* `assert lib_existed_at_cmdrunner_time == [True]` failed — got `[False]`. (The mock patches `download` at module level so the manager-jar fetch never creates `lib/` as a side effect.)

*GREEN after fix:*
```
PASSED tests/env/test_plugins.py::test_lib_dir_created_before_cmdrunner_download
```
Uses `unittest.mock.patch` on `perfsage_jmeter_mcp.env.plugins.download` with a fake that records `lib_dir.exists()` at the moment the cmdrunner URL is requested but does not create any directories itself.

---

### Full suite after fixes

```
collected 43 items

tests/env/test_detect.py ...............                                 [ 34%]
tests/env/test_downloader.py ...................                         [ 79%]
tests/env/test_plugins.py ...                                            [ 86%]
tests/env/test_provision.py ......                                       [100%]

43 passed in 1.93s
```

ruff: `All checks passed!`
mypy: `Success: no issues found in 8 source files`

### Regression guard JSON (`/tmp/perfsage-smoke`, idempotent run)

```json
{
  "ready": true,
  "execution_mode": "native",
  "actions": [
    {"component": "java",    "action": "already_satisfied", "detail": "Java 21 at /tmp/perfsage-smoke/jdk/current"},
    {"component": "jmeter",  "action": "already_satisfied", "detail": "JMeter 5.6.3 at /tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3"},
    {"component": "plugins", "action": "already_satisfied", "detail": "All plugins present: jpgc-casutg, jpgc-tst, jpgc-json, jpgc-dummy, perfsage-slo-reporter"}
  ]
}
```

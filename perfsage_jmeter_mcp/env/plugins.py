from __future__ import annotations

import io
import platform
import zipfile
from collections.abc import Sequence
from pathlib import Path

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.env.detect import CommandRunner
from perfsage_jmeter_mcp.env.downloader import Fetcher, download

PLUGIN_MANAGER_URL: str = (
    "https://repo1.maven.org/maven2/kg/apc/jmeter-plugins-manager/1.10"
    "/jmeter-plugins-manager-1.10.jar"
)
CMDRUNNER_URL: str = (
    "https://repo1.maven.org/maven2/kg/apc/cmdrunner/2.3/cmdrunner-2.3.jar"
)

_MINIMAL_MANIFEST = b"Manifest-Version: 1.0\r\n\r\n"


def _jar_missing_manifest(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as zf:
            try:
                zf.getinfo("META-INF/MANIFEST.MF")
            except KeyError:
                return True
            return False
    except zipfile.BadZipFile:
        return False


def _inject_manifest(path: Path) -> None:
    with zipfile.ZipFile(path) as src:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as dst:
            for info in src.infolist():
                if info.filename == "META-INF/MANIFEST.MF":
                    continue
                dst.writestr(info, src.read(info.filename))
            dst.writestr("META-INF/MANIFEST.MF", _MINIMAL_MANIFEST)
    path.write_bytes(buffer.getvalue())


def repair_ext_jar_manifests(jmeter_home: Path) -> tuple[Path, ...]:
    """Inject a minimal MANIFEST.MF into lib/ext jars that lack one.

    JMeter's ClassFinder NPEs when ``JarFile.getManifest()`` is null, which
    breaks CompoundVariable / ``${__P(...)}`` resolution for the whole plan.
    """
    ext_dir = jmeter_home / "lib" / "ext"
    if not ext_dir.is_dir():
        return ()

    repaired: list[Path] = []
    for jar in sorted(ext_dir.glob("*.jar")):
        if not _jar_missing_manifest(jar):
            continue
        _inject_manifest(jar)
        repaired.append(jar)
    return tuple(repaired)


def install_plugins(
    jmeter_home: Path,
    plugin_ids: Sequence[str],
    runner: CommandRunner,
    fetcher: Fetcher | None = None,
    java_executable: Path | None = None,
) -> tuple[str, ...]:
    """Ensure the JMeter Plugin Manager is present and install *plugin_ids*.

    Returns the tuple of installed plugin IDs.
    Raises ``ProvisioningError`` when any subprocess step exits non-zero.
    """
    ext_dir = jmeter_home / "lib" / "ext"
    lib_dir = jmeter_home / "lib"
    bin_dir = jmeter_home / "bin"

    manager_jar = ext_dir / "jmeter-plugins-manager-1.10.jar"
    cmdrunner_jar = lib_dir / "cmdrunner-2.3.jar"

    download(PLUGIN_MANAGER_URL, manager_jar, fetcher=fetcher)
    lib_dir.mkdir(parents=True, exist_ok=True)
    download(CMDRUNNER_URL, cmdrunner_jar, fetcher=fetcher)

    java_bin = str(java_executable) if java_executable is not None else "java"

    installer_cmd = [
        java_bin,
        "-cp",
        str(manager_jar),
        "org.jmeterplugins.repository.PluginManagerCMDInstaller",
    ]
    rc, _stdout, stderr = runner(installer_cmd)
    if rc != 0:
        raise errors.ProvisioningError(
            attempted="install plugin manager",
            failure="installer exited non-zero",
            values={"stderr": stderr, "rc": rc},
        )

    is_windows = platform.system().lower() == "windows"
    cmd_script = "PluginsManagerCMD.bat" if is_windows else "PluginsManagerCMD.sh"
    cmd_path = bin_dir / cmd_script

    ids_csv = ",".join(plugin_ids)
    plugin_cmd = [str(cmd_path), "install", ids_csv]
    rc, _stdout, stderr = runner(plugin_cmd)
    if rc != 0:
        raise errors.ProvisioningError(
            attempted="install plugins",
            failure="plugin installer exited non-zero",
            values={"stderr": stderr, "rc": rc, "plugins": ids_csv},
        )

    repair_ext_jar_manifests(jmeter_home)
    return tuple(plugin_ids)

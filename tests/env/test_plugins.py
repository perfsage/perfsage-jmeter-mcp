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

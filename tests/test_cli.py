from __future__ import annotations

import subprocess
import sys
from importlib.metadata import version

from perfsage_jmeter_mcp import __version__


def test_cli_version_exits_zero() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "perfsage_jmeter_mcp", "--version"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert "perfsage-jmeter-mcp" in proc.stdout
    assert any(ch.isdigit() for ch in proc.stdout)


def test_cli_help_exits_zero() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "perfsage_jmeter_mcp", "--help"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert "usage" in proc.stdout.lower() or "MCP" in proc.stdout


def test_package_versions_agree_on_0_4_0() -> None:
    assert __version__ == version("perfsage-jmeter-mcp") == "0.4.0"

from __future__ import annotations

import argparse
from importlib.metadata import PackageNotFoundError, version


def _package_version() -> str:
    try:
        return version("perfsage-jmeter-mcp")
    except PackageNotFoundError:
        return "0.0.0+local"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="perfsage-jmeter-mcp",
        description=(
            "PerfSage JMeter MCP server — run with no args to start stdio MCP "
            "(for Cursor / Claude Desktop)."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"perfsage-jmeter-mcp {_package_version()}",
    )
    parser.parse_args(argv)

    from perfsage_jmeter_mcp.server.app import create_server

    create_server().run()


if __name__ == "__main__":
    main()

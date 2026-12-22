"""Directory metadata: the official MCP Registry server.json and Glama's glama.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema

from perfsage_jmeter_mcp import __version__

ROOT = Path(__file__).resolve().parents[1]
SERVER_NAME = "io.github.perfsage/perfsage-jmeter-mcp"
# Vendored copy of https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json,
# the registry's CurrentSchemaURL.
SCHEMA = ROOT / "tests" / "fixtures" / "mcp-registry" / "server.schema.json"


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_server_json_is_valid_against_the_registry_schema() -> None:
    schema = _load(SCHEMA)
    server = _load(ROOT / "server.json")

    assert server["$schema"] == schema["$id"]
    validator_cls = jsonschema.validators.validator_for(schema)
    validator_cls.check_schema(schema)
    errors = sorted(
        validator_cls(schema, format_checker=validator_cls.FORMAT_CHECKER).iter_errors(server),
        key=str,
    )
    assert [error.message for error in errors] == []


def test_server_json_describes_the_pypi_package_at_this_version() -> None:
    server = _load(ROOT / "server.json")

    assert server["name"] == SERVER_NAME
    assert server["version"] == __version__
    assert server["repository"]["url"] == "https://github.com/perfsage/perfsage-jmeter-mcp"
    [package] = server["packages"]
    assert package["registryType"] == "pypi"
    assert package["registryBaseUrl"] == "https://pypi.org"
    assert package["identifier"] == "perfsage-jmeter-mcp"
    assert package["version"] == __version__
    assert package["runtimeHint"] == "uvx"
    assert package["transport"] == {"type": "stdio"}


def test_server_json_lists_only_environment_variables_the_server_reads() -> None:
    server = _load(ROOT / "server.json")
    source = "\n".join(
        path.read_text(encoding="utf-8") for path in (ROOT / "perfsage_jmeter_mcp").rglob("*.py")
    )
    [package] = server["packages"]
    variables = {item["name"]: item for item in package["environmentVariables"]}

    assert set(variables) == {"REVEAL_URL", "REVEAL_TOKEN", "REVEAL_BIN", "SIGNALPILOT_BIN"}
    for name in variables:
        assert f'"{name}"' in source, name
    assert variables["REVEAL_TOKEN"]["isSecret"] is True
    assert all(item["isRequired"] is False for item in variables.values())


def test_readme_carries_the_pypi_ownership_marker() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert f"<!-- mcp-name: {SERVER_NAME} -->" in readme


def test_glama_json_names_the_maintainer() -> None:
    glama = _load(ROOT / "glama.json")

    assert glama == {
        "$schema": "https://glama.ai/mcp/schemas/server.json",
        "maintainers": ["aashu320"],
    }

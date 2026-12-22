"""The PerfSage agent pack: one plugin for Cursor and Claude Code.

The playbooks may only name tools, parameters, result fields, CLI flags and
environment variables that exist. JMeter MCP names come from the live server;
SignalPilot and Reveal names are pinned below from their sources.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import anyio
import pytest

from perfsage_jmeter_mcp import __version__
from perfsage_jmeter_mcp.runner.adaptive import DiscoveryConfig
from perfsage_jmeter_mcp.server.app import create_server

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "plugins" / "perfsage"
SKILLS = ("release-regression", "capacity-sizing", "migration-parity", "incident-to-load-test")

# SignalPilot MCP (SignalPilot 1.2) and Reveal MCP (`reveal mcp`) tool names from the
# 2027 roadmap section 7; both servers are read-only by default.
SIGNALPILOT_TOOLS = frozenset(
    {"issues", "get_changes", "timeline", "investigate", "get_evidence", "compare_windows"}
)
REVEAL_TOOLS = frozenset(
    {
        "list_runs",
        "get_run",
        "compare_runs",
        "load_equivalence",
        "get_trend",
        "explain_regression",
        "get_chart_data",
        "set_run_metadata",
        "live_status",
        "abort_run",
    }
)

# Released CLI flags: SignalPilot 1.1 `src/signalpilot/cli.py`, Reveal 2.0
# `crates/reveal-cli/src/main.rs`, Locust 2.x `locust --help`, k6 `k6 run --help`.
CLI_FLAGS: dict[str, dict[str, frozenset[str]]] = {
    "signalpilot": {
        "analyze": frozenset(
            {
                "--deployment", "-d", "--all-deployments", "-a", "--git-repo", "-g",
                "--output", "-o", "--json-out", "--deep-network", "--quiet", "-q",
                "--gate", "--slack", "--ai", "--window", "--baseline-window",
                "--run-id", "--format",
            }
        ),
        "gate": frozenset(
            {
                "--deployment", "-d", "--threshold", "-t", "--junit-xml", "--markdown",
                "--window", "--baseline-window", "--run-id", "--format",
            }
        ),
        "size": frozenset({"--output", "-o"}),
        "mcp": frozenset(),
    },
    "reveal": {
        "analyze": frozenset(
            {
                "--out", "-o", "--format", "--threads", "--json", "--p90-ms", "--p99-ms",
                "--error-rate-pct", "--apdex-t", "--fail-on-breach", "--junit",
            }
        ),
        "serve": frozenset({"--host", "--port"}),
        "mcp": frozenset({"--url", "--token"}),
    },
    "locust": {
        "": frozenset({"-f", "--headless", "--host", "--csv", "--csv-full-history"}),
    },
    "k6": {"run": frozenset({"--out"})},
}

REVEAL_FORMATS = frozenset(
    {
        "jmeter-csv", "jmeter-xml", "k6-json", "k6-csv", "locust-requests",
        "locust-stats-history", "gatling-log", "generic-csv",
    }
)

ENV_VARS = frozenset(
    {
        "REVEAL_URL",
        "REVEAL_TOKEN",
        "REVEAL_BIN",
        "REVEAL_LOCUST_LOG",
        "SIGNALPILOT_BIN",
        "SIGNALPILOT_PROMETHEUS_URL",
        "SIGNALPILOT_KUBE_CONTEXT",
    }
)

# Result fields and other identifiers the playbooks quote; each must appear in the
# package source so a rename breaks this test.
RESULT_FIELDS = frozenset(
    {
        "run_id",
        "results_path",
        "next_action",
        "required_env",
        "origin_env",
        "command",
        "knee",
        "stop_reason",
        "saturation_throughput_rps",
        "recommended",
        "verdict",
        "findings",
        "summary",
        "by_label",
        "p95_ms",
        "p99_ms",
        "error_rate",
        "throughput_rps",
        "breach",
        "suggestions",
        "correlations",
        "integration_failures",
        "set_workload",
    }
)
STRATEGIES = frozenset({"fixed", "ramp", "stress", "burst"})
# Latency fields of other tools: Locust's request event (and Reveal's per-request
# Locust log column) and the k6 metric Reveal reads as elapsed time.
EXTERNAL_FIELDS = frozenset({"response_time", "http_req_duration"})


def _jmeter_tools() -> dict[str, dict[str, Any]]:
    async def _list() -> dict[str, dict[str, Any]]:
        server = create_server()
        return {tool.name: tool.inputSchema for tool in await server.list_tools()}

    return anyio.run(_list)


def _property_names(schema: Any) -> set[str]:
    names: set[str] = set()
    if isinstance(schema, dict):
        for key, value in schema.items():
            if key == "properties" and isinstance(value, dict):
                names.update(value)
            names |= _property_names(value)
    elif isinstance(schema, list):
        for item in schema:
            names |= _property_names(item)
    return names


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _frontmatter(text: str) -> dict[str, str]:
    match = re.match(r"\A---\n(.*?)\n---\n", text, re.DOTALL)
    assert match is not None, "SKILL.md must start with YAML frontmatter"
    fields: dict[str, str] = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        assert sep, f"frontmatter line is not key: value: {line!r}"
        fields[key.strip()] = value.strip()
    return fields


def _skill_text(name: str) -> str:
    return (PACK / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def _code_snippets(text: str) -> list[str]:
    fenced = re.findall(r"```[a-z]*\n(.*?)```", text, re.DOTALL)
    without_fences = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    inline = re.findall(r"`([^`\n]+)`", without_fences)
    lines = [line for block in fenced for line in block.splitlines()]
    return [snippet.strip() for snippet in [*lines, *inline] if snippet.strip()]


def test_cursor_manifest_names_the_plugin_and_version() -> None:
    manifest = _load(PACK / ".cursor-plugin" / "plugin.json")

    assert manifest["name"] == "perfsage"
    assert manifest["version"] == __version__
    assert manifest["license"] == "MIT"
    assert manifest["repository"] == "https://github.com/perfsage/perfsage-jmeter-mcp"
    assert set(manifest) <= {
        "name", "description", "version", "author", "homepage", "repository",
        "license", "keywords", "logo",
    }


def test_claude_manifest_points_at_the_shared_mcp_file() -> None:
    manifest = _load(PACK / ".claude-plugin" / "plugin.json")

    assert manifest["name"] == "perfsage"
    assert manifest["version"] == __version__
    assert manifest["mcpServers"] == "./mcp.json"
    assert not manifest["name"].startswith(("claude-", "anthropic-"))


def test_mcp_servers_use_the_documented_commands() -> None:
    servers = _load(PACK / "mcp.json")["mcpServers"]

    assert set(servers) == {"perfsage-jmeter", "signalpilot", "reveal"}
    jmeter = servers["perfsage-jmeter"]
    assert jmeter["command"] == "uvx"
    assert jmeter["args"] == [
        "--from",
        f"perfsage-jmeter-mcp>={__version__}",
        "perfsage-jmeter-mcp",
    ]
    assert servers["signalpilot"] == {"command": "signalpilot", "args": ["mcp"]}
    assert servers["reveal"] == {"command": "reveal", "args": ["mcp"]}


def test_pack_files_hold_no_credentials() -> None:
    for path in PACK.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"--token\s+(?!TOKEN\b|\"?\$)[A-Za-z0-9_\-]{8,}", text), path
            assert "Bearer " not in text, path


def test_marketplaces_list_the_pack_for_both_products() -> None:
    claude = _load(ROOT / ".claude-plugin" / "marketplace.json")
    cursor = _load(ROOT / ".cursor-plugin" / "marketplace.json")

    assert claude["name"] == cursor["name"] == "perfsage"
    [claude_entry] = claude["plugins"]
    [cursor_entry] = cursor["plugins"]
    assert claude_entry["name"] == cursor_entry["name"] == "perfsage"
    assert (ROOT / claude_entry["source"]).resolve() == PACK
    assert (ROOT / cursor_entry["source"]).resolve() == PACK
    assert claude_entry["source"].startswith("./")
    assert ".." not in cursor_entry["source"]
    assert claude_entry["version"] == __version__


@pytest.mark.parametrize("name", SKILLS)
def test_skill_frontmatter_matches_its_directory(name: str) -> None:
    fields = _frontmatter(_skill_text(name))

    assert set(fields) == {"name", "description"}
    assert fields["name"] == name
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name)
    assert 40 <= len(fields["description"]) <= 1024


def test_pack_ships_exactly_the_four_playbooks() -> None:
    found = sorted(path.parent.name for path in (PACK / "skills").glob("*/SKILL.md"))
    assert found == sorted(SKILLS)


@pytest.mark.parametrize("name", SKILLS)
def test_skill_names_only_existing_identifiers(name: str) -> None:
    tools = _jmeter_tools()
    parameters = _property_names(list(tools.values())) | set(DiscoveryConfig().to_dict())
    source = "\n".join(
        path.read_text(encoding="utf-8") for path in (ROOT / "perfsage_jmeter_mcp").rglob("*.py")
    )
    missing_fields = sorted(field for field in RESULT_FIELDS if f'"{field}"' not in source)
    assert missing_fields == []
    allowed = (
        set(tools)
        | SIGNALPILOT_TOOLS
        | REVEAL_TOOLS
        | parameters
        | RESULT_FIELDS
        | STRATEGIES
        | EXTERNAL_FIELDS
    )

    text = _skill_text(name)
    identifiers = {
        snippet
        for snippet in _code_snippets(text)
        if re.fullmatch(r"[a-z][a-z0-9]*(_[a-z0-9]+)+", snippet)
    }
    assert sorted(identifiers - allowed) == []
    mentioned_tools = {
        word for word in re.findall(r"`([a-z_]+)`", text) if word in tools or word in REVEAL_TOOLS
    }
    assert mentioned_tools, f"{name} names no tools"


@pytest.mark.parametrize("name", SKILLS)
def test_skill_commands_use_existing_flags(name: str) -> None:
    text = _skill_text(name)
    checked = 0
    for snippet in _code_snippets(text):
        words = snippet.split()
        if len(words) < 2 or words[0] not in CLI_FLAGS:
            continue
        program = words[0]
        commands = CLI_FLAGS[program]
        subcommand = "" if "" in commands else words[1]
        assert subcommand in commands, f"unknown command: {snippet}"
        flags = {word.split("=")[0] for word in words if word.startswith("-")}
        assert sorted(flags - commands[subcommand]) == [], snippet
        if program == "reveal" and "--format" in words:
            assert words[words.index("--format") + 1] in REVEAL_FORMATS, snippet
        checked += 1
    assert checked > 0, f"{name} gives no CLI fallback"


@pytest.mark.parametrize("name", SKILLS)
def test_skill_environment_variables_exist(name: str) -> None:
    names = set(re.findall(r"\b((?:REVEAL|SIGNALPILOT)_[A-Z_]+)\b", _skill_text(name)))
    assert sorted(names - ENV_VARS) == []


def test_pack_readme_documents_both_installs() -> None:
    readme = (PACK / "README.md").read_text(encoding="utf-8")

    assert "/plugin marketplace add perfsage/perfsage-jmeter-mcp" in readme
    assert "/plugin install perfsage@perfsage" in readme
    assert "~/.cursor/plugins/local/perfsage" in readme
    assert "reveal mcp --url" in readme


def test_signalpilot_install_names_the_right_package() -> None:
    pack = (PACK / "README.md").read_text(encoding="utf-8")
    root = (ROOT / "README.md").read_text(encoding="utf-8")

    assert 'pipx install "perfsage-signalpilot>=1.1"' in pack
    assert "brew install perfsage/tap/signalpilot" in pack
    assert "kubectl krew install signalpilot" in pack
    assert "https://github.com/perfsage/signalpilot/releases" in pack
    assert "perfsage-signalpilot>=1.1" in root
    for text in (pack, root):
        assert not re.search(r"pip[x3]? install (-U )?\"?signalpilot\b", text)
        assert not re.search(r"install (-U )?perfsage-signalpilot\b", text)


def test_changelog_flags_the_label_change_as_breaking() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    release = changelog.split("## [0.4.0]")[1].split("\n## ")[0]

    assert "### Breaking" in release
    breaking = release.split("### Breaking")[1].split("### ")[0]
    assert "{cart_id}" in breaking
    assert "0.3" in breaking
    assert "baseline" in breaking


def test_docs_say_exactly_what_locust_host_changes() -> None:
    docs = {
        "TOOLS.md": (ROOT / "docs" / "TOOLS.md").read_text(encoding="utf-8"),
        "migration-parity": _skill_text("migration-parity"),
        "incident-to-load-test": _skill_text("incident-to-load-test"),
    }

    for name, text in docs.items():
        assert "retargets the test" not in text, name
        assert "PERFSAGE_ORIGIN_" in text, name

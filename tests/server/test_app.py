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

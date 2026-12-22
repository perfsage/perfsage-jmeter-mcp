from __future__ import annotations

import json
from pathlib import Path

import pytest

import perfsage_jmeter_mcp
from perfsage_jmeter_mcp import config, errors
from perfsage_jmeter_mcp.analytics import jtl, reveal, slo
from perfsage_jmeter_mcp.env import detect, provision
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, CapturedResponse, Flow
from perfsage_jmeter_mcp.runner import executor
from perfsage_jmeter_mcp.server import app
from perfsage_jmeter_mcp.server.state import RunStore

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


def _fake_provision(tmp_path: Path) -> provision.ProvisionResult:
    jmeter_home = tmp_path / "jmeter" / config.JMETER_DIR_NAME
    (jmeter_home / "bin").mkdir(parents=True, exist_ok=True)
    executable = jmeter_home / "bin" / "jmeter"
    if not executable.exists():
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
        plugins=detect.PluginStatus(
            installed=tuple(config.REQUIRED_PLUGINS),
            missing=(),
            ext_dir=None,
        ),
        docker_available=False,
        ready=True,
        problems=(),
    )
    return provision.ProvisionResult(
        report=report,
        actions=(),
        ready=True,
        execution_mode="native",
    )


def _fake_run_result(plan: Path, run_id: str, results_path: Path) -> executor.RunResult:
    metrics = jtl.Metrics(
        label="overall",
        count=10,
        errors=0,
        error_rate=0.0,
        avg_ms=50.0,
        min_ms=1,
        max_ms=100,
        p50_ms=40.0,
        p90_ms=80.0,
        p95_ms=90.0,
        p99_ms=95.0,
        throughput_rps=10.0,
        tail_ratio=2.0,
        duration_seconds=60.0,
    )
    summary = jtl.ResultSummary(
        overall=metrics, by_label=(metrics,), start_ms=0, end_ms=60_000, error_codes={}
    )
    return executor.RunResult(
        run_id=run_id,
        status="completed",
        exit_code=0,
        plan=plan,
        results_path=results_path,
        html_report=None,
        summary=summary,
        breach=None,
        execution_mode="native",
        argv=(),
        stdout_tail="",
        stderr_tail="",
        started_at=0.0,
        finished_at=1.0,
    )


def test_server_reports_the_package_version_to_clients(server) -> None:
    assert server._mcp_server.version == perfsage_jmeter_mcp.__version__


def test_instructions_name_the_environment_gate_and_the_asf_trademark() -> None:
    assert "ensure_environment" in app.SERVER_INSTRUCTIONS
    assert "Apache Software Foundation" in app.SERVER_INSTRUCTIONS


def test_workload_aliases_map_and_unknown_keys_raise() -> None:
    from perfsage_jmeter_mcp import errors

    profile = app._workload_from_dict(
        {
            "profile": "stress",
            "threads": 5,
            "duration": 15,
            "ramp_seconds": 2,
        }
    )
    assert profile.strategy == "stress"
    assert profile.duration_seconds == 15
    assert profile.ramp_up_seconds == 2

    with pytest.raises(errors.ScriptGenerationError) as excinfo:
        app._workload_from_dict(
            {"strategy": "fixed", "threads": 1, "duration_seconds": 10, "bogus": 1}
        )
    assert "bogus" in str(excinfo.value)


def test_guardrail_aliases_map_and_unknown_keys_raise() -> None:
    from perfsage_jmeter_mcp import errors

    config_model = app._guardrails_from_dict(
        {
            "max_error_rate": 0.1,
            "max_p95_ms": 2000,
            "i_understand_the_risk": True,
        }
    )
    assert config_model.error_rate_threshold == 0.1
    assert config_model.p95_ceiling_ms == 2000.0
    assert config_model.acknowledged_risk is True

    with pytest.raises(errors.ExecutionError) as excinfo:
        app._guardrails_from_dict({"max_error_rate": 0.1, "typo_key": True})
    assert "typo_key" in str(excinfo.value)



@pytest.mark.anyio
async def test_every_planned_tool_is_registered(server) -> None:
    names = {tool.name for tool in await server.list_tools()}

    assert {
        "diagnose_environment",
        "ensure_environment",
        "import_traffic",
        "correlate_flow",
        "generate_jmx",
        "generate_locust",
        "edit_jmx",
        "run_test",
        "discover_workload",
        "analyze_results",
        "evaluate_slo",
        "correlate_with_signalpilot",
        "compile_report",
    } <= names


@pytest.mark.anyio
async def test_generate_jmx_workload_schema_exposes_strategy_enum(server) -> None:
    tools = {tool.name: tool for tool in await server.list_tools()}
    schema = tools["generate_jmx"].inputSchema
    blob = json.dumps(schema)

    assert "strategy" in blob
    assert "fixed" in blob and "ramp" in blob and "stress" in blob and "burst" in blob
    assert "WorkloadInput" in blob
    assert '"additionalProperties": false' in blob


@pytest.mark.anyio
async def test_edit_jmx_applies_ops_and_writes_new_plan(
    server, tmp_path: Path
) -> None:
    sample = Path(__file__).parents[1] / "editor" / "fixtures" / "sample_plan.jmx"
    out = tmp_path / "edited.jmx"
    result = await _call(
        server,
        "edit_jmx",
        {
            "plan_path": str(sample),
            "operations": [
                {
                    "op": "set_workload",
                    "workload": {
                        "strategy": "burst",
                        "threads": 10,
                        "duration_seconds": 1200,
                        "burst_threads": 50,
                        "burst_duration_seconds": 300,
                        "burst_start_seconds": 600,
                    },
                }
            ],
            "output_path": str(out),
        },
    )

    assert result["ok"] is True
    assert Path(result["path"]) == out
    assert out.is_file()
    assert "UltimateThreadGroup" in out.read_text(encoding="utf-8")
    assert "next_action" in result
    assert result.get("ops_applied")


@pytest.mark.anyio
async def test_edit_jmx_unknown_op_returns_ok_false(server, tmp_path: Path) -> None:
    sample = Path(__file__).parents[1] / "editor" / "fixtures" / "sample_plan.jmx"
    result = await _call(
        server,
        "edit_jmx",
        {
            "plan_path": str(sample),
            "operations": [{"op": "not_a_real_op"}],
            "output_path": str(tmp_path / "x.jmx"),
        },
    )

    assert result["ok"] is False
    assert result["error"]["type"] == "ScriptGenerationError"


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
    assert "next_action" in payload
    assert isinstance(payload["next_action"], str) and payload["next_action"]
    assert payload.get("flow_id")
    assert Path(payload["flow_path"]).is_file()


@pytest.mark.anyio
async def test_correlate_and_generate_accept_flow_path_string(
    server, tmp_path: Path
) -> None:
    imported = await _call(
        server,
        "import_traffic",
        {"source_path": str(HAR), "include_response_detail": True},
    )
    correlated = await _call(
        server,
        "correlate_flow",
        {"flow": imported["flow_path"]},
    )
    assert correlated["ok"] is True
    assert Path(correlated["flow_path"]).is_file()

    generated = await _call(
        server,
        "generate_jmx",
        {
            "flow": correlated["flow_path"],
            "correlation_report": correlated["report"],
            "workload": {"strategy": "fixed", "threads": 2, "duration_seconds": 10},
            "output_path": str(tmp_path / "from-path.jmx"),
        },
    )
    assert generated["ok"] is True
    assert Path(generated["path"]).is_file()


@pytest.mark.anyio
async def test_import_traffic_compacts_response_bodies_by_default(server) -> None:
    payload = await _call(server, "import_traffic", {"source_path": str(HAR)})
    bodies = [req.get("response", {}).get("body") for req in payload["flow"]["requests"]]
    headers = [req.get("response", {}).get("headers") for req in payload["flow"]["requests"]]

    assert all(body in ("", None) for body in bodies)
    assert all(hdr == {} or hdr is None for hdr in headers)


@pytest.mark.anyio
async def test_import_traffic_include_response_detail_keeps_bodies(server) -> None:
    payload = await _call(
        server,
        "import_traffic",
        {"source_path": str(HAR), "include_response_detail": True},
    )
    bodies = [req["response"]["body"] for req in payload["flow"]["requests"] if req.get("response")]

    assert any(body for body in bodies)


@pytest.mark.anyio
async def test_import_traffic_reports_a_missing_file_without_raising(server) -> None:
    payload = await _call(server, "import_traffic", {"source_path": "/nope/absent.har"})

    assert payload["ok"] is False
    assert "absent.har" in json.dumps(payload["error"])


@pytest.mark.anyio
async def test_import_traffic_rejects_empty_explicit_kind_mismatch(server) -> None:
    payload = await _call(
        server,
        "import_traffic",
        {"source_path": str(HAR), "kind": "postman"},
    )

    assert payload["ok"] is False
    assert payload["error"]["type"] == "RecordingError"
    assert "0" in payload["error"]["failure"] or "empty" in payload["error"]["failure"].lower()
    assert "kind" in json.dumps(payload["error"]).lower() or "postman" in json.dumps(
        payload["error"]
    ).lower()


@pytest.mark.anyio
async def test_the_scripting_pipeline_produces_a_jmx_file(server, tmp_path: Path) -> None:
    imported = await _call(
        server,
        "import_traffic",
        {"source_path": str(HAR), "include_response_detail": True},
    )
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
async def test_generate_locust_writes_a_locustfile_without_secrets(
    server, tmp_path: Path
) -> None:
    imported = await _call(
        server,
        "import_traffic",
        {"source_path": str(HAR), "include_response_detail": True},
    )
    correlated = await _call(server, "correlate_flow", {"flow": imported["flow_path"]})
    out = tmp_path / "locustfile.py"
    generated = await _call(
        server,
        "generate_locust",
        {
            "flow": correlated["flow_path"],
            "correlation_report": correlated["report"],
            "workload": {"strategy": "ramp", "threads": 5, "ramp_up_seconds": 5,
                         "duration_seconds": 60},
            "output_path": str(out),
        },
    )

    assert generated["ok"] is True
    assert Path(generated["path"]) == out
    source = out.read_text(encoding="utf-8")
    assert generated["locustfile"] == source
    assert '"pass":"demo"' not in source
    assert "Bearer ${token}" in source
    assert generated["required_env"] == [
        {
            "name": "PERFSAGE_SECRET_USER",
            "description": '"user" in the body of POST /api/auth/login '
            "(recorded with the same value as PERFSAGE_SECRET_PASS)",
            "secret": True,
        },
        {
            "name": "PERFSAGE_SECRET_PASS",
            "description": '"pass" in the body of POST /api/auth/login',
            "secret": True,
        },
    ]
    assert generated["command"] == f"locust -f {out} --headless"
    assert "PERFSAGE_SECRET_PASS" in generated["next_action"]
    assert generated["origin_env"] == []
    assert "--host replaces https://shop.perfsage.test" in generated["next_action"]


@pytest.mark.anyio
async def test_generate_locust_names_the_variables_for_other_origins(
    server, tmp_path: Path
) -> None:
    flow = Flow(
        name="two-hosts",
        source="har",
        requests=tuple(
            CapturedRequest(
                index=index,
                method="GET",
                url=url,
                headers={},
                query={},
                body=None,
                mime_type=None,
                response=CapturedResponse(status=200, headers={}, body="", mime_type=""),
                started_at=float(index),
            )
            for index, url in enumerate(("https://app.test/a", "https://auth.test/token"))
        ),
    )
    generated = await _call(
        server,
        "generate_locust",
        {
            "flow": flow.to_dict(),
            "correlation_report": {"correlations": [], "suggestions": [], "cookie_managed": []},
            "workload": {"threads": 1, "duration_seconds": 10},
            "output_path": str(tmp_path / "locustfile.py"),
        },
    )

    assert generated["required_env"] == []
    assert generated["origin_env"] == [
        {
            "name": "PERFSAGE_ORIGIN_2",
            "description": "origin of GET /token (recorded: https://auth.test)",
            "secret": False,
        }
    ]
    assert "--host replaces https://app.test" in generated["next_action"]
    assert "PERFSAGE_ORIGIN_2" in generated["next_action"]


@pytest.mark.anyio
async def test_generate_locust_defaults_to_a_run_directory(server) -> None:
    imported = await _call(
        server,
        "import_traffic",
        {"source_path": str(HAR), "include_response_detail": True},
    )
    correlated = await _call(server, "correlate_flow", {"flow": imported["flow_path"]})
    generated = await _call(
        server,
        "generate_locust",
        {
            "flow": correlated["flow"],
            "correlation_report": correlated["report"],
            "workload": {"threads": 1, "duration_seconds": 10},
        },
    )

    path = Path(generated["path"])
    assert path.name == "locustfile.py"
    assert path.parent.name.startswith("locust-")
    assert path.is_file()


@pytest.mark.anyio
async def test_generate_locust_rejects_throughput_rpm(server, tmp_path: Path) -> None:
    imported = await _call(server, "import_traffic", {"source_path": str(HAR)})
    generated = await _call(
        server,
        "generate_locust",
        {
            "flow": imported["flow_path"],
            "correlation_report": {"correlations": [], "suggestions": [], "cookie_managed": []},
            "workload": {"threads": 1, "duration_seconds": 10, "throughput_rpm": 60},
            "output_path": str(tmp_path / "x.py"),
        },
    )

    assert generated["ok"] is False
    assert generated["error"]["type"] == "ScriptGenerationError"
    assert "throughput_rpm" in generated["error"]["failure"]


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


@pytest.mark.anyio
async def test_malformed_workload_returns_ok_false_not_tool_error(server) -> None:
    imported = await _call(server, "import_traffic", {"source_path": str(HAR)})
    correlated = await _call(server, "correlate_flow", {"flow": imported["flow"]})
    payload = await _call(
        server,
        "generate_jmx",
        {
            "flow": correlated["flow"],
            "correlation_report": correlated["report"],
            "workload": {"strategy": "fixed"},
        },
    )

    assert payload["ok"] is False
    assert "attempted" in payload["error"]
    assert "failure" in payload["error"]
    assert "values" in payload["error"]


@pytest.mark.anyio
async def test_malformed_correlation_report_returns_ok_false_not_tool_error(server) -> None:
    imported = await _call(server, "import_traffic", {"source_path": str(HAR)})
    payload = await _call(
        server,
        "generate_jmx",
        {
            "flow": imported["flow"],
            "correlation_report": {
                "correlations": [
                    {
                        "variable": "token",
                        "value": "abc",
                        "source_index": 0,
                        "confidence": 0.9,
                        "kind": "opaque",
                        "extractor": {"kind": "json", "variable": "token"},
                    }
                ]
            },
            "workload": {"strategy": "fixed", "threads": 1, "duration_seconds": 10},
        },
    )

    assert payload["ok"] is False
    assert payload["error"]["attempted"]
    assert payload["error"]["failure"]


@pytest.mark.anyio
async def test_run_test_missing_plan_returns_ok_false(
    server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        provision,
        "ensure_environment",
        lambda paths, **kwargs: _fake_provision(tmp_path),
    )

    payload = await _call(
        server,
        "run_test",
        {"plan_path": str(tmp_path / "absent.jmx")},
    )

    assert payload["ok"] is False
    assert payload["error"]["type"] == "ExecutionError"
    assert "absent.jmx" in json.dumps(payload["error"])
    assert payload.get("status") != "failed"


@pytest.mark.anyio
async def test_run_test_calls_ensure_environment_and_includes_provisioning(
    server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = tmp_path / "plan.jmx"
    plan.write_text("<jmeterTestPlan/>")
    provisioned = _fake_provision(tmp_path)
    order: list[str] = []

    def fake_ensure(paths: config.PerfSagePaths, **kwargs: object) -> provision.ProvisionResult:
        order.append("ensure")
        return provisioned

    def fake_run_test(
        request: executor.RunRequest,
        *,
        provision: provision.ProvisionResult,
        paths: config.PerfSagePaths,
        **kwargs: object,
    ) -> executor.RunResult:
        order.append("run")
        results = paths.runs / request.run_id / "results.jtl"
        results.parent.mkdir(parents=True, exist_ok=True)
        results.write_text(JTL.read_text(encoding="utf-8"), encoding="utf-8")
        return _fake_run_result(request.plan, request.run_id, results)

    monkeypatch.setattr(provision, "ensure_environment", fake_ensure)
    monkeypatch.setattr(executor, "run_test", fake_run_test)

    payload = await _call(server, "run_test", {"plan_path": str(plan)})

    assert order == ["ensure", "run"]
    assert payload["ok"] is True
    assert payload["provisioning"]["ready"] is True
    assert payload["provisioning"]["execution_mode"] == "native"


@pytest.mark.anyio
async def test_run_test_honors_optional_run_id(
    server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = tmp_path / "plan.jmx"
    plan.write_text("<jmeterTestPlan/>")
    monkeypatch.setattr(
        provision, "ensure_environment", lambda paths, **kwargs: _fake_provision(tmp_path)
    )

    def fake_run_test(
        request: executor.RunRequest,
        *,
        provision: provision.ProvisionResult,
        paths: config.PerfSagePaths,
        **kwargs: object,
    ) -> executor.RunResult:
        results = paths.runs / request.run_id / "results.jtl"
        results.parent.mkdir(parents=True, exist_ok=True)
        results.write_text(JTL.read_text(encoding="utf-8"), encoding="utf-8")
        return _fake_run_result(request.plan, request.run_id, results)

    monkeypatch.setattr(executor, "run_test", fake_run_test)

    payload = await _call(
        server,
        "run_test",
        {"plan_path": str(plan), "run_id": "qa-custom_1"},
    )

    assert payload["ok"] is True
    assert payload["run_id"] == "qa-custom_1"
    assert (tmp_path / "runs" / "qa-custom_1" / "run.json").is_file()

    collision = await _call(
        server,
        "run_test",
        {"plan_path": str(plan), "run_id": "qa-custom_1"},
    )
    assert collision["ok"] is False

    overwrite = await _call(
        server,
        "run_test",
        {"plan_path": str(plan), "run_id": "qa-custom_1", "overwrite": True},
    )
    assert overwrite["ok"] is True
    assert overwrite["run_id"] == "qa-custom_1"


@pytest.mark.anyio
async def test_discover_workload_calls_ensure_environment_and_compile_report_rehydrates(
    server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = tmp_path / "plan.jmx"
    plan.write_text("<jmeterTestPlan/>")
    provisioned = _fake_provision(tmp_path)
    order: list[str] = []

    def fake_ensure(paths: config.PerfSagePaths, **kwargs: object) -> provision.ProvisionResult:
        order.append("ensure")
        return provisioned

    def fake_run_test(
        request: executor.RunRequest,
        *,
        provision: provision.ProvisionResult,
        paths: config.PerfSagePaths,
        **kwargs: object,
    ) -> executor.RunResult:
        order.append("run")
        results = paths.runs / request.run_id / "results.jtl"
        results.parent.mkdir(parents=True, exist_ok=True)
        results.write_text(JTL.read_text(encoding="utf-8"), encoding="utf-8")
        return _fake_run_result(request.plan, request.run_id, results)

    monkeypatch.setattr(provision, "ensure_environment", fake_ensure)
    monkeypatch.setattr(executor, "run_test", fake_run_test)

    discovered = await _call(
        server,
        "discover_workload",
        {
            "plan_path": str(plan),
            "discovery": {
                "start_threads": 5,
                "step_threads": 5,
                "max_threads": 10,
                "max_steps": 2,
                "hold_seconds": 30,
                "warmup_seconds": 0,
            },
        },
    )

    assert order[0] == "ensure"
    assert "run" in order
    assert discovered["ok"] is True
    assert discovered["provisioning"]["ready"] is True
    recorded = RunStore(config.PerfSagePaths.for_root(tmp_path)).get(discovered["run_id"])
    assert 0 < recorded["window_start_ms"] <= recorded["window_end_ms"]
    assert discovered.get("results_path")
    assert Path(discovered["results_path"]).is_file()

    compiled = await _call(server, "compile_report", {"run_id": discovered["run_id"]})

    assert compiled["ok"] is True
    assert compiled["report"]["discovery"] is not None
    assert compiled["report"]["discovery"]["stop_reason"] == discovered["stop_reason"]
    assert compiled["report"]["discovery"]["steps"]


def test_discovery_results_path_prefers_knee_when_requested(tmp_path: Path) -> None:
    paths = config.PerfSagePaths.for_root(tmp_path)
    paths.ensure()
    run_id = "discover-knee"
    knee_jtl = paths.runs / f"{run_id}-step-1" / "results.jtl"
    last_jtl = paths.runs / f"{run_id}-step-2" / "results.jtl"
    knee_jtl.parent.mkdir(parents=True)
    last_jtl.parent.mkdir(parents=True)
    knee_jtl.write_text("knee")
    last_jtl.write_text("last")

    recorded = {
        "run_id": run_id,
        "results_path": str(last_jtl),
        "steps": [{"step": 1}, {"step": 2}],
        "knee": {
            "step": 1,
            "threads": 5,
            "throughput_rps": 1,
            "p95_ms": 1,
            "p99_ms": 1,
            "error_rate": 0,
            "status": "completed",
        },
    }

    default_path = app._discovery_results_path(recorded, paths=paths, use_knee_results=False)
    knee_path = app._discovery_results_path(recorded, paths=paths, use_knee_results=True)

    assert default_path == last_jtl
    assert knee_path == knee_jtl


def _fake_signalpilot(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[list[str]], list[object]]:
    calls: list[list[str]] = []
    envs: list[object] = []
    envelope = {
        "schema": "perfsage.signalpilot.analysis/1.0",
        "signalpilot_version": "1.1.0",
        "analysis": {
            "run_id": "r1",
            "window": None,
            "findings": [],
            "regressions": [],
            "source_coverage": [],
            "degraded": False,
            "collection_errors": [],
        },
    }

    def fake_make_runner(timeout: int = 30, env: object = None) -> detect.CommandRunner:
        envs.append(env)

        def runner(argv: list[str]) -> tuple[int, str, str]:
            calls.append(argv)
            return 0, json.dumps(envelope), ""

        return runner

    monkeypatch.setattr(detect, "make_runner", fake_make_runner)
    return calls, envs


@pytest.mark.anyio
async def test_correlate_with_signalpilot_passes_context_deployment_and_run_id(
    server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    RunStore(config.PerfSagePaths.for_root(tmp_path)).record(
        "r1", {"window_start_ms": 1735689600000, "window_end_ms": 1735689660000}
    )
    calls, envs = _fake_signalpilot(monkeypatch)

    payload = await _call(
        server,
        "correlate_with_signalpilot",
        {"run_id": "r1", "namespace": "shop", "context": "staging", "deployment": "api"},
    )

    assert payload["ok"] is True, payload
    assert payload["available"] is True
    assert envs == [{"PYTHONIOENCODING": "utf-8", "SIGNALPILOT_KUBE_CONTEXT": "staging"}]
    assert calls[0][1:3] == ["analyze", "shop"]
    assert calls[0][-4:] == ["--deployment", "api", "--run-id", "r1"]


def _record_run(tmp_path: Path) -> None:
    RunStore(config.PerfSagePaths.for_root(tmp_path)).record(
        "r1",
        {
            "results_path": str(JTL),
            "window_start_ms": 1735689600000,
            "window_end_ms": 1735689660000,
        },
    )


def _local_reveal(path: Path, output_dir: Path, **kwargs: object) -> reveal.RevealReport:
    return reveal.RevealReport(available=False, detail="not installed")


@pytest.mark.anyio
async def test_compile_report_passes_slos_url_and_token_to_reveal(
    server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record_run(tmp_path)
    seen: dict[str, object] = {}

    def fake_generate(path: Path, output_dir: Path, **kwargs: object) -> reveal.RevealReport:
        seen.update(kwargs, path=path)
        return _local_reveal(path, output_dir)

    def fake_upload(path: Path, url: str, **kwargs: object) -> str:
        seen.update(kwargs, url=url)
        return "http://reveal.local/reports/x"

    monkeypatch.setattr(reveal, "generate", fake_generate)
    monkeypatch.setattr(reveal, "upload", fake_upload)
    monkeypatch.setenv("REVEAL_URL", "http://reveal.local")
    monkeypatch.setenv("REVEAL_TOKEN", "rvl_secret")

    payload = await _call(
        server, "compile_report", {"run_id": "r1", "use_reveal": True, "slo_path": str(SLO)}
    )

    assert payload["ok"] is True, payload
    assert seen["path"] == tmp_path / "runs" / "r1" / "report" / "reveal" / JTL.name
    assert seen["slo_definitions"] == slo.load_slo_properties(SLO)
    assert (seen["url"], seen["name"], seen["token"]) == (
        "http://reveal.local",
        "r1",
        "rvl_secret",
    )
    assert payload["report"]["reveal"]["report_url"] == "http://reveal.local/reports/x"
    assert payload["integration_failures"] == []
    written = "".join(Path(path).read_text() for path in payload["paths"].values())
    assert "rvl_secret" not in written + json.dumps(payload)


def _failing_signalpilot(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_make_runner(timeout: int = 30, env: object = None) -> detect.CommandRunner:
        return lambda argv: (1, "", "none was reachable at SIGNALPILOT_PROMETHEUS_URL")

    monkeypatch.setattr(detect, "make_runner", fake_make_runner)


@pytest.mark.anyio
async def test_compile_report_survives_a_signalpilot_failure(
    server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record_run(tmp_path)
    _failing_signalpilot(monkeypatch)

    payload = await _call(
        server, "compile_report", {"run_id": "r1", "namespace": "shop", "slo_path": str(SLO)}
    )

    assert payload["ok"] is True, payload
    assert payload["verdict"].startswith("FAIL")
    assert payload["report"]["slo"]["results"]
    assert payload["report"]["summary"]["overall"]["count"] > 0
    failure = payload["report"]["kubernetes"]["failure"]
    assert failure["attempted"] == "correlate with SignalPilot"
    assert "SIGNALPILOT_PROMETHEUS_URL" in failure["failure"]
    assert failure["values"]["exit_code"] == 1
    assert payload["integration_failures"][0]["integration"] == "SignalPilot"
    for path in payload["paths"].values():
        assert "SIGNALPILOT_PROMETHEUS_URL" in Path(path).read_text()

    standalone = await _call(
        server, "correlate_with_signalpilot", {"run_id": "r1", "namespace": "shop"}
    )
    assert standalone["ok"] is False
    assert standalone["error"]["type"] == "AnalysisError"


@pytest.mark.anyio
async def test_compile_report_sends_reveal_only_request_samples(
    server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    header, *rows = JTL.read_text(encoding="utf-8").splitlines(keepends=True)
    parent = (
        "1735689600000,100,GET /slow,200,"
        '"Number of samples in transaction : 1, number of failing samples : 0",'
        "TG 1-1,,true,,145,148,1,1,null,90,0,5\n"
    )
    results = tmp_path / "results.jtl"
    results.write_text(header + "".join(rows) + parent, encoding="utf-8")
    RunStore(config.PerfSagePaths.for_root(tmp_path)).record(
        "r1",
        {
            "results_path": str(results),
            "window_start_ms": 1735689600000,
            "window_end_ms": 1735689660000,
        },
    )
    seen: dict[str, str] = {}

    def fake_generate(path: Path, output_dir: Path, **kwargs: object) -> reveal.RevealReport:
        seen["generate"] = path.read_text(encoding="utf-8")
        return _local_reveal(path, output_dir)

    def fake_upload(path: Path, url: str, **kwargs: object) -> str:
        seen["upload"] = path.read_text(encoding="utf-8")
        seen["upload_name"] = path.name
        return "http://reveal.local/reports/x"

    monkeypatch.setattr(reveal, "generate", fake_generate)
    monkeypatch.setattr(reveal, "upload", fake_upload)
    monkeypatch.setenv("REVEAL_URL", "http://reveal.local")

    payload = await _call(server, "compile_report", {"run_id": "r1", "use_reveal": True})

    assert payload["ok"] is True, payload
    assert seen["generate"] == seen["upload"] == header + "".join(rows)
    assert seen["upload_name"] == "results.jtl"


@pytest.mark.anyio
async def test_compile_report_keeps_the_local_summary_when_the_upload_fails(
    server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record_run(tmp_path)

    def fake_upload(path: Path, url: str, **kwargs: object) -> str:
        raise errors.AnalysisError(
            attempted="upload JTL to Reveal",
            failure="connection refused",
            values={"host": "reveal.local"},
        )

    monkeypatch.setattr(reveal, "generate", _local_reveal)
    monkeypatch.setattr(reveal, "upload", fake_upload)
    monkeypatch.setenv("REVEAL_URL", "http://reveal.local")

    payload = await _call(server, "compile_report", {"run_id": "r1", "use_reveal": True})

    assert payload["ok"] is True, payload
    summary = payload["report"]["reveal"]
    assert summary["detail"] == "not installed"
    assert summary["failure"] is None
    assert summary["upload_error"]["failure"] == "connection refused"
    assert payload["integration_failures"][0]["integration"] == "Reveal upload"
    assert "Upload FAILED" in Path(payload["paths"]["markdown"]).read_text()


@pytest.mark.anyio
async def test_compile_report_survives_a_reveal_analysis_failure(
    server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record_run(tmp_path)

    def fake_generate(path: Path, output_dir: Path, **kwargs: object) -> reveal.RevealReport:
        raise errors.AnalysisError(attempted="analyse JTL with Reveal", failure="no rows")

    monkeypatch.setattr(reveal, "generate", fake_generate)
    monkeypatch.delenv("REVEAL_URL", raising=False)

    payload = await _call(server, "compile_report", {"run_id": "r1", "use_reveal": True})

    assert payload["ok"] is True, payload
    assert payload["report"]["reveal"]["failure"]["failure"] == "no rows"


@pytest.mark.anyio
async def test_compile_report_survives_a_file_in_place_of_the_reveal_dir(
    server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record_run(tmp_path)
    blocked = tmp_path / "runs" / "r1" / "report" / "reveal"
    blocked.parent.mkdir(parents=True)
    blocked.write_text("not a directory")
    monkeypatch.delenv("REVEAL_URL", raising=False)

    payload = await _call(server, "compile_report", {"run_id": "r1", "use_reveal": True})

    assert payload["ok"] is True, payload
    assert payload["report"]["reveal"]["failure"]["values"]["path"] == str(blocked)
    assert payload["integration_failures"][0]["integration"] == "Reveal analysis"

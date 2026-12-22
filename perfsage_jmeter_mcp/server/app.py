from __future__ import annotations

import json
import shlex
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from perfsage_jmeter_mcp import __version__, config, errors
from perfsage_jmeter_mcp.analytics import bottlenecks, jtl, report, reveal, signalpilot, slo
from perfsage_jmeter_mcp.analytics.failure import IntegrationFailure
from perfsage_jmeter_mcp.correlator import engine
from perfsage_jmeter_mcp.correlator.engine import (
    Correlation,
    CorrelationReport,
    Extractor,
)
from perfsage_jmeter_mcp.editor.apply import edit_jmx as apply_edit_jmx
from perfsage_jmeter_mcp.env import detect, provision
from perfsage_jmeter_mcp.generator.jmx import write_jmx
from perfsage_jmeter_mcp.generator.locust import write_locustfile
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile, parse_workload
from perfsage_jmeter_mcp.recorder import har, openapi, postman
from perfsage_jmeter_mcp.recorder.models import Flow
from perfsage_jmeter_mcp.runner import adaptive, executor
from perfsage_jmeter_mcp.runner import guardrails as guardrail_mod
from perfsage_jmeter_mcp.server.state import RunStore

# Schema-only annotations: FastMCP exposes enums / forbids free-form props in the
# tool schema, while runtime validation stays in _workload_from_dict / _guardrails_from_dict
# (so aliases and PerfSageError still flow through _guard as ok:false).
WorkloadInput = Annotated[
    dict[str, Any],
    Field(
        json_schema_extra={
            "title": "WorkloadInput",
            "type": "object",
            "properties": {
                "strategy": {
                    "type": "string",
                    "enum": ["fixed", "ramp", "stress", "burst"],
                    "default": "fixed",
                },
                "profile": {
                    "type": "string",
                    "enum": ["fixed", "ramp", "stress", "burst"],
                    "description": "Alias for strategy",
                },
                "threads": {"type": "integer"},
                "ramp_up_seconds": {"type": "integer", "default": 0},
                "ramp_seconds": {
                    "type": "integer",
                    "description": "Alias for ramp_up_seconds",
                },
                "duration_seconds": {"type": "integer"},
                "duration": {
                    "type": "integer",
                    "description": "Alias for duration_seconds",
                },
                "loops": {"type": "integer", "default": -1},
                "throughput_rpm": {"type": "number"},
                "think_time_ms": {"type": "integer", "default": 0},
                "burst_threads": {"type": "integer"},
                "burst_duration_seconds": {"type": "integer"},
                "burst_start_seconds": {"type": "integer", "default": 0},
            },
            "required": ["threads"],
            "additionalProperties": False,
        }
    ),
]
EditOperations = Annotated[
    list[dict[str, Any]],
    Field(
        json_schema_extra={
            "title": "EditOperations",
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "op": {
                        "type": "string",
                        "enum": [
                            "set_workload",
                            "change_method",
                            "set_path",
                            "set_header",
                            "set_body",
                            "rename_sampler",
                            "wrap_loop",
                            "wrap_while",
                            "add_jsr223",
                        ],
                    }
                },
                "required": ["op"],
                "additionalProperties": True,
            },
        }
    ),
]
GuardrailInput = Annotated[
    dict[str, Any],
    Field(
        json_schema_extra={
            "title": "GuardrailInput",
            "type": "object",
            "properties": {
                "error_rate_threshold": {"type": "number"},
                "max_error_rate": {
                    "type": "number",
                    "description": "Alias for error_rate_threshold",
                },
                "p95_ceiling_ms": {"type": "number"},
                "max_p95_ms": {
                    "type": "number",
                    "description": "Alias for p95_ceiling_ms",
                },
                "gateway_error_streak": {"type": "integer"},
                "window_seconds": {"type": "number"},
                "minimum_samples": {"type": "integer"},
                "acknowledged_risk": {"type": "boolean"},
                "i_understand_the_risk": {
                    "type": "boolean",
                    "description": "Alias for acknowledged_risk",
                },
            },
            "additionalProperties": False,
        }
    ),
]

SERVER_INSTRUCTIONS = (
    "PerfSage JMeter MCP turns an LLM client into an autonomous performance engineer. "
    "Tools that need JMeter call ensure_environment first automatically before execution. "
    "Prefer p95/p99 over averages; every analysis should end in a verdict and a next action. "
    "Apache JMeter is a trademark of the Apache Software Foundation. "
    "This project is an independent tool and is not affiliated with or endorsed by the ASF."
)

_JMX_INLINE_LIMIT = 200_000


_DEFAULT_SUCCESS_NEXT = "Continue the PerfSage workflow based on this result."
_DEFAULT_FAILURE_NEXT = (
    "Inspect error.type/failure/values, correct the inputs, and retry the same tool."
)


def _guard(
    fn: Callable[[], dict[str, Any]],
    *,
    next_action: str | None = None,
) -> dict[str, Any]:
    try:
        payload = dict(fn())
        action = str(payload.pop("next_action", None) or next_action or _DEFAULT_SUCCESS_NEXT)
        return {"ok": True, **payload, "next_action": action}
    except errors.PerfSageError as exc:
        return {
            "ok": False,
            "error": {
                "type": type(exc).__name__,
                "attempted": exc.attempted,
                "failure": exc.failure,
                "values": exc.values,
            },
            "next_action": _DEFAULT_FAILURE_NEXT,
        }
    except Exception as exc:
        wrapped = errors.AnalysisError(
            attempted="invoke tool",
            failure=str(exc) or type(exc).__name__,
            values={"exception_type": type(exc).__name__},
        )
        return {
            "ok": False,
            "error": {
                "type": type(exc).__name__,
                "attempted": wrapped.attempted,
                "failure": wrapped.failure,
                "values": wrapped.values,
            },
            "next_action": _DEFAULT_FAILURE_NEXT,
        }


def _compact_flow_dict(flow_dict: dict[str, Any]) -> dict[str, Any]:
    requests: list[dict[str, Any]] = []
    for request in flow_dict.get("requests", []):
        compact = dict(request)
        response = compact.get("response")
        if isinstance(response, dict):
            compact["response"] = {
                "status": response.get("status", 0),
                "headers": {},
                "body": "",
                "mime_type": response.get("mime_type", ""),
            }
        requests.append(compact)
    return {**flow_dict, "requests": requests}


def _persist_flow(
    paths: config.PerfSagePaths,
    flow: Flow,
    *,
    flow_id: str | None = None,
) -> tuple[str, Path]:
    paths.cache.mkdir(parents=True, exist_ok=True)
    flows_dir = paths.cache / "flows"
    flows_dir.mkdir(parents=True, exist_ok=True)
    resolved_id = flow_id or RunStore(paths).new_run_id("flow")
    RunStore.validate_run_id(resolved_id)
    path = flows_dir / f"{resolved_id}.json"
    path.write_text(json.dumps(flow.to_dict(), indent=2) + "\n", encoding="utf-8")
    return resolved_id, path


def _resolve_flow(flow: dict[str, Any] | str) -> Flow:
    if isinstance(flow, str):
        path = Path(flow)
        if not path.is_file():
            # Allow bare flow_id under the default cache when an absolute path wasn't given.
            raise errors.RecordingError(
                attempted="load persisted flow",
                failure="flow_path does not exist",
                values={"flow_path": flow},
            )
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise errors.RecordingError(
                attempted="load persisted flow",
                failure="unable to read flow JSON",
                values={"flow_path": flow, "error": str(exc)},
            ) from exc
        if not isinstance(payload, dict):
            raise errors.RecordingError(
                attempted="load persisted flow",
                failure="flow JSON root must be an object",
                values={"flow_path": flow},
            )
        return Flow.from_dict(payload)
    return Flow.from_dict(flow)


def _extractor_from_dict(payload: dict[str, Any]) -> Extractor:
    return Extractor(
        kind=str(payload["kind"]),
        variable=str(payload["variable"]),
        expression=str(payload["expression"]),
        match_number=int(payload.get("match_number", 1)),
        default_value=str(payload.get("default_value", "NOT_FOUND")),
        left_boundary=str(payload.get("left_boundary", "")),
        right_boundary=str(payload.get("right_boundary", "")),
        scope=str(payload.get("scope", "body")),
    )


def _correlation_from_dict(payload: dict[str, Any]) -> Correlation:
    return Correlation(
        variable=str(payload["variable"]),
        value=str(payload["value"]),
        source_index=int(payload["source_index"]),
        target_indexes=tuple(int(index) for index in payload.get("target_indexes", [])),
        extractor=_extractor_from_dict(payload["extractor"]),
        confidence=float(payload["confidence"]),
        kind=str(payload["kind"]),
        locations=tuple(str(location) for location in payload.get("locations", [])),
    )


def _correlation_report_from_dict(payload: dict[str, Any]) -> CorrelationReport:
    return CorrelationReport(
        correlations=tuple(
            _correlation_from_dict(item) for item in payload.get("correlations", [])
        ),
        suggestions=tuple(
            _correlation_from_dict(item) for item in payload.get("suggestions", [])
        ),
        cookie_managed=tuple(str(name) for name in payload.get("cookie_managed", [])),
    )


_GUARDRAIL_ALIASES = {
    "i_understand_the_risk": "acknowledged_risk",
    "max_error_rate": "error_rate_threshold",
    "max_p95_ms": "p95_ceiling_ms",
}
_GUARDRAIL_KEYS = frozenset(
    {
        "error_rate_threshold",
        "p95_ceiling_ms",
        "gateway_error_streak",
        "window_seconds",
        "minimum_samples",
        "acknowledged_risk",
        *_GUARDRAIL_ALIASES,
    }
)


def _apply_aliases(
    payload: dict[str, Any],
    aliases: dict[str, str],
    *,
    attempted: str,
    error_type: type[errors.PerfSageError],
) -> dict[str, Any]:
    data = dict(payload)
    for alias, canonical in aliases.items():
        if alias not in data:
            continue
        if canonical in data and data[canonical] != data[alias]:
            raise error_type(
                attempted=attempted,
                failure="conflicting alias and canonical key",
                values={"alias": alias, "canonical": canonical},
            )
        data[canonical] = data.pop(alias)
    return data


def _reject_unknown_keys(
    payload: dict[str, Any],
    allowed: frozenset[str],
    *,
    attempted: str,
    error_type: type[errors.PerfSageError],
) -> None:
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise error_type(
            attempted=attempted,
            failure="unknown keys",
            values={
                "unknown": ",".join(unknown),
                "allowed": ",".join(sorted(allowed)),
            },
        )


def _workload_from_dict(payload: dict[str, Any]) -> WorkloadProfile:
    return parse_workload(payload)


def _guardrails_from_dict(payload: dict[str, Any] | None) -> guardrail_mod.GuardrailConfig:
    if payload is None:
        return guardrail_mod.GuardrailConfig()
    _reject_unknown_keys(
        payload,
        _GUARDRAIL_KEYS,
        attempted="parse guardrail config",
        error_type=errors.ExecutionError,
    )
    data = _apply_aliases(
        payload,
        _GUARDRAIL_ALIASES,
        attempted="parse guardrail config",
        error_type=errors.ExecutionError,
    )
    return guardrail_mod.GuardrailConfig.from_dict(data)


def _window_ms(recorded: dict[str, Any]) -> tuple[int, int]:
    if "window_start_ms" in recorded or "window_end_ms" in recorded:
        return (
            int(recorded.get("window_start_ms") or 0),
            int(recorded.get("window_end_ms") or 0),
        )
    return 0, 0


def _discovery_results_path(
    recorded: dict[str, Any],
    *,
    paths: config.PerfSagePaths,
    use_knee_results: bool = False,
) -> Path | None:
    """Resolve the JTL used for compile_report on a discovery run."""
    run_id = str(recorded.get("run_id") or "")
    if use_knee_results:
        knee = recorded.get("knee")
        if isinstance(knee, dict) and knee.get("step") is not None and run_id:
            knee_candidate = paths.runs / f"{run_id}-step-{int(knee['step'])}" / "results.jtl"
            if knee_candidate.is_file():
                return knee_candidate
    results_path_raw = recorded.get("results_path")
    if results_path_raw:
        return Path(str(results_path_raw))
    steps = recorded.get("steps") or []
    if steps and run_id:
        last_step = int(steps[-1]["step"])
        candidate = paths.runs / f"{run_id}-step-{last_step}" / "results.jtl"
        if candidate.is_file():
            return candidate
    return None


def _detect_import_kind(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".har":
        return "har"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise errors.RecordingError(
            attempted="detect traffic source kind",
            failure="unable to read JSON document for kind=auto",
            values={"path": str(path), "error": str(exc)},
        ) from exc
    if not isinstance(document, dict):
        raise errors.RecordingError(
            attempted="detect traffic source kind",
            failure="JSON document root must be an object for kind=auto",
            values={"path": str(path)},
        )
    if "openapi" in document or "swagger" in document:
        return "openapi"
    info = document.get("info")
    if isinstance(info, dict) and "schema" in info:
        return "postman"
    raise errors.RecordingError(
        attempted="detect traffic source kind",
        failure="could not infer source kind from extension or content",
        values={"path": str(path), "suffix": suffix},
    )


def _import_flow(
    source_path: str,
    *,
    kind: str,
    base_url: str | None,
    include_static: bool,
) -> Flow:
    path = Path(source_path)
    if not path.is_file():
        raise errors.RecordingError(
            attempted="import traffic",
            failure="source file does not exist",
            values={"source_path": source_path},
        )
    resolved_kind = kind if kind != "auto" else _detect_import_kind(path)
    if resolved_kind == "har":
        flow = har.load_har(path, include_static=include_static)
    elif resolved_kind == "openapi":
        flow = openapi.load_openapi(path, base_url=base_url)
    elif resolved_kind == "postman":
        flow = postman.load_postman(path, base_url=base_url)
    else:
        raise errors.RecordingError(
            attempted="import traffic",
            failure="unsupported traffic source kind",
            values={"kind": resolved_kind, "source_path": source_path},
        )
    if kind != "auto" and len(flow) == 0:
        raise errors.RecordingError(
            attempted="import traffic",
            failure="explicit kind produced an empty flow (possible kind mismatch)",
            values={
                "kind": kind,
                "source_path": source_path,
                "hint": "use kind=auto or pick har/openapi/postman that matches the file",
            },
        )
    return flow


def _kubernetes_section(
    namespace: str, start_ms: int, end_ms: int, run_id: str
) -> signalpilot.SignalPilotReport:
    """SignalPilot for compile_report: a failure is reported, not raised."""
    try:
        return signalpilot.correlate(
            namespace,
            start_ms,
            end_ms,
            runner=detect.make_runner(timeout=120, env=signalpilot.build_env(None)),
            run_id=run_id,
        )
    except errors.AnalysisError as exc:
        return signalpilot.SignalPilotReport(
            available=False,
            namespace=namespace,
            window_start_ms=start_ms,
            window_end_ms=end_ms,
            findings=(),
            detail="",
            failure=IntegrationFailure.from_error(exc),
        )


def _reveal_section(
    results_path: Path,
    output_dir: Path,
    slo_definitions: tuple[slo.SLODefinition, ...],
    run_id: str,
) -> reveal.RevealReport:
    """Reveal for compile_report: analysis and upload fail independently."""
    url = reveal.resolve_reveal_url()
    try:
        results_path = jtl.write_request_samples(results_path, output_dir / results_path.name)
    except errors.AnalysisError as exc:
        failure = IntegrationFailure.from_error(exc)
        return reveal.RevealReport(
            available=False,
            detail="",
            failure=failure,
            upload_error=failure if url is not None else None,
        )
    try:
        summary = reveal.generate(
            results_path,
            output_dir,
            runner=detect.make_runner(timeout=300),
            slo_definitions=slo_definitions,
        )
    except errors.AnalysisError as exc:
        summary = reveal.RevealReport(
            available=False, detail="", failure=IntegrationFailure.from_error(exc)
        )
    if url is None:
        return summary
    try:
        report_url = reveal.upload(
            results_path, url, name=run_id, token=reveal.resolve_reveal_token()
        )
    except errors.AnalysisError as exc:
        return replace(summary, upload_error=IntegrationFailure.from_error(exc))
    return replace(summary, report_url=report_url)


def create_server(paths: config.PerfSagePaths | None = None) -> FastMCP:
    resolved = paths if paths is not None else config.PerfSagePaths.default()
    resolved.ensure()
    store = RunStore(resolved)

    server = FastMCP("perfsage-jmeter-mcp", instructions=SERVER_INSTRUCTIONS)
    # FastMCP has no version argument and would report the mcp SDK version instead.
    server._mcp_server.version = __version__

    @server.tool()
    def diagnose_environment() -> dict[str, Any]:
        """Read-only environment diagnosis for Java, JMeter, plugins, and Docker.

        Use before planning work when you only need readiness details. Returns an
        EnvironmentReport with ready/java/jmeter/plugins fields.
        """

        def _run() -> dict[str, Any]:
            return detect.detect_environment(resolved).to_dict()

        return _guard(_run)

    @server.tool()
    def ensure_environment(
        allow_download: bool = True,
        force_docker: bool = False,
    ) -> dict[str, Any]:
        """Diagnose and heal the local JMeter runtime (JDK, JMeter, plugins, Docker).

        Call when the host may lack a usable runtime. Returns a ProvisionResult
        describing actions taken and the resulting execution_mode. Set
        force_docker=true to prefer Docker when docker_available (even if native
        is ready).
        """

        def _run() -> dict[str, Any]:
            return provision.ensure_environment(
                resolved,
                allow_download=allow_download,
                force_docker=force_docker,
            ).to_dict()

        return _guard(_run)

    @server.tool()
    def import_traffic(
        source_path: str,
        kind: str = "auto",
        base_url: str | None = None,
        include_static: bool = False,
        include_response_detail: bool = False,
    ) -> dict[str, Any]:
        """Import HAR, OpenAPI, or Postman traffic into a normalised Flow.

        Use at the start of scripting. kind=auto detects by extension/content.
        Returns flow JSON plus request_count. Response headers/bodies are omitted
        unless include_response_detail=true.
        """

        def _run() -> dict[str, Any]:
            flow = _import_flow(
                source_path,
                kind=kind,
                base_url=base_url,
                include_static=include_static,
            )
            # Persist the full flow (bodies included) for later correlate/generate.
            flow_id, flow_path = _persist_flow(resolved, flow)
            flow_dict = flow.to_dict()
            if not include_response_detail:
                flow_dict = _compact_flow_dict(flow_dict)
            return {
                "flow": flow_dict,
                "request_count": len(flow),
                "flow_id": flow_id,
                "flow_path": str(flow_path),
                "next_action": (
                    "Call correlate_flow with flow_path (preferred) or the returned flow; "
                    "use include_response_detail=true only when you need inline bodies."
                ),
            }

        return _guard(_run)

    @server.tool()
    def correlate_flow(
        flow: dict[str, Any] | str,
        confidence_floor: float = 0.6,
    ) -> dict[str, Any]:
        """Detect dynamic values and rewrite the flow with JMeter variables.

        Use after import_traffic. Accepts a flow object or a persisted flow_path.
        Returns the correlation report, rewritten flow, and a new flow_path.
        """

        def _run() -> dict[str, Any]:
            model = _resolve_flow(flow)
            correlation_report = engine.correlate(model, floor=confidence_floor)
            rewritten = engine.apply(model, correlation_report)
            flow_id, flow_path = _persist_flow(resolved, rewritten)
            return {
                "report": correlation_report.to_dict(),
                "flow": rewritten.to_dict(),
                "flow_id": flow_id,
                "flow_path": str(flow_path),
                "next_action": "Call generate_jmx with flow_path or the rewritten flow.",
            }

        return _guard(_run)

    @server.tool()
    def generate_jmx(
        flow: dict[str, Any] | str,
        correlation_report: dict[str, Any],
        workload: WorkloadInput,
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Build an Apache JMeter 5.6.3 plan from a correlated flow and workload.

        Use after correlate_flow. Accepts a flow object or a persisted flow_path.
        Returns the written path and inline jmx (or jmx_truncated when the XML
        exceeds 200_000 characters).
        """

        def _run() -> dict[str, Any]:
            model = _resolve_flow(flow)
            report_model = _correlation_report_from_dict(correlation_report)
            profile = _workload_from_dict(workload)
            if output_path is None:
                run_id = store.new_run_id("plan")
                path = resolved.runs / run_id / "plan.jmx"
            else:
                path = Path(output_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            write_jmx(model, report_model, profile, path=path)
            xml = path.read_text(encoding="utf-8")
            payload: dict[str, Any] = {"path": str(path)}
            if len(xml) > _JMX_INLINE_LIMIT:
                payload["jmx_truncated"] = True
            else:
                payload["jmx"] = xml
            return payload

        return _guard(_run)

    @server.tool()
    def generate_locust(
        flow: dict[str, Any] | str,
        correlation_report: dict[str, Any],
        workload: WorkloadInput,
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Build a runnable Locust locustfile from the same correlated flow and workload.

        Use after correlate_flow, like generate_jmx. Request names match the JMX
        samplers; extractors, cookies, think time, users and spawn rate are kept.
        Recorded credentials are replaced by environment variables listed in
        required_env. Locust's --host replaces only the first request's origin;
        each other recorded origin is read from the variable listed in
        origin_env (default: the recorded origin). Returns path, locustfile (or
        locustfile_truncated), required_env, origin_env and the command to run
        it headless.
        """

        def _run() -> dict[str, Any]:
            model = _resolve_flow(flow)
            report_model = _correlation_report_from_dict(correlation_report)
            profile = _workload_from_dict(workload)
            if output_path is None:
                run_id = store.new_run_id("locust")
                path = resolved.runs / run_id / "locustfile.py"
            else:
                path = Path(output_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            script = write_locustfile(model, report_model, profile, path=path)
            command = f"locust -f {shlex.quote(str(path))} --headless"
            required = [item.to_dict() for item in script.required_env]
            if required:
                names = ", ".join(item["name"] for item in required)
                next_action = f"Set {names} in the environment, then run: {command}."
            else:
                next_action = f"Run: {command}."
            next_action += f" --host replaces {script.host} only"
            if script.origin_env:
                origins = ", ".join(item.name for item in script.origin_env)
                next_action += (
                    f"; set {origins} to send the other recorded origins elsewhere"
                    " (each defaults to its recorded origin)"
                )
            next_action += "."
            payload: dict[str, Any] = {
                "path": str(path),
                "required_env": required,
                "origin_env": [item.to_dict() for item in script.origin_env],
                "command": command,
                "next_action": next_action,
            }
            if len(script.source) > _JMX_INLINE_LIMIT:
                payload["locustfile_truncated"] = True
            else:
                payload["locustfile"] = script.source
            return payload

        return _guard(_run)

    @server.tool()
    def edit_jmx(
        plan_path: str,
        operations: EditOperations,
        output_path: str | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Apply structured edits to an existing JMX plan and write a new file.

        Use after generate_jmx (or with a hand-written single-ThreadGroup plan).
        The LLM translates natural-language asks into operations such as
        set_workload (fixed/ramp/stress/burst), change_method, wrap_loop,
        wrap_while, and add_jsr223. Writes a new plan by default; set
        overwrite=true only to replace plan_path. Returns path, summary,
        ops_applied, and next_action.
        """

        def _run() -> dict[str, Any]:
            if output_path is None:
                run_id = store.new_run_id("edit")
                dest = resolved.runs / run_id / "plan.jmx"
            else:
                dest = Path(output_path)
            result = apply_edit_jmx(
                plan_path,
                list(operations),
                output_path=dest,
                overwrite=overwrite,
            )
            payload: dict[str, Any] = {
                "path": str(result.path),
                "summary": result.summary,
                "ops_applied": result.ops_applied,
                "next_action": (
                    f"Call run_test with plan_path={result.path!s} "
                    "(or edit_jmx again for further changes)."
                ),
            }
            if len(result.xml) > _JMX_INLINE_LIMIT:
                payload["jmx_truncated"] = True
            else:
                payload["jmx"] = result.xml
            return payload

        return _guard(_run)

    @server.tool()
    def run_test(
        plan_path: str,
        guardrails: GuardrailInput | None = None,
        properties: dict[str, str] | None = None,
        generate_html_report: bool = True,
        timeout_seconds: float | None = 3600,
        run_id: str | None = None,
        overwrite: bool = False,
        force_docker: bool = False,
    ) -> dict[str, Any]:
        """Execute a JMX plan with always-on guardrails and streamable JTL output.

        Calls ensure_environment first. Returns RunResult fields, run_id, and the
        provisioning block. Loose guardrails require acknowledged_risk (alias
        i_understand_the_risk). Optional run_id must match [A-Za-z0-9._-]{1,64};
        collisions require overwrite=true. force_docker prefers Docker when available.
        """

        def _run() -> dict[str, Any]:
            provisioned = provision.ensure_environment(
                resolved, force_docker=force_docker
            )
            resolved_run_id = store.resolve_run_id(run_id, overwrite=overwrite)
            wall_start = time.time()
            result = executor.run_test(
                executor.RunRequest(
                    plan=Path(plan_path),
                    run_id=resolved_run_id,
                    workdir=resolved.runs / resolved_run_id,
                    guardrails=_guardrails_from_dict(guardrails),
                    properties=dict(properties or {}),
                    generate_html_report=generate_html_report,
                    timeout_seconds=timeout_seconds,
                ),
                provision=provisioned,
                paths=resolved,
            )
            wall_end = time.time()
            verdict = (
                result.breach.message
                if result.breach is not None
                else f"status={result.status}"
            )
            recorded = {
                **result.to_dict(),
                "run_id": resolved_run_id,
                "created_at": wall_end,
                "status": result.status,
                "verdict": verdict,
                "window_start_ms": int(wall_start * 1000),
                "window_end_ms": int(wall_end * 1000),
                "provisioning": provisioned.to_dict(),
            }
            store.record(resolved_run_id, recorded)
            return {
                **result.to_dict(),
                "run_id": resolved_run_id,
                "provisioning": provisioned.to_dict(),
            }

        return _guard(_run)

    @server.tool()
    def discover_workload(
        plan_path: str,
        discovery: dict[str, Any] | None = None,
        guardrails: GuardrailInput | None = None,
        run_id: str | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Find a capacity knee by stepping concurrency via -Jperfsage.threads.

        Calls ensure_environment first. Each step reuses the same plan and overrides
        thread count/duration through JMeter properties. Returns DiscoveryOutcome
        plus provisioning and a recorded run_id. Optional run_id must match
        [A-Za-z0-9._-]{1,64}; collisions require overwrite=true.
        """

        def _run() -> dict[str, Any]:
            provisioned = provision.ensure_environment(resolved)
            config_model = (
                adaptive.DiscoveryConfig.from_dict(discovery)
                if discovery is not None
                else adaptive.DiscoveryConfig()
            )
            guardrail_model = _guardrails_from_dict(guardrails)
            plan = Path(plan_path)
            discovery_run_id = store.resolve_run_id(
                run_id, overwrite=overwrite, prefix="discover"
            )
            last_results_path: Path | None = None

            def step_runner(step_index: int, threads: int) -> executor.RunResult:
                nonlocal last_results_path
                step_id = f"{discovery_run_id}-step-{step_index}"
                result = executor.run_test(
                    executor.RunRequest(
                        plan=plan,
                        run_id=step_id,
                        workdir=resolved.runs / step_id,
                        guardrails=guardrail_model,
                        properties={
                            "perfsage.threads": str(threads),
                            "perfsage.duration": str(config_model.hold_seconds),
                        },
                        generate_html_report=False,
                        timeout_seconds=float(config_model.hold_seconds + 120),
                    ),
                    provision=provisioned,
                    paths=resolved,
                )
                last_results_path = result.results_path
                return result

            wall_start = time.time()
            outcome = adaptive.discover_workload(config_model, step_runner)
            wall_end = time.time()
            recorded: dict[str, Any] = {
                **outcome.to_dict(),
                "run_id": discovery_run_id,
                "created_at": wall_end,
                "window_start_ms": int(wall_start * 1000),
                "window_end_ms": int(wall_end * 1000),
                "status": outcome.stop_reason,
                "verdict": outcome.verdict,
                "provisioning": provisioned.to_dict(),
                "plan_path": str(plan),
            }
            if last_results_path is not None:
                recorded["results_path"] = str(last_results_path)
            store.record(discovery_run_id, recorded)
            response: dict[str, Any] = {
                **outcome.to_dict(),
                "run_id": discovery_run_id,
                "provisioning": provisioned.to_dict(),
            }
            if last_results_path is not None:
                response["results_path"] = str(last_results_path)
            return response

        return _guard(_run)

    @server.tool()
    def analyze_results(results_path: str) -> dict[str, Any]:
        """Summarise a JTL and rank bottleneck findings at p95/p99.

        Use after a completed run. Returns summary metrics and findings.
        """

        def _run() -> dict[str, Any]:
            summary = jtl.summarize(Path(results_path))
            findings = bottlenecks.analyze(summary)
            return {
                "summary": summary.to_dict(),
                "findings": [finding.to_dict() for finding in findings],
            }

        return _guard(_run)

    @server.tool()
    def evaluate_slo(results_path: str, slo_path: str) -> dict[str, Any]:
        """Gate JTL results against an slo.properties file.

        Use for CI pass/fail decisions. Returns an SLOVerdict with compliance_pct.
        """

        def _run() -> dict[str, Any]:
            summary = jtl.summarize(Path(results_path))
            definitions = slo.load_slo_properties(Path(slo_path))
            return slo.evaluate(summary, definitions).to_dict()

        return _guard(_run)

    @server.tool()
    def correlate_with_signalpilot(
        run_id: str,
        namespace: str,
        context: str | None = None,
        deployment: str | None = None,
    ) -> dict[str, Any]:
        """Merge Kubernetes RCA from SignalPilot for a recorded run window.

        Use when client-side latency needs server-side explanation. Requires
        SignalPilot >= 1.1. context sets the kube context; deployment narrows the
        analysis. Returns a SignalPilotReport (available=False when the CLI is missing).
        """

        def _run() -> dict[str, Any]:
            recorded = store.get(run_id)
            start_ms, end_ms = _window_ms(recorded)
            runner = detect.make_runner(timeout=120, env=signalpilot.build_env(context))
            return signalpilot.correlate(
                namespace,
                start_ms,
                end_ms,
                runner=runner,
                deployment=deployment,
                run_id=run_id,
            ).to_dict()

        return _guard(_run)

    @server.tool()
    def compile_report(
        run_id: str,
        slo_path: str | None = None,
        namespace: str | None = None,
        use_reveal: bool = False,
        use_knee_results: bool = False,
    ) -> dict[str, Any]:
        """Compile Markdown/HTML/JSON artifacts with a verdict-led summary.

        Use after analyze/evaluate. Optionally evaluates SLOs, SignalPilot, and Reveal.
        use_reveal needs the reveal binary or Docker; with REVEAL_URL set the JTL
        is also uploaded to that server. For discovery runs, set
        use_knee_results=true to analyze/SLO the knee step JTL when a knee exists
        (default remains the last step for compatibility).
        Returns verdict, written paths, and the report dict.
        """

        def _run() -> dict[str, Any]:
            recorded = store.get(run_id)
            # Ensure helper can resolve `{run_id}-step-N` paths.
            recorded = {**recorded, "run_id": run_id}
            results_path = _discovery_results_path(
                recorded, paths=resolved, use_knee_results=use_knee_results
            )
            if results_path is None:
                raise errors.AnalysisError(
                    attempted="compile report",
                    failure="run metadata has no results_path",
                    values={"run_id": run_id, "use_knee_results": use_knee_results},
                )
            summary = jtl.summarize(results_path)
            findings = bottlenecks.analyze(summary)

            slo_verdict = None
            slo_definitions: tuple[slo.SLODefinition, ...] = ()
            if slo_path is not None:
                slo_definitions = slo.load_slo_properties(Path(slo_path))
                slo_verdict = slo.evaluate(summary, slo_definitions)

            kubernetes_report = None
            if namespace is not None:
                start_ms, end_ms = _window_ms(recorded)
                kubernetes_report = _kubernetes_section(namespace, start_ms, end_ms, run_id)

            reveal_report = None
            report_dir = resolved.runs / run_id / "report"
            report_dir.mkdir(parents=True, exist_ok=True)
            if use_reveal:
                reveal_report = _reveal_section(
                    results_path, report_dir / "reveal", slo_definitions, run_id
                )

            discovery_outcome = None
            if recorded.get("steps") is not None:
                discovery_outcome = adaptive.DiscoveryOutcome(
                    steps=tuple(
                        adaptive.StepResult(
                            step=int(item["step"]),
                            threads=int(item["threads"]),
                            throughput_rps=float(item["throughput_rps"]),
                            p95_ms=float(item["p95_ms"]),
                            p99_ms=float(item["p99_ms"]),
                            error_rate=float(item["error_rate"]),
                            status=str(item["status"]),
                        )
                        for item in recorded.get("steps", [])
                    ),
                    knee=(
                        adaptive.StepResult(
                            step=int(recorded["knee"]["step"]),
                            threads=int(recorded["knee"]["threads"]),
                            throughput_rps=float(recorded["knee"]["throughput_rps"]),
                            p95_ms=float(recorded["knee"]["p95_ms"]),
                            p99_ms=float(recorded["knee"]["p99_ms"]),
                            error_rate=float(recorded["knee"]["error_rate"]),
                            status=str(recorded["knee"]["status"]),
                        )
                        if recorded.get("knee") is not None
                        else None
                    ),
                    stop_reason=str(recorded.get("stop_reason", "")),
                    saturation_throughput_rps=float(
                        recorded.get("saturation_throughput_rps", 0.0)
                    ),
                    recommended=(
                        WorkloadProfile.from_dict(recorded["recommended"])
                        if recorded.get("recommended") is not None
                        else None
                    ),
                    verdict=str(recorded.get("verdict", "")),
                )

            built = report.build_report(
                run_id=run_id,
                summary=summary,
                slo=slo_verdict,
                findings=findings,
                kubernetes=kubernetes_report,
                reveal=reveal_report,
                discovery=discovery_outcome,
            )
            written = report.write_report(built, report_dir)
            store.record(
                run_id,
                {
                    **recorded,
                    "verdict": built.verdict,
                    "report_paths": {key: str(path) for key, path in written.items()},
                },
            )
            payload = built.to_dict()
            return {
                "verdict": built.verdict,
                "integration_failures": payload["integration_failures"],
                "paths": {key: str(path) for key, path in written.items()},
                "report": payload,
            }

        return _guard(_run)

    @server.resource("perfsage://env/status")
    def env_status() -> str:
        """Current environment readiness report as JSON."""
        return json.dumps(detect.detect_environment(resolved).to_dict(), indent=2)

    @server.resource("perfsage://runs")
    def runs_resource() -> str:
        """Newest-first list of recorded runs as JSON."""
        return json.dumps(store.list_runs(), indent=2)

    @server.resource("perfsage://runs/{run_id}/summary")
    def run_summary(run_id: str) -> str:
        """Stored run metadata summary for the given run_id."""
        return json.dumps(store.get(run_id), indent=2)

    @server.resource("perfsage://runs/{run_id}/report")
    def run_report_resource(run_id: str) -> str:
        """Compiled report JSON for the given run_id when present."""
        recorded = store.get(run_id)
        report_paths = recorded.get("report_paths") or {}
        json_path = report_paths.get("json")
        if json_path and Path(str(json_path)).is_file():
            return Path(str(json_path)).read_text(encoding="utf-8")
        return json.dumps(recorded, indent=2)

    @server.prompt(name="setup-perf-environment")
    def setup_perf_environment() -> str:
        """Guide the agent through diagnosing and healing the JMeter runtime."""
        return (
            "Call ensure_environment (allow_download=true) and summarise readiness, "
            "execution_mode, and any provision actions. If not ready, explain what failed "
            "and the next host-side fix."
        )

    @server.prompt(name="record-and-script")
    def record_and_script() -> str:
        """Guide import → correlate → generate_jmx for a recorded flow."""
        return (
            "Import traffic with import_traffic, correlate_flow at confidence_floor 0.6, "
            "then generate_jmx with a fixed workload. Report correlations, suggestions, "
            "and the JMX path."
        )

    @server.prompt(name="find-capacity")
    def find_capacity() -> str:
        """Guide adaptive workload discovery to a recommended sustained profile."""
        return (
            "Ensure the plan uses ${__P(perfsage.threads,...)} / ${__P(perfsage.duration,...)}. "
            "Call discover_workload, report the knee, stop_reason, and recommended profile, "
            "then optionally run_test at that profile."
        )

    @server.prompt(name="explain-the-regression")
    def explain_the_regression() -> str:
        """Guide results analysis, SLO gating, SignalPilot, and report compilation."""
        return (
            "analyze_results on the JTL, evaluate_slo when an SLO file exists, "
            "correlate_with_signalpilot when a namespace is known, then compile_report. "
            "Lead with the verdict and p95/p99 evidence."
        )

    return server

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from perfsage_jmeter_mcp import config, errors
from perfsage_jmeter_mcp.analytics import bottlenecks, jtl, report, reveal, signalpilot, slo
from perfsage_jmeter_mcp.correlator import engine
from perfsage_jmeter_mcp.correlator.engine import (
    Correlation,
    CorrelationReport,
    Extractor,
)
from perfsage_jmeter_mcp.env import detect, provision
from perfsage_jmeter_mcp.generator.jmx import write_jmx
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile
from perfsage_jmeter_mcp.recorder import har, openapi, postman
from perfsage_jmeter_mcp.recorder.models import Flow
from perfsage_jmeter_mcp.runner import adaptive, executor
from perfsage_jmeter_mcp.runner import guardrails as guardrail_mod
from perfsage_jmeter_mcp.server.state import RunStore

SERVER_INSTRUCTIONS = (
    "PerfSage JMeter MCP turns an LLM client into an autonomous performance engineer. "
    "Tools that need JMeter call ensure_environment first automatically before execution. "
    "Prefer p95/p99 over averages; every analysis should end in a verdict and a next action. "
    "Apache JMeter is a trademark of the Apache Software Foundation. "
    "This project is an independent tool and is not affiliated with or endorsed by the ASF."
)

_JMX_INLINE_LIMIT = 200_000


def _guard(fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return {"ok": True, **fn()}
    except errors.PerfSageError as exc:
        return {
            "ok": False,
            "error": {
                "type": type(exc).__name__,
                "attempted": exc.attempted,
                "failure": exc.failure,
                "values": exc.values,
            },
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
        }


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


def _workload_from_dict(payload: dict[str, Any]) -> WorkloadProfile:
    return WorkloadProfile.from_dict(
        {
            "strategy": payload.get("strategy", "fixed"),
            "threads": int(payload["threads"]),
            "ramp_up_seconds": int(payload.get("ramp_up_seconds", 0)),
            "duration_seconds": int(payload["duration_seconds"]),
            "loops": int(payload.get("loops", -1)),
            "throughput_rpm": payload.get("throughput_rpm"),
            "think_time_ms": int(payload.get("think_time_ms", 0)),
        }
    )


def _guardrails_from_dict(payload: dict[str, Any] | None) -> guardrail_mod.GuardrailConfig:
    if payload is None:
        return guardrail_mod.GuardrailConfig()
    data = dict(payload)
    if "acknowledged_risk" not in data and "i_understand_the_risk" in data:
        data["acknowledged_risk"] = bool(data["i_understand_the_risk"])
    data.pop("i_understand_the_risk", None)
    return guardrail_mod.GuardrailConfig.from_dict(data)


def _window_ms(recorded: dict[str, Any]) -> tuple[int, int]:
    if "window_start_ms" in recorded or "window_end_ms" in recorded:
        return (
            int(recorded.get("window_start_ms") or 0),
            int(recorded.get("window_end_ms") or 0),
        )
    return 0, 0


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
        return har.load_har(path, include_static=include_static)
    if resolved_kind == "openapi":
        return openapi.load_openapi(path, base_url=base_url)
    if resolved_kind == "postman":
        return postman.load_postman(path)
    raise errors.RecordingError(
        attempted="import traffic",
        failure="unsupported traffic source kind",
        values={"kind": resolved_kind, "source_path": source_path},
    )


def create_server(paths: config.PerfSagePaths | None = None) -> FastMCP:
    resolved = paths if paths is not None else config.PerfSagePaths.default()
    resolved.ensure()
    store = RunStore(resolved)

    server = FastMCP("perfsage-jmeter-mcp", instructions=SERVER_INSTRUCTIONS)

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
    def ensure_environment(allow_download: bool = True) -> dict[str, Any]:
        """Diagnose and heal the local JMeter runtime (JDK, JMeter, plugins, Docker).

        Call when the host may lack a usable runtime. Returns a ProvisionResult
        describing actions taken and the resulting execution_mode.
        """

        def _run() -> dict[str, Any]:
            return provision.ensure_environment(
                resolved, allow_download=allow_download
            ).to_dict()

        return _guard(_run)

    @server.tool()
    def import_traffic(
        source_path: str,
        kind: str = "auto",
        base_url: str | None = None,
        include_static: bool = False,
    ) -> dict[str, Any]:
        """Import HAR, OpenAPI, or Postman traffic into a normalised Flow.

        Use at the start of scripting. kind=auto detects by extension/content.
        Returns flow JSON plus request_count.
        """

        def _run() -> dict[str, Any]:
            flow = _import_flow(
                source_path,
                kind=kind,
                base_url=base_url,
                include_static=include_static,
            )
            return {"flow": flow.to_dict(), "request_count": len(flow)}

        return _guard(_run)

    @server.tool()
    def correlate_flow(
        flow: dict[str, Any],
        confidence_floor: float = 0.6,
    ) -> dict[str, Any]:
        """Detect dynamic values and rewrite the flow with JMeter variables.

        Use after import_traffic. Returns the correlation report and rewritten flow.
        """

        def _run() -> dict[str, Any]:
            model = Flow.from_dict(flow)
            correlation_report = engine.correlate(model, floor=confidence_floor)
            rewritten = engine.apply(model, correlation_report)
            return {
                "report": correlation_report.to_dict(),
                "flow": rewritten.to_dict(),
            }

        return _guard(_run)

    @server.tool()
    def generate_jmx(
        flow: dict[str, Any],
        correlation_report: dict[str, Any],
        workload: dict[str, Any],
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Build an Apache JMeter 5.6.3 plan from a correlated flow and workload.

        Use after correlate_flow. Returns the written path and inline jmx (or
        jmx_truncated when the XML exceeds 200_000 characters).
        """

        def _run() -> dict[str, Any]:
            model = Flow.from_dict(flow)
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
    def run_test(
        plan_path: str,
        guardrails: dict[str, Any] | None = None,
        properties: dict[str, str] | None = None,
        generate_html_report: bool = True,
        timeout_seconds: float | None = 3600,
    ) -> dict[str, Any]:
        """Execute a JMX plan with always-on guardrails and streamable JTL output.

        Calls ensure_environment first. Returns RunResult fields, run_id, and the
        provisioning block. Loose guardrails require acknowledged_risk (alias
        i_understand_the_risk).
        """

        def _run() -> dict[str, Any]:
            provisioned = provision.ensure_environment(resolved)
            run_id = store.new_run_id()
            wall_start = time.time()
            result = executor.run_test(
                executor.RunRequest(
                    plan=Path(plan_path),
                    run_id=run_id,
                    workdir=resolved.runs / run_id,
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
                "run_id": run_id,
                "created_at": wall_end,
                "status": result.status,
                "verdict": verdict,
                "window_start_ms": int(wall_start * 1000),
                "window_end_ms": int(wall_end * 1000),
                "provisioning": provisioned.to_dict(),
            }
            store.record(run_id, recorded)
            return {**result.to_dict(), "run_id": run_id, "provisioning": provisioned.to_dict()}

        return _guard(_run)

    @server.tool()
    def discover_workload(
        plan_path: str,
        discovery: dict[str, Any] | None = None,
        guardrails: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Find a capacity knee by stepping concurrency via -Jperfsage.threads.

        Calls ensure_environment first. Each step reuses the same plan and overrides
        thread count/duration through JMeter properties. Returns DiscoveryOutcome
        plus provisioning and a recorded run_id.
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
            discovery_run_id = store.new_run_id("discover")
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

            outcome = adaptive.discover_workload(config_model, step_runner)
            recorded: dict[str, Any] = {
                **outcome.to_dict(),
                "run_id": discovery_run_id,
                "created_at": time.time(),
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
    ) -> dict[str, Any]:
        """Merge Kubernetes RCA from SignalPilot for a recorded run window.

        Use when client-side latency needs server-side explanation. Returns a
        SignalPilotReport (available=False when the CLI is missing).
        """

        def _run() -> dict[str, Any]:
            recorded = store.get(run_id)
            start_ms, end_ms = _window_ms(recorded)
            runner = detect.make_runner(timeout=120)
            return signalpilot.correlate(
                namespace,
                start_ms,
                end_ms,
                runner=runner,
                context=context,
            ).to_dict()

        return _guard(_run)

    @server.tool()
    def compile_report(
        run_id: str,
        slo_path: str | None = None,
        namespace: str | None = None,
        use_reveal: bool = False,
    ) -> dict[str, Any]:
        """Compile Markdown/HTML/JSON artifacts with a verdict-led summary.

        Use after analyze/evaluate. Optionally evaluates SLOs, SignalPilot, and Reveal.
        Returns verdict, written paths, and the report dict.
        """

        def _run() -> dict[str, Any]:
            recorded = store.get(run_id)
            results_path_raw = recorded.get("results_path")
            if not results_path_raw:
                steps = recorded.get("steps") or []
                if steps:
                    last_step = int(steps[-1]["step"])
                    candidate = resolved.runs / f"{run_id}-step-{last_step}" / "results.jtl"
                    if candidate.is_file():
                        results_path_raw = str(candidate)
            if not results_path_raw:
                raise errors.AnalysisError(
                    attempted="compile report",
                    failure="run metadata has no results_path",
                    values={"run_id": run_id},
                )
            results_path = Path(str(results_path_raw))
            summary = jtl.summarize(results_path)
            findings = bottlenecks.analyze(summary)

            slo_verdict = None
            if slo_path is not None:
                slo_verdict = slo.evaluate(summary, slo.load_slo_properties(Path(slo_path)))

            kubernetes_report = None
            if namespace is not None:
                start_ms, end_ms = _window_ms(recorded)
                kubernetes_report = signalpilot.correlate(
                    namespace,
                    start_ms,
                    end_ms,
                    runner=detect.make_runner(timeout=120),
                )

            reveal_report = None
            report_dir = resolved.runs / run_id / "report"
            report_dir.mkdir(parents=True, exist_ok=True)
            if use_reveal:
                reveal_report = reveal.generate(
                    results_path,
                    report_dir / "reveal",
                    runner=detect.make_runner(timeout=300),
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
            return {
                "verdict": built.verdict,
                "paths": {key: str(path) for key, path in written.items()},
                "report": built.to_dict(),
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

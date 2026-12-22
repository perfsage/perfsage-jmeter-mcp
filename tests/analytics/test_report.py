from __future__ import annotations

import dataclasses
import json
from pathlib import Path

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics import bottlenecks, jtl, report, reveal, signalpilot, slo
from perfsage_jmeter_mcp.analytics.failure import IntegrationFailure

JTL_FIXTURE = Path(__file__).parent / "fixtures" / "sample_results.jtl"
SLO_FIXTURE = Path(__file__).parent / "fixtures" / "slo.properties"


def _report(**overrides: object) -> report.PerformanceReport:
    summary = jtl.summarize(JTL_FIXTURE)
    defaults: dict[str, object] = {
        "run_id": "run-1",
        "summary": summary,
        "slo": None,
        "findings": bottlenecks.analyze(summary),
        "kubernetes": None,
        "reveal": None,
        "discovery": None,
    }
    defaults.update(overrides)
    return report.build_report(**defaults)  # type: ignore[arg-type]


def test_slo_failure_dominates_the_verdict() -> None:
    summary = jtl.summarize(JTL_FIXTURE)
    verdict = _report(slo=slo.evaluate(summary, slo.load_slo_properties(SLO_FIXTURE))).verdict

    assert verdict.startswith("FAIL")
    assert "SLO" in verdict


def test_a_clean_run_passes_and_states_p95_and_p99() -> None:
    clean = jtl.ResultSummary(
        overall=jtl.Metrics(
            label="overall",
            count=100,
            errors=0,
            error_rate=0.0,
            avg_ms=100.0,
            min_ms=10,
            max_ms=300,
            p50_ms=100.0,
            p90_ms=180.0,
            p95_ms=200.0,
            p99_ms=280.0,
            throughput_rps=50.0,
            tail_ratio=2.8,
            duration_seconds=2.0,
        ),
        by_label=(),
        start_ms=0,
        end_ms=2000,
        error_codes={},
    )

    built = report.build_report(
        run_id="clean",
        summary=clean,
        slo=None,
        findings=(),
        kubernetes=None,
        reveal=None,
        discovery=None,
    )

    assert built.verdict.startswith("PASS")
    assert "p95" in built.verdict and "p99" in built.verdict


def test_markdown_leads_with_the_verdict() -> None:
    markdown = report.render_markdown(_report())
    lines = [line for line in markdown.splitlines() if line.strip()]

    assert lines[0].startswith("# ")
    assert lines[1].startswith(("PASS", "WARN", "FAIL", "**PASS", "**WARN", "**FAIL"))


def test_markdown_includes_recommended_next_step() -> None:
    markdown = report.render_markdown(_report())

    assert "Recommended next step" in markdown


def test_user_facing_metrics_are_rounded() -> None:
    clean = jtl.ResultSummary(
        overall=jtl.Metrics(
            label="overall",
            count=3,
            errors=0,
            error_rate=0.333333333,
            avg_ms=103.729999999999,
            min_ms=10,
            max_ms=300,
            p50_ms=100.0,
            p90_ms=180.0,
            p95_ms=859.9999999999966,
            p99_ms=280.0,
            throughput_rps=12.345678,
            tail_ratio=2.8,
            duration_seconds=2.0,
        ),
        by_label=(),
        start_ms=0,
        end_ms=2000,
        error_codes={},
    )
    built = report.build_report(
        run_id="round",
        summary=clean,
        slo=None,
        findings=(),
        kubernetes=None,
        reveal=None,
        discovery=None,
    )
    payload = built.to_dict()["summary"]["overall"]

    assert payload["avg_ms"] == 103.73
    assert payload["p95_ms"] == 860.0
    assert payload["error_rate"] == 0.33
    assert "859.999999" not in built.verdict


def test_markdown_reports_the_full_percentile_set() -> None:
    markdown = report.render_markdown(_report())

    for percentile in ("p50", "p90", "p95", "p99"):
        assert percentile in markdown


def _kubernetes_report() -> signalpilot.SignalPilotReport:
    return signalpilot.SignalPilotReport(
        available=True,
        namespace="shop",
        window_start_ms=0,
        window_end_ms=1000,
        findings=(
            signalpilot.KubernetesFinding(
                id="f-1",
                rule_id="cpu-throttle",
                severity="high",
                title="CPU throttling on <api>",
                confidence=0.92,
                blast_radius=0.5,
                resource="Pod/api-1",
                namespace="shop",
                container="api",
                explanation="limit below demand",
                evidence=("throttled 83%", "log cluster 0 -> 41"),
                remediation=("kubectl set resources deploy/api --limits=cpu=2",),
            ),
        ),
        detail="",
        regressions=(
            signalpilot.Regression(
                metric="latency_p95",
                before_mean=120.0,
                after_mean=300.0,
                pct_change=1.5,
                z_score=4.2,
                is_regression=True,
            ),
        ),
        source_coverage=(
            signalpilot.SourceCoverage(source="events", status="partial", detail="1h retention"),
        ),
        degraded=True,
        collection_errors=("loki: refused",),
        window=signalpilot.AnalysisWindow(
            start="2026-12-22T14:00:00Z",
            end="2026-12-22T14:30:00Z",
            baseline_start="2026-12-22T13:30:00Z",
            baseline_end="2026-12-22T14:00:00Z",
            step_s=15,
        ),
    )


def test_markdown_and_html_render_the_kubernetes_analysis() -> None:
    built = _report(kubernetes=_kubernetes_report())
    markdown = report.render_markdown(built)
    page = report.render_html(built)

    for expected in (
        "Pod/api-1",
        "high",
        "throttled 83%",
        "log cluster 0",
        "kubectl set resources",
        "latency_p95",
        "+150.0%",
        "events: partial",
        "loki: refused",
        "degraded",
        "2026-12-22T14:00:00Z",
    ):
        assert expected in markdown
        assert expected in page
    assert "CPU throttling on &lt;api&gt;" in page


def test_html_is_self_contained_with_the_perfsage_palette() -> None:
    html = report.render_html(_report())

    assert html.startswith("<!DOCTYPE html>")
    assert "#7c6af7" in html
    assert "http://" not in html and "https://cdn" not in html


def test_write_report_emits_markdown_html_and_json(tmp_path: Path) -> None:
    paths = report.write_report(_report(), tmp_path)

    assert set(paths) == {"markdown", "html", "json"}
    for path in paths.values():
        assert path.is_file() and path.stat().st_size > 0
    payload = json.loads(paths["json"].read_text())
    assert payload["run_id"] == "run-1"
    assert payload["summary"]["overall"]["p99_ms"] > 0


def test_markdown_and_html_render_the_reveal_summary() -> None:
    summary = reveal.RevealReport(
        available=True,
        detail="",
        engine="native",
        verdict="fail",
        slo_pass=False,
        slo_config={"p90_ms": 1000.0, "p99_ms": 500.0, "error_rate_pct": 1.0, "apdex_t": 0.5},
        breached_labels=("GET /<cart>",),
        kpis={
            "samples": 10,
            "duration_s": 14.0,
            "throughput_rps": 12.5,
            "error_rate_pct": 10.0,
            "p50_ms": 215.0,
            "p90_ms": 815.0,
            "p95_ms": 2907.5,
            "p99_ms": 4581.5,
        },
        warmup_seconds=5.0,
        knee={"knee_rps": 120.0, "knee_p90_ms": 340.0},
        analysis_path=Path("/runs/r/report/reveal/analysis.json"),
        report_url="http://reveal.local/reports/rep-9",
    )

    built = _report(reveal=summary)
    markdown = report.render_markdown(built)
    page = report.render_html(built)

    for expected in (
        "Reveal Analysis",
        "FAIL",
        "SLO breached",
        "4581.50",
        "12.50 req/s",
        "10.00%",
        "Warmup: 5.0 s",
        "Knee: 120.00 req/s",
        "analysis.json",
        "http://reveal.local/reports/rep-9",
    ):
        assert expected in markdown
        assert expected in page
    assert "GET /&lt;cart&gt;" in page


def test_an_unavailable_reveal_is_explained() -> None:
    built = _report(reveal=reveal.RevealReport(available=False, detail="install reveal"))

    assert "Unavailable: install reveal" in report.render_markdown(built)
    assert "Unavailable: install reveal" in report.render_html(built)


def _failure(attempted: str) -> IntegrationFailure:
    return IntegrationFailure.from_error(
        errors.AnalysisError(attempted=attempted, failure="boom <x>", values={"exit_code": 1})
    )


def test_failed_integrations_are_flagged_next_to_the_verdict() -> None:
    kubernetes = signalpilot.SignalPilotReport(
        available=False,
        namespace="shop",
        window_start_ms=1,
        window_end_ms=2,
        findings=(),
        detail="",
        failure=_failure("correlate with SignalPilot"),
    )
    summary = reveal.RevealReport(
        available=False, detail="install reveal", upload_error=_failure("upload JTL to Reveal")
    )

    built = _report(kubernetes=kubernetes, reveal=summary)
    markdown = report.render_markdown(built)
    page = report.render_html(built)
    head = markdown.split("## Metrics")[0]

    assert "Integrations FAILED: SignalPilot, Reveal upload" in head
    assert "Integrations FAILED: SignalPilot, Reveal upload" in page.split("<main>")[0]
    assert "FAILED: `correlate with SignalPilot: boom <x> (exit_code=1)`" in markdown
    assert "FAILED: correlate with SignalPilot: boom &lt;x&gt; (exit_code=1)" in page
    assert "Upload FAILED: `upload JTL to Reveal" in markdown and "install reveal" in markdown
    assert [item["integration"] for item in built.to_dict()["integration_failures"]] == [
        "SignalPilot",
        "Reveal upload",
    ]
    assert built.to_dict()["reveal"]["upload_error"]["values"] == {"exit_code": 1}


def test_a_failed_reveal_analysis_is_not_shown_as_not_installed() -> None:
    built = _report(
        reveal=reveal.RevealReport(
            available=False, detail="", failure=_failure("analyse JTL with Reveal")
        )
    )
    markdown = report.render_markdown(built)

    assert "FAILED: `analyse JTL with Reveal" in markdown
    assert "Unavailable" not in markdown


def test_a_degraded_analysis_without_findings_is_reported_as_incomplete() -> None:
    kubernetes = dataclasses.replace(
        _kubernetes_report(),
        findings=(),
        source_coverage=(
            signalpilot.SourceCoverage(source="prometheus", status="failed", detail="503"),
        ),
    )

    built = _report(kubernetes=kubernetes)

    for rendered in (report.render_markdown(built), report.render_html(built)):
        assert "No Kubernetes findings" not in rendered
        assert "Analysis incomplete" in rendered
        assert "Collection errors: loki: refused" in rendered
        assert "Failed sources: prometheus (503)" in rendered


def test_failure_text_cannot_break_out_of_markdown_code() -> None:
    hostile = IntegrationFailure(
        attempted="analyse", failure="a ` b\n# heading [x](http://evil)", values={}
    )
    built = _report(
        reveal=reveal.RevealReport(
            available=False, detail="", failure=hostile, upload_error=hostile
        )
    )

    markdown = report.render_markdown(built)

    quoted = "`analyse: a ' b # heading [x](http://evil)`"
    assert f"- FAILED: {quoted}" in markdown
    assert f"- Upload FAILED: {quoted}" in markdown
    assert "`analyse" not in report.render_html(built)

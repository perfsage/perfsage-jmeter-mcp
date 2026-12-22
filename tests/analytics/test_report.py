from __future__ import annotations

import json
from pathlib import Path

from perfsage_jmeter_mcp.analytics import bottlenecks, jtl, report, signalpilot, slo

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

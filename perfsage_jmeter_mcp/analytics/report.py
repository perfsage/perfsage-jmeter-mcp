from __future__ import annotations

import html
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from perfsage_jmeter_mcp.analytics.bottlenecks import Finding
from perfsage_jmeter_mcp.analytics.failure import IntegrationFailure
from perfsage_jmeter_mcp.analytics.jtl import Metrics, ResultSummary
from perfsage_jmeter_mcp.analytics.reveal import RevealReport
from perfsage_jmeter_mcp.analytics.signalpilot import (
    KubernetesFinding,
    Regression,
    SignalPilotReport,
)
from perfsage_jmeter_mcp.analytics.slo import SLOVerdict
from perfsage_jmeter_mcp.runner.adaptive import DiscoveryOutcome


@dataclass(frozen=True)
class PerformanceReport:
    run_id: str
    summary: ResultSummary
    slo: SLOVerdict | None
    findings: tuple[Finding, ...]
    kubernetes: SignalPilotReport | None
    reveal: RevealReport | None
    discovery: DiscoveryOutcome | None
    verdict: str

    @property
    def integration_failures(self) -> tuple[tuple[str, IntegrationFailure], ...]:
        """Optional integrations that failed; the verdict does not include them."""
        candidates = (
            ("SignalPilot", self.kubernetes.failure if self.kubernetes else None),
            ("Reveal analysis", self.reveal.failure if self.reveal else None),
            ("Reveal upload", self.reveal.upload_error if self.reveal else None),
        )
        return tuple((name, failure) for name, failure in candidates if failure is not None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "summary": self.summary.to_dict(),
            "slo": self.slo.to_dict() if self.slo is not None else None,
            "findings": [finding.to_dict() for finding in self.findings],
            "kubernetes": (
                self.kubernetes.to_dict() if self.kubernetes is not None else None
            ),
            "reveal": self.reveal.to_dict() if self.reveal is not None else None,
            "discovery": (
                self.discovery.to_dict() if self.discovery is not None else None
            ),
            "verdict": self.verdict,
            "integration_failures": [
                {"integration": name, **failure.to_dict()}
                for name, failure in self.integration_failures
            ],
        }


def _compute_verdict(
    summary: ResultSummary,
    slo: SLOVerdict | None,
    findings: tuple[Finding, ...],
) -> str:
    if slo is not None and not slo.passed:
        breached = [result for result in slo.results if not result.passed]
        first_message = breached[0].message if breached else slo.summary
        return f"FAIL: {len(breached)} SLO(s) breached — {first_message}"

    for finding in findings:
        if finding.severity == "critical":
            return f"FAIL: {finding.message}"

    for finding in findings:
        if finding.severity == "high":
            return f"WARN: {finding.message}"

    overall = summary.overall
    return (
        f"PASS: p95 {overall.p95_ms:.2f} ms, p99 {overall.p99_ms:.2f} ms at "
        f"{overall.throughput_rps:.2f} req/s over {overall.count} samples"
    )


def build_report(
    *,
    run_id: str,
    summary: ResultSummary,
    slo: SLOVerdict | None,
    findings: tuple[Finding, ...],
    kubernetes: SignalPilotReport | None,
    reveal: RevealReport | None,
    discovery: DiscoveryOutcome | None,
) -> PerformanceReport:
    return PerformanceReport(
        run_id=run_id,
        summary=summary,
        slo=slo,
        findings=findings,
        kubernetes=kubernetes,
        reveal=reveal,
        discovery=discovery,
        verdict=_compute_verdict(summary, slo, findings),
    )


def _fmt(value: float) -> str:
    return f"{value:.2f}"


def _metrics_row(metrics: Metrics) -> str:
    return (
        f"| {metrics.label} | {metrics.count} | {_fmt(metrics.avg_ms)} | "
        f"{_fmt(metrics.p50_ms)} | {_fmt(metrics.p90_ms)} | {_fmt(metrics.p95_ms)} | "
        f"{_fmt(metrics.p99_ms)} | {_fmt(metrics.error_rate)} | {_fmt(metrics.throughput_rps)} |"
    )


def _recommended_next_step(report: PerformanceReport) -> str:
    if report.slo is not None and not report.slo.passed:
        return (
            "Tighten or investigate failing SLO labels, "
            "then re-run evaluate_slo / compile_report."
        )
    for finding in report.findings:
        if finding.severity in {"critical", "high"}:
            return (
                f"Investigate {finding.severity} finding on {finding.label}, "
                "then re-run analyze_results."
            )
    if report.discovery is not None and report.discovery.recommended is not None:
        return "Apply the recommended workload from discovery and validate with run_test."
    return "Keep this plan as a baseline; re-run after the next code or config change."


def _failures_flag(report: PerformanceReport) -> str | None:
    names = ", ".join(name for name, _ in report.integration_failures)
    if not names:
        return None
    return f"Integrations FAILED: {names} (the verdict does not include them)"


def _no_findings_line(kubernetes: SignalPilotReport) -> str:
    if not kubernetes.degraded:
        return "No Kubernetes findings in the test window."
    failed = ", ".join(
        f"{item.source} ({item.detail})" if item.detail else item.source
        for item in kubernetes.source_coverage
        if item.status == "failed"
    )
    return (
        "Analysis incomplete: SignalPilot was degraded and reported no findings, so "
        "problems cannot be ruled out. "
        f"Collection errors: {'; '.join(kubernetes.collection_errors) or 'none listed'}. "
        f"Failed sources: {failed or 'none listed'}."
    )


def _regression_line(item: Regression) -> str:
    change = "n/a" if item.pct_change is None else f"{item.pct_change:+.1%}"
    z_score = "n/a" if item.z_score is None else _fmt(item.z_score)
    flag = "regression" if item.is_regression else "within noise"
    return (
        f"{item.metric}: {_fmt(item.before_mean)} -> {_fmt(item.after_mean)} "
        f"({change}, z={z_score}, {flag})"
    )


def _kubernetes_context_lines(kubernetes: SignalPilotReport) -> list[str]:
    """Window, regressions and data-quality notes shared by Markdown and HTML."""
    lines: list[str] = []
    if kubernetes.window is not None:
        window = kubernetes.window
        lines.append(
            f"Window {window.start} to {window.end} "
            f"(baseline {window.baseline_start} to {window.baseline_end})"
        )
    if kubernetes.degraded:
        lines.append("Analysis is degraded: some sources failed, so findings may be incomplete")
    lines.extend(f"Regression {_regression_line(item)}" for item in kubernetes.regressions)
    lines.extend(
        f"Source {item.source}: {item.status}" + (f" ({item.detail})" if item.detail else "")
        for item in kubernetes.source_coverage
    )
    lines.extend(f"Collection error: {error}" for error in kubernetes.collection_errors)
    return lines


def _kubernetes_finding_text(finding: KubernetesFinding) -> str:
    text = (
        f"{finding.severity}: {finding.resource}, confidence={finding.confidence}. "
        f"{finding.explanation}"
    )
    if finding.evidence:
        text += f" Evidence: {'; '.join(finding.evidence)}."
    if finding.remediation:
        text += f" Remediation: {'; '.join(finding.remediation)}"
    return text


def _reveal_lines(summary: RevealReport) -> list[str]:
    """Reveal section body shared by Markdown and HTML."""
    lines: list[str] = []
    if summary.failure is not None:
        lines.append(f"FAILED: {summary.failure.describe()}")
    elif not summary.available:
        lines.append(f"Unavailable: {summary.detail}")
    else:
        config = summary.slo_config
        status = "SLO met" if summary.slo_pass else "SLO breached"
        lines.append(
            f"Verdict: {str(summary.verdict).upper()} ({status}; Reveal objectives "
            f"p90<={config['p90_ms']:g} ms, p99<={config['p99_ms']:g} ms, "
            f"errors<={config['error_rate_pct']:g}%, {summary.engine} engine)"
        )
        if summary.breached_labels:
            lines.append(f"Breached labels: {', '.join(summary.breached_labels)}")
        kpis = summary.kpis
        lines.append(
            f"p50/p90/p95/p99: {_fmt(kpis['p50_ms'])} / {_fmt(kpis['p90_ms'])} / "
            f"{_fmt(kpis['p95_ms'])} / {_fmt(kpis['p99_ms'])} ms"
        )
        lines.append(
            f"Error rate: {_fmt(kpis['error_rate_pct'])}%, "
            f"throughput: {_fmt(kpis['throughput_rps'])} req/s, "
            f"samples: {kpis['samples']}"
        )
        if summary.warmup_seconds is not None:
            lines.append(f"Warmup: {summary.warmup_seconds:.1f} s")
        if summary.knee is not None:
            lines.append(
                f"Knee: {_fmt(summary.knee['knee_rps'])} req/s "
                f"at p90 {_fmt(summary.knee['knee_p90_ms'])} ms"
            )
        lines.append(f"Raw analysis: {summary.analysis_path}")
    if summary.upload_error is not None:
        lines.append(f"Upload FAILED: {summary.upload_error.describe()}")
    if summary.report_url is not None:
        lines.append(f"Report: {summary.report_url}")
    return lines


def render_markdown(report: PerformanceReport) -> str:
    lines: list[str] = [
        f"# Performance Report — {report.run_id}",
        "",
        report.verdict,
        "",
    ]
    flag = _failures_flag(report)
    if flag is not None:
        lines.extend([f"**{flag}**", ""])
    lines.extend([
        "## Metrics",
        "",
        "| Label | Samples | Avg (ms) | p50 | p90 | p95 | p99 | Error rate | Throughput (req/s) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        _metrics_row(report.summary.overall),
    ])
    for metrics in report.summary.by_label:
        lines.append(_metrics_row(metrics))

    lines.extend(["", "## Findings", ""])
    if report.findings:
        for finding in report.findings:
            lines.append(
                f"- **{finding.severity}** [{finding.category}] {finding.label}: "
                f"{finding.message} "
                f"(p95={finding.evidence.get('p95_ms')}, p99={finding.evidence.get('p99_ms')})"
            )
    else:
        lines.append("- None")

    lines.extend(["", "## SLO Results", ""])
    if report.slo is None:
        lines.append("- No SLO evaluation was performed.")
    else:
        lines.append(report.slo.summary)
        for result in report.slo.results:
            status = "PASS" if result.passed else "FAIL"
            lines.append(f"- {status}: {result.message}")

    lines.extend(["", "## Kubernetes Findings", ""])
    if report.kubernetes is None:
        lines.append("- No Kubernetes correlation was performed.")
    elif report.kubernetes.failure is not None:
        lines.append(f"- FAILED: {report.kubernetes.failure.describe()}")
    elif not report.kubernetes.available:
        lines.append(f"- Unavailable: {report.kubernetes.detail}")
    else:
        if not report.kubernetes.findings:
            lines.append(f"- {_no_findings_line(report.kubernetes)}")
        for k8s_finding in report.kubernetes.findings:
            lines.append(
                f"- **{k8s_finding.title}** — {_kubernetes_finding_text(k8s_finding)}"
            )
        lines.extend(f"- {line}" for line in _kubernetes_context_lines(report.kubernetes))

    if report.reveal is not None:
        lines.extend(["", "## Reveal Analysis", ""])
        lines.extend(f"- {line}" for line in _reveal_lines(report.reveal))

    if report.discovery is not None:
        lines.extend(
            [
                "",
                "## Discovery",
                "",
                f"- {report.discovery.verdict}",
            ]
        )

    lines.extend(
        [
            "",
            "## Recommended next step",
            "",
            _recommended_next_step(report),
            "",
        ]
    )
    return "\n".join(lines)


def _verdict_class(verdict: str) -> str:
    if verdict.startswith("FAIL"):
        return "fail"
    if verdict.startswith("WARN"):
        return "warn"
    return "pass"


def _html_metrics_rows(summary: ResultSummary) -> str:
    rows: list[str] = []
    for metrics in (summary.overall, *summary.by_label):
        rows.append(
            "<tr>"
            f"<td>{html.escape(metrics.label)}</td>"
            f"<td>{metrics.count}</td>"
            f"<td>{metrics.avg_ms}</td>"
            f"<td>{metrics.p50_ms}</td>"
            f"<td>{metrics.p90_ms}</td>"
            f"<td>{metrics.p95_ms}</td>"
            f"<td>{metrics.p99_ms}</td>"
            f"<td>{metrics.error_rate}</td>"
            f"<td>{metrics.throughput_rps}</td>"
            "</tr>"
        )
    return "\n".join(rows)


def render_html(report: PerformanceReport) -> str:
    verdict_class = _verdict_class(report.verdict)
    finding_items = []
    for finding in report.findings:
        finding_items.append(
            "<li>"
            f"<span class='badge'>{html.escape(finding.severity)}</span> "
            f"{html.escape(finding.label)}: {html.escape(finding.message)} "
            f"(p95={finding.evidence.get('p95_ms')}, p99={finding.evidence.get('p99_ms')})"
            "</li>"
        )
    findings_html = (
        "<ul>\n" + "\n".join(finding_items) + "\n</ul>"
        if finding_items
        else "<p>None</p>"
    )

    if report.slo is None:
        slo_html = "<p>No SLO evaluation was performed.</p>"
    else:
        slo_items = [
            f"<li><span class='badge {'pass' if result.passed else 'fail'}'>"
            f"{'PASS' if result.passed else 'FAIL'}</span> "
            f"{html.escape(result.message)}</li>"
            for result in report.slo.results
        ]
        slo_html = (
            f"<p>{html.escape(report.slo.summary)}</p>\n<ul>\n"
            + "\n".join(slo_items)
            + "\n</ul>"
        )

    if report.kubernetes is None:
        k8s_html = "<p>No Kubernetes correlation was performed.</p>"
    elif report.kubernetes.failure is not None:
        k8s_html = f"<p>FAILED: {html.escape(report.kubernetes.failure.describe())}</p>"
    elif not report.kubernetes.available:
        k8s_html = f"<p>Unavailable: {html.escape(report.kubernetes.detail)}</p>"
    else:
        k8s_items = [
            "<li>"
            f"<strong>{html.escape(finding.title)}</strong> "
            f"{html.escape(_kubernetes_finding_text(finding))}"
            "</li>"
            for finding in report.kubernetes.findings
        ] or [f"<li>{html.escape(_no_findings_line(report.kubernetes))}</li>"]
        k8s_items.extend(
            f"<li>{html.escape(line)}</li>"
            for line in _kubernetes_context_lines(report.kubernetes)
        )
        k8s_html = "<ul>\n" + "\n".join(k8s_items) + "\n</ul>"

    reveal_section = ""
    if report.reveal is not None:
        reveal_items = "\n".join(
            f"<li>{html.escape(line)}</li>" for line in _reveal_lines(report.reveal)
        )
        reveal_section = (
            f"<section>\n    <h2>Reveal Analysis</h2>\n    <ul>\n{reveal_items}\n</ul>\n"
            "  </section>"
        )

    flag = _failures_flag(report)
    failures_banner = (
        "" if flag is None else f'<div class="banner warn">{html.escape(flag)}</div>'
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Performance Report — {html.escape(report.run_id)}</title>
<style>
:root {{
  --primary: #7c6af7;
  --teal: #00d4aa;
  --fail: #ff5c5c;
  --warn: #f0a500;
  --bg: #0f1117;
  --card: #1a1d27;
  --text: #e8eaf0;
}}
body {{
  margin: 0;
  font-family: Georgia, "Times New Roman", serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.5;
}}
header {{
  background: var(--primary);
  padding: 1.5rem 2rem;
}}
header h1 {{
  margin: 0 0 0.75rem;
  font-size: 1.5rem;
}}
.banner {{
  display: inline-block;
  padding: 0.5rem 1rem;
  border-radius: 4px;
  font-weight: bold;
}}
.banner.pass {{ background: var(--teal); color: #0f1117; }}
.banner.fail {{ background: var(--fail); color: #0f1117; }}
.banner.warn {{ background: var(--warn); color: #0f1117; }}
main {{
  padding: 2rem;
  max-width: 960px;
  margin: 0 auto;
}}
section {{
  margin-bottom: 2rem;
}}
h2 {{
  color: var(--teal);
  border-bottom: 1px solid #2a2f3d;
  padding-bottom: 0.25rem;
}}
table {{
  width: 100%;
  border-collapse: collapse;
  background: var(--card);
}}
th {{
  background: #7c6af7;
  color: #fff;
  text-align: left;
  padding: 0.5rem;
}}
td {{
  padding: 0.5rem;
  border-bottom: 1px solid #2a2f3d;
}}
.badge {{
  display: inline-block;
  padding: 0.1rem 0.4rem;
  border-radius: 3px;
  background: #7c6af7;
  color: #fff;
  font-size: 0.85rem;
}}
.badge.pass {{ background: #00d4aa; color: #0f1117; }}
.badge.fail {{ background: #ff5c5c; color: #0f1117; }}
</style>
</head>
<body>
<header>
  <h1>Performance Report — {html.escape(report.run_id)}</h1>
  <div class="banner {verdict_class}">{html.escape(report.verdict)}</div>
  {failures_banner}
</header>
<main>
  <section>
    <h2>Metrics</h2>
    <table>
      <thead>
        <tr>
          <th>Label</th>
          <th>Samples</th>
          <th>Avg (ms)</th>
          <th>p50</th>
          <th>p90</th>
          <th>p95</th>
          <th>p99</th>
          <th>Error rate</th>
          <th>Throughput (req/s)</th>
        </tr>
      </thead>
      <tbody>
{_html_metrics_rows(report.summary)}
      </tbody>
    </table>
  </section>
  <section>
    <h2>Findings</h2>
    {findings_html}
  </section>
  <section>
    <h2>SLO Results</h2>
    {slo_html}
  </section>
  <section>
    <h2>Kubernetes Findings</h2>
    {k8s_html}
  </section>
  {reveal_section}
</main>
</body>
</html>
"""


def write_report(report: PerformanceReport, directory: Path) -> dict[str, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    markdown_path = directory / "report.md"
    html_path = directory / "report.html"
    json_path = directory / "report.json"

    markdown_path.write_text(render_markdown(report), encoding="utf-8")
    html_path.write_text(render_html(report), encoding="utf-8")
    json_path.write_text(
        json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    return {
        "markdown": markdown_path,
        "html": html_path,
        "json": json_path,
    }

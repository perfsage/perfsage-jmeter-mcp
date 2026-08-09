from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path

import pytest

from perfsage_jmeter_mcp import config
from perfsage_jmeter_mcp.analytics import bottlenecks, report
from perfsage_jmeter_mcp.correlator.engine import CorrelationReport
from perfsage_jmeter_mcp.env import provision
from perfsage_jmeter_mcp.generator.jmx import write_jmx
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, Flow
from perfsage_jmeter_mcp.runner import executor, guardrails

pytestmark = pytest.mark.e2e


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


@pytest.fixture()
def local_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/health"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_full_pipeline_produces_a_passing_verdict(local_server: str, tmp_path: Path) -> None:
    paths = config.PerfSagePaths.for_root(Path("/tmp/perfsage-smoke"))
    paths.ensure()
    provisioned = provision.ensure_environment(paths)
    if not provisioned.ready:
        pytest.skip(f"no usable JMeter runtime: {[a.detail for a in provisioned.actions]}")

    flow = Flow(
        name="health",
        source="manual",
        requests=(
            CapturedRequest(
                index=0,
                method="GET",
                url=local_server,
                headers={},
                query={},
                body=None,
                mime_type=None,
                response=None,
                started_at=0.0,
            ),
        ),
    )
    plan = write_jmx(
        flow,
        CorrelationReport(correlations=(), suggestions=(), cookie_managed=()),
        WorkloadProfile.fixed(threads=5, duration_seconds=15),
        path=tmp_path / "plan.jmx",
    )

    result = executor.run_test(
        executor.RunRequest(
            plan=plan,
            run_id="e2e-1",
            workdir=tmp_path,
            guardrails=guardrails.GuardrailConfig(),
            properties={},
            generate_html_report=True,
            timeout_seconds=180,
        ),
        provision=provisioned,
        paths=paths,
    )

    assert result.status == "completed", result.stderr_tail
    assert result.summary is not None
    assert result.summary.overall.count > 0
    assert result.summary.overall.error_rate == 0.0

    built = report.build_report(
        run_id=result.run_id,
        summary=result.summary,
        slo=None,
        findings=bottlenecks.analyze(result.summary),
        kubernetes=None,
        reveal=None,
        discovery=None,
    )

    assert built.verdict.startswith("PASS")
    written = report.write_report(built, tmp_path / "report")
    assert written["html"].is_file()

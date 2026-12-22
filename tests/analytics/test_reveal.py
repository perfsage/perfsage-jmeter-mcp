from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics import reveal, slo
from perfsage_jmeter_mcp.env import detect

# Trimmed from `reveal 2.0.0 analyze sample_results.jtl --json --p99-ms 500`.
ANALYSIS: dict[str, Any] = {
    "config": {"p90_ms": 1000.0, "p99_ms": 500.0, "error_rate_pct": 1.0, "apdex_t": 0.5},
    "window": {
        "start_ms": 1735689600000,
        "warmup_end_ms": 1735689605000,
        "test_end_ms": 1735689614000,
    },
    "overall": {
        "rows": 10,
        "duration_s": 14.0,
        "throughput_rps": 0.7142857142857143,
        "error_rate_pct": 10.0,
        "p50": 215.0,
        "p90": 815.0,
        "p95": 2907.5,
        "p99": 4581.5,
    },
    "labels": [],
    "slo": [
        {"label": "GET /api/cart", "overall_compliant": False},
        {"label": "POST /api/auth/login", "overall_compliant": True},
    ],
    "slo_pass": False,
    "anomalies": {"rt_spikes": [], "error_spikes": [], "knee": None},
    "recommendations": [],
    "verdict": "fail",
}
PAYLOAD = json.dumps(ANALYSIS, indent=2)


@pytest.fixture()
def jtl_file(tmp_path: Path) -> Path:
    path = tmp_path / "run" / "results.jtl"
    path.parent.mkdir()
    path.write_text("timeStamp,elapsed,label\n1,2,a\n")
    return path


@pytest.fixture()
def native(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reveal, "resolve_reveal_bin", lambda: "/opt/bin/reveal")


@pytest.fixture()
def no_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reveal, "resolve_reveal_bin", lambda: None)


class _Runner:
    def __init__(self, code: int = 0, stdout: str = PAYLOAD, stderr: str = "") -> None:
        self.result = (code, stdout, stderr)
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> tuple[int, str, str]:
        self.calls.append(argv)
        return self.result


def test_native_binary_runs_analyze_with_json_and_a_bundle_path(
    jtl_file: Path, tmp_path: Path, native: None
) -> None:
    runner = _Runner()

    reveal.generate(jtl_file, tmp_path / "out", runner=runner)

    assert runner.calls == [
        [
            "/opt/bin/reveal",
            "analyze",
            str(jtl_file),
            "--json",
            "--out",
            str(tmp_path / "out" / "report.rvl"),
        ]
    ]


def test_docker_fallback_mounts_only_the_jtl_read_only(
    jtl_file: Path, tmp_path: Path, no_binary: None
) -> None:
    runner = _Runner()

    report = reveal.generate(jtl_file, tmp_path / "out", runner=runner)

    assert runner.calls == [
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{jtl_file}:/data/results.jtl:ro",
            "aashu3201/reveal:latest",
            "analyze",
            "/data/results.jtl",
            "--json",
            "--out",
            "/tmp/report.rvl",
        ]
    ]
    assert report.engine == "docker"


def test_global_slos_become_reveal_objectives(
    jtl_file: Path, tmp_path: Path, native: None
) -> None:
    definitions = slo.parse_slo_properties(
        "slo.global.p99=500\nslo.global.error_rate=0.02\n"
        "slo.global.p95=250\nslo.label.GET /login.p99=10\n"
    )
    runner = _Runner()

    reveal.generate(jtl_file, tmp_path / "out", runner=runner, slo_definitions=definitions)

    assert runner.calls[0][-4:] == ["--p99-ms", "500.0", "--error-rate-pct", "2.0"]
    assert "--p90-ms" not in runner.calls[0]


@pytest.mark.parametrize("code", [0, 2])
def test_the_analysis_is_summarised_and_saved(
    jtl_file: Path, tmp_path: Path, native: None, code: int
) -> None:
    report = reveal.generate(jtl_file, tmp_path / "out", runner=_Runner(code))

    assert report.available is True
    assert report.engine == "native"
    assert report.verdict == "fail"
    assert report.slo_pass is False
    assert report.slo_config == ANALYSIS["config"]
    assert report.breached_labels == ("GET /api/cart",)
    assert report.kpis == {
        "samples": 10,
        "duration_s": 14.0,
        "throughput_rps": 0.7142857142857143,
        "error_rate_pct": 10.0,
        "p50_ms": 215.0,
        "p90_ms": 815.0,
        "p95_ms": 2907.5,
        "p99_ms": 4581.5,
    }
    assert report.warmup_seconds == 5.0
    assert report.knee is None
    assert report.analysis_path == tmp_path / "out" / "analysis.json"
    assert json.loads(report.analysis_path.read_text()) == ANALYSIS
    assert report.report_url is None
    json.dumps(report.to_dict())


def test_a_knee_is_reported_when_present(jtl_file: Path, tmp_path: Path, native: None) -> None:
    analysis = copy.deepcopy(ANALYSIS)
    analysis["anomalies"]["knee"] = {"knee_rps": 120.0, "knee_p90_ms": 340.0}

    report = reveal.generate(
        jtl_file, tmp_path / "out", runner=_Runner(stdout=json.dumps(analysis))
    )

    assert report.knee == {"knee_rps": 120.0, "knee_p90_ms": 340.0}


@pytest.mark.parametrize(
    ("code", "stderr"), [(1, "error: unknown format"), (2, "error: unexpected argument")]
)
def test_reveal_errors_raise_with_stderr(
    jtl_file: Path, tmp_path: Path, native: None, code: int, stderr: str
) -> None:
    with pytest.raises(errors.AnalysisError) as excinfo:
        reveal.generate(jtl_file, tmp_path / "out", runner=_Runner(code, "", stderr))

    assert stderr in excinfo.value.failure
    assert excinfo.value.values["exit_code"] == code


@pytest.mark.parametrize("code", [124, 127])
def test_a_resolved_binary_that_cannot_complete_raises(
    jtl_file: Path, tmp_path: Path, native: None, code: int
) -> None:
    with pytest.raises(errors.AnalysisError):
        reveal.generate(jtl_file, tmp_path / "out", runner=_Runner(code, "", "nope"))


@pytest.mark.parametrize(
    ("stdout", "field"),
    [
        ("", None),
        ("not json", None),
        ("{}", "analysis.verdict"),
        (json.dumps({**ANALYSIS, "overall": {}}), "analysis.overall.rows"),
        (json.dumps({**ANALYSIS, "slo_pass": "no"}), "analysis.slo_pass"),
    ],
)
def test_unexpected_output_raises(
    jtl_file: Path, tmp_path: Path, native: None, stdout: str, field: str | None
) -> None:
    with pytest.raises(errors.AnalysisError) as excinfo:
        reveal.generate(jtl_file, tmp_path / "out", runner=_Runner(stdout=stdout))

    assert excinfo.value.values.get("field") == field


@pytest.mark.parametrize(
    ("code", "stderr"),
    [
        (127, "No such file or directory: 'docker'"),
        (125, "Unable to find image 'aashu3201/reveal:latest' locally"),
        (125, "docker: Cannot connect to the Docker daemon"),
        (1, "Cannot connect to the Docker daemon at unix:///var/run/docker.sock"),
    ],
)
def test_neither_binary_nor_docker_is_unavailable_with_install_hint(
    jtl_file: Path, tmp_path: Path, no_binary: None, code: int, stderr: str
) -> None:
    report = reveal.generate(jtl_file, tmp_path / "out", runner=_Runner(code, "", stderr))

    assert report.available is False
    assert "https://github.com/perfsage/reveal/releases" in report.detail
    assert "docker pull aashu3201/reveal" in report.detail
    assert stderr in report.detail
    assert report.analysis_path is None


def test_an_analysis_error_inside_docker_still_raises(
    jtl_file: Path, tmp_path: Path, no_binary: None
) -> None:
    with pytest.raises(errors.AnalysisError):
        reveal.generate(
            jtl_file, tmp_path / "out", runner=_Runner(1, "", "error: no rows parsed")
        )


def test_a_missing_jtl_raises_before_docker_can_create_it(
    tmp_path: Path, no_binary: None
) -> None:
    runner = _Runner()

    with pytest.raises(errors.AnalysisError):
        reveal.generate(tmp_path / "absent.jtl", tmp_path / "out", runner=runner)

    assert runner.calls == []


def test_resolve_reveal_bin_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local = tmp_path / "reveal"
    local.write_text("#!/bin/sh\n")
    local.chmod(0o755)
    monkeypatch.setenv("REVEAL_BIN", "/custom/reveal")
    monkeypatch.setattr(reveal.shutil, "which", lambda name: "/on/path/reveal")
    monkeypatch.setattr(reveal, "_candidate_bins", lambda: (local,))

    assert reveal.resolve_reveal_bin() == "/custom/reveal"
    monkeypatch.delenv("REVEAL_BIN")
    assert reveal.resolve_reveal_bin() == "/on/path/reveal"
    monkeypatch.setattr(reveal.shutil, "which", lambda name: None)
    assert reveal.resolve_reveal_bin() == str(local)
    local.unlink()
    assert reveal.resolve_reveal_bin() is None


def test_the_jtl_is_uploaded_when_a_reveal_url_is_given(
    jtl_file: Path, tmp_path: Path, native: None
) -> None:
    seen: list[tuple[str, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.read()))
        return httpx.Response(202, json={"report_id": "rep-9", "job_id": "job-1"})

    report = reveal.generate(
        jtl_file,
        tmp_path / "out",
        runner=_Runner(),
        reveal_url="http://reveal.local:8000/",
        upload_name="run-7",
        transport=httpx.MockTransport(handler),
    )

    url, body = seen[0]
    assert url == "http://reveal.local:8000/api/uploads/upload"
    assert b"run-7" in body and jtl_file.read_bytes() in body
    assert body.index(b'name="name"') < body.index(b'name="file"')
    assert report.report_url == "http://reveal.local:8000/reports/rep-9"


def test_url_credentials_are_not_copied_into_the_report_link(
    jtl_file: Path, tmp_path: Path, native: None
) -> None:
    transport = httpx.MockTransport(lambda r: httpx.Response(202, json={"report_id": "x"}))

    report = reveal.generate(
        jtl_file,
        tmp_path / "out",
        runner=_Runner(),
        reveal_url="https://user:s3cret@reveal.local",
        transport=transport,
    )

    assert report.report_url == "https://reveal.local/reports/x"


def _refuse(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


@pytest.mark.parametrize(
    ("url", "handler"),
    [
        ("http://reveal.local", _refuse),
        ("http://reveal.local", lambda r: httpx.Response(422, json={"detail": "bad file"})),
        ("http://reveal.local", lambda r: httpx.Response(202, text="<html>")),
        ("reveal.local:8000", _refuse),
    ],
)
def test_a_failed_upload_raises(
    jtl_file: Path, tmp_path: Path, native: None, url: str, handler: Any
) -> None:
    with pytest.raises(errors.AnalysisError) as excinfo:
        reveal.generate(
            jtl_file,
            tmp_path / "out",
            runner=_Runner(),
            reveal_url=url,
            transport=httpx.MockTransport(handler),
        )

    assert excinfo.value.attempted == "upload JTL to Reveal"


def test_an_unrunnable_reveal_binary_is_a_structured_error(
    jtl_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REVEAL_BIN", str(tmp_path))

    with pytest.raises(errors.AnalysisError) as excinfo:
        reveal.generate(jtl_file, tmp_path / "out", runner=detect.make_runner())

    assert excinfo.value.failure.startswith("command could not be executed")
    assert excinfo.value.values["binary"] == str(tmp_path)
    assert excinfo.value.values["exit_code"] == 126

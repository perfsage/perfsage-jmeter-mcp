from __future__ import annotations

import copy
import json
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any
from uuid import UUID

import httpx
import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics import reveal, slo
from perfsage_jmeter_mcp.env import detect

# Unedited `reveal analyze sample_results.jtl --json --p99-ms 500` output (Reveal 2.0.0).
FIXTURE = Path(__file__).parents[1] / "fixtures" / "reveal" / "analyze-sample-results.json"
PAYLOAD = FIXTURE.read_text(encoding="utf-8")
ANALYSIS: dict[str, Any] = json.loads(PAYLOAD)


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
    jtl_file: Path, tmp_path: Path, no_binary: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reveal, "uuid4", lambda: UUID(int=1))
    runner = _Runner()

    report = reveal.generate(jtl_file, tmp_path / "out", runner=runner)

    assert runner.calls == [
        [
            "docker",
            "run",
            "--rm",
            "--name",
            f"perfsage-reveal-{UUID(int=1).hex}",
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


@pytest.mark.parametrize(
    "path",
    [
        PureWindowsPath(r"C:\Users\Ana Maria\runs\results.jtl"),
        PurePosixPath("/home/ana/runs/a:b/results.jtl"),
        PurePosixPath("/home/ana/runs/results-10:30.jtl"),
        PureWindowsPath(r"\\server\share\results.jtl"),
    ],
)
def test_docker_mount_carries_drive_letters_and_colons(path: PurePath) -> None:
    argv = reveal.build_docker_argv(path, name="n")

    mount = f"type=bind,source={path},target=/data/{path.name},readonly"
    assert argv[argv.index("--mount") + 1] == mount


@pytest.mark.parametrize(
    "path", ["/runs/a,b/results.jtl", "/runs/results,1.jtl", '/runs/a "b"/results.jtl']
)
def test_docker_volume_carries_commas_quotes_and_spaces(path: str) -> None:
    argv = reveal.build_docker_argv(PurePosixPath(path), name="n")

    assert argv[argv.index("-v") + 1] == f"{path}:/data/{PurePosixPath(path).name}:ro"
    assert "--mount" not in argv


@pytest.mark.parametrize(
    "path",
    [
        PureWindowsPath(r"C:\runs\a,b\results.jtl"),
        PurePosixPath("/runs/results:1,2.jtl"),
        PurePosixPath('/runs/a:"b/results.jtl'),
    ],
)
def test_docker_mount_rejects_commas_and_quotes(path: PurePath) -> None:
    with pytest.raises(errors.AnalysisError) as excinfo:
        reveal.build_docker_argv(path, name="n")

    assert excinfo.value.values["jtl"] == str(path)


@pytest.mark.parametrize("cleanup", [(0, "", ""), (1, "", "No such container")])
def test_a_docker_timeout_removes_the_container(
    jtl_file: Path, tmp_path: Path, no_binary: None, cleanup: tuple[int, str, str]
) -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str]) -> tuple[int, str, str]:
        calls.append(argv)
        return (124, "", "timed out after 300 seconds") if argv[1] == "run" else cleanup

    with pytest.raises(errors.AnalysisError) as excinfo:
        reveal.generate(jtl_file, tmp_path / "out", runner=runner)

    name = calls[0][calls[0].index("--name") + 1]
    assert calls[1] == ["docker", "rm", "-f", name]
    assert excinfo.value.values["container"] == name
    assert excinfo.value.values["container_removed"] is (cleanup[0] == 0)


@pytest.mark.parametrize("missing", ["p90_ms", "p99_ms", "error_rate_pct"])
def test_a_config_without_an_objective_raises(
    jtl_file: Path, tmp_path: Path, native: None, missing: str
) -> None:
    analysis = copy.deepcopy(ANALYSIS)
    del analysis["config"][missing]

    with pytest.raises(errors.AnalysisError) as excinfo:
        reveal.generate(jtl_file, tmp_path / "out", runner=_Runner(stdout=json.dumps(analysis)))

    assert excinfo.value.values["field"] == f"analysis.config.{missing}"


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
    assert report.breached_labels == ("GET /api/cart", "GET /login")
    assert report.kpis == {
        "samples": 10,
        "duration_s": 14.0,
        "throughput_rps": 0.7142857142857143,
        "error_rate_pct": 10.0,
        "p50_ms": 215.0,
        "p90_ms": pytest.approx(815.0),
        "p95_ms": pytest.approx(2907.5),
        "p99_ms": pytest.approx(4581.5),
    }
    assert report.warmup_seconds == 0.0
    assert report.knee is None
    assert report.analysis_path == tmp_path / "out" / "analysis.json"
    assert json.loads(report.analysis_path.read_text()) == ANALYSIS
    assert report.report_url is None
    json.dumps(report.to_dict())


def test_warmup_is_measured_from_the_first_sample(
    jtl_file: Path, tmp_path: Path, native: None
) -> None:
    analysis = copy.deepcopy(ANALYSIS)
    analysis["window"]["warmup_end_ms"] = analysis["window"]["start_ms"] + 5000

    report = reveal.generate(
        jtl_file, tmp_path / "out", runner=_Runner(stdout=json.dumps(analysis))
    )

    assert report.warmup_seconds == 5.0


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


def _accept(seen: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        request.read()
        seen.append(request)
        return httpx.Response(202, json={"report_id": "rep-9", "job_id": "job-1"})

    return httpx.MockTransport(handler)


def test_the_jtl_is_uploaded_to_the_reveal_server(jtl_file: Path) -> None:
    seen: list[httpx.Request] = []

    url = reveal.upload(
        jtl_file, "http://reveal.local:8000/", name="run-7", transport=_accept(seen)
    )

    body = seen[0].content
    assert str(seen[0].url) == "http://reveal.local:8000/api/uploads/upload"
    assert b"run-7" in body and jtl_file.read_bytes() in body
    assert body.index(b'name="name"') < body.index(b'name="file"')
    assert "authorization" not in seen[0].headers
    assert url == "http://reveal.local:8000/reports/rep-9"


def test_url_credentials_are_not_copied_into_the_report_link(jtl_file: Path) -> None:
    url = reveal.upload(
        jtl_file, "https://user:s3cret@reveal.local", name="r", transport=_accept([])
    )

    assert url == "https://reveal.local/reports/rep-9"


TOKEN = "rvl_ab12_" + "f" * 64


def test_the_token_is_sent_as_a_bearer_header(jtl_file: Path) -> None:
    seen: list[httpx.Request] = []

    url = reveal.upload(
        jtl_file, "http://reveal.local", name="r", token=TOKEN, transport=_accept(seen)
    )

    assert seen[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in url


def test_resolve_reveal_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REVEAL_TOKEN", raising=False)
    assert reveal.resolve_reveal_token() is None
    monkeypatch.setenv("REVEAL_TOKEN", f" {TOKEN}\n")
    assert reveal.resolve_reveal_token() == TOKEN


def _upload_error(jtl_file: Path, url: str, handler: Any, **kwargs: Any) -> errors.AnalysisError:
    with pytest.raises(errors.AnalysisError) as excinfo:
        reveal.upload(
            jtl_file, url, name="r", transport=httpx.MockTransport(handler), **kwargs
        )
    assert excinfo.value.attempted == "upload JTL to Reveal"
    return excinfo.value


@pytest.mark.parametrize("status", [401, 403])
def test_auth_rejections_say_what_is_wrong_with_the_token(jtl_file: Path, status: int) -> None:
    error = _upload_error(
        jtl_file,
        "http://reveal.local",
        lambda r: httpx.Response(status, json={"detail": f"bad {TOKEN}"}),
        token=TOKEN,
    )

    assert "token missing or lacks ingest scope" in error.failure
    assert error.values["status"] == status
    assert TOKEN not in str(error) + repr(error.values)


@pytest.mark.parametrize("padding", [0, 170])
def test_an_echoed_token_is_redacted_before_truncation(jtl_file: Path, padding: int) -> None:
    error = _upload_error(
        jtl_file,
        "http://reveal.local",
        lambda r: httpx.Response(500, text="x" * padding + r.headers["authorization"]),
        token=TOKEN,
    )

    assert "rvl_" not in str(error) + repr(error.values)


@pytest.mark.parametrize(
    ("url", "token"),
    [
        ("http://reveal.local", "rvl_a\r\nb"),
        ("http://reveal.local", "rvl_é"),
        ("http://user:pw@reveal.local", TOKEN),
    ],
)
def test_an_unusable_token_raises_without_echoing_it(
    jtl_file: Path, url: str, token: str
) -> None:
    error = _upload_error(jtl_file, url, _refuse, token=token)

    assert "REVEAL_TOKEN" in error.failure
    assert token not in str(error) + repr(error.values)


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
def test_a_failed_upload_raises(jtl_file: Path, url: str, handler: Any) -> None:
    _upload_error(jtl_file, url, handler)


def test_an_unrunnable_reveal_binary_is_a_structured_error(
    jtl_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REVEAL_BIN", str(tmp_path))

    with pytest.raises(errors.AnalysisError) as excinfo:
        reveal.generate(jtl_file, tmp_path / "out", runner=detect.make_runner())

    assert excinfo.value.failure.startswith("command could not be executed")
    assert excinfo.value.values["binary"] == str(tmp_path)
    assert excinfo.value.values["exit_code"] == 126


def test_reveal_stderr_is_reported_once_sanitised(
    jtl_file: Path, tmp_path: Path, native: None
) -> None:
    stderr = "\x1b[31mmarker password=s3cr3tvalue\x1b[0m " + "x" * 10_000

    with pytest.raises(errors.AnalysisError) as excinfo:
        reveal.generate(jtl_file, tmp_path / "out", runner=_Runner(1, "", stderr))

    message = str(excinfo.value)
    assert message.count("marker") == 1
    assert "s3cr3tvalue" not in message and "\x1b" not in message
    assert len(message) < 2_300
    assert "stderr" not in excinfo.value.values


def test_an_unavailable_detail_is_sanitised(
    jtl_file: Path, tmp_path: Path, no_binary: None
) -> None:
    runner = _Runner(125, "", "pull failed\nhttps://u:s3cr3tvalue@registry.local denied")

    detail = reveal.generate(jtl_file, tmp_path / "out", runner=runner).detail

    assert "s3cr3tvalue" not in detail and "\n" not in detail


@pytest.mark.parametrize("blocked", ["out", "out/analysis.json"])
def test_an_unwritable_output_path_is_a_structured_error(
    jtl_file: Path, tmp_path: Path, native: None, blocked: str
) -> None:
    target = tmp_path / blocked
    if blocked == "out":
        target.write_text("a file where the directory goes")
    else:
        target.mkdir(parents=True)

    with pytest.raises(errors.AnalysisError) as excinfo:
        reveal.generate(jtl_file, tmp_path / "out", runner=_Runner())

    assert excinfo.value.values["path"] == str(target)


def test_non_numeric_extra_config_keys_are_ignored(
    jtl_file: Path, tmp_path: Path, native: None
) -> None:
    analysis = copy.deepcopy(ANALYSIS)
    analysis["config"].update(percentile_method="hdr", strict=True)

    report = reveal.generate(
        jtl_file, tmp_path / "out", runner=_Runner(stdout=json.dumps(analysis))
    )

    assert report.slo_config == ANALYSIS["config"]


def test_a_non_numeric_objective_raises(jtl_file: Path, tmp_path: Path, native: None) -> None:
    analysis = copy.deepcopy(ANALYSIS)
    analysis["config"]["p99_ms"] = "500"

    with pytest.raises(errors.AnalysisError) as excinfo:
        reveal.generate(jtl_file, tmp_path / "out", runner=_Runner(stdout=json.dumps(analysis)))

    assert excinfo.value.values["field"] == "analysis.config.p99_ms"

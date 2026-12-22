from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics import signalpilot

START_MS = 1_798_000_000_000
END_MS = 1_798_001_800_000

# Copied from perfsage-spec/examples/signalpilot-analysis/valid.
FIXTURES = Path(__file__).parents[1] / "fixtures" / "signalpilot-analysis"
ENVELOPE: dict[str, Any] = json.loads((FIXTURES / "full.json").read_text(encoding="utf-8"))
PAYLOAD = json.dumps(ENVELOPE)


def _correlate(
    code: int, stdout: str = "", stderr: str = "", **kwargs: Any
) -> signalpilot.SignalPilotReport:
    def runner(argv: list[str]) -> tuple[int, str, str]:
        return code, stdout, stderr

    return signalpilot.correlate("shop", START_MS, END_MS, runner=runner, **kwargs)


def _mutated(mutate: Any) -> str:
    envelope = copy.deepcopy(ENVELOPE)
    mutate(envelope)
    return json.dumps(envelope)


def test_argv_follows_the_1_1_window_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(signalpilot, "resolve_signalpilot_bin", lambda: "signalpilot")

    argv = signalpilot.build_argv(
        "shop", 1735689600000, 1735689660000, deployment="api", run_id="run-7"
    )

    assert argv == [
        "signalpilot",
        "analyze",
        "shop",
        "--window",
        "2025-01-01T00:00:00Z..2025-01-01T00:01:00Z",
        "--format",
        "json",
        "--deployment",
        "api",
        "--run-id",
        "run-7",
    ]


def test_optional_flags_are_omitted_when_not_given() -> None:
    argv = signalpilot.build_argv("shop", START_MS, END_MS)

    assert argv[-2:] == ["--format", "json"]


@pytest.mark.parametrize(("start_ms", "end_ms"), [(0, 0), (0, 1000), (2000, 1000)])
def test_a_missing_or_inverted_window_raises(start_ms: int, end_ms: int) -> None:
    def runner(argv: list[str]) -> tuple[int, str, str]:
        raise AssertionError("signalpilot must not run without a window")

    with pytest.raises(errors.AnalysisError) as excinfo:
        signalpilot.correlate("shop", start_ms, end_ms, runner=runner)

    assert excinfo.value.values == {"window_start_ms": start_ms, "window_end_ms": end_ms}


@pytest.mark.parametrize("namespace", ["", "--help"])
def test_a_namespace_that_would_parse_as_an_option_raises(namespace: str) -> None:
    with pytest.raises(errors.AnalysisError):
        signalpilot.build_argv(namespace, START_MS, END_MS)


def test_kube_context_travels_in_the_environment() -> None:
    utf8 = {"PYTHONIOENCODING": "utf-8"}

    assert signalpilot.build_env("staging") == {**utf8, "SIGNALPILOT_KUBE_CONTEXT": "staging"}
    assert signalpilot.build_env(None) == utf8


@pytest.mark.parametrize("name", ["full", "minimal", "unknown-keys"])
def test_every_valid_contract_fixture_parses(name: str) -> None:
    payload = (FIXTURES / f"{name}.json").read_text(encoding="utf-8")
    document = json.loads(payload)

    report = _correlate(0, payload)

    assert report.available is True
    assert report.schema == document["schema"]
    assert len(report.findings) == len(document["analysis"]["findings"])
    assert len(report.source_coverage) == len(document["analysis"]["source_coverage"])
    json.dumps(report.to_dict())


def test_the_envelope_is_mapped_into_the_report() -> None:
    report = _correlate(0, PAYLOAD, "Collecting signals...\n")

    assert report.signalpilot_version == "1.1.0"
    assert report.run_id == "01JFQZ8M2N4R6T8V0X2Z4B6D8F"
    assert report.degraded is True
    assert report.collection_errors == ("logs: pod checkout-7d9f8-abcde no longer exists",)
    assert report.window is not None
    assert report.window.start == "2026-12-22T14:00:00Z"
    assert report.window.step_s == 15
    assert [(item.source, item.status) for item in report.source_coverage] == [
        ("prometheus", "ok"),
        ("events", "partial"),
        ("kube_api", "skipped"),
        ("logs", "failed"),
    ]
    assert report.regressions[0].metric == "cpu_throttled"
    assert report.regressions[0].pct_change == pytest.approx(13.0)

    finding = report.findings[0]
    assert finding.severity == "high"
    assert finding.resource == "Deployment/checkout"
    assert finding.container == "app"
    assert finding.confidence == pytest.approx(0.86)
    assert finding.rule_id == "cpu_throttled"
    signal, log_cluster, git_change = finding.evidence
    assert "cpu_throttled" in signal and "62% of CFS periods throttled" in signal
    assert "request timed out" in log_cluster and "0 -> 118" in log_cluster
    assert "(new)" in log_cluster
    assert "1a2b3c4..9f1c2d3" in git_change and "Lower the CPU limit" in git_change
    assert "deploy/checkout.yaml" in git_change
    assert finding.remediation == (
        "Restore the CPU limit to 2 cores: kubectl -n shop set resources deploy/checkout "
        "--limits=cpu=2 (expected: Throttling below 5%)",
    )


def test_optional_contract_properties_may_be_absent() -> None:
    def mutate(envelope: dict[str, Any]) -> None:
        analysis = envelope["analysis"]
        del analysis["source_coverage"][0]["detail"]
        git_change = analysis["findings"][0]["evidence"][2]
        del git_change["suspect_commits"], git_change["suspect_files"]

    report = _correlate(0, _mutated(mutate))

    assert report.source_coverage[0].detail == ""
    assert report.findings[0].evidence[2] == "git example/checkout 1a2b3c4..9f1c2d3"


def test_nullable_contract_fields_are_accepted() -> None:
    def mutate(envelope: dict[str, Any]) -> None:
        analysis = envelope["analysis"]
        analysis["window"] = None
        analysis["run_id"] = None
        analysis["regressions"][0]["z_score"] = None
        finding = analysis["findings"][0]
        finding["rule_id"] = None
        finding["target"]["container"] = None
        finding["evidence"][0]["value"] = None
        finding["evidence"][2]["from_sha"] = None

    report = _correlate(0, _mutated(mutate))

    assert report.window is None
    assert report.regressions[0].z_score is None
    assert report.findings[0].container is None


def test_a_later_1_x_schema_is_accepted() -> None:
    payload = _mutated(lambda e: e.update(schema="perfsage.signalpilot.analysis/1.3"))

    assert _correlate(0, payload).schema == "perfsage.signalpilot.analysis/1.3"


@pytest.mark.parametrize("schema", ["perfsage.signalpilot.analysis/2.0", "other/1.0", None])
def test_other_schemas_are_rejected(schema: str | None) -> None:
    payload = _mutated(lambda e: e.update(schema=schema))

    with pytest.raises(errors.AnalysisError) as excinfo:
        _correlate(0, payload)

    assert excinfo.value.values["schema"] == repr(schema)


@pytest.mark.parametrize(
    ("mutate", "field"),
    [
        (lambda a: a.pop("findings"), "analysis.findings"),
        (lambda a: a.update(findings={}), "analysis.findings"),
        (lambda a: a.update(findings=["x"]), "analysis.findings[0]"),
        (lambda a: a["findings"][0].pop("title"), "analysis.findings[0].title"),
        (lambda a: a["findings"][0].update(severity="urgent"), "analysis.findings[0].severity"),
        (lambda a: a["findings"][0].update(confidence="0.9"), "analysis.findings[0].confidence"),
        (lambda a: a["findings"][0].update(confidence=7), "analysis.findings[0].confidence"),
        (
            lambda a: a["findings"][0].update(evidence="cpu high"),
            "analysis.findings[0].evidence",
        ),
        (
            lambda a: a["findings"][0]["evidence"][0].update(type="trace"),
            "analysis.findings[0].evidence[0].type",
        ),
        (lambda a: a["findings"][0].pop("fixes"), "analysis.findings[0].fixes"),
        (lambda a: a["regressions"][0].pop("metric"), "analysis.regressions[0].metric"),
        (
            lambda a: a["source_coverage"][0].update(status="fine"),
            "analysis.source_coverage[0].status",
        ),
        (lambda a: a.update(degraded="no"), "analysis.degraded"),
        (lambda a: a.update(collection_errors=[1]), "analysis.collection_errors[0]"),
    ],
)
def test_shape_mismatches_raise_and_name_the_field(mutate: Any, field: str) -> None:
    payload = _mutated(lambda envelope: mutate(envelope["analysis"]))

    with pytest.raises(errors.AnalysisError) as excinfo:
        _correlate(0, payload)

    assert excinfo.value.values["field"] == field
    assert "got" in excinfo.value.values


@pytest.mark.parametrize("stdout", ["", "not json", "Analysing...\n{}", "[]", "{}"])
def test_unusable_stdout_raises_instead_of_returning_nothing(stdout: str) -> None:
    with pytest.raises(errors.AnalysisError):
        _correlate(0, stdout)


def test_analysis_failure_reports_the_stderr_reason() -> None:
    with pytest.raises(errors.AnalysisError) as excinfo:
        _correlate(1, stderr="none was reachable at SIGNALPILOT_PROMETHEUS_URL\n")

    assert "SIGNALPILOT_PROMETHEUS_URL" in excinfo.value.failure
    assert excinfo.value.values["exit_code"] == 1


def test_signalpilot_1_0_is_told_to_upgrade() -> None:
    stderr = (
        "Usage: signalpilot analyze [OPTIONS] NAMESPACE\n"
        "╭─ Error ───╮\n│ \x1b[1mNo such option: --window\x1b[0m │\n╰───╯\n"
    )

    with pytest.raises(errors.AnalysisError) as excinfo:
        _correlate(2, stderr=stderr)

    assert excinfo.value.failure == (
        "SignalPilot >= 1.1 required, upgrade with pipx install 'perfsage-signalpilot>=1.1' "
        "or brew install perfsage/tap/signalpilot"
    )


def test_other_usage_errors_keep_their_reason() -> None:
    with pytest.raises(errors.AnalysisError) as excinfo:
        _correlate(2, stderr="Invalid value for '--window': end is in the future")

    assert "end is in the future" in excinfo.value.failure
    assert "upgrade" not in excinfo.value.failure


def test_a_timeout_is_an_error_not_a_missing_install() -> None:
    with pytest.raises(errors.AnalysisError):
        _correlate(124, stderr="timed out after 120 seconds")


def test_resolve_signalpilot_bin_honors_env_and_local_bin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom = tmp_path / "custom-sp"
    custom.write_text("#!/bin/sh\n")
    custom.chmod(0o755)
    monkeypatch.setenv("SIGNALPILOT_BIN", str(custom))

    assert signalpilot.resolve_signalpilot_bin() == str(custom)

    monkeypatch.delenv("SIGNALPILOT_BIN")
    local = tmp_path / ".local" / "bin" / "signalpilot"
    local.parent.mkdir(parents=True)
    local.write_text("#!/bin/sh\n")
    local.chmod(0o755)
    monkeypatch.setattr(signalpilot.shutil, "which", lambda name: None)
    monkeypatch.setattr(signalpilot, "_candidate_bins", lambda: (local,))

    assert signalpilot.resolve_signalpilot_bin() == str(local)
    assert signalpilot.build_argv("shop", START_MS, END_MS)[0] == str(local)


def test_missing_signalpilot_degrades_gracefully_with_a_pointer_to_the_repo() -> None:
    report = _correlate(127, stderr="command not found")

    assert report.available is False
    assert "github.com/perfsage/signalpilot" in report.detail
    assert report.findings == ()


def test_non_finite_statistics_become_null() -> None:
    payload = _mutated(lambda e: e["analysis"]["regressions"][0].update(z_score=float("inf")))

    assert "Infinity" in payload
    assert _correlate(0, payload).regressions[0].z_score is None


def test_an_unrunnable_binary_is_a_structured_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIGNALPILOT_BIN", "/opt/broken/signalpilot")

    with pytest.raises(errors.AnalysisError) as excinfo:
        _correlate(126, stderr="[Errno 13] Permission denied")

    assert "Permission denied" in excinfo.value.failure
    assert excinfo.value.values["binary"] == "/opt/broken/signalpilot"
    assert excinfo.value.values["exit_code"] == 126


@pytest.mark.parametrize("code", [1, 2, 126])
def test_stderr_is_reported_once_sanitised(code: int) -> None:
    stderr = "\x1b[31mmarker token=s3cr3tvalue\x1b[0m " + "x" * 10_000

    with pytest.raises(errors.AnalysisError) as excinfo:
        _correlate(code, stderr=stderr)

    message = str(excinfo.value)
    assert message.count("marker") == 1
    assert "s3cr3tvalue" not in message and "\x1b" not in message
    assert len(message) < 2_300
    assert "stderr" not in excinfo.value.values


def test_a_degraded_result_without_findings_says_it_is_incomplete() -> None:
    payload = _mutated(lambda e: e["analysis"].update(findings=[]))

    detail = _correlate(0, payload).detail

    assert detail.startswith("Analysis incomplete")
    assert "logs: pod checkout-7d9f8-abcde no longer exists" in detail
    assert "Failed sources: logs" in detail


def test_a_healthy_result_without_findings_has_no_detail() -> None:
    payload = (FIXTURES / "minimal.json").read_text(encoding="utf-8")

    assert _correlate(0, payload).detail == ""

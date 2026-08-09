from __future__ import annotations

import json

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics import signalpilot

PAYLOAD = json.dumps(
    {
        "findings": [
            {
                "title": "CPU throttling on checkout-api",
                "confidence": 0.92,
                "resource": "deployment/checkout-api",
                "evidence": "container_cpu_cfs_throttled_seconds_total rose 8x during the window",
                "remediation": "kubectl set resources deployment/checkout-api --limits=cpu=2",
            }
        ]
    }
)


def test_argv_includes_the_namespace_and_iso_window() -> None:
    argv = signalpilot.build_argv("shop", 1735689600000, 1735689660000)

    assert argv[0] == "signalpilot"
    assert "--namespace" in argv and "shop" in argv
    assert any(part.startswith("2025-01-01T") for part in argv)


def test_argv_includes_the_kube_context_when_given() -> None:
    argv = signalpilot.build_argv("shop", 0, 1000, context="staging")

    assert "--context" in argv and "staging" in argv


def test_findings_are_parsed_with_confidence_and_remediation() -> None:
    findings = signalpilot.parse_signalpilot_json(PAYLOAD)

    assert len(findings) == 1
    assert findings[0].confidence == pytest.approx(0.92)
    assert findings[0].remediation.startswith("kubectl")


def test_payload_without_findings_is_an_empty_result() -> None:
    assert signalpilot.parse_signalpilot_json('{"status": "ok"}') == ()


def test_non_json_payload_raises() -> None:
    with pytest.raises(errors.AnalysisError):
        signalpilot.parse_signalpilot_json("not json")


def test_missing_signalpilot_degrades_gracefully_with_a_pointer_to_the_repo() -> None:
    def runner(argv: list[str]) -> tuple[int, str, str]:
        return 127, "", "command not found"

    report = signalpilot.correlate("shop", 0, 1000, runner=runner)

    assert report.available is False
    assert "github.com/perfsage/signalpilot" in report.detail


def test_successful_correlation_returns_findings() -> None:
    def runner(argv: list[str]) -> tuple[int, str, str]:
        return 0, PAYLOAD, ""

    report = signalpilot.correlate("shop", 0, 1000, runner=runner)

    assert report.available is True
    assert report.findings[0].resource == "deployment/checkout-api"


def test_signalpilot_failure_raises_with_stderr() -> None:
    def runner(argv: list[str]) -> tuple[int, str, str]:
        return 2, "", "no kube context"

    with pytest.raises(errors.AnalysisError) as excinfo:
        signalpilot.correlate("shop", 0, 1000, runner=runner)

    assert "no kube context" in str(excinfo.value)

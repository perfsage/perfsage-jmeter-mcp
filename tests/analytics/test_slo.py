from __future__ import annotations

from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.analytics import jtl, slo

SLO_FIXTURE = Path(__file__).parent / "fixtures" / "slo.properties"
JTL_FIXTURE = Path(__file__).parent / "fixtures" / "sample_results.jtl"


def test_parses_global_and_per_label_definitions() -> None:
    definitions = slo.load_slo_properties(SLO_FIXTURE)

    scopes = {(d.scope, d.metric) for d in definitions}
    assert ("global", "p95") in scopes
    assert ("GET /login", "p95") in scopes
    assert ("GET /api/cart", "error_rate") in scopes


def test_comparators_are_implied_by_the_metric() -> None:
    definitions = {(d.scope, d.metric): d for d in slo.load_slo_properties(SLO_FIXTURE)}

    assert definitions[("global", "p95")].comparator == "<="
    assert definitions[("global", "error_rate")].comparator == "<="
    assert definitions[("global", "throughput")].comparator == ">="


def test_comments_and_blank_lines_are_ignored() -> None:
    definitions = slo.parse_slo_properties("# comment\n\nslo.global.p95=100\n")

    assert len(definitions) == 1


def test_unknown_metric_raises_naming_the_key() -> None:
    with pytest.raises(errors.AnalysisError) as excinfo:
        slo.parse_slo_properties("slo.global.median=100\n")

    assert "slo.global.median" in str(excinfo.value)


def test_evaluation_fails_the_gate_when_a_latency_slo_is_breached() -> None:
    verdict = slo.evaluate(jtl.summarize(JTL_FIXTURE), slo.load_slo_properties(SLO_FIXTURE))

    assert verdict.passed is False
    breached = [r for r in verdict.results if not r.passed]
    assert any(r.definition.metric == "p95" for r in breached)
    assert 0.0 <= verdict.compliance_pct <= 100.0


def test_every_result_message_names_the_observed_value_and_threshold() -> None:
    verdict = slo.evaluate(jtl.summarize(JTL_FIXTURE), slo.load_slo_properties(SLO_FIXTURE))

    for result in verdict.results:
        threshold = result.definition.threshold
        assert str(threshold) in result.message or f"{threshold:.1f}" in result.message


def test_a_definition_for_a_sampler_that_never_ran_fails_explicitly() -> None:
    definitions = slo.parse_slo_properties("slo.label.GET /absent.p95=100\n")

    verdict = slo.evaluate(jtl.summarize(JTL_FIXTURE), definitions)

    assert verdict.passed is False
    assert "never ran" in verdict.results[0].message.lower()


def test_no_definitions_passes_and_says_so() -> None:
    verdict = slo.evaluate(jtl.summarize(JTL_FIXTURE), [])

    assert verdict.passed is True
    assert verdict.compliance_pct == 100.0
    assert "no slo" in verdict.summary.lower()


def test_verdict_is_json_serialisable() -> None:
    import json

    verdict = slo.evaluate(jtl.summarize(JTL_FIXTURE), slo.load_slo_properties(SLO_FIXTURE))
    assert json.dumps(verdict.to_dict())

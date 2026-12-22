from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.correlator import engine
from perfsage_jmeter_mcp.correlator.engine import Extractor
from perfsage_jmeter_mcp.generator import elements
from perfsage_jmeter_mcp.generator.jmx import _extractor_element, build_jmx, write_jmx
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile
from perfsage_jmeter_mcp.recorder import har
from perfsage_jmeter_mcp.recorder.models import CapturedRequest

FIXTURE = Path(__file__).parents[1] / "recorder" / "fixtures" / "login_flow.har"


def _document() -> ET.Element:
    flow = har.load_har(FIXTURE)
    report = engine.correlate(flow)
    xml = build_jmx(
        engine.apply(flow, report),
        report,
        WorkloadProfile.fixed(threads=10, duration_seconds=60),
    )
    return ET.fromstring(xml)


def test_empty_flow_raises_script_generation_error() -> None:
    from perfsage_jmeter_mcp.recorder.models import Flow

    empty = Flow(name="empty", source="har", requests=())
    report = engine.correlate(empty)

    with pytest.raises(errors.ScriptGenerationError) as excinfo:
        build_jmx(empty, report, WorkloadProfile.fixed(threads=1, duration_seconds=10))

    assert "empty" in str(excinfo.value).lower() or "0" in str(excinfo.value)


def test_response_assertion_defaults_to_2xx_not_recorded_5xx() -> None:
    from perfsage_jmeter_mcp.recorder.models import (
        CapturedRequest,
        CapturedResponse,
        Flow,
    )

    flow = Flow(
        name="err",
        source="har",
        requests=(
            CapturedRequest(
                index=0,
                method="GET",
                url="https://example.test/error",
                headers={},
                query={},
                body=None,
                mime_type=None,
                response=CapturedResponse(
                    status=500, headers={}, body="err", mime_type="text/plain"
                ),
                started_at=0.0,
            ),
        ),
    )
    report = engine.correlate(flow)
    root = ET.fromstring(
        build_jmx(flow, report, WorkloadProfile.fixed(threads=1, duration_seconds=5))
    )
    assertion_strings = [
        el.text
        for el in root.findall(".//ResponseAssertion/collectionProp/stringProp")
    ]

    assert "500" not in assertion_strings
    assert any(text is not None and text.startswith("2") for text in assertion_strings) or any(
        text == "200" for text in assertion_strings
    )


def test_document_declares_the_pinned_jmeter_version() -> None:
    flow = har.load_har(FIXTURE)
    xml = build_jmx(
        flow,
        engine.correlate(flow),
        WorkloadProfile.fixed(threads=1, duration_seconds=10),
    )

    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert 'jmeter="5.6.3"' in xml


def test_document_is_well_formed_xml_with_a_test_plan_and_thread_group() -> None:
    root = _document()

    assert root.tag == "jmeterTestPlan"
    assert root.find("./hashTree/TestPlan") is not None
    assert root.find("./hashTree/hashTree/ThreadGroup") is not None


def test_thread_group_carries_the_workload_profile() -> None:
    root = _document()
    group = root.find("./hashTree/hashTree/ThreadGroup")

    assert group is not None
    num_threads = group.find("./stringProp[@name='ThreadGroup.num_threads']")
    duration = group.find("./stringProp[@name='ThreadGroup.duration']")
    assert num_threads is not None and num_threads.text == "${__P(perfsage.threads,10)}"
    assert duration is not None and duration.text == "${__P(perfsage.duration,60)}"


def test_every_application_request_becomes_a_sampler() -> None:
    root = _document()
    samplers = root.findall(".//HTTPSamplerProxy")

    paths = [s.find("./stringProp[@name='HTTPSampler.path']") for s in samplers]
    values = [p.text for p in paths if p is not None]
    assert len(samplers) == 4
    assert "/login" in values
    assert any(value is not None and "${cart_id}" in value for value in values)


def test_correlated_extractors_are_attached_under_their_source_sampler() -> None:
    root = _document()
    json_extractors = root.findall(".//JSONPostProcessor")
    regex_extractors = root.findall(".//RegexExtractor")

    json_names = {
        e.find("./stringProp[@name='JSONPostProcessor.referenceNames']").text  # type: ignore[union-attr]
        for e in json_extractors
    }
    assert {"token", "session_id", "cart_id"} <= json_names
    assert len(regex_extractors) >= 1


def test_cookie_manager_is_present_when_the_flow_sets_cookies() -> None:
    root = _document()

    assert root.find(".//CookieManager") is not None


def test_response_assertions_are_added_by_default() -> None:
    root = _document()

    assert len(root.findall(".//ResponseAssertion")) == 4


def test_stress_strategy_emits_a_stepping_thread_group() -> None:
    flow = har.load_har(FIXTURE)
    report = engine.correlate(flow)
    xml = build_jmx(
        flow,
        report,
        WorkloadProfile.stress(threads=200, ramp_up_seconds=10, duration_seconds=600),
    )

    assert "SteppingThreadGroup" in xml


def test_burst_strategy_emits_an_ultimate_thread_group() -> None:
    flow = har.load_har(FIXTURE)
    report = engine.correlate(flow)
    xml = build_jmx(
        flow,
        report,
        WorkloadProfile.burst(
            threads=20,
            duration_seconds=1200,
            burst_threads=100,
            burst_duration_seconds=300,
            burst_start_seconds=600,
        ),
    )

    assert "UltimateThreadGroup" in xml
    assert "ultimatethreadgroupdata" in xml
    assert ">20<" in xml or ">20</" in xml
    assert "100" in xml or "80" in xml  # peak or additional spike threads


def test_think_time_emits_a_constant_timer() -> None:
    flow = har.load_har(FIXTURE)
    report = engine.correlate(flow)
    xml = build_jmx(
        flow, report, WorkloadProfile.fixed(threads=1, duration_seconds=10, think_time_ms=750)
    )

    assert "ConstantTimer" in xml
    assert "750" in xml


def test_write_jmx_creates_a_file_that_parses(tmp_path: Path) -> None:
    flow = har.load_har(FIXTURE)
    report = engine.correlate(flow)
    target = tmp_path / "plan.jmx"

    written = write_jmx(
        flow,
        report,
        WorkloadProfile.fixed(threads=1, duration_seconds=10),
        path=target,
    )

    assert written == target
    ET.parse(target)


def test_unknown_extractor_kind_raises_script_generation_error() -> None:
    extractor = Extractor(kind="xpath", variable="x", expression="//x")

    with pytest.raises(errors.ScriptGenerationError) as exc_info:
        _extractor_element(extractor)

    err = exc_info.value
    assert err.attempted
    assert err.failure
    assert err.values.get("kind") == "xpath"


def test_http_sampler_puts_query_on_path_when_body_is_set() -> None:
    """postBodyRaw concatenates all Argument values into the entity body.

    Named query args must not be siblings of the raw body arg; put them on path.
    """
    request = CapturedRequest(
        index=0,
        method="POST",
        url="https://shop.perfsage.test/items?session_id=abc&sort=desc",
        headers={"Content-Type": "application/json"},
        query={"session_id": "abc", "sort": "desc"},
        body='{"sku":"x"}',
        mime_type="application/json",
        response=None,
        started_at=0.0,
    )

    sampler = elements.http_sampler(request)
    xml = ET.tostring(sampler, encoding="unicode")

    assert 'name="HTTPSampler.postBodyRaw"' in xml
    assert ">{\"sku\":\"x\"}<" in xml or ">{&quot;sku&quot;:&quot;x&quot;}<" in xml
    path = sampler.find("./stringProp[@name='HTTPSampler.path']")
    assert path is not None and path.text is not None
    assert path.text.startswith("/items?")
    assert "session_id=abc" in path.text
    assert "sort=desc" in path.text
    args = sampler.findall(".//elementProp[@elementType='HTTPArgument']")
    assert len(args) == 1
    assert args[0].find("./stringProp[@name='Argument.name']") is None
    named = {
        prop.text
        for prop in sampler.findall(".//stringProp[@name='Argument.name']")
        if prop.text is not None
    }
    assert named == set()


def test_sample_labels_never_contain_jmeter_variables() -> None:
    root = _document()
    labels = [
        element.get("testname", "")
        for element in root.iter()
        if element.tag in {"HTTPSamplerProxy", "TransactionController"}
    ]

    assert "POST /api/cart/{cart_id}/checkout" in labels
    assert [label for label in labels if "${" in label] == []

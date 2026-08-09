from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from pathlib import Path

from perfsage_jmeter_mcp import config, errors
from perfsage_jmeter_mcp.correlator.engine import CorrelationReport, Extractor
from perfsage_jmeter_mcp.generator import elements
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, Flow

ChildSpec = tuple[ET.Element, Sequence["ChildSpec"]]


def _append(
    parent_hash_tree: ET.Element,
    element: ET.Element,
    children: Sequence[ChildSpec] = (),
) -> None:
    parent_hash_tree.append(element)
    child_tree = ET.SubElement(parent_hash_tree, "hashTree")
    for child_element, grandchildren in children:
        _append(child_tree, child_element, grandchildren)


def _extractor_element(extractor: Extractor) -> ET.Element:
    if extractor.kind == "json":
        return elements.json_extractor(extractor)
    if extractor.kind == "regex":
        return elements.regex_extractor(extractor)
    if extractor.kind == "boundary":
        return elements.boundary_extractor(extractor)
    raise errors.ScriptGenerationError(
        attempted="build extractor element",
        failure="unsupported extractor kind",
        values={"kind": extractor.kind},
    )


def _extractors_by_source(report: CorrelationReport) -> dict[int, list[Extractor]]:
    grouped: dict[int, list[Extractor]] = {}
    for correlation in report.correlations:
        grouped.setdefault(correlation.source_index, []).append(correlation.extractor)
    return grouped


def _request_headers(request: CapturedRequest) -> dict[str, str]:
    return {
        name: value
        for name, value in request.headers.items()
        if name.lower() not in {"content-length", "host", "connection", "cookie"}
    }


def _sampler_children(
    request: CapturedRequest,
    extractors: Sequence[Extractor],
    *,
    assert_status: bool,
    think_time_ms: int,
) -> list[ChildSpec]:
    children: list[ChildSpec] = []
    for extractor in extractors:
        children.append((_extractor_element(extractor), ()))
    if assert_status:
        code = 200
        if request.response is not None and 200 <= request.response.status < 300:
            code = request.response.status
        children.append((elements.response_assertion([code]), ()))
    if think_time_ms > 0:
        children.append((elements.constant_timer(think_time_ms), ()))
    return children


def _transaction_children(
    request: CapturedRequest,
    extractors: Sequence[Extractor],
    *,
    assert_status: bool,
    think_time_ms: int,
) -> list[ChildSpec]:
    children: list[ChildSpec] = []
    headers = _request_headers(request)
    if headers:
        children.append((elements.header_manager(headers), ()))
    children.append(
        (
            elements.http_sampler(request),
            _sampler_children(
                request,
                extractors,
                assert_status=assert_status,
                think_time_ms=think_time_ms,
            ),
        )
    )
    return children


def build_jmx(
    flow: Flow,
    report: CorrelationReport,
    profile: WorkloadProfile,
    *,
    name: str | None = None,
    assert_status: bool = True,
    csv_variables: tuple[str, Sequence[str]] | None = None,
    backend_listener: tuple[str, Mapping[str, str]] | None = None,
) -> str:
    profile.validate()
    if len(flow) == 0:
        raise errors.ScriptGenerationError(
            attempted="build jmx",
            failure="flow has no requests",
            values={"flow_name": flow.name, "source": flow.source},
        )
    plan_name = name if name is not None else flow.name
    by_source = _extractors_by_source(report)

    root = ET.Element(
        "jmeterTestPlan",
        {
            "version": "1.2",
            "properties": "5.0",
            "jmeter": config.JMETER_VERSION,
        },
    )
    top = ET.SubElement(root, "hashTree")
    plan_children: list[ChildSpec] = []

    tg_children: list[ChildSpec] = []
    if csv_variables is not None:
        filename, variable_names = csv_variables
        tg_children.append((elements.csv_data_set(filename, variable_names), ()))
    if report.cookie_managed:
        tg_children.append((elements.cookie_manager(), ()))
    if flow.requests:
        first = flow.requests[0]
        tg_children.append(
            (elements.http_defaults(first.scheme, first.host, first.port), ())
        )

    for request in flow.requests:
        extractors = by_source.get(request.index, [])
        tg_children.append(
            (
                elements.transaction_controller(request.name),
                _transaction_children(
                    request,
                    extractors,
                    assert_status=assert_status,
                    think_time_ms=profile.think_time_ms,
                ),
            )
        )

    if backend_listener is not None:
        implementation, properties = backend_listener
        tg_children.append((elements.backend_listener(implementation, properties), ()))

    plan_children.append((elements.thread_group(profile), tg_children))
    _append(top, elements.test_plan(plan_name), plan_children)

    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n{body}\n'


def write_jmx(
    flow: Flow,
    report: CorrelationReport,
    profile: WorkloadProfile,
    *,
    path: Path,
    name: str | None = None,
    assert_status: bool = True,
    csv_variables: tuple[str, Sequence[str]] | None = None,
    backend_listener: tuple[str, Mapping[str, str]] | None = None,
) -> Path:
    xml = build_jmx(
        flow,
        report,
        profile,
        name=name,
        assert_status=assert_status,
        csv_variables=csv_variables,
        backend_listener=backend_listener,
    )
    path.write_text(xml, encoding="utf-8")
    return path

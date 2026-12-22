from __future__ import annotations

import json
from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.recorder import har

FIXTURE = Path(__file__).parent / "fixtures" / "login_flow.har"


def test_har_import_drops_static_assets_by_default() -> None:
    flow = har.load_har(FIXTURE)

    assert [request.name for request in flow.requests] == [
        "GET /login",
        "POST /api/auth/login",
        "GET /api/cart",
        "POST /api/cart/c-9931/checkout",
    ]
    assert flow.source == "har"


def test_har_import_can_keep_static_assets() -> None:
    flow = har.load_har(FIXTURE, include_static=True)

    assert len(flow) == 5


def test_har_import_captures_request_bodies_headers_and_query() -> None:
    flow = har.load_har(FIXTURE)
    login = flow.requests[1]
    cart = flow.requests[2]

    assert login.method == "POST"
    assert login.body is not None and "csrf_token" in login.body
    assert cart.query == {"session_id": "550e8400-e29b-41d4-a716-446655440000"}
    assert cart.headers["Authorization"].startswith("Bearer ")


def test_har_import_captures_responses_with_headers_and_body() -> None:
    flow = har.load_har(FIXTURE)
    login_response = flow.requests[1].response

    assert login_response is not None
    assert login_response.status == 200
    assert "token" in login_response.body
    assert login_response.headers["Set-Cookie"].startswith("SESSION=")


def test_requests_are_ordered_by_start_time_and_indexed_from_zero() -> None:
    flow = har.load_har(FIXTURE)

    assert [request.index for request in flow.requests] == [0, 1, 2, 3]
    started = [request.started_at for request in flow.requests]
    assert started == sorted(started)


def test_missing_file_raises_a_recording_error(tmp_path: Path) -> None:
    with pytest.raises(errors.RecordingError):
        har.load_har(tmp_path / "absent.har")


def test_malformed_har_raises_a_recording_error_naming_the_problem(tmp_path: Path) -> None:
    broken = tmp_path / "broken.har"
    broken.write_text(json.dumps({"notlog": {}}))

    with pytest.raises(errors.RecordingError) as excinfo:
        har.load_har(broken)

    assert "log" in str(excinfo.value)


def test_query_params_in_url_are_captured_when_query_string_array_empty(
    tmp_path: Path,
) -> None:
    path = tmp_path / "limit.har"
    path.write_text(
        json.dumps(
            {
                "log": {
                    "entries": [
                        {
                            "startedDateTime": "2026-08-09T00:00:00.000Z",
                            "request": {
                                "method": "GET",
                                "url": "https://example.test/posts?_limit=2&sort=asc",
                                "headers": [],
                                "queryString": [],
                            },
                            "response": {
                                "status": 200,
                                "headers": [],
                                "content": {"text": "[]", "mimeType": "application/json"},
                            },
                        }
                    ]
                }
            }
        )
    )

    flow = har.load_har(path)

    assert flow.requests[0].query == {"_limit": "2", "sort": "asc"}


def test_generated_jmx_preserves_url_query_on_sampler_path(tmp_path: Path) -> None:
    import xml.etree.ElementTree as ET

    from perfsage_jmeter_mcp.correlator import engine
    from perfsage_jmeter_mcp.generator.jmx import build_jmx
    from perfsage_jmeter_mcp.generator.workload import WorkloadProfile

    path = tmp_path / "limit.har"
    path.write_text(
        json.dumps(
            {
                "log": {
                    "entries": [
                        {
                            "startedDateTime": "2026-08-09T00:00:00.000Z",
                            "request": {
                                "method": "GET",
                                "url": "https://example.test/posts?_limit=2",
                                "headers": [],
                                "queryString": [],
                            },
                            "response": {
                                "status": 200,
                                "headers": [],
                                "content": {"text": "[]", "mimeType": "application/json"},
                            },
                        }
                    ]
                }
            }
        )
    )
    flow = har.load_har(path)
    report = engine.correlate(flow)
    xml = build_jmx(flow, report, WorkloadProfile.fixed(threads=1, duration_seconds=5))
    root = ET.fromstring(xml)
    sampler_path = root.find(".//HTTPSamplerProxy/stringProp[@name='HTTPSampler.path']")
    args = root.findall(".//HTTPSamplerProxy//stringProp[@name='Argument.name']")
    arg_names = [a.text for a in args]

    assert sampler_path is not None
    assert (
        sampler_path.text is not None and "_limit=2" in sampler_path.text
    ) or "_limit" in arg_names


def test_a_query_from_the_url_is_kept_raw() -> None:
    flow = har.parse_har(
        {
            "log": {
                "entries": [
                    {
                        "startedDateTime": "2026-08-09T00:00:00.000Z",
                        "request": {
                            "method": "GET",
                            "url": "https://example.test/s?q=a%26b&x=1+2&flag",
                            "queryString": [],
                        },
                        "response": {"status": 200, "content": {"text": ""}},
                    }
                ]
            }
        },
        name="raw",
    )

    assert flow.requests[0].query == {"q": "a%26b", "x": "1+2", "flag": ""}

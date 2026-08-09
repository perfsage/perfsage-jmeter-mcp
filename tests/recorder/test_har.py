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

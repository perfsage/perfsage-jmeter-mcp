from __future__ import annotations

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, CapturedResponse, Flow


def _request(**overrides: object) -> CapturedRequest:
    defaults: dict[str, object] = {
        "index": 0,
        "method": "GET",
        "url": "https://shop.perfsage.test:8443/api/cart?session_id=1",
        "headers": {"Accept": "application/json"},
        "query": {"session_id": "1"},
        "body": None,
        "mime_type": None,
        "response": None,
        "started_at": 1.0,
    }
    defaults.update(overrides)
    return CapturedRequest(**defaults)  # type: ignore[arg-type]


def test_request_splits_the_url_into_addressable_parts() -> None:
    request = _request()

    assert request.scheme == "https"
    assert request.host == "shop.perfsage.test"
    assert request.port == 8443
    assert request.path == "/api/cart"


def test_request_port_defaults_by_scheme() -> None:
    assert _request(url="http://a.test/x").port == 80
    assert _request(url="https://a.test/x").port == 443


def test_sampler_name_is_method_and_path() -> None:
    assert _request().name == "GET /api/cart"


def test_sampler_name_shows_correlated_path_segments_without_the_dollar() -> None:
    # JMeter expands ${...} in sample labels, which would give every cart its own label.
    request = _request(method="POST", url="https://a.test/api/cart/${cart_id}/items/${item}")

    assert request.name == "POST /api/cart/{cart_id}/items/{item}"


def test_flow_round_trips_through_a_dict() -> None:
    flow = Flow(
        name="checkout",
        source="har",
        requests=(
            _request(
                response=CapturedResponse(
                    status=200, headers={}, body="{}", mime_type="application/json"
                )
            ),
        ),
    )

    restored = Flow.from_dict(flow.to_dict())

    assert restored == flow


def test_flow_length_is_the_request_count() -> None:
    assert len(Flow(name="f", source="har", requests=(_request(), _request(index=1)))) == 2


def test_malformed_flow_dict_raises_recording_error() -> None:
    with pytest.raises(errors.RecordingError) as excinfo:
        Flow.from_dict({"not_a_flow": True})

    assert "name" in str(excinfo.value) or "required" in str(excinfo.value).lower()

from __future__ import annotations

import pytest

from perfsage_jmeter_mcp.recorder import filters
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, Flow


def _request(url: str, index: int = 0) -> CapturedRequest:
    return CapturedRequest(
        index=index,
        method="GET",
        url=url,
        headers={},
        query={},
        body=None,
        mime_type=None,
        response=None,
        started_at=float(index),
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://a.test/static/app.css",
        "https://a.test/bundle.js",
        "https://a.test/logo.png",
        "https://a.test/font.woff2",
        "https://www.google-analytics.com/collect",
    ],
)
def test_static_and_analytics_traffic_is_recognised(url: str) -> None:
    assert filters.is_static_asset(_request(url)) is True


@pytest.mark.parametrize(
    "url",
    ["https://a.test/api/cart", "https://a.test/login", "https://a.test/api/v1/orders.json"],
)
def test_application_traffic_is_kept(url: str) -> None:
    assert filters.is_static_asset(_request(url)) is False


def test_drop_static_assets_reindexes_the_remaining_requests() -> None:
    flow = Flow(
        name="f",
        source="har",
        requests=(
            _request("https://a.test/login", 0),
            _request("https://a.test/static/app.css", 1),
            _request("https://a.test/api/cart", 2),
        ),
    )

    trimmed = filters.drop_static_assets(flow)

    assert [r.url for r in trimmed.requests] == ["https://a.test/login", "https://a.test/api/cart"]
    assert [r.index for r in trimmed.requests] == [0, 1]

from __future__ import annotations

from pathlib import Path

from perfsage_jmeter_mcp.recorder import postman

FIXTURE = Path(__file__).parent / "fixtures" / "shop_postman.json"


def test_nested_folders_are_flattened_depth_first_in_order() -> None:
    flow = postman.load_postman(FIXTURE)

    assert [request.method for request in flow.requests] == ["POST", "GET"]
    assert flow.source == "postman"
    assert flow.name == "Shop"


def test_postman_variables_are_rewritten_as_jmeter_variables() -> None:
    flow = postman.load_postman(FIXTURE)

    assert "${base_url}" in flow.requests[0].url
    assert flow.requests[1].headers["Authorization"] == "Bearer ${token}"


def test_raw_json_body_is_preserved() -> None:
    flow = postman.load_postman(FIXTURE)

    assert flow.requests[0].body == '{"user":"demo"}'
    assert flow.requests[0].mime_type == "application/json"


def test_raw_body_without_options_has_none_mime_type() -> None:
    doc = {
        "info": {"name": "T"},
        "item": [
            {
                "name": "R",
                "request": {
                    "method": "POST",
                    "url": "https://example.com/api",
                    "header": [],
                    "body": {"mode": "raw", "raw": '{"x":1}'},
                },
            }
        ],
    }
    flow = postman.parse_postman(doc, name="T")

    assert flow.requests[0].body == '{"x":1}'
    assert flow.requests[0].mime_type is None

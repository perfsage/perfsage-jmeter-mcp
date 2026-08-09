from __future__ import annotations

import json
from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.recorder import openapi

FIXTURE = Path(__file__).parent / "fixtures" / "petstore_openapi.json"


def test_every_operation_becomes_a_request_in_deterministic_order() -> None:
    flow = openapi.load_openapi(FIXTURE)

    assert [request.name for request in flow.requests] == [
        "GET /pets",
        "POST /pets",
        "GET /pets/${petId}",
        "DELETE /pets/${petId}",
    ]
    assert flow.source == "openapi"


def test_server_url_is_used_as_the_request_base() -> None:
    flow = openapi.load_openapi(FIXTURE)

    assert flow.requests[0].url.startswith("https://api.perfsage.test/pets")


def test_base_url_argument_overrides_the_document_server() -> None:
    flow = openapi.load_openapi(FIXTURE, base_url="https://staging.perfsage.test")

    assert flow.requests[0].host == "staging.perfsage.test"


def test_path_parameters_become_jmeter_variables() -> None:
    flow = openapi.load_openapi(FIXTURE)

    assert "/pets/${petId}" in flow.requests[2].url


def test_query_parameter_defaults_are_applied() -> None:
    flow = openapi.load_openapi(FIXTURE)

    assert flow.requests[0].query == {"limit": "20"}


def test_request_body_example_becomes_the_json_body() -> None:
    flow = openapi.load_openapi(FIXTURE)
    create = flow.requests[1]

    assert create.mime_type == "application/json"
    assert json.loads(create.body or "") == {"name": "fido", "tag": "dog"}


def test_document_without_a_server_or_base_url_raises(tmp_path: Path) -> None:
    document = tmp_path / "noserver.json"
    document.write_text(json.dumps({"openapi": "3.0.3", "paths": {"/x": {"get": {}}}}))

    with pytest.raises(errors.RecordingError) as excinfo:
        openapi.load_openapi(document)

    assert "base url" in str(excinfo.value).lower()

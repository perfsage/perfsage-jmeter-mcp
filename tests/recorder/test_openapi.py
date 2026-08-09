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
        "GET /v1/pets",
        "POST /v1/pets",
        "GET /v1/pets/${petId}",
        "DELETE /v1/pets/${petId}",
    ]
    assert flow.source == "openapi"


def test_server_url_is_used_as_the_request_base() -> None:
    flow = openapi.load_openapi(FIXTURE)

    assert flow.requests[0].url.startswith("https://api.perfsage.test/v1/pets")


def test_base_url_argument_overrides_the_document_server() -> None:
    flow = openapi.load_openapi(FIXTURE, base_url="https://staging.perfsage.test")

    assert flow.requests[0].host == "staging.perfsage.test"
    assert flow.requests[0].path == "/pets"


def test_base_url_with_path_is_preserved() -> None:
    flow = openapi.load_openapi(FIXTURE, base_url="https://staging.perfsage.test/v2")

    assert flow.requests[0].url.startswith("https://staging.perfsage.test/v2/pets")


def test_path_parameters_become_jmeter_variables() -> None:
    flow = openapi.load_openapi(FIXTURE)

    assert "/v1/pets/${petId}" in flow.requests[2].url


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


def test_empty_object_fails_for_missing_openapi_structure_before_base_url(
    tmp_path: Path,
) -> None:
    document = tmp_path / "empty.json"
    document.write_text("{}")

    with pytest.raises(errors.RecordingError) as excinfo:
        openapi.load_openapi(document)

    message = str(excinfo.value).lower()
    assert "openapi" in message or "paths" in message
    assert "base url" not in message


def test_server_base_path_is_preserved_in_the_request_url() -> None:
    flow = openapi.load_openapi(FIXTURE)

    assert flow.requests[0].path == "/v1/pets"


def test_server_url_without_base_path_yields_bare_operation_path(tmp_path: Path) -> None:
    doc = {
        "openapi": "3.0.3",
        "servers": [{"url": "https://api.example.com"}],
        "paths": {"/items": {"get": {}}},
    }
    document = tmp_path / "nopath.json"
    document.write_text(json.dumps(doc))

    flow = openapi.load_openapi(document)

    assert flow.requests[0].path == "/items"
    assert not flow.requests[0].url.startswith("https://api.example.com//")


def test_server_url_trailing_slash_is_normalised(tmp_path: Path) -> None:
    doc = {
        "openapi": "3.0.3",
        "servers": [{"url": "https://api.example.com/v1/"}],
        "paths": {"/items": {"get": {}}},
    }
    document = tmp_path / "trailing.json"
    document.write_text(json.dumps(doc))

    flow = openapi.load_openapi(document)

    assert flow.requests[0].path == "/v1/items"
    assert "/v1//items" not in flow.requests[0].url


# ── Finding 4: base_url override test should also assert path ───────────────


def test_base_url_argument_overrides_path_not_carried_through() -> None:
    flow = openapi.load_openapi(FIXTURE, base_url="https://staging.perfsage.test")

    assert flow.requests[0].path == "/pets"


# ── Finding 1: path-level parameters are merged, not replaced ───────────────


def test_path_level_parameters_are_inherited_by_all_operations() -> None:
    doc = {
        "openapi": "3.0.3",
        "servers": [{"url": "https://api.example.com"}],
        "paths": {
            "/items": {
                "parameters": [
                    {"name": "tenantId", "in": "query", "example": "abc"},
                ],
                "get": {},
                "post": {
                    "parameters": [
                        {"name": "dryRun", "in": "query", "example": "true"},
                    ]
                },
            }
        },
    }
    flow = openapi.parse_openapi(doc, base_url=None, name="test")

    get_req, post_req = flow.requests[0], flow.requests[1]

    # GET has no own params — must inherit path-level tenantId
    assert get_req.query == {"tenantId": "abc"}
    # POST adds dryRun but must ALSO carry the inherited path-level tenantId
    assert post_req.query == {"tenantId": "abc", "dryRun": "true"}


def test_path_level_parameter_override_wins_for_matching_name_in() -> None:
    doc = {
        "openapi": "3.0.3",
        "servers": [{"url": "https://api.example.com"}],
        "paths": {
            "/items": {
                "parameters": [
                    {"name": "limit", "in": "query", "schema": {"default": "10"}},
                    {"name": "tenantId", "in": "query", "example": "root"},
                ],
                "get": {
                    "parameters": [
                        # overrides path-level limit; tenantId must still be inherited
                        {"name": "limit", "in": "query", "schema": {"default": "50"}},
                    ]
                },
                "post": {},
            }
        },
    }
    flow = openapi.parse_openapi(doc, base_url=None, name="test")

    get_req, post_req = flow.requests[0], flow.requests[1]

    # GET: op-level limit (50) wins; path-level tenantId is still present
    assert get_req.query == {"limit": "50", "tenantId": "root"}
    # POST: no own params — inherits both path-level entries unchanged
    assert post_req.query == {"limit": "10", "tenantId": "root"}


# ── Finding 2: schema-properties body fallback has no test ──────────────────


def test_body_synthesised_from_schema_properties_with_mixed_defaults() -> None:
    doc = {
        "openapi": "3.0.3",
        "servers": [{"url": "https://api.example.com"}],
        "paths": {
            "/items": {
                "post": {
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {
                                    "properties": {
                                        "name": {"type": "string"},
                                        "count": {"type": "integer", "default": 1},
                                        "tag": {"type": "string", "default": "misc"},
                                    }
                                }
                            }
                        }
                    }
                }
            }
        },
    }
    flow = openapi.parse_openapi(doc, base_url=None, name="test")

    body = json.loads(flow.requests[0].body or "null")
    assert body == {"name": "${name}", "count": 1, "tag": "misc"}
    assert flow.requests[0].mime_type == "application/json"


def test_body_with_no_example_and_no_properties_emits_none_body() -> None:
    doc = {
        "openapi": "3.0.3",
        "servers": [{"url": "https://api.example.com"}],
        "paths": {
            "/items": {
                "post": {
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {"type": "object"}
                            }
                        }
                    }
                }
            }
        },
    }
    flow = openapi.parse_openapi(doc, base_url=None, name="test")

    # No example, no properties — body is None but mime_type is still set
    # so that downstream tooling knows content-type without generating a bad stub.
    assert flow.requests[0].body is None
    assert flow.requests[0].mime_type == "application/json"

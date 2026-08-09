from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from perfsage_jmeter_mcp.errors import RecordingError
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, CapturedResponse, Flow

_METHOD_RANK: dict[str, int] = {
    "get": 0,
    "post": 1,
    "put": 2,
    "patch": 3,
    "delete": 4,
    "head": 5,
    "options": 6,
}

_SYNTHETIC_RESPONSE = CapturedResponse(status=0, headers={}, body="", mime_type="")


def _path_to_jmeter(path: str) -> str:
    """Replace {param} OpenAPI path parameters with JMeter ${param} variables."""
    return re.sub(r"\{(\w+)\}", r"${\1}", path)


def _build_query(parameters: list[dict[str, Any]]) -> dict[str, str]:
    result: dict[str, str] = {}
    for param in parameters:
        if param.get("in") != "query":
            continue
        name: str = param["name"]
        schema = param.get("schema", {})
        if "example" in param:
            result[name] = str(param["example"])
        elif "default" in schema:
            result[name] = str(schema["default"])
        elif "example" in schema:
            result[name] = str(schema["example"])
        else:
            result[name] = f"${{{name}}}"
    return result


def _merge_parameters(
    path_params: list[dict[str, Any]],
    op_params: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge operation-level params into path-level params per OpenAPI 3.x spec.

    Operation-level entries override path-level entries matched on ``(name, in)``.
    Unmatched path-level entries are preserved in document order; genuinely new
    operation-level entries are appended after them.
    """
    if not op_params:
        return path_params
    op_by_key = {(p["name"], p["in"]): p for p in op_params}
    path_keys = {(p["name"], p["in"]) for p in path_params}
    result = [op_by_key.get((p["name"], p["in"]), p) for p in path_params]
    result.extend(p for p in op_params if (p["name"], p["in"]) not in path_keys)
    return result


def _build_body(operation: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return (body_str, mime_type) from an operation's requestBody, if any."""
    request_body = operation.get("requestBody", {})
    content: dict[str, Any] = request_body.get("content", {})
    if not content:
        return None, None

    json_content = content.get("application/json")
    if json_content is None:
        mime = next(iter(content))
        return None, mime

    if "example" in json_content:
        return json.dumps(json_content["example"]), "application/json"

    schema = json_content.get("schema", {})
    if "example" in schema:
        return json.dumps(schema["example"]), "application/json"

    props = schema.get("properties", {})
    if props:
        placeholder = {k: v.get("default", f"${{{k}}}") for k, v in props.items()}
        return json.dumps(placeholder), "application/json"

    return None, "application/json"


def parse_openapi(
    document: dict[str, Any],
    *,
    base_url: str | None,
    name: str,
) -> Flow:
    if "openapi" not in document and "swagger" not in document:
        raise RecordingError(
            attempted="parse OpenAPI document",
            failure="missing openapi/swagger version field",
            values={"top_level_keys": list(document.keys())},
        )
    if "paths" not in document or not isinstance(document.get("paths"), dict):
        raise RecordingError(
            attempted="parse OpenAPI document",
            failure="missing paths object",
            values={"top_level_keys": list(document.keys())},
        )

    servers: list[dict[str, Any]] = document.get("servers", [])
    if base_url is None and servers:
        base_url = servers[0]["url"]

    if base_url is None:
        raise RecordingError(
            attempted="parse OpenAPI document",
            failure="no base url available",
            values={"hint": "add a servers entry or pass base_url="},
        )

    # Preserve the server base-path so the full endpoint is correct.
    # urljoin cannot be used: urljoin("https://host/v1", "/pets") → "https://host/pets".
    # Instead we strip the trailing slash from the server path and prepend it to the
    # operation path, which always starts with "/".
    parsed = urlsplit(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    server_base = parsed.path.rstrip("/")  # "" when server URL has no path segment

    paths: dict[str, Any] = document.get("paths", {})
    requests: list[CapturedRequest] = []
    index = 0

    for path_str, path_item in paths.items():
        jmeter_path = _path_to_jmeter(path_str)
        url_base = f"{origin}{server_base}{jmeter_path}"

        operations = sorted(
            (
                (method, op)
                for method, op in path_item.items()
                if method in _METHOD_RANK and isinstance(op, dict)
            ),
            key=lambda pair: _METHOD_RANK[pair[0]],
        )

        parameters: list[dict[str, Any]] = path_item.get("parameters", [])

        for method, operation in operations:
            op_params = _merge_parameters(parameters, operation.get("parameters", []))
            query = _build_query(op_params)
            body, mime_type = _build_body(operation)

            if query:
                qs = "&".join(f"{k}={v}" for k, v in query.items())
                url = f"{url_base}?{qs}"
            else:
                url = url_base

            requests.append(
                CapturedRequest(
                    index=index,
                    method=method.upper(),
                    url=url,
                    headers={},
                    query=query,
                    body=body,
                    mime_type=mime_type,
                    response=_SYNTHETIC_RESPONSE,
                    started_at=float(index),
                )
            )
            index += 1

    return Flow(name=name, source="openapi", requests=tuple(requests))


def load_openapi(
    path: Path,
    *,
    base_url: str | None = None,
    name: str | None = None,
) -> Flow:
    if not path.exists():
        raise RecordingError(
            attempted="load OpenAPI file",
            failure="file not found",
            values={"path": str(path)},
        )

    try:
        document: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RecordingError(
            attempted="load OpenAPI file",
            failure="invalid JSON",
            values={"path": str(path), "error": str(exc)},
        ) from exc

    flow_name = name if name is not None else path.stem
    return parse_openapi(document, base_url=base_url, name=flow_name)

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from perfsage_jmeter_mcp.errors import RecordingError
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, CapturedResponse, Flow

_SYNTHETIC_RESPONSE = CapturedResponse(status=0, headers={}, body="", mime_type="")

_POSTMAN_VAR = re.compile(r"\{\{(\w+)\}\}")


def _collection_variables(document: dict[str, Any]) -> dict[str, str]:
    variables: dict[str, str] = {}
    for entry in document.get("variable", []) or []:
        if not isinstance(entry, dict):
            continue
        key = entry.get("key")
        if not key:
            continue
        value = entry.get("value")
        if value is None:
            continue
        variables[str(key)] = str(value)
    return variables


def _resolve_text(value: str, variables: dict[str, str]) -> str:
    """Substitute known Postman vars; leave unknowns as JMeter ${var}."""

    def replacer(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in variables and variables[name] != "":
            return variables[name]
        return f"${{{name}}}"

    return _POSTMAN_VAR.sub(replacer, value)


def _extract_url(url: str | dict[str, Any], variables: dict[str, str]) -> str:
    if isinstance(url, dict):
        raw: str = url.get("raw", "")
        return _resolve_text(raw, variables)
    return _resolve_text(url, variables)


def _extract_headers(
    header_list: list[dict[str, Any]], variables: dict[str, str]
) -> dict[str, str]:
    result: dict[str, str] = {}
    for entry in header_list:
        if entry.get("disabled"):
            continue
        key: str = entry.get("key", "")
        value: str = _resolve_text(entry.get("value", ""), variables)
        if key:
            result[key] = value
    return result


def _extract_body(
    body: dict[str, Any] | None, variables: dict[str, str]
) -> tuple[str | None, str | None]:
    if body is None:
        return None, None
    mode: str = body.get("mode", "")
    if mode == "raw":
        raw: str = _resolve_text(body.get("raw", ""), variables)
        options: dict[str, Any] = body.get("options", {})
        lang = options.get("raw", {}).get("language", "")
        mime = "application/json" if lang == "json" else None
        return raw, mime
    return None, None


def _query_from_url(url: str) -> dict[str, str]:
    return {name: value for name, value in parse_qsl(urlsplit(url).query, keep_blank_values=True)}


def parse_postman(
    document: dict[str, Any],
    *,
    name: str,
    base_url: str | None = None,
) -> Flow:
    variables = _collection_variables(document)
    if base_url is not None and base_url != "":
        variables["base_url"] = base_url.rstrip("/")

    items: list[dict[str, Any]] = document.get("item", [])
    requests: list[CapturedRequest] = []
    index = 0

    def collect(item_list: list[dict[str, Any]]) -> None:
        nonlocal index
        for item in item_list:
            if "item" in item:
                collect(item["item"])
            elif "request" in item:
                req = item["request"]
                method: str = req.get("method", "GET").upper()
                url = _extract_url(req.get("url", ""), variables)
                headers = _extract_headers(req.get("header", []), variables)
                body_data, mime_type = _extract_body(req.get("body"), variables)
                requests.append(
                    CapturedRequest(
                        index=index,
                        method=method,
                        url=url,
                        headers=headers,
                        query=_query_from_url(url),
                        body=body_data,
                        mime_type=mime_type,
                        response=_SYNTHETIC_RESPONSE,
                        started_at=float(index),
                    )
                )
                index += 1

    collect(items)
    return Flow(name=name, source="postman", requests=tuple(requests))


def load_postman(
    path: Path,
    *,
    name: str | None = None,
    base_url: str | None = None,
) -> Flow:
    if not path.exists():
        raise RecordingError(
            attempted="load Postman collection",
            failure="file not found",
            values={"path": str(path)},
        )

    try:
        document: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RecordingError(
            attempted="load Postman collection",
            failure="invalid JSON",
            values={"path": str(path), "error": str(exc)},
        ) from exc

    if name is None:
        info = document.get("info", {})
        name = info.get("name") or path.stem

    return parse_postman(document, name=name, base_url=base_url)

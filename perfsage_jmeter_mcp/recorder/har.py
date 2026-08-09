from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from perfsage_jmeter_mcp.errors import RecordingError
from perfsage_jmeter_mcp.recorder.filters import drop_static_assets
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, CapturedResponse, Flow


def _parse_datetime(value: str) -> datetime:
    normalised = value.replace("Z", "+00:00")
    return datetime.fromisoformat(normalised)


def _headers_to_dict(header_list: list[dict[str, str]]) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in header_list:
        result[item["name"]] = item["value"]
    return result


def _query_to_dict(query_list: list[dict[str, str]]) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in query_list:
        result[item["name"]] = item["value"]
    return result


def _query_from_url(url: str) -> dict[str, str]:
    return {name: value for name, value in parse_qsl(urlsplit(url).query, keep_blank_values=True)}


def _parse_entry(index: int, entry: dict[str, Any]) -> CapturedRequest:
    started_dt = _parse_datetime(entry["startedDateTime"])
    if started_dt.tzinfo is None:
        started_at = started_dt.replace(tzinfo=timezone.utc).timestamp()
    else:
        started_at = started_dt.timestamp()

    req = entry["request"]
    resp = entry["response"]

    method: str = req["method"]
    url: str = req["url"]
    headers = _headers_to_dict(req.get("headers", []))
    query = _query_to_dict(req.get("queryString", []))
    if not query:
        query = _query_from_url(url)

    post_data = req.get("postData")
    body: str | None = post_data["text"] if post_data else None
    mime_type: str | None = post_data["mimeType"] if post_data else None

    content = resp.get("content", {})
    response = CapturedResponse(
        status=resp["status"],
        headers=_headers_to_dict(resp.get("headers", [])),
        body=content.get("text", ""),
        mime_type=content.get("mimeType", ""),
    )

    return CapturedRequest(
        index=index,
        method=method,
        url=url,
        headers=headers,
        query=query,
        body=body,
        mime_type=mime_type,
        response=response,
        started_at=started_at,
    )


def parse_har(payload: dict[str, Any], *, name: str, include_static: bool = False) -> Flow:
    if "log" not in payload:
        raise RecordingError(
            attempted="parse HAR document",
            failure="missing 'log' key",
            values={"top_level_keys": list(payload.keys())},
        )

    log = payload["log"]
    entries: list[dict[str, Any]] = log.get("entries", [])

    sorted_entries = sorted(entries, key=lambda e: _parse_datetime(e["startedDateTime"]))

    requests = tuple(
        _parse_entry(i, entry) for i, entry in enumerate(sorted_entries)
    )

    flow = Flow(name=name, source="har", requests=requests)

    if not include_static:
        flow = drop_static_assets(flow)

    return flow


def load_har(path: Path, *, name: str | None = None, include_static: bool = False) -> Flow:
    if not path.exists():
        raise RecordingError(
            attempted="load HAR file",
            failure="file not found",
            values={"path": str(path)},
        )

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RecordingError(
            attempted="load HAR file",
            failure="invalid JSON",
            values={"path": str(path), "error": str(exc)},
        ) from exc

    flow_name = name if name is not None else path.stem

    return parse_har(payload, name=flow_name, include_static=include_static)

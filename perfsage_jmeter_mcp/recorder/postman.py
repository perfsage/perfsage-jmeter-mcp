from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from perfsage_jmeter_mcp.errors import RecordingError
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, CapturedResponse, Flow

_SYNTHETIC_RESPONSE = CapturedResponse(status=0, headers={}, body="", mime_type="")

_POSTMAN_VAR = re.compile(r"\{\{(\w+)\}\}")


def _to_jmeter(value: str) -> str:
    """Replace Postman {{var}} references with JMeter ${var}."""
    return _POSTMAN_VAR.sub(r"${\1}", value)


def _extract_url(url: str | dict[str, Any]) -> str:
    if isinstance(url, dict):
        raw: str = url.get("raw", "")
        return _to_jmeter(raw)
    return _to_jmeter(url)


def _extract_headers(header_list: list[dict[str, Any]]) -> dict[str, str]:
    result: dict[str, str] = {}
    for entry in header_list:
        if entry.get("disabled"):
            continue
        key: str = entry.get("key", "")
        value: str = _to_jmeter(entry.get("value", ""))
        if key:
            result[key] = value
    return result


def _extract_body(body: dict[str, Any] | None) -> tuple[str | None, str | None]:
    if body is None:
        return None, None
    mode: str = body.get("mode", "")
    if mode == "raw":
        raw: str = body.get("raw", "")
        options: dict[str, Any] = body.get("options", {})
        lang = options.get("raw", {}).get("language", "")
        mime = "application/json" if lang == "json" else None
        return raw, mime
    return None, None


def _collect_requests(
    items: list[dict[str, Any]],
    requests: list[CapturedRequest],
    counter: list[int],
) -> None:
    """Depth-first walk of Postman item tree, appending CapturedRequest objects."""
    for item in items:
        if "item" in item:
            _collect_requests(item["item"], requests, counter)
        elif "request" in item:
            req = item["request"]
            method: str = req.get("method", "GET").upper()
            url = _extract_url(req.get("url", ""))
            headers = _extract_headers(req.get("header", []))
            body_data, mime_type = _extract_body(req.get("body"))
            index = counter[0]
            requests.append(
                CapturedRequest(
                    index=index,
                    method=method,
                    url=url,
                    headers=headers,
                    query={},
                    body=body_data,
                    mime_type=mime_type,
                    response=_SYNTHETIC_RESPONSE,
                    started_at=float(index),
                )
            )
            counter[0] += 1


def parse_postman(document: dict[str, Any], *, name: str) -> Flow:
    items: list[dict[str, Any]] = document.get("item", [])
    requests: list[CapturedRequest] = []
    counter = [0]
    _collect_requests(items, requests, counter)
    return Flow(name=name, source="postman", requests=tuple(requests))


def load_postman(path: Path, *, name: str | None = None) -> Flow:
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

    return parse_postman(document, name=name)

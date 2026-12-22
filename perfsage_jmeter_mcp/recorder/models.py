from __future__ import annotations

import dataclasses
import re
from typing import Any
from urllib.parse import urlsplit

from perfsage_jmeter_mcp import errors

# JMeter expands ${...} in sample labels; labels show a correlated segment as {name}.
_LABEL_VARIABLE = re.compile(r"\$\{([^}]*)\}")


def raw_query(url: str) -> dict[str, str]:
    """Query arguments exactly as written in the URL, never percent- or plus-decoded."""
    query: dict[str, str] = {}
    for piece in urlsplit(url).query.split("&"):
        if piece:
            name, _, value = piece.partition("=")
            query[name] = value
    return query


@dataclasses.dataclass(frozen=True)
class CapturedResponse:
    status: int
    headers: dict[str, str]
    body: str
    mime_type: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "headers": dict(self.headers),
            "body": self.body,
            "mime_type": self.mime_type,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> CapturedResponse:
        try:
            return cls(
                status=payload["status"],
                headers=payload["headers"],
                body=payload["body"],
                mime_type=payload["mime_type"],
            )
        except KeyError as exc:
            raise errors.RecordingError(
                attempted="parse CapturedResponse",
                failure="missing required field",
                values={"field": str(exc).strip("'"), "required": "status,headers,body,mime_type"},
            ) from exc


@dataclasses.dataclass(frozen=True)
class CapturedRequest:
    index: int
    method: str
    url: str
    headers: dict[str, str]
    query: dict[str, str]
    body: str | None
    mime_type: str | None
    response: CapturedResponse | None
    started_at: float

    @property
    def scheme(self) -> str:
        return urlsplit(self.url).scheme

    @property
    def host(self) -> str:
        return urlsplit(self.url).hostname or ""

    @property
    def port(self) -> int:
        parsed = urlsplit(self.url)
        if parsed.port is not None:
            return parsed.port
        return 443 if parsed.scheme == "https" else 80

    @property
    def path(self) -> str:
        return urlsplit(self.url).path

    @property
    def name(self) -> str:
        label_path = _LABEL_VARIABLE.sub(r"{\1}", self.path)
        return f"{self.method} {label_path}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "method": self.method,
            "url": self.url,
            "headers": dict(self.headers),
            "query": dict(self.query),
            "body": self.body,
            "mime_type": self.mime_type,
            "response": self.response.to_dict() if self.response is not None else None,
            "started_at": self.started_at,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> CapturedRequest:
        try:
            response_data = payload.get("response")
            return cls(
                index=payload["index"],
                method=payload["method"],
                url=payload["url"],
                headers=payload["headers"],
                query=payload["query"],
                body=payload.get("body"),
                mime_type=payload.get("mime_type"),
                response=(
                    CapturedResponse.from_dict(response_data)
                    if response_data is not None
                    else None
                ),
                started_at=payload["started_at"],
            )
        except KeyError as exc:
            raise errors.RecordingError(
                attempted="parse CapturedRequest",
                failure="missing required field",
                values={
                    "field": str(exc).strip("'"),
                    "required": "index,method,url,headers,query,started_at",
                },
            ) from exc


@dataclasses.dataclass(frozen=True)
class Flow:
    name: str
    source: str
    requests: tuple[CapturedRequest, ...]

    def __len__(self) -> int:
        return len(self.requests)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "source": self.source,
            "requests": [r.to_dict() for r in self.requests],
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Flow:
        try:
            return cls(
                name=payload["name"],
                source=payload["source"],
                requests=tuple(CapturedRequest.from_dict(r) for r in payload["requests"]),
            )
        except KeyError as exc:
            raise errors.RecordingError(
                attempted="parse Flow",
                failure="missing required field",
                values={"field": str(exc).strip("'"), "required": "name,source,requests"},
            ) from exc

    def filtered(self, predicate: Any) -> Flow:
        kept = tuple(r for r in self.requests if predicate(r))
        reindexed = tuple(
            dataclasses.replace(r, index=i) for i, r in enumerate(kept)
        )
        return dataclasses.replace(self, requests=reindexed)

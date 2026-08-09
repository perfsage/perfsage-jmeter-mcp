from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from perfsage_jmeter_mcp.correlator import signatures
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, CapturedResponse, Flow

_MIN_VALUE_LEN = 4
_BOUNDARY_CONTEXT = 20
_PATH_SEGMENT_FLOOR = 0.7

# Field / attribute names that look dynamic even when the value shape is weak
# (e.g. short cart ids like "c-9931"). Used only as a confidence boost after a
# structural reuse is confirmed — never to invent candidates on its own.
_RE_DYNAMIC_NAME = re.compile(
    r"(?i)(^|_)(id|token|csrf|nonce|session|sid|auth|jwt|key)(_|$)|_id$"
)
# Names that look like timestamps / dates even when classify() scores them opaque.
_RE_TIME_NAME = re.compile(r"(?i)(date|time|timestamp|expires|created|updated|modified)")

_RE_HTML_NAME_VALUE = re.compile(
    r'name="([^"]+)"\s+value="([^"]*)"',
    re.IGNORECASE,
)
_RE_HTML_DATA_ATTR = re.compile(
    r'\b(data-[a-zA-Z0-9_-]+)="([^"]*)"',
    re.IGNORECASE,
)
_RE_SET_COOKIE_NAME = re.compile(r"^\s*([^=\s;]+)\s*=")


@dataclass(frozen=True)
class Extractor:
    kind: str
    variable: str
    expression: str
    match_number: int = 1
    default_value: str = "NOT_FOUND"
    left_boundary: str = ""
    right_boundary: str = ""
    scope: str = "body"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "variable": self.variable,
            "expression": self.expression,
            "match_number": self.match_number,
            "default_value": self.default_value,
            "left_boundary": self.left_boundary,
            "right_boundary": self.right_boundary,
            "scope": self.scope,
        }


@dataclass(frozen=True)
class Correlation:
    variable: str
    value: str
    source_index: int
    target_indexes: tuple[int, ...]
    extractor: Extractor
    confidence: float
    kind: str
    locations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "variable": self.variable,
            "value": self.value,
            "source_index": self.source_index,
            "target_indexes": list(self.target_indexes),
            "extractor": self.extractor.to_dict(),
            "confidence": self.confidence,
            "kind": self.kind,
            "locations": list(self.locations),
        }


@dataclass(frozen=True)
class CorrelationReport:
    correlations: tuple[Correlation, ...]
    suggestions: tuple[Correlation, ...]
    cookie_managed: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "correlations": [c.to_dict() for c in self.correlations],
            "suggestions": [c.to_dict() for c in self.suggestions],
            "cookie_managed": list(self.cookie_managed),
        }


@dataclass(frozen=True)
class _Candidate:
    value: str
    json_path: str | None
    html_hint: str | None
    cookie_name: str | None
    suggested_name: str


def _is_json_mime(mime_type: str) -> bool:
    return "json" in mime_type.lower()


def _is_html_mime(mime_type: str) -> bool:
    return "html" in mime_type.lower()


def _walk_json(
    node: Any,
    path: str,
    out: list[_Candidate],
) -> None:
    if isinstance(node, dict):
        for key, child in node.items():
            child_path = f"{path}.{key}" if path else str(key)
            _walk_json(child, child_path, out)
        return
    if isinstance(node, list):
        for index, child in enumerate(node):
            child_path = f"{path}[{index}]"
            _walk_json(child, child_path, out)
        return
    if isinstance(node, bool) or node is None:
        return
    if isinstance(node, (str, int, float)):
        value = str(node)
        if len(value) < _MIN_VALUE_LEN:
            return
        dotted = path.replace("[", "_").replace("]", "")
        suggested = dotted.replace(".", "_")
        out.append(
            _Candidate(
                value=value,
                json_path=f"$.{path}" if path else "$",
                html_hint=None,
                cookie_name=None,
                suggested_name=suggested or "value",
            )
        )


def _index_json_body(body: str) -> list[_Candidate]:
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return []
    found: list[_Candidate] = []
    _walk_json(parsed, "", found)
    return found


def _boundary_around(body: str, value: str) -> tuple[str, str]:
    idx = body.find(value)
    if idx < 0:
        return "", ""
    left = body[max(0, idx - _BOUNDARY_CONTEXT) : idx]
    right = body[idx + len(value) : idx + len(value) + _BOUNDARY_CONTEXT]
    return left, right


def _index_html_body(body: str) -> list[_Candidate]:
    found: list[_Candidate] = []
    seen_values: set[str] = set()

    for match in _RE_HTML_NAME_VALUE.finditer(body):
        name, value = match.group(1), match.group(2)
        if len(value) < _MIN_VALUE_LEN or value in seen_values:
            continue
        seen_values.add(value)
        found.append(
            _Candidate(
                value=value,
                json_path=None,
                html_hint=name,
                cookie_name=None,
                suggested_name=name.replace("-", "_"),
            )
        )

    for match in _RE_HTML_DATA_ATTR.finditer(body):
        attr, value = match.group(1), match.group(2)
        if len(value) < _MIN_VALUE_LEN or value in seen_values:
            continue
        seen_values.add(value)
        suggested = attr.replace("-", "_")
        found.append(
            _Candidate(
                value=value,
                json_path=None,
                html_hint=attr,
                cookie_name=None,
                suggested_name=suggested,
            )
        )

    return found


def _index_cookies(headers: dict[str, str]) -> list[_Candidate]:
    found: list[_Candidate] = []
    for header_name, header_value in headers.items():
        if header_name.lower() != "set-cookie":
            continue
        match = _RE_SET_COOKIE_NAME.match(header_value)
        if match is None:
            continue
        cookie_name = match.group(1)
        # Value between first '=' and first ';'
        rest = header_value.split(";", 1)[0]
        if "=" not in rest:
            continue
        cookie_value = rest.split("=", 1)[1].strip()
        found.append(
            _Candidate(
                value=cookie_value,
                json_path=None,
                html_hint=None,
                cookie_name=cookie_name,
                suggested_name=cookie_name,
            )
        )
    return found


def _index_response_values(response: CapturedResponse) -> list[_Candidate]:
    candidates: list[_Candidate] = []
    candidates.extend(_index_cookies(response.headers))
    if _is_json_mime(response.mime_type) and response.body:
        candidates.extend(_index_json_body(response.body))
    elif _is_html_mime(response.mime_type) and response.body:
        candidates.extend(_index_html_body(response.body))
    return candidates


def _json_string_values(body: str) -> set[str]:
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return set()
    values: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)
        elif isinstance(node, str) and len(node) >= _MIN_VALUE_LEN:
            values.add(node)

    walk(parsed)
    return values


def _path_segments(url: str) -> list[str]:
    path = urlsplit(url).path
    return [seg for seg in path.split("/") if seg]


def _find_consumers(
    value: str,
    requests: tuple[CapturedRequest, ...],
    after_index: int,
) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for req in requests:
        if req.index <= after_index:
            continue
        for qname, qvalue in req.query.items():
            if qvalue == value:
                hits.append((req.index, f"query:{qname}"))
        for hname, hvalue in req.headers.items():
            if hvalue == value or hvalue == f"Bearer {value}":
                hits.append((req.index, f"header:{hname}"))
        if value in _path_segments(req.url):
            hits.append((req.index, "path"))
        if req.body is not None and value in _json_string_values(req.body):
            hits.append((req.index, "body"))
    return hits


def _build_extractor(candidate: _Candidate, variable: str, source_body: str) -> Extractor:
    if candidate.json_path is not None:
        return Extractor(
            kind="json",
            variable=variable,
            expression=candidate.json_path,
        )
    if candidate.html_hint is not None and not candidate.html_hint.startswith("data-"):
        expression = f'name="{candidate.html_hint}"\\s+value="([^"]+)"'
        return Extractor(
            kind="regex",
            variable=variable,
            expression=expression,
        )
    left, right = _boundary_around(source_body, candidate.value)
    return Extractor(
        kind="boundary",
        variable=variable,
        expression="",
        left_boundary=left,
        right_boundary=right,
    )


def _score_confidence(
    value: str,
    suggested_name: str,
    locations: tuple[str, ...],
) -> tuple[str, float]:
    signature = signatures.classify(value)
    confidence = signature.confidence
    kind = signature.kind

    if _RE_TIME_NAME.search(suggested_name) and kind == signatures.KIND_OPAQUE:
        return signatures.KIND_STATIC, 0.0

    if any(loc == "path" for loc in locations):
        confidence = max(confidence, _PATH_SEGMENT_FLOOR)

    if _RE_DYNAMIC_NAME.search(suggested_name):
        confidence = max(confidence, 0.65)

    # Structurally reused unknowns still surface as low-confidence suggestions.
    if confidence == 0.0 and kind == signatures.KIND_STATIC and locations:
        return kind, 0.4

    return kind, confidence


def _allocate_name(base: str, used: dict[str, int]) -> str:
    count = used.get(base, 0) + 1
    used[base] = count
    if count == 1:
        return base
    return f"{base}_{count}"


def correlate(
    flow: Flow,
    *,
    floor: float = signatures.CONFIDENCE_FLOOR,
) -> CorrelationReport:
    # Earliest response wins: first time we see a value as a non-cookie candidate,
    # that source owns it.
    claimed_values: set[str] = set()
    cookie_names: list[str] = []
    correlations: list[Correlation] = []
    suggestions: list[Correlation] = []
    used_names: dict[str, int] = {}

    for req in flow.requests:
        response = req.response
        if response is None:
            continue
        for candidate in _index_response_values(response):
            if candidate.cookie_name is not None:
                if candidate.cookie_name not in cookie_names:
                    cookie_names.append(candidate.cookie_name)
                continue
            if len(candidate.value) < _MIN_VALUE_LEN:
                continue
            if candidate.value in claimed_values:
                continue

            consumers = _find_consumers(candidate.value, flow.requests, req.index)
            if not consumers:
                continue

            claimed_values.add(candidate.value)
            target_indexes = tuple(sorted({idx for idx, _ in consumers}))
            locations = tuple(dict.fromkeys(loc for _, loc in consumers))
            kind, confidence = _score_confidence(
                candidate.value,
                candidate.suggested_name,
                locations,
            )
            variable = _allocate_name(candidate.suggested_name, used_names)
            extractor = _build_extractor(candidate, variable, response.body)
            item = Correlation(
                variable=variable,
                value=candidate.value,
                source_index=req.index,
                target_indexes=target_indexes,
                extractor=extractor,
                confidence=confidence,
                kind=kind,
                locations=locations,
            )
            if confidence >= floor:
                correlations.append(item)
            else:
                suggestions.append(item)

    return CorrelationReport(
        correlations=tuple(correlations),
        suggestions=tuple(suggestions),
        cookie_managed=tuple(cookie_names),
    )


def _replace_literal(text: str, value: str, variable: str) -> str:
    token = "${" + variable + "}"
    return text.replace(value, token)


def apply(flow: Flow, report: CorrelationReport) -> Flow:
    # Longest value first so a value that contains another is rewritten before
    # its substring can claim the shorter match.
    ordered = sorted(report.correlations, key=lambda c: len(c.value), reverse=True)
    rewritten: list[CapturedRequest] = []
    for req in flow.requests:
        url = req.url
        query = dict(req.query)
        headers = dict(req.headers)
        body = req.body
        for correlation in ordered:
            value = correlation.value
            variable = correlation.variable
            url = _replace_literal(url, value, variable)
            query = {k: _replace_literal(v, value, variable) for k, v in query.items()}
            headers = {k: _replace_literal(v, value, variable) for k, v in headers.items()}
            if body is not None:
                body = _replace_literal(body, value, variable)
        rewritten.append(
            CapturedRequest(
                index=req.index,
                method=req.method,
                url=url,
                headers=headers,
                query=query,
                body=body,
                mime_type=req.mime_type,
                response=req.response,
                started_at=req.started_at,
            )
        )
    return Flow(name=flow.name, source=flow.source, requests=tuple(rewritten))

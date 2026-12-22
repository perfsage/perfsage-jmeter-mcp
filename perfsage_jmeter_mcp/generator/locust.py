"""Locust script generation from the same correlated Flow that feeds the JMX builder.

The generated locustfile keeps the JMX sampler names, replays the correlation
extractors, carries the workload as a ``LoadTestShape`` and never contains a
recorded secret: credentials become required environment variables. Every
recorded value is written as a Python literal, so untrusted text cannot become
code.
"""

from __future__ import annotations

import html
import json
import math
import pprint
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus, unquote, unquote_plus, urlsplit

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.correlator.engine import CorrelationReport, Extractor
from perfsage_jmeter_mcp.generator.elements import request_query
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, Flow

_TOKEN = re.compile(r"\$\{([^}]+)\}")
_TOKEN_SPAN = re.compile(r"(\$\{[^}]+\})")
_JWT = re.compile(r"ey[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_JSON_STEP = re.compile(r"\.([^.\[\]]+)|\[(\d+)\]")
_WORD = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")
_XML_ELEMENT = re.compile(r"(<((?:[\w.-]+:)?([\w.-]+))(?:\s[^<>]*)?>)([^<]*)(</\2\s*>)")
_XML_CDATA_ELEMENT = re.compile(
    r"(<((?:[\w.-]+:)?([\w.-]+))(?:\s[^<>]*)?>)<!\[CDATA\[(.*?)\]\]>(</\2\s*>)", re.DOTALL
)
_XML_ATTRIBUTE = re.compile(r"(\s((?:[\w.-]+:)?([\w.-]+))\s*=\s*)([\"'])([^<>]*?)\4")
_MULTIPART_FIELD = re.compile(
    r'(Content-Disposition:[^\r\n]*?\bname="([^"]*)"([^\r\n]*)\r?\n(?:[^\r\n]+\r?\n)*\r?\n)'
    r"(.*?)(?=\r?\n--)",
    re.IGNORECASE | re.DOTALL,
)
_GRAPHQL_STRING_ARGUMENT = re.compile(
    r'([_A-Za-z][_0-9A-Za-z]*)(\s*:\s*)"((?:[^"\\\n]|\\.)*)"'
)
_DROPPED_HEADERS = frozenset({"content-length", "host", "connection", "cookie"})
# requests decodes these only with optional packages (brotli, zstandard) that
# Locust does not install, so asking for them breaks the response body.
_UNDECODABLE_ENCODINGS = frozenset({"br", "zstd"})
# A recorded secret this long is also replaced where it is copied: as another whole
# value, inside other text or percent-encoded. Shorter values collide with ordinary ones.
_MIN_COPIED_SECRET = 8
# A name made of any of these words carries a credential.
_SENSITIVE_WORDS = frozenset(
    {
        "apikey",
        "auth",
        "authorization",
        "bearer",
        "cookie",
        "credential",
        "credentials",
        "cvc",
        "cvv",
        "jwt",
        "otp",
        "pass",
        "passcode",
        "passphrase",
        "passwd",
        "password",
        "pin",
        "pwd",
        "secret",
        "session",
        "sessionid",
        "sig",
        "signature",
        "ssn",
        "token",
    }
)
# Compact (lower-case, alphanumeric) fragments that mark a credential anywhere in a name.
_SENSITIVE_FRAGMENTS = (
    "apikey",
    "password",
    "passphrase",
    "secret",
    "token",
    "accesskey",
    "privatekey",
    "creditcard",
    "cardnumber",
)
# "key" names a credential unless another word says what kind of plain key it is.
_PLAIN_KEY_WORDS = frozenset(
    {
        "cache",
        "composite",
        "dedup",
        "deduplication",
        "entity",
        "foreign",
        "group",
        "hash",
        "idempotency",
        "index",
        "item",
        "lookup",
        "natural",
        "object",
        "order",
        "partition",
        "primary",
        "public",
        "range",
        "routing",
        "row",
        "search",
        "shard",
        "sort",
        "surrogate",
        "unique",
    }
)
# A name ending in one of these words describes a credential instead of holding one.
_DESCRIPTOR_WORDS = frozenset(
    {
        "algorithm",
        "count",
        "enabled",
        "endpoint",
        "expires",
        "expiry",
        "field",
        "fields",
        "format",
        "hint",
        "kind",
        "label",
        "length",
        "method",
        "mode",
        "name",
        "policy",
        "prefix",
        "required",
        "scope",
        "strength",
        "timeout",
        "ttl",
        "type",
        "uri",
        "url",
        "version",
    }
)
# What may remain around correlation tokens in a value that is not a secret.
_SCHEME_PREFIXES = frozenset({"", "Bearer", "Token", "JWT"})


@dataclass(frozen=True)
class EnvInput:
    """An environment variable the generated locustfile reads at start-up."""

    name: str
    description: str
    secret: bool

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "secret": self.secret}


@dataclass(frozen=True)
class LocustScript:
    source: str
    required_env: tuple[EnvInput, ...]
    host: str
    origin_env: tuple[EnvInput, ...]


def _env_suffix(name: str) -> str:
    suffix = re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")
    return suffix or "VALUE"


def _is_descriptor_name(name: str) -> bool:
    words = _WORD.findall(name)
    return bool(words) and words[-1].lower() in _DESCRIPTOR_WORDS


def _is_sensitive_name(name: str) -> bool:
    if _is_descriptor_name(name):
        return False
    words = {word.lower() for word in _WORD.findall(name)}
    if "key" in words and not words & _PLAIN_KEY_WORDS:
        return True
    compact = re.sub(r"[^a-z0-9]", "", name.lower())
    return bool(words & _SENSITIVE_WORDS) or any(
        fragment in compact for fragment in _SENSITIVE_FRAGMENTS
    )


def _child_sensitive(parent_sensitive: bool, name: str) -> bool:
    """Everything under a credential key is secret, except names that describe it."""
    return (parent_sensitive and not _is_descriptor_name(name)) or _is_sensitive_name(name)


def _filtered(token: str, name: str) -> str:
    """``${ENV}`` -> ``${ENV|name}``: the generated file encodes the value with *name*."""
    return f"{token[:-1]}|{name}}}"


def _is_templated(value: str) -> bool:
    """True when *value* is only correlation tokens (plus an auth scheme word)."""
    if not _TOKEN.search(value):
        return False
    return _TOKEN.sub("", value).strip() in _SCHEME_PREFIXES


class _Secrets:
    """Replaces recorded credentials with tokens backed by environment variables."""

    def __init__(self) -> None:
        self._by_value: dict[str, str] = {}
        self._copies: dict[tuple[str, str], str] = {}
        self.inputs: dict[str, EnvInput] = {}
        self.copying = False

    def _allocate(self, name: str, description: str) -> str:
        base = f"PERFSAGE_SECRET_{_env_suffix(name)}"
        env = base
        counter = 2
        while env in self.inputs:
            env = f"{base}_{counter}"
            counter += 1
        self.inputs[env] = EnvInput(name=env, description=description, secret=True)
        return env

    def token(self, value: str, *, name: str, where: str) -> str:
        env = self._by_value.get(value)
        if env is None:
            env = self._allocate(name, where)
            self._by_value[value] = env
        return "${" + env + "}"

    def match(
        self, name: str, value: str, *, where: str, sensitive: bool = False
    ) -> str | None:
        """Token for a whole value that is a credential, or equals one seen before.

        A copy under another name gets its own variable, so changing the secret
        does not silently change, say, a username that happened to match it.
        """
        if not value or _is_templated(value):
            return None
        if sensitive or _is_sensitive_name(name):
            return self.token(value, name=name, where=where)
        original = self._by_value.get(value)
        if original is None or not self.copying or len(value) < _MIN_COPIED_SECRET:
            return None
        key = (value, _env_suffix(name))
        env = self._copies.get(key)
        if env is None:
            env = self._allocate(name, f"{where} (recorded with the same value as {original})")
            self._copies[key] = env
        return "${" + env + "}"

    def field(self, name: str, value: str, *, where: str, sensitive: bool = False) -> str:
        token = self.match(name, value, where=where, sensitive=sensitive)
        return token if token is not None else self.text(value, where=where)

    def text(self, text: str, *, where: str, escape: str = "") -> str:
        """Replace known secrets and JWTs inside free text, leaving ${...} tokens alone.

        Percent-encoded copies are replaced too, and re-encoded the same way when the
        file renders them; *escape* names the encoding for plain copies (``json``
        inside a JSON string).
        """
        forms: dict[str, str] = {}
        for value, env in self._by_value.items():
            if len(value) < _MIN_COPIED_SECRET:
                continue
            token = "${" + env + "}"
            forms.setdefault(value, _filtered(token, escape) if escape else token)
            encodings = ((quote(value, safe=""), "url"), (quote_plus(value, safe=""), "form"))
            for encoded, encoding in encodings:
                if encoded != value:
                    forms.setdefault(encoded, _filtered(token, encoding))
        known = (
            re.compile("|".join(map(re.escape, sorted(forms, key=len, reverse=True))))
            if forms
            else None
        )
        pieces = _TOKEN_SPAN.split(text)
        for index in range(0, len(pieces), 2):
            piece = pieces[index]
            if known is not None:
                piece = known.sub(lambda hit: forms[hit.group(0)], piece)
            pieces[index] = _JWT.sub(
                lambda hit: self.token(hit.group(0), name="jwt", where=where), piece
            )
        return "".join(pieces)


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}"


def _require_host(request: CapturedRequest) -> None:
    parts = urlsplit(request.url)
    if not parts.scheme or not parts.netloc or "${" in parts.netloc:
        raise errors.ScriptGenerationError(
            attempted="build locustfile",
            failure="request URL has no host",
            values={
                "request": request.name,
                "url": request.url,
                "hint": "pass base_url to import_traffic",
            },
        )


def _expected_status(request: CapturedRequest) -> int:
    if request.response is not None and 200 <= request.response.status < 300:
        return request.response.status
    return 200


def _json_steps(expression: str) -> list[str | int]:
    if not expression.startswith("$"):
        raise errors.ScriptGenerationError(
            attempted="translate JSON extractor for Locust",
            failure="JSON path must start with $",
            values={"expression": expression},
        )
    rest = expression[1:]
    steps: list[str | int] = []
    position = 0
    for match in _JSON_STEP.finditer(rest):
        if match.start() != position:
            break
        steps.append(match.group(1) if match.group(1) is not None else int(match.group(2)))
        position = match.end()
    if position != len(rest):
        raise errors.ScriptGenerationError(
            attempted="translate JSON extractor for Locust",
            failure="unsupported JSON path (only .key and [index] steps)",
            values={"expression": expression},
        )
    return steps


def _extract_rule(extractor: Extractor) -> dict[str, Any]:
    if extractor.match_number < 1:
        raise errors.ScriptGenerationError(
            attempted="translate extractor for Locust",
            failure="match_number must be 1 or greater",
            values={"variable": extractor.variable, "match_number": extractor.match_number},
        )
    rule: dict[str, Any] = {
        "variable": extractor.variable,
        "kind": extractor.kind,
        "scope": extractor.scope,
        "match": extractor.match_number,
        "default": extractor.default_value,
    }
    if extractor.kind == "json":
        rule["path"] = _json_steps(extractor.expression)
    elif extractor.kind == "regex":
        try:
            re.compile(extractor.expression)
        except re.error as exc:
            raise errors.ScriptGenerationError(
                attempted="translate regex extractor for Locust",
                failure="expression is not a valid Python regular expression",
                values={"expression": extractor.expression, "error": str(exc)},
            ) from exc
        rule["pattern"] = extractor.expression
    elif extractor.kind == "boundary":
        rule["left"] = extractor.left_boundary
        rule["right"] = extractor.right_boundary
    else:
        raise errors.ScriptGenerationError(
            attempted="translate extractor for Locust",
            failure="unsupported extractor kind",
            values={"kind": extractor.kind, "variable": extractor.variable},
        )
    return rule


def _content_type(request: CapturedRequest, headers: dict[str, str]) -> str:
    for name, value in headers.items():
        if name.lower() == "content-type":
            return value.lower()
    return (request.mime_type or "").lower()


def _scrub_json(
    node: Any,
    secrets: _Secrets,
    where: str,
    numbers: list[str],
    *,
    key: str = "",
    sensitive: bool = False,
) -> Any:
    """Scrub a parsed JSON body; everything under a sensitive key is a secret."""
    if isinstance(node, dict):
        return {
            name: _scrub_json(
                child,
                secrets,
                where,
                numbers,
                key=str(name),
                sensitive=_child_sensitive(sensitive, str(name)),
            )
            for name, child in node.items()
        }
    if isinstance(node, list):
        return [
            _scrub_json(child, secrets, where, numbers, key=key, sensitive=sensitive)
            for child in node
        ]
    described = f'"{key}" in {where}' if key else where
    if isinstance(node, str):
        if key == "query" and not sensitive and "{" in node:
            return _scrub_graphql(node, secrets, described)
        return secrets.field(key, node, where=described, sensitive=sensitive)
    if sensitive and isinstance(node, (int, float)) and not isinstance(node, bool):
        token = secrets.token(json.dumps(node), name=key, where=described)
        numbers.append(token[2:-1])
        return token
    return node


def _scrub_graphql(query: str, secrets: _Secrets, where: str) -> str:
    """Scrub credential-named string arguments written inline in a GraphQL document."""

    def argument(hit: re.Match[str]) -> str:
        try:
            value = json.loads(f'"{hit.group(3)}"')
        except json.JSONDecodeError:
            return hit.group(0)
        token = secrets.match(hit.group(1), value, where=f"argument {hit.group(1)} in {where}")
        if token is None:
            return hit.group(0)
        return f'{hit.group(1)}{hit.group(2)}"{_filtered(token, "json")}"'

    return secrets.text(_GRAPHQL_STRING_ARGUMENT.sub(argument, query), where=where)


def _has_non_finite(node: Any) -> bool:
    if isinstance(node, float):
        return not math.isfinite(node)
    if isinstance(node, dict):
        return any(_has_non_finite(child) for child in node.values())
    if isinstance(node, list):
        return any(_has_non_finite(child) for child in node)
    return False


def _scrub_json_text(body: str, parsed: Any, secrets: _Secrets, where: str) -> str:
    """Scrub a JSON body in place, for bodies that json.dumps cannot write back unchanged.

    NaN, Infinity and out-of-range numbers such as 1e999 are sent as recorded, like the
    JMX sends them.
    """
    found: dict[str, tuple[str, str]] = {}

    def visit(node: Any, key: str, sensitive: bool) -> None:
        if isinstance(node, dict):
            for name, child in node.items():
                visit(child, str(name), _child_sensitive(sensitive, str(name)))
        elif isinstance(node, list):
            for child in node:
                visit(child, key, sensitive)
        elif isinstance(node, str):
            described = f'"{key}" in {where}' if key else where
            token = secrets.match(key, node, where=described, sensitive=sensitive)
            if token is not None:
                found[node] = (token, key)
        elif sensitive and isinstance(node, (int, float)) and not isinstance(node, bool):
            raise errors.ScriptGenerationError(
                attempted="scrub a JSON body for Locust",
                failure="cannot scrub a numeric secret in a JSON body with non-finite numbers",
                values={"request": where, "field": key},
            )

    visit(parsed, "", False)
    for value, (token, key) in found.items():
        literals = {json.dumps(value), json.dumps(value, ensure_ascii=False)}
        if not any(literal in body for literal in literals):
            raise errors.ScriptGenerationError(
                attempted="scrub a JSON body with non-finite numbers for Locust",
                failure="the secret is written with JSON escapes and cannot be replaced in place",
                values={"request": where, "field": key},
            )
        for literal in literals:
            body = body.replace(literal, f'"{_filtered(token, "json")}"')
    return secrets.text(body, where=where, escape="json")


def _scrub_form(body: str, secrets: _Secrets, where: str) -> str:
    pieces: list[str] = []
    for piece in body.split("&"):
        raw_name, sep, raw_value = piece.partition("=")
        name = unquote_plus(raw_name)
        token = None
        if sep:
            token = secrets.match(name, unquote_plus(raw_value), where=f'"{name}" in {where}')
        value = token if token is not None else secrets.text(raw_value, where=where)
        pieces.append(f"{raw_name}{sep}{value}")
    return "&".join(pieces)


def _scrub_xml(body: str, secrets: _Secrets, where: str) -> str:
    def cdata(hit: re.Match[str]) -> str:
        token = secrets.match(hit.group(3), hit.group(4), where=f"<{hit.group(2)}> in {where}")
        if token is None:
            return hit.group(0)
        return f"{hit.group(1)}{token}{hit.group(5)}"

    def element(hit: re.Match[str]) -> str:
        token = secrets.match(
            hit.group(3), html.unescape(hit.group(4)), where=f"<{hit.group(2)}> in {where}"
        )
        text = token if token is not None else hit.group(4)
        return f"{hit.group(1)}{text}{hit.group(5)}"

    def attribute(hit: re.Match[str]) -> str:
        token = secrets.match(
            hit.group(3),
            html.unescape(hit.group(5)),
            where=f'attribute "{hit.group(2)}" in {where}',
        )
        value = token if token is not None else hit.group(5)
        return f"{hit.group(1)}{hit.group(4)}{value}{hit.group(4)}"

    body = _XML_ELEMENT.sub(element, _XML_CDATA_ELEMENT.sub(cdata, body))
    return secrets.text(_XML_ATTRIBUTE.sub(attribute, body), where=where)


def _scrub_multipart(body: str, secrets: _Secrets, where: str) -> str:
    def part(hit: re.Match[str]) -> str:
        if "filename=" in hit.group(3).lower():
            return hit.group(0)
        token = secrets.match(hit.group(2), hit.group(4), where=f'"{hit.group(2)}" in {where}')
        return f"{hit.group(1)}{token if token is not None else hit.group(4)}"

    return secrets.text(_MULTIPART_FIELD.sub(part, body), where=where)


def _scrub_body(
    body: str, content_type: str, secrets: _Secrets, where: str
) -> tuple[Any, str, list[str]]:
    """Return the scrubbed body, how its inputs are rendered, and its numeric inputs."""
    where = f"the body of {where}"
    if "x-www-form-urlencoded" in content_type:
        return _scrub_form(body, secrets, where), "form", []
    if "multipart/form-data" in content_type:
        return _scrub_multipart(body, secrets, where), "raw", []
    if "json" in content_type:
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            return secrets.text(body, where=where), "raw", []
        if _has_non_finite(parsed):
            return _scrub_json_text(body, parsed, secrets, where), "raw", []
        numbers: list[str] = []
        scrubbed = _scrub_json(parsed, secrets, where, numbers)
        if scrubbed == parsed and not _TOKEN.search(body):
            return body, "raw", []
        return scrubbed, "json", numbers
    if "xml" in content_type or body.lstrip().startswith("<"):
        return _scrub_xml(body, secrets, where), "xml", []
    return secrets.text(body, where=where), "raw", []


def _decodable_encodings(value: str) -> str:
    kept = [
        item.strip()
        for item in value.split(",")
        if item.strip() and item.split(";")[0].strip().lower() not in _UNDECODABLE_ENCODINGS
    ]
    return ", ".join(kept)


def _step(
    request: CapturedRequest,
    extractors: list[Extractor],
    *,
    origins: dict[str, str | None],
    secrets: _Secrets,
) -> dict[str, Any]:
    where = request.name
    parts = urlsplit(request.url)
    headers: dict[str, str] = {}
    for name, value in request.headers.items():
        lowered = name.lower()
        if name.startswith(":") or lowered in _DROPPED_HEADERS:
            continue
        if lowered == "accept-encoding":
            value = _decodable_encodings(value)
            if not value:
                continue
        headers[name] = secrets.field(name, value, where=f"the {name} header of {where}")
    query: list[str] = []
    for name, value in request_query(request).items():
        described = f'query "{name}" of {where}'
        token = secrets.match(name, unquote_plus(value), where=described)
        if token is None:
            token = secrets.text(value, where=described)
        query.append(f"{name}={token}")
    body: Any = None
    body_kind = "raw"
    numbers: list[str] = []
    if request.body is not None:
        content_type = _content_type(request, headers)
        body, body_kind, numbers = _scrub_body(request.body, content_type, secrets, where)
        if request.mime_type and not any(name.lower() == "content-type" for name in headers):
            headers["Content-Type"] = request.mime_type
    auth: list[str] | None = None
    if parts.username is not None:
        password = unquote(parts.password or "")
        auth = [
            unquote(parts.username),
            secrets.token(password, name="url password", where=f"the URL password of {where}")
            if password
            else "",
        ]
    return {
        "name": request.name,
        "method": request.method,
        "origin": origins[_origin(request.url)],
        "url": secrets.text(parts.path or "/", where=f"the URL of {where}"),
        "query": "&".join(query),
        "auth": auth,
        "headers": headers,
        "body": body,
        "body_kind": body_kind,
        "numbers": numbers,
        "expect": _expected_status(request),
        "extract": [_extract_rule(extractor) for extractor in extractors],
    }


def _strings(node: Any) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for key, child in node.items():
            yield from _strings(key)
            yield from _strings(child)
    elif isinstance(node, list):
        for child in node:
            yield from _strings(child)


def _spawn_rate(users: int, seconds: int) -> float:
    if seconds <= 0:
        return float(users)
    return max(0.001, round(users / seconds, 3))


def _stages(profile: WorkloadProfile) -> list[tuple[int, int, float]]:
    """(end second, users, spawn rate) rows mirroring the JMX thread group."""
    threads = profile.threads
    duration = profile.duration_seconds
    ramp = profile.ramp_up_seconds
    if profile.strategy == "stress":
        if ramp <= 0:
            return [(duration, threads, float(threads))]
        step = max(1, threads // 10)
        count = math.ceil(threads / step)
        rate = float(step)
        rows = [(index * ramp, min(threads, index * step), rate) for index in range(1, count)]
        rows.append(((count - 1) * ramp + duration, threads, rate))
        return rows
    if profile.strategy == "burst":
        burst_threads = int(profile.burst_threads or 0)
        burst_end = int(profile.burst_start_seconds or 0) + int(
            profile.burst_duration_seconds or 0
        )
        burst_start = int(profile.burst_start_seconds or 0)
        rows = []
        if burst_start > 0:
            rows.append((burst_start, threads, float(threads)))
        rows.append((burst_end, burst_threads, float(burst_threads)))
        if burst_end < duration:
            rows.append((duration, threads, float(burst_threads)))
        return rows
    return [(duration, threads, _spawn_rate(threads, ramp))]


def _describe_load(profile: WorkloadProfile) -> str:
    if profile.strategy == "burst":
        return (
            f"burst, {profile.threads} users for {profile.duration_seconds} s with "
            f"{profile.burst_threads} users from {int(profile.burst_start_seconds or 0)} s "
            f"for {profile.burst_duration_seconds} s"
        )
    if profile.strategy == "stress":
        return (
            f"stress, up to {profile.threads} users in steps every "
            f"{profile.ramp_up_seconds} s, then {profile.duration_seconds} s at the top"
        )
    return (
        f"{profile.strategy}, {profile.threads} users, ramp-up {profile.ramp_up_seconds} s, "
        f"{profile.duration_seconds} s in total"
    )


def _docstring_text(text: str) -> str:
    """Text that cannot end or break the docstring it is written into."""
    return text.encode("unicode_escape").decode("ascii").replace('"', '\\"')


def _literal(value: Any) -> str:
    return pprint.pformat(value, width=96, sort_dicts=False)


_TEMPLATE = '''"""Locust load test generated by PerfSage JMeter MCP.

Run it with:  locust -f <this file> --headless
LOAD describes the load and STAGES carries it; edit STAGES (or regenerate) to change it.
--host replaces HOST, the origin of the first recorded request, and nothing else.
Requests to the other recorded origins go to ORIGINS: set the environment
variable named there to send them somewhere else.
Recorded credentials are not in this file: INPUTS names the environment
variables that supply them, and the file refuses to start without them.

Origins after HOST, numbered in order of first appearance:
__ORIGIN_LINES__
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, quote_plus, urlsplit
from xml.sax.saxutils import escape

import gevent
from locust import HttpUser, LoadTestShape, constant, task
from locust.exception import StopUser

FLOW_NAME = __FLOW_NAME__
LOAD = __LOAD__
# Origin of the first recorded request; --host replaces it.
HOST = __HOST__
# Environment variable -> recorded origin (its default), for every other origin.
ORIGINS: dict[str, str] = __ORIGINS__
# (end of the stage in seconds since start, users, spawn rate in users per second)
STAGES: list[tuple[int, int, float]] = __STAGES__
THINK_TIME_SECONDS = __THINK__
# Flow iterations per user; -1 repeats the flow until the last stage ends.
ITERATIONS = __ITERATIONS__
# Template name -> environment variable that supplies it.
INPUTS: dict[str, str] = __INPUTS__
INPUT_HELP: dict[str, str] = __INPUT_HELP__
# Correlation variables and the value used when extraction fails.
DEFAULTS: dict[str, str] = __DEFAULTS__
STEPS: list[dict[str, Any]] = __STEPS__

_TOKEN = re.compile(r"\\$\\{([^}]+)\\}")


def _load_inputs() -> dict[str, str]:
    missing = sorted(env for env in INPUTS.values() if env not in os.environ)
    if missing:
        detail = "; ".join(f"{env} ({INPUT_HELP[env]})" for env in missing)
        raise RuntimeError(f"Set these environment variables before running: {detail}")
    return {name: os.environ[env] for name, env in INPUTS.items()}


def _is_origin(value: str) -> bool:
    parts = urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme in ("http", "https")
        and bool(parts.hostname)
        and port != 0
        and "@" not in parts.netloc
        and value == f"{parts.scheme}://{parts.netloc}"
    )


def _load_origins() -> dict[str, str]:
    origins = {}
    for env, recorded in ORIGINS.items():
        value = os.environ.get(env, recorded).rstrip("/")
        if not _is_origin(value):
            raise RuntimeError(
                f"{env} must be an origin such as https://host:port (port 1-65535), got {value!r}"
            )
        origins[env] = value
    return origins


_INPUT_VALUES = _load_inputs()
_ORIGIN_VALUES = _load_origins()


def _render(
    template: str, values: dict[str, str], encode: Callable[[str], str] | None = None
) -> str:
    """Substitute ${name} tokens; encode only applies to values from INPUTS.

    ${name|url}, ${name|form} and ${name|json} insert an input percent-encoded,
    form-encoded or escaped for a JSON or GraphQL string, as it was recorded.
    """

    def replace(match: re.Match[str]) -> str:
        name, _, encoding = match.group(1).partition("|")
        if encoding in _ENCODINGS and name in INPUTS:
            return _ENCODINGS[encoding](values[name])
        name = match.group(1)
        value = values[name]
        return encode(value) if encode is not None and name in INPUTS else value

    return _TOKEN.sub(replace, template)


def _xml_escape(value: str) -> str:
    return escape(value, {'"': "&quot;", "\'": "&apos;"})


_ENCODINGS: dict[str, Callable[[str], str]] = {
    "url": lambda value: quote(value, safe=""),
    "form": lambda value: quote_plus(value, safe=""),
    "json": lambda value: json.dumps(value, ensure_ascii=False)[1:-1],
}


def _number(name: str, text: str) -> int | float:
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        raise RuntimeError(
            f"{INPUTS[name]} must be a number for the JSON body, got {text!r}"
        ) from None


def _render_json(node: Any, values: dict[str, str], numbers: list[str]) -> Any:
    if isinstance(node, dict):
        return {
            _render(key, values): _render_json(child, values, numbers)
            for key, child in node.items()
        }
    if isinstance(node, list):
        return [_render_json(child, values, numbers) for child in node]
    if isinstance(node, str):
        whole = _TOKEN.fullmatch(node)
        if whole is not None and whole.group(1) in numbers:
            return _number(whole.group(1), values[whole.group(1)])
        return _render(node, values)
    return node


def _body(step: dict[str, Any], values: dict[str, str]) -> bytes | None:
    body = step["body"]
    if body is None:
        return None
    kind = step["body_kind"]
    if kind == "json":
        rendered = _render_json(body, values, step["numbers"])
        return json.dumps(rendered, separators=(",", ":"), ensure_ascii=False).encode()
    if kind == "form":
        return _render(body, values, quote_plus).encode()
    if kind == "xml":
        return _render(body, values, _xml_escape).encode()
    return _render(body, values).encode()


def _json_value(text: str, path: list[str | int]) -> str | None:
    try:
        node: Any = json.loads(text)
    except ValueError:
        return None
    for step in path:
        if isinstance(step, int):
            if not isinstance(node, list) or step >= len(node):
                return None
        elif not isinstance(node, dict) or step not in node:
            return None
        node = node[step]
    if node is None:
        return None
    if isinstance(node, bool):
        return "true" if node else "false"
    if isinstance(node, (dict, list)):
        return json.dumps(node)
    return str(node)


def _regex_value(text: str, pattern: str, match: int) -> str | None:
    found = list(re.finditer(pattern, text))
    if len(found) < match:
        return None
    hit = found[match - 1]
    return hit.group(1) if hit.re.groups else hit.group(0)


def _boundary_value(text: str, left: str, right: str, match: int) -> str | None:
    start = 0
    value = None
    for _ in range(match):
        begin = text.find(left, start)
        if begin < 0:
            return None
        begin += len(left)
        end = text.find(right, begin) if right else len(text)
        if end < 0:
            return None
        value = text[begin:end]
        start = max(end + len(right), begin + 1)
    return value


def _extract(response: Any, rule: dict[str, Any]) -> str | None:
    if rule["scope"] == "headers":
        text = "\\n".join(f"{name}: {value}" for name, value in response.headers.items())
    else:
        text = response.text or ""
    if rule["kind"] == "json":
        return _json_value(text, rule["path"])
    if rule["kind"] == "regex":
        return _regex_value(text, rule["pattern"], rule["match"])
    return _boundary_value(text, rule["left"], rule["right"], rule["match"])


class FlowShape(LoadTestShape):
    """Follows STAGES, then stops the test."""

    def tick(self) -> tuple[int, float] | None:
        run_time = self.get_run_time()
        for end, users, spawn_rate in STAGES:
            if run_time < end:
                return users, spawn_rate
        return None


class FlowUser(HttpUser):
    """Replays the recorded flow in order, one iteration per task run."""

    host = HOST
    wait_time = constant(0)

    def on_start(self) -> None:
        self.values: dict[str, str] = {**DEFAULTS, **_INPUT_VALUES}
        self.iterations = 0

    @task
    def flow(self) -> None:
        if 0 <= ITERATIONS <= self.iterations:
            raise StopUser()
        self.iterations += 1
        for step in STEPS:
            if THINK_TIME_SECONDS > 0:
                gevent.sleep(THINK_TIME_SECONDS)
            self._send(step)

    def _send(self, step: dict[str, Any]) -> None:
        values = self.values
        # The query goes out exactly as recorded, like the JMX: never re-encoded.
        url = _render(step["url"], values)
        if step["query"]:
            url = f"{url}?{_render(step['query'], values, quote_plus)}"
        if step["origin"] is not None:
            url = _ORIGIN_VALUES[step["origin"]] + url
        auth = step["auth"]
        with self.client.request(
            step["method"],
            url,
            name=step["name"],
            headers={
                _render(name, values): _render(value, values)
                for name, value in step["headers"].items()
            },
            data=_body(step, values),
            auth=None if auth is None else (_render(auth[0], values), _render(auth[1], values)),
            catch_response=True,
        ) as response:
            problems = []
            if response.status_code != step["expect"]:
                problems.append(f"expected HTTP {step['expect']}, got {response.status_code}")
            for rule in step["extract"]:
                value = _extract(response, rule)
                if value is None:
                    values[rule["variable"]] = rule["default"]
                    problems.append(f"correlation {rule['variable']} not found")
                else:
                    values[rule["variable"]] = value
            if problems:
                response.failure("; ".join(problems))
            else:
                response.success()
'''


def build_locustfile(
    flow: Flow,
    report: CorrelationReport,
    profile: WorkloadProfile,
) -> LocustScript:
    profile.validate()
    if len(flow) == 0:
        raise errors.ScriptGenerationError(
            attempted="build locustfile",
            failure="flow has no requests",
            values={"flow_name": flow.name, "source": flow.source},
        )
    if profile.throughput_rpm is not None:
        raise errors.ScriptGenerationError(
            attempted="build locustfile",
            failure="throughput_rpm is not supported for Locust; use threads and think_time_ms",
            values={"throughput_rpm": profile.throughput_rpm},
        )
    for request in flow.requests:
        _require_host(request)

    host = _origin(flow.requests[0].url)
    origins: dict[str, str | None] = {host: None}
    origin_env: list[EnvInput] = []
    for request in flow.requests:
        origin = _origin(request.url)
        if origin not in origins:
            env = f"PERFSAGE_ORIGIN_{len(origins) + 1}"
            origins[origin] = env
            origin_env.append(
                EnvInput(
                    name=env,
                    description=f"origin first used by {request.name} (recorded: {origin})",
                    secret=False,
                )
            )
    by_source: dict[int, list[Extractor]] = {}
    defaults: dict[str, str] = {}
    for correlation in report.correlations:
        by_source.setdefault(correlation.source_index, []).append(correlation.extractor)
        defaults[correlation.variable] = correlation.extractor.default_value

    secrets = _Secrets()
    steps: list[dict[str, Any]] = []
    # The first pass finds every secret by name; the second also scrubs copies of
    # them, including copies recorded before the secret itself.
    for copying in (False, True):
        secrets.copying = copying
        steps = [
            _step(request, by_source.get(request.index, []), origins=origins, secrets=secrets)
            for request in flow.requests
        ]

    referenced: list[str] = []
    for step in steps:
        for field in ("url", "query", "auth", "headers", "body"):
            for text in _strings(step[field]):
                for name in _TOKEN.findall(text):
                    base, _, encoding = name.partition("|")
                    in_secrets = encoding in ("url", "form", "json") and base in secrets.inputs
                    referenced.append(base if in_secrets else name)

    inputs: dict[str, str] = {}
    env_inputs: dict[str, EnvInput] = {}
    for name in dict.fromkeys(referenced):
        if name in defaults:
            continue
        if name in secrets.inputs:
            inputs[name] = name
            env_inputs[name] = secrets.inputs[name]
            continue
        env = f"PERFSAGE_VAR_{_env_suffix(name)}"
        if env in env_inputs:
            raise errors.ScriptGenerationError(
                attempted="build locustfile",
                failure="two template variables map to the same environment variable",
                values={"variable": name, "env": env},
            )
        inputs[name] = env
        env_inputs[env] = EnvInput(
            name=env, description=f"value of ${{{name}}} (not recorded)", secret=False
        )
    clashes = sorted(set(defaults) & set(inputs))
    if clashes:
        raise errors.ScriptGenerationError(
            attempted="build locustfile",
            failure="correlation variables clash with input names",
            values={"names": ",".join(clashes)},
        )

    iterations = profile.loops if profile.strategy in ("fixed", "ramp") else -1
    origin_lines = "\n".join(
        f"    {env} = {_docstring_text(origin)}"
        for origin, env in origins.items()
        if env is not None
    )
    replacements = {
        "__ORIGIN_LINES__": origin_lines or "    (none: every request goes to HOST)",
        "__FLOW_NAME__": _literal(flow.name),
        "__LOAD__": _literal(_describe_load(profile)),
        "__HOST__": _literal(host),
        "__ORIGINS__": _literal(
            {env: origin for origin, env in origins.items() if env is not None}
        ),
        "__STAGES__": _literal(_stages(profile)),
        "__THINK__": _literal(profile.think_time_ms / 1000),
        "__ITERATIONS__": _literal(iterations),
        "__INPUTS__": _literal(inputs),
        "__INPUT_HELP__": _literal({env: item.description for env, item in env_inputs.items()}),
        "__DEFAULTS__": _literal(defaults),
        "__STEPS__": _literal(steps),
    }
    # One pass, so text inserted for one marker is never scanned for another.
    markers = re.compile("|".join(map(re.escape, replacements)))
    source = markers.sub(lambda match: replacements[match.group(0)], _TEMPLATE)
    return LocustScript(
        source=source,
        required_env=tuple(env_inputs.values()),
        host=host,
        origin_env=tuple(origin_env),
    )


def write_locustfile(
    flow: Flow,
    report: CorrelationReport,
    profile: WorkloadProfile,
    *,
    path: Path,
) -> LocustScript:
    script = build_locustfile(flow, report, profile)
    path.write_text(script.source, encoding="utf-8")
    return script

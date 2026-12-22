"""Locust script generation from the same correlated Flow that feeds the JMX builder.

The generated locustfile keeps the JMX sampler names, replays the correlation
extractors, carries the workload as a ``LoadTestShape`` and never contains a
recorded secret: credentials become required environment variables.
"""

from __future__ import annotations

import json
import math
import pprint
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote_plus, urlsplit

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.correlator.engine import CorrelationReport, Extractor
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, Flow

_TOKEN = re.compile(r"\$\{([^}]+)\}")
_JWT = re.compile(r"ey[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_JSON_STEP = re.compile(r"\.([^.\[\]]+)|\[(\d+)\]")
_WORD = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")
_DROPPED_HEADERS = frozenset({"content-length", "host", "connection", "cookie"})
# A name made of any of these words carries a credential.
_SENSITIVE_WORDS = frozenset(
    {
        "apikey",
        "auth",
        "authorization",
        "bearer",
        "credential",
        "credentials",
        "jwt",
        "key",
        "otp",
        "pass",
        "passcode",
        "passwd",
        "password",
        "pin",
        "pwd",
        "secret",
        "session",
        "sessionid",
        "sig",
        "signature",
        "token",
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


def _env_suffix(name: str) -> str:
    suffix = re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")
    return suffix or "VALUE"


def _is_sensitive_name(name: str) -> bool:
    words = {word.lower() for word in _WORD.findall(name)}
    compact = re.sub(r"[^a-z0-9]", "", name.lower())
    return bool(words & _SENSITIVE_WORDS) or any(
        marker in compact for marker in ("apikey", "password", "secret", "token")
    )


def _is_templated(value: str) -> bool:
    """True when *value* is only correlation tokens (plus an auth scheme word)."""
    if not _TOKEN.search(value):
        return False
    return _TOKEN.sub("", value).strip() in _SCHEME_PREFIXES


class _Secrets:
    """Replaces recorded credentials with tokens backed by environment variables."""

    def __init__(self) -> None:
        self._by_value: dict[str, str] = {}
        self.inputs: dict[str, EnvInput] = {}

    def token(self, value: str, *, name: str, where: str) -> str:
        env = self._by_value.get(value)
        if env is None:
            base = f"PERFSAGE_SECRET_{_env_suffix(name)}"
            env = base
            counter = 2
            while env in self.inputs:
                env = f"{base}_{counter}"
                counter += 1
            self._by_value[value] = env
            self.inputs[env] = EnvInput(name=env, description=where, secret=True)
        return "${" + env + "}"

    def named(self, name: str, value: str, *, where: str) -> str:
        if value and _is_sensitive_name(name) and not _is_templated(value):
            return self.token(value, name=name, where=where)
        return self.scrub_jwts(value, where=where)

    def scrub_jwts(self, text: str, *, where: str) -> str:
        return _JWT.sub(lambda match: self.token(match.group(0), name="jwt", where=where), text)


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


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


def _query_pairs(request: CapturedRequest) -> list[tuple[str, str]]:
    if request.query:
        return list(request.query.items())
    return parse_qsl(urlsplit(request.url).query, keep_blank_values=True)


def _content_type(request: CapturedRequest, headers: dict[str, str]) -> str:
    for name, value in headers.items():
        if name.lower() == "content-type":
            return value.lower()
    return (request.mime_type or "").lower()


def _scrub_json(node: Any, secrets: _Secrets, where: str) -> Any:
    if isinstance(node, dict):
        scrubbed: dict[str, Any] = {}
        for key, child in node.items():
            if isinstance(child, str):
                scrubbed[key] = secrets.named(str(key), child, where=f'"{key}" in {where}')
            else:
                scrubbed[key] = _scrub_json(child, secrets, where)
        return scrubbed
    if isinstance(node, list):
        return [_scrub_json(child, secrets, where) for child in node]
    if isinstance(node, str):
        return secrets.scrub_jwts(node, where=where)
    return node


def _scrub_form(body: str, secrets: _Secrets, where: str) -> str:
    pieces: list[str] = []
    for piece in body.split("&"):
        raw_name, sep, raw_value = piece.partition("=")
        name = unquote_plus(raw_name)
        if sep and raw_value and _is_sensitive_name(name) and not _is_templated(raw_value):
            raw_value = secrets.token(
                unquote_plus(raw_value), name=name, where=f'"{name}" in {where}'
            )
        else:
            raw_value = secrets.scrub_jwts(raw_value, where=where)
        pieces.append(f"{raw_name}{sep}{raw_value}")
    return "&".join(pieces)


def _scrub_body(
    body: str, content_type: str, secrets: _Secrets, where: str
) -> tuple[str, bool]:
    """Return the body with secrets replaced, and whether it is form-encoded."""
    if "x-www-form-urlencoded" in content_type:
        return _scrub_form(body, secrets, f"the body of {where}"), True
    if "json" in content_type:
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            return secrets.scrub_jwts(body, where=f"the body of {where}"), False
        scrubbed = _scrub_json(parsed, secrets, f"the body of {where}")
        if scrubbed == parsed:
            return body, False
        return json.dumps(scrubbed, separators=(",", ":"), ensure_ascii=False), False
    return secrets.scrub_jwts(body, where=f"the body of {where}"), False


def _step(
    request: CapturedRequest,
    extractors: list[Extractor],
    *,
    host: str,
    secrets: _Secrets,
) -> dict[str, Any]:
    where = request.name
    parts = urlsplit(request.url)
    path = parts.path or "/"
    url = path if _origin(request.url) == host else f"{_origin(request.url)}{path}"
    headers: dict[str, str] = {}
    for name, value in request.headers.items():
        if name.startswith(":") or name.lower() in _DROPPED_HEADERS:
            continue
        headers[name] = secrets.named(name, value, where=f"the {name} header of {where}")
    params = [
        [name, secrets.named(name, value, where=f'query "{name}" of {where}')]
        for name, value in _query_pairs(request)
    ]
    body: str | None = None
    form = False
    if request.body is not None:
        content_type = _content_type(request, headers)
        body, form = _scrub_body(request.body, content_type, secrets, where)
        if request.mime_type and not any(name.lower() == "content-type" for name in headers):
            headers["Content-Type"] = request.mime_type
    return {
        "name": request.name,
        "method": request.method,
        "url": secrets.scrub_jwts(url, where=f"the URL of {where}"),
        "params": params,
        "headers": headers,
        "body": body,
        "form": form,
        "expect": _expected_status(request),
        "extract": [_extract_rule(extractor) for extractor in extractors],
    }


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


def _literal(value: Any) -> str:
    return pprint.pformat(value, width=96, sort_dicts=False)


_TEMPLATE = '''"""Locust load test generated by PerfSage JMeter MCP.

Load: __LOAD__.
Run it with:  locust -f <this file> --headless
Override the target with --host. Edit STAGES (or regenerate) to change the load.
Recorded credentials are not in this file: INPUTS names the environment
variables that supply them, and the file refuses to start without them.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any
from urllib.parse import quote_plus

import gevent
from locust import HttpUser, LoadTestShape, constant, task
from locust.exception import StopUser

FLOW_NAME = __FLOW_NAME__
HOST = __HOST__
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


_INPUT_VALUES = _load_inputs()


def _render(template: str, values: dict[str, str], *, form: bool = False) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        value = values[name]
        return quote_plus(value) if form and name in INPUTS else value

    return _TOKEN.sub(replace, template)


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
        body = step["body"]
        with self.client.request(
            step["method"],
            _render(step["url"], values),
            name=step["name"],
            params=[(_render(k, values), _render(v, values)) for k, v in step["params"]],
            headers={name: _render(value, values) for name, value in step["headers"].items()},
            data=None if body is None else _render(body, values, form=step["form"]).encode(),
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
    by_source: dict[int, list[Extractor]] = {}
    defaults: dict[str, str] = {}
    for correlation in report.correlations:
        by_source.setdefault(correlation.source_index, []).append(correlation.extractor)
        defaults[correlation.variable] = correlation.extractor.default_value

    secrets = _Secrets()
    steps = [
        _step(request, by_source.get(request.index, []), host=host, secrets=secrets)
        for request in flow.requests
    ]

    referenced: list[str] = []
    for step in steps:
        texts = [step["url"], *step["headers"].values()]
        texts.extend(value for pair in step["params"] for value in pair)
        if step["body"] is not None:
            texts.append(step["body"])
        for text in texts:
            referenced.extend(_TOKEN.findall(text))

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

    replacements = {
        "__LOAD__": _describe_load(profile),
        "__FLOW_NAME__": _literal(flow.name),
        "__HOST__": _literal(host),
        "__STAGES__": _literal(_stages(profile)),
        "__THINK__": _literal(profile.think_time_ms / 1000),
        "__ITERATIONS__": _literal(profile.loops),
        "__INPUTS__": _literal(inputs),
        "__INPUT_HELP__": _literal({env: item.description for env, item in env_inputs.items()}),
        "__DEFAULTS__": _literal(defaults),
        "__STEPS__": _literal(steps),
    }
    source = _TEMPLATE
    for marker, value in replacements.items():
        source = source.replace(marker, value)
    return LocustScript(source=source, required_env=tuple(env_inputs.values()))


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

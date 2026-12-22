from __future__ import annotations

import ast
import json
import re
import shutil
import sys
import tempfile
import types
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus, urlsplit

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.correlator import engine
from perfsage_jmeter_mcp.correlator.engine import Correlation, CorrelationReport, Extractor
from perfsage_jmeter_mcp.generator.jmx import build_jmx
from perfsage_jmeter_mcp.generator.locust import LocustScript, build_locustfile, write_locustfile
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile
from perfsage_jmeter_mcp.recorder import har
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, CapturedResponse, Flow

FIXTURE = Path(__file__).parents[1] / "recorder" / "fixtures" / "login_flow.har"


def _login_script(profile: WorkloadProfile | None = None) -> LocustScript:
    flow = har.load_har(FIXTURE)
    report = engine.correlate(flow)
    return build_locustfile(
        engine.apply(flow, report),
        report,
        profile or WorkloadProfile.fixed(threads=10, duration_seconds=60),
    )


def _request(
    index: int,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    query: dict[str, str] | None = None,
    body: str | None = None,
    mime_type: str | None = None,
    status: int = 200,
    response_body: str = "",
    response_mime: str = "application/json",
) -> CapturedRequest:
    return CapturedRequest(
        index=index,
        method=method,
        url=url,
        headers=headers or {},
        query=query or {},
        body=body,
        mime_type=mime_type,
        response=CapturedResponse(
            status=status, headers={}, body=response_body, mime_type=response_mime
        ),
        started_at=float(index),
    )


def _constant(source: str, name: str) -> Any:
    for node in ast.parse(source).body:
        target = None
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            target = node.targets[0].id
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target = node.target.id
        if target == name and node.value is not None:
            return ast.literal_eval(node.value)
    raise AssertionError(f"constant {name} not found")


class _FakeResponse:
    def __init__(self, status: int, text: str, headers: dict[str, str]) -> None:
        self.status_code = status
        self.text = text
        self.headers = headers
        self.outcome: str | None = None

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def success(self) -> None:
        self.outcome = "success"

    def failure(self, message: str) -> None:
        self.outcome = f"failure: {message}"


class _FakeClient:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self._responses = responses
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        return self._responses[len(self.calls) - 1]


@pytest.fixture()
def fake_locust(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Stand-ins for the parts of Locust and gevent a generated file imports."""

    class StopUser(Exception):
        pass

    class HttpUser:
        host: str | None = None

    class LoadTestShape:
        run_time = 0.0

        def get_run_time(self) -> float:
            return self.run_time

    locust = types.ModuleType("locust")
    locust.HttpUser = HttpUser  # type: ignore[attr-defined]
    locust.LoadTestShape = LoadTestShape  # type: ignore[attr-defined]
    locust.constant = lambda seconds: seconds  # type: ignore[attr-defined]
    locust.task = lambda fn: fn  # type: ignore[attr-defined]
    exception = types.ModuleType("locust.exception")
    exception.StopUser = StopUser  # type: ignore[attr-defined]
    gevent = types.ModuleType("gevent")
    gevent.sleep = lambda seconds: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "locust", locust)
    monkeypatch.setitem(sys.modules, "locust.exception", exception)
    monkeypatch.setitem(sys.modules, "gevent", gevent)
    monkeypatch.setenv("PERFSAGE_SECRET_PASS", "demo")
    yield


def _load(source: str) -> dict[str, Any]:
    namespace: dict[str, Any] = {"__name__": "generated_locustfile"}
    exec(compile(source, "locustfile.py", "exec"), namespace)
    return namespace


def test_empty_flow_raises_script_generation_error() -> None:
    empty = Flow(name="empty", source="har", requests=())

    with pytest.raises(errors.ScriptGenerationError, match="no requests"):
        build_locustfile(
            empty, engine.correlate(empty), WorkloadProfile.fixed(threads=1, duration_seconds=5)
        )


def test_throughput_rpm_is_rejected_rather_than_ignored() -> None:
    flow = har.load_har(FIXTURE)
    profile = WorkloadProfile.fixed(threads=2, duration_seconds=10, throughput_rpm=60.0)

    with pytest.raises(errors.ScriptGenerationError, match="throughput_rpm"):
        build_locustfile(flow, engine.correlate(flow), profile)


def test_locustfile_is_valid_python_with_a_user_and_a_shape() -> None:
    source = _login_script().source
    tree = ast.parse(source)
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}

    assert {"FlowUser", "FlowShape"} <= set(classes)
    assert "from locust import HttpUser, LoadTestShape, constant, task" in source


def test_requests_keep_the_jmx_sampler_names_and_relative_paths() -> None:
    steps = _constant(_login_script().source, "STEPS")

    assert [step["name"] for step in steps] == [
        "GET /login",
        "POST /api/auth/login",
        "GET /api/cart",
        "POST /api/cart/{cart_id}/checkout",
    ]
    assert steps[0]["url"] == "/login"
    assert _constant(_login_script().source, "HOST") == "https://shop.perfsage.test"


def test_correlation_extractors_follow_their_source_request() -> None:
    steps = _constant(_login_script().source, "STEPS")

    assert [rule["variable"] for rule in steps[0]["extract"]] == ["csrf_token"]
    assert steps[0]["extract"][0]["kind"] == "regex"
    login_rules = {rule["variable"]: rule for rule in steps[1]["extract"]}
    assert login_rules["token"]["path"] == ["token"]
    assert login_rules["session_id"]["path"] == ["session_id"]
    assert [rule["variable"] for rule in steps[2]["extract"]] == ["cart_id"]
    assert steps[2]["headers"]["Authorization"] == "Bearer ${token}"
    assert steps[2]["query"] == "session_id=${session_id}"


def test_expected_status_mirrors_the_jmx_assertion() -> None:
    steps = _constant(_login_script().source, "STEPS")

    assert [step["expect"] for step in steps] == [200, 200, 200, 201]


def test_cookie_and_hop_headers_are_not_replayed() -> None:
    flow = Flow(
        name="cookies",
        source="har",
        requests=(
            _request(
                0,
                "GET",
                "https://app.test/a",
                headers={
                    "Cookie": "SESSION=abc",
                    "Host": "app.test",
                    ":authority": "app.test",
                    "Accept": "application/json",
                },
            ),
        ),
    )
    source = build_locustfile(
        flow, engine.correlate(flow), WorkloadProfile.fixed(threads=1, duration_seconds=5)
    ).source

    assert _constant(source, "STEPS")[0]["headers"] == {"Accept": "application/json"}
    assert "SESSION=abc" not in source


def test_recorded_secrets_become_required_environment_variables() -> None:
    flow = Flow(
        name="secrets",
        source="har",
        requests=(
            _request(
                0,
                "POST",
                "https://app.test/login?api_key=k-123456789&page=2",
                headers={
                    "Authorization": "Bearer static-token-abcdef",
                    "X-Api-Key": "xk-9988776655",
                    "Content-Type": "application/json",
                },
                body=json.dumps({"user": "demo-user", "password": "hunter2-pass"}),
                mime_type="application/json",
            ),
            _request(
                1,
                "POST",
                "https://app.test/form",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                body="username=demo-user&passwd=s3cret%21&remember=1",
                mime_type="application/x-www-form-urlencoded",
            ),
            _request(
                2,
                "POST",
                "https://app.test/raw",
                headers={"Authorization": "Bearer static-token-abcdef"},
                body="token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl end",
                mime_type="text/plain",
            ),
        ),
    )
    script = build_locustfile(
        flow, engine.correlate(flow), WorkloadProfile.fixed(threads=1, duration_seconds=5)
    )

    for secret in (
        "static-token-abcdef",
        "xk-9988776655",
        "k-123456789",
        "hunter2-pass",
        "s3cret",
        "eyJhbGciOiJIUzI1NiJ9",
    ):
        assert secret not in script.source
    assert "demo-user" in script.source
    secrets = {item.name for item in script.required_env if item.secret}
    assert {
        "PERFSAGE_SECRET_AUTHORIZATION",
        "PERFSAGE_SECRET_X_API_KEY",
        "PERFSAGE_SECRET_API_KEY",
        "PERFSAGE_SECRET_PASSWORD",
        "PERFSAGE_SECRET_PASSWD",
    } <= secrets
    steps = _constant(script.source, "STEPS")
    assert steps[0]["query"] == "api_key=${PERFSAGE_SECRET_API_KEY}&page=2"
    assert steps[2]["headers"]["Authorization"] == "${PERFSAGE_SECRET_AUTHORIZATION}"
    assert steps[1]["body_kind"] == "form"
    assert all(item.description for item in script.required_env)


def test_unresolved_template_variables_become_inputs() -> None:
    flow = Flow(
        name="openapi",
        source="openapi",
        requests=(
            CapturedRequest(
                index=0,
                method="GET",
                url="https://api.test/pets/${petId}",
                headers={},
                query={},
                body=None,
                mime_type=None,
                response=CapturedResponse(status=0, headers={}, body="", mime_type=""),
                started_at=0.0,
            ),
        ),
    )
    script = build_locustfile(
        flow, engine.correlate(flow), WorkloadProfile.fixed(threads=1, duration_seconds=5)
    )

    assert _constant(script.source, "INPUTS") == {"petId": "PERFSAGE_VAR_PETID"}
    assert [(item.name, item.secret) for item in script.required_env] == [
        ("PERFSAGE_VAR_PETID", False)
    ]


def test_request_without_a_host_is_rejected() -> None:
    flow = Flow(
        name="postman",
        source="postman",
        requests=(_request(0, "GET", "${base_url}/items"),),
    )

    with pytest.raises(errors.ScriptGenerationError, match="host"):
        build_locustfile(
            flow, engine.correlate(flow), WorkloadProfile.fixed(threads=1, duration_seconds=5)
        )


def _two_origin_script() -> LocustScript:
    flow = Flow(
        name="two-hosts",
        source="har",
        requests=(
            _request(0, "GET", "https://app.test/a"),
            _request(1, "GET", "https://auth.test/token"),
            _request(2, "GET", "https://cdn.test:8443/c"),
            _request(3, "GET", "https://auth.test/again"),
        ),
    )
    return build_locustfile(
        flow, engine.correlate(flow), WorkloadProfile.fixed(threads=1, duration_seconds=5)
    )


def test_every_other_origin_gets_its_own_environment_variable() -> None:
    script = _two_origin_script()
    steps = _constant(script.source, "STEPS")

    assert [(step["origin"], step["url"]) for step in steps] == [
        (None, "/a"),
        ("PERFSAGE_ORIGIN_2", "/token"),
        ("PERFSAGE_ORIGIN_3", "/c"),
        ("PERFSAGE_ORIGIN_2", "/again"),
    ]
    assert _constant(script.source, "ORIGINS") == {
        "PERFSAGE_ORIGIN_2": "https://auth.test",
        "PERFSAGE_ORIGIN_3": "https://cdn.test:8443",
    }
    assert [(item.name, item.secret) for item in script.origin_env] == [
        ("PERFSAGE_ORIGIN_2", False),
        ("PERFSAGE_ORIGIN_3", False),
    ]
    assert "https://auth.test" in script.origin_env[0].description
    assert script.required_env == ()


def test_other_origins_default_to_the_recording_and_follow_their_variable(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _two_origin_script().source
    user = _load(source)["FlowUser"]()
    user.client = _FakeClient([_FakeResponse(200, "", {})] * 4)
    user.on_start()
    user.flow()
    assert [call["url"] for call in user.client.calls] == [
        "/a",
        "https://auth.test/token",
        "https://cdn.test:8443/c",
        "https://auth.test/again",
    ]

    monkeypatch.setenv("PERFSAGE_ORIGIN_2", "http://localhost:9002/")
    user = _load(source)["FlowUser"]()
    user.client = _FakeClient([_FakeResponse(200, "", {})] * 4)
    user.on_start()
    user.flow()
    assert user.client.calls[1]["url"] == "http://localhost:9002/token"
    assert user.client.calls[3]["url"] == "http://localhost:9002/again"


def test_an_origin_variable_that_is_not_an_origin_fails_loudly(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PERFSAGE_ORIGIN_3", "cdn.internal/path")

    with pytest.raises(RuntimeError, match=r"PERFSAGE_ORIGIN_3.*cdn\.internal/path"):
        _load(_two_origin_script().source)


def test_untrusted_names_cannot_inject_code() -> None:
    flow = Flow(
        name='x"""\nimport os\nos.system("boom")\n"""',
        source="har",
        requests=(_request(0, "GET", 'https://app.test/p"""\nraise SystemExit\n"""'),),
    )
    source = build_locustfile(
        flow, engine.correlate(flow), WorkloadProfile.fixed(threads=1, duration_seconds=5)
    ).source
    tree = ast.parse(source)
    system_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "system"
    ]

    assert system_calls == []
    assert not any(isinstance(node, ast.Raise) for node in tree.body)
    assert _constant(source, "STEPS")[0]["url"].startswith('/p"""')


@pytest.mark.parametrize(
    ("profile", "stages"),
    [
        (WorkloadProfile.fixed(threads=10, duration_seconds=60), [(60, 10, 10.0)]),
        (
            WorkloadProfile.ramp(threads=10, ramp_up_seconds=4, duration_seconds=60),
            [(60, 10, 2.5)],
        ),
        (
            WorkloadProfile.stress(threads=30, ramp_up_seconds=10, duration_seconds=60),
            [(10, 3, 3.0), (20, 6, 3.0), (30, 9, 3.0), (40, 12, 3.0), (50, 15, 3.0),
             (60, 18, 3.0), (70, 21, 3.0), (80, 24, 3.0), (90, 27, 3.0), (150, 30, 3.0)],
        ),
        (
            WorkloadProfile.burst(
                threads=5,
                duration_seconds=120,
                burst_threads=20,
                burst_duration_seconds=30,
                burst_start_seconds=60,
            ),
            [(60, 5, 5.0), (90, 20, 20.0), (120, 5, 20.0)],
        ),
    ],
)
def test_load_profile_becomes_shape_stages(
    profile: WorkloadProfile, stages: list[tuple[int, int, float]]
) -> None:
    assert _constant(_login_script(profile).source, "STAGES") == stages


def test_think_time_and_loops_are_carried() -> None:
    source = _login_script(
        WorkloadProfile.fixed(threads=1, duration_seconds=5, think_time_ms=1500, loops=3)
    ).source

    assert _constant(source, "THINK_TIME_SECONDS") == 1.5
    assert _constant(source, "ITERATIONS") == 3


def test_generated_user_replays_the_flow_with_extracted_values(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _load(_login_script().source)
    user = module["FlowUser"]()
    user.client = _FakeClient(
        [
            _FakeResponse(
                200, '<input type="hidden" name="csrf_token" value="live-csrf-1">', {}
            ),
            _FakeResponse(
                200,
                json.dumps({"token": "eyJlive.tok.en", "session_id": "sess-live-42"}),
                {"Set-Cookie": "SESSION=x"},
            ),
            _FakeResponse(200, json.dumps({"cart_id": "c-777", "items": []}), {}),
            _FakeResponse(201, json.dumps({"order_id": "o-1"}), {}),
        ]
    )
    user.on_start()
    user.flow()

    calls = user.client.calls
    assert json.loads(calls[1]["data"])["csrf_token"] == "live-csrf-1"
    assert calls[2]["headers"]["Authorization"] == "Bearer eyJlive.tok.en"
    assert calls[2]["url"] == "/api/cart?session_id=sess-live-42"
    assert "params" not in calls[2]
    assert calls[3]["url"] == "/api/cart/c-777/checkout"
    assert json.loads(calls[3]["data"]) == {"cart_id": "c-777"}
    assert calls[3]["name"] == "POST /api/cart/{cart_id}/checkout"
    assert all(call["catch_response"] is True for call in calls)
    assert [response.outcome for response in user.client._responses] == ["success"] * 4


def test_missing_correlation_and_wrong_status_fail_the_request(fake_locust: None) -> None:
    module = _load(_login_script().source)
    user = module["FlowUser"]()
    user.client = _FakeClient(
        [
            _FakeResponse(500, "oops", {}),
            _FakeResponse(200, "{}", {}),
            _FakeResponse(200, "{}", {}),
            _FakeResponse(201, "{}", {}),
        ]
    )
    user.on_start()
    user.flow()

    outcomes = [response.outcome for response in user.client._responses]
    assert outcomes[0] == (
        "failure: expected HTTP 200, got 500; correlation csrf_token not found"
    )
    assert "correlation token not found" in str(outcomes[1])
    assert json.loads(user.client.calls[1]["data"])["csrf_token"] == "NOT_FOUND"


def test_boundary_and_header_extractors_work(fake_locust: None) -> None:
    flow = Flow(
        name="boundary",
        source="har",
        requests=(
            _request(0, "GET", "https://app.test/a"),
            _request(1, "GET", "https://app.test/b/${tok}"),
        ),
    )
    report = CorrelationReport(
        correlations=(
            Correlation(
                variable="tok",
                value="v",
                source_index=0,
                target_indexes=(1,),
                extractor=Extractor(
                    kind="boundary",
                    variable="tok",
                    expression="",
                    left_boundary="Location: /next/",
                    right_boundary="\n",
                    scope="headers",
                ),
                confidence=0.9,
                kind="opaque",
                locations=("path",),
            ),
        ),
        suggestions=(),
        cookie_managed=(),
    )
    source = build_locustfile(
        flow, report, WorkloadProfile.fixed(threads=1, duration_seconds=5)
    ).source
    user = _load(source)["FlowUser"]()
    user.client = _FakeClient(
        [
            _FakeResponse(200, "", {"Location": "/next/abc123", "X-Other": "1"}),
            _FakeResponse(200, "", {}),
        ]
    )
    user.on_start()
    user.flow()

    assert user.client.calls[1]["url"] == "/b/abc123"


def test_loops_stop_the_user_after_the_last_iteration(fake_locust: None) -> None:
    module = _load(
        _login_script(WorkloadProfile.fixed(threads=1, duration_seconds=5, loops=1)).source
    )
    user = module["FlowUser"]()
    user.client = _FakeClient([_FakeResponse(200, "", {})] * 4)
    user.on_start()
    user.flow()

    with pytest.raises(sys.modules["locust.exception"].StopUser):
        user.flow()


def test_missing_environment_input_fails_loudly(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = Flow(
        name="secret",
        source="har",
        requests=(
            _request(
                0, "GET", "https://app.test/a", headers={"Authorization": "Basic Zm9vOmJhcg=="}
            ),
        ),
    )
    source = build_locustfile(
        flow, engine.correlate(flow), WorkloadProfile.fixed(threads=1, duration_seconds=5)
    ).source
    monkeypatch.delenv("PERFSAGE_SECRET_AUTHORIZATION", raising=False)

    with pytest.raises(RuntimeError, match="PERFSAGE_SECRET_AUTHORIZATION"):
        _load(source)

    monkeypatch.setenv("PERFSAGE_SECRET_AUTHORIZATION", "Basic live")
    user = _load(source)["FlowUser"]()
    user.client = _FakeClient([_FakeResponse(200, "", {})])
    user.on_start()
    user.flow()
    assert user.client.calls[0]["headers"]["Authorization"] == "Basic live"


def test_form_secrets_are_url_encoded_when_rendered(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = Flow(
        name="form",
        source="har",
        requests=(
            _request(
                0,
                "POST",
                "https://app.test/login",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                body="user=a&password=old",
                mime_type="application/x-www-form-urlencoded",
            ),
        ),
    )
    source = build_locustfile(
        flow, engine.correlate(flow), WorkloadProfile.fixed(threads=1, duration_seconds=5)
    ).source
    monkeypatch.setenv("PERFSAGE_SECRET_PASSWORD", "p&ss word")
    user = _load(source)["FlowUser"]()
    user.client = _FakeClient([_FakeResponse(200, "", {})])
    user.on_start()
    user.flow()

    assert user.client.calls[0]["data"] == b"user=a&password=p%26ss+word"


def test_shape_follows_the_stages_and_then_stops(fake_locust: None) -> None:
    module = _load(
        _login_script(
            WorkloadProfile.burst(
                threads=2,
                duration_seconds=30,
                burst_threads=6,
                burst_duration_seconds=10,
                burst_start_seconds=10,
            )
        ).source
    )
    shape = module["FlowShape"]()
    observed = []
    for second in (0, 9.9, 10, 19.9, 20, 29.9, 30):
        shape.run_time = second
        observed.append(shape.tick())

    assert observed == [(2, 2.0), (2, 2.0), (6, 6.0), (6, 6.0), (2, 6.0), (2, 6.0), None]


def test_write_locustfile_writes_the_source(tmp_path: Path) -> None:
    flow = har.load_har(FIXTURE)
    report = engine.correlate(flow)
    path = tmp_path / "locustfile.py"
    script = write_locustfile(
        engine.apply(flow, report),
        report,
        WorkloadProfile.fixed(threads=2, duration_seconds=10),
        path=path,
    )

    assert path.read_text(encoding="utf-8") == script.source
    assert [item.name for item in script.required_env] == ["PERFSAGE_SECRET_PASS"]


_FIXED = WorkloadProfile.fixed(threads=1, duration_seconds=5)


def _build(
    flow: Flow,
    report: CorrelationReport | None = None,
    profile: WorkloadProfile | None = None,
) -> LocustScript:
    return build_locustfile(flow, report or engine.correlate(flow), profile or _FIXED)


def _report(*sources: tuple[int, Extractor]) -> CorrelationReport:
    return CorrelationReport(
        correlations=tuple(
            Correlation(
                variable=extractor.variable,
                value="v",
                source_index=index,
                target_indexes=(index + 1,),
                extractor=extractor,
                confidence=0.9,
                kind="opaque",
                locations=("body",),
            )
            for index, extractor in sources
        ),
        suggestions=(),
        cookie_managed=(),
    )


def _run(
    source: str, monkeypatch: pytest.MonkeyPatch, env: dict[str, str], *, responses: int
) -> _FakeClient:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    user = _load(source)["FlowUser"]()
    user.client = _FakeClient([_FakeResponse(200, "", {}) for _ in range(responses)])
    user.on_start()
    user.flow()
    client: _FakeClient = user.client
    return client


def _assert_every_secret_is_required(script: LocustScript) -> None:
    used = set(re.findall(r"PERFSAGE_SECRET_[A-Z0-9_]+", script.source))
    assert used == {item.name for item in script.required_env if item.secret}


@pytest.fixture()
def sandbox() -> Iterator[Path]:
    """A /tmp directory whose path has no dots, so it fits in a JSON path key."""
    path = Path(tempfile.mkdtemp(prefix="lp", dir="/tmp"))
    yield path
    shutil.rmtree(path)


# --- Critical 1: untrusted text can never become code ------------------------

_PAYLOAD = "+getattr(__import__('os'),'system')('touch /tmp/lp/PWNED')+"
_FORBIDDEN = frozenset({"__import__", "getattr", "system", "eval", "exec", "popen"})
_CONSTANTS = (
    "FLOW_NAME",
    "HOST",
    "LOAD",
    "STAGES",
    "THINK_TIME_SECONDS",
    "ITERATIONS",
    "ORIGINS",
    "INPUTS",
    "INPUT_HELP",
    "DEFAULTS",
    "STEPS",
)


def _program_names(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.alias)):
            names.add(node.name)
    return names


def _assert_inert(source: str) -> None:
    """The file is the template's program; untrusted text only appears inside literals."""
    compile(source, "locustfile.py", "exec")
    benign = _login_script().source
    tree, benign_tree = ast.parse(source), ast.parse(benign)
    names = _program_names(source)
    assert not names & _FORBIDDEN
    assert names <= _program_names(benign)
    assert [type(node).__name__ for node in tree.body] == [
        type(node).__name__ for node in benign_tree.body
    ]
    docstring, benign_docstring = ast.get_docstring(tree), ast.get_docstring(benign_tree)
    assert docstring is not None and benign_docstring is not None
    assert docstring.split("\nOrigins")[0] == benign_docstring.split("\nOrigins")[0]
    for constant in _CONSTANTS:
        _constant(source, constant)


def _reviewer_flow(payload_key: str) -> Flow:
    value = "a8f3c9d2e7b14f60aa11"
    return har.parse_har(
        {
            "log": {
                "entries": [
                    {
                        "startedDateTime": "2026-12-22T10:00:00Z",
                        "request": {"method": "GET", "url": "https://app.test/login"},
                        "response": {
                            "status": 200,
                            "content": {
                                "mimeType": "application/json",
                                "text": json.dumps({payload_key: value}),
                            },
                        },
                    },
                    {
                        "startedDateTime": "2026-12-22T10:00:01Z",
                        "request": {
                            "method": "POST",
                            "url": "https://app.test/next",
                            "headers": [{"name": "Content-Type", "value": "application/json"}],
                            "postData": {
                                "mimeType": "application/json",
                                "text": json.dumps({"ref": value, "note": "${x'__DEFAULTS__}"}),
                            },
                        },
                        "response": {"status": 200, "content": {"text": "{}"}},
                    },
                ]
            }
        },
        name="reviewer",
    )


def test_reviewer_reproduction_exact_strings_stay_literals() -> None:
    flow = _reviewer_flow(_PAYLOAD)
    report = engine.correlate(flow)
    assert [item.variable for item in report.correlations] == [_PAYLOAD]

    source = _build(engine.apply(flow, report), report).source

    _assert_inert(source)
    assert _PAYLOAD in _constant(source, "DEFAULTS")
    assert _constant(source, "INPUTS") == {"x'__DEFAULTS__": "PERFSAGE_VAR_X_DEFAULTS"}


def test_reviewer_reproduction_does_not_execute_at_import(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch, sandbox: Path
) -> None:
    key = _PAYLOAD.replace("/tmp/lp/PWNED", f"{sandbox}/PWNED")
    flow = _reviewer_flow(key)
    report = engine.correlate(flow)
    script = _build(engine.apply(flow, report), report)

    _assert_inert(script.source)
    _run(script.source, monkeypatch, {"PERFSAGE_VAR_X_DEFAULTS": "v"}, responses=2)
    assert not (sandbox / "PWNED").exists()


def test_reviewer_reproduction_url_userinfo_marker(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch, sandbox: Path
) -> None:
    key = _PAYLOAD.replace("/tmp/lp/PWNED", f"{sandbox}/PWNED")
    flow = Flow(
        name="userinfo",
        source="har",
        requests=(
            _request(0, "GET", "https://x'__DEFAULTS__@app.test/a"),
            _request(1, "GET", "https://app.test/b"),
        ),
    )
    script = _build(flow, _report((0, Extractor(kind="regex", variable=key, expression="id"))))

    _assert_inert(script.source)
    assert _constant(script.source, "HOST") == "https://app.test"
    client = _run(script.source, monkeypatch, {}, responses=2)
    assert client.calls[0]["auth"] == ("x'__DEFAULTS__", "")
    assert not (sandbox / "PWNED").exists()


_HOSTILE = (
    _PAYLOAD,
    "x'__DEFAULTS__",
    'q"__STEPS__"""\n__LOAD__\\',
    "__INPUTS__'\"__HOST____ORIGINS__}{",
)


@pytest.mark.parametrize("text", _HOSTILE)
def test_hostile_text_in_every_field_stays_inside_literals(
    text: str, fake_locust: None, monkeypatch: pytest.MonkeyPatch, sandbox: Path
) -> None:
    text = text.replace("/tmp/lp/PWNED", f"{sandbox}/PWNED")
    host_text = re.sub(r"[/?#@:\s\\]", "", text)
    flow = Flow(
        name=text,
        source="har",
        requests=(
            _request(
                0,
                "POST",
                f"https://x'__DEFAULTS__:{quote_plus(text)}@app.test/p/{text}",
                headers={f"X-{text}": text, "Authorization": text, "Accept-Encoding": text},
                query={text: text, "password": text},
                body=json.dumps({text: text, "password": text, "tokens": [text]}),
                mime_type="application/json",
            ),
            _request(
                1,
                "POST",
                "https://auth.test/f",
                body=f"{quote_plus(text)}={quote_plus(text)}&pin={quote_plus(text)}",
                mime_type="application/x-www-form-urlencoded",
            ),
            _request(
                2,
                "POST",
                f"https://{host_text}.test/x/${{{text}}}",
                body=f"<a><password>{text}</password><b>{text}</b></a>",
                mime_type="text/xml",
            ),
            _request(
                3,
                "PUT",
                "https://app.test/raw",
                body=f"${{y'__DEFAULTS__}} {text}",
                mime_type="text/plain",
            ),
        ),
    )
    report = _report(
        (0, Extractor(kind="regex", variable=text, expression=re.escape(text), default_value=text)),
        (
            1,
            Extractor(
                kind="boundary",
                variable=text + "_b",
                expression="",
                left_boundary=text,
                right_boundary=text,
                default_value=text,
            ),
        ),
    )

    script = _build(flow, report)

    _assert_inert(script.source)
    assert _constant(script.source, "FLOW_NAME") == text
    _assert_every_secret_is_required(script)
    env = {item.name: text for item in script.required_env}
    _run(script.source, monkeypatch, env, responses=4)
    assert not (sandbox / "PWNED").exists()


def test_load_description_is_a_literal_constant() -> None:
    source = _login_script(WorkloadProfile.ramp(threads=10, ramp_up_seconds=4, duration_seconds=60))
    assert _constant(source.source, "LOAD") == "ramp, 10 users, ramp-up 4 s, 60 s in total"


# --- Important 2: no recorded secret reaches the file ------------------------


def test_a_value_equal_to_a_secret_is_scrubbed_everywhere() -> None:
    flow = Flow(
        name="copies",
        source="har",
        requests=(
            _request(
                0,
                "POST",
                "https://app.test/signup",
                body=json.dumps({"confirm": "hunter22", "password": "hunter22", "note": "n"}),
                mime_type="application/json",
            ),
            _request(1, "GET", "https://app.test/check?pw=hunter22", query={"pw": "hunter22"}),
            _request(2, "GET", "https://app.test/echo", headers={"X-Echo": "hunter22"}),
            _request(
                3,
                "POST",
                "https://app.test/p",
                body=json.dumps({"password": "x", "confirm": "x"}),
                mime_type="application/json",
            ),
        ),
    )
    script = _build(flow)
    steps = _constant(script.source, "STEPS")

    assert "hunter22" not in script.source
    assert steps[0]["body"] == {
        "confirm": "${PERFSAGE_SECRET_CONFIRM}",
        "password": "${PERFSAGE_SECRET_PASSWORD}",
        "note": "n",
    }
    assert steps[1]["query"] == "pw=${PERFSAGE_SECRET_PW}"
    assert steps[2]["headers"]["X-Echo"] == "${PERFSAGE_SECRET_X_ECHO}"
    # Copies shorter than 8 characters are not matched: too many ordinary values collide.
    assert steps[3]["body"] == {"password": "${PERFSAGE_SECRET_PASSWORD_2}", "confirm": "x"}
    help_text = {item.name: item.description for item in script.required_env}
    assert help_text["PERFSAGE_SECRET_CONFIRM"] == (
        '"confirm" in the body of POST /signup '
        "(recorded with the same value as PERFSAGE_SECRET_PASSWORD)"
    )
    _assert_every_secret_is_required(script)


def test_list_items_under_sensitive_keys_are_scrubbed() -> None:
    flow = Flow(
        name="lists",
        source="har",
        requests=(
            _request(
                0,
                "POST",
                "https://app.test/a",
                body=json.dumps(
                    {"tokens": ["tok-aaaa-1111", "tok-bbbb-2222"], "ids": ["id-1"]}
                ),
                mime_type="application/json",
            ),
        ),
    )
    script = _build(flow)

    assert "tok-aaaa-1111" not in script.source
    assert "tok-bbbb-2222" not in script.source
    assert _constant(script.source, "STEPS")[0]["body"]["ids"] == ["id-1"]
    assert len([item for item in script.required_env if item.secret]) == 2
    _assert_every_secret_is_required(script)


@pytest.mark.parametrize(
    "name",
    [
        "passphrase",
        "secret",
        "api_key",
        "apikey",
        "access_key",
        "accessKey",
        "private_key",
        "client_secret",
        "session",
        "cookie",
        "authorization",
        "otp",
        "pin",
        "ssn",
        "credit_card",
        "creditCardNumber",
        "card_number",
        "cvv",
        "cvc",
        "refresh_token",
        "x-auth-token",
    ],
)
def test_sensitive_names_are_recognised(name: str) -> None:
    flow = Flow(
        name="names",
        source="har",
        requests=(
            _request(
                0,
                "POST",
                "https://app.test/a",
                body=json.dumps({name: "recorded-v4lue"}),
                mime_type="application/json",
            ),
        ),
    )
    script = _build(flow)

    assert "recorded-v4lue" not in script.source
    _assert_every_secret_is_required(script)


def test_xml_and_soap_secrets_are_scrubbed_and_escaped_when_rendered(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = (
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>'
        "<Login><username>bob</username><wsse:Password>S3cr3t!pw</wsse:Password>"
        '<Auth token="abc123xyz789"/></Login></soap:Body></soap:Envelope>'
    )
    flow = Flow(
        name="soap",
        source="har",
        requests=(_request(0, "POST", "https://app.test/ws", body=body, mime_type="text/xml"),),
    )
    script = _build(flow)

    assert "S3cr3t!pw" not in script.source
    assert "abc123xyz789" not in script.source
    assert "<username>bob</username>" in _constant(script.source, "STEPS")[0]["body"]
    _assert_every_secret_is_required(script)
    client = _run(
        script.source,
        monkeypatch,
        {"PERFSAGE_SECRET_PASSWORD": "a<b&c", "PERFSAGE_SECRET_TOKEN": 'q"t'},
        responses=1,
    )
    assert b"<wsse:Password>a&lt;b&amp;c</wsse:Password>" in client.calls[0]["data"]
    assert b'<Auth token="q&quot;t"/>' in client.calls[0]["data"]


def test_multipart_password_fields_are_scrubbed(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = (
        "--XyZ\r\n"
        'Content-Disposition: form-data; name="username"\r\n\r\n'
        "bob\r\n"
        "--XyZ\r\n"
        'Content-Disposition: form-data; name="password"\r\n\r\n'
        "MultiP4ss!\r\n"
        "--XyZ--\r\n"
    )
    flow = Flow(
        name="multipart",
        source="har",
        requests=(
            _request(
                0,
                "POST",
                "https://app.test/upload",
                headers={"Content-Type": "multipart/form-data; boundary=XyZ"},
                body=body,
                mime_type="multipart/form-data; boundary=XyZ",
            ),
        ),
    )
    script = _build(flow)

    assert "MultiP4ss!" not in script.source
    _assert_every_secret_is_required(script)
    client = _run(script.source, monkeypatch, {"PERFSAGE_SECRET_PASSWORD": "live"}, responses=1)
    assert client.calls[0]["data"] == body.replace("MultiP4ss!", "live").encode()


def test_url_userinfo_becomes_basic_auth_from_the_environment(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = Flow(
        name="userinfo",
        source="har",
        requests=(
            _request(0, "GET", "https://alice:S3cretPw@app.test/a"),
            _request(1, "GET", "https://bob:pw2%40secret@auth.test/t"),
            _request(2, "GET", "https://app.test/b"),
        ),
    )
    script = _build(flow)

    assert "S3cretPw" not in script.source
    assert "pw2" not in script.source
    assert _constant(script.source, "HOST") == "https://app.test"
    assert _constant(script.source, "ORIGINS") == {"PERFSAGE_ORIGIN_2": "https://auth.test"}
    steps = _constant(script.source, "STEPS")
    assert steps[0]["auth"] == ["alice", "${PERFSAGE_SECRET_URL_PASSWORD}"]
    assert steps[1]["auth"] == ["bob", "${PERFSAGE_SECRET_URL_PASSWORD_2}"]
    assert steps[2]["auth"] is None
    _assert_every_secret_is_required(script)
    client = _run(
        script.source,
        monkeypatch,
        {"PERFSAGE_SECRET_URL_PASSWORD": "live-1", "PERFSAGE_SECRET_URL_PASSWORD_2": "p@2"},
        responses=3,
    )
    assert [call["auth"] for call in client.calls] == [("alice", "live-1"), ("bob", "p@2"), None]


# --- Important 3: query strings go out exactly as the JMX sends them --------


def _jmx_queries(xml: str) -> list[str]:
    queries: list[str] = []
    for sampler in ET.fromstring(xml).iter("HTTPSamplerProxy"):
        path = sampler.findtext("stringProp[@name='HTTPSampler.path']") or ""
        if "?" in path:
            queries.append(path.partition("?")[2])
            continue
        pairs = []
        for arg in sampler.iter("elementProp"):
            if arg.get("elementType") != "HTTPArgument" or not arg.get("name"):
                continue
            assert arg.findtext("boolProp[@name='HTTPArgument.always_encode']") == "false"
            value = arg.findtext("stringProp[@name='Argument.value']") or ""
            pairs.append(f"{arg.get('name')}={value}")
        queries.append("&".join(pairs))
    return queries


def test_query_values_are_sent_exactly_as_the_jmx_sends_them(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = Flow(
        name="query",
        source="har",
        requests=(
            _request(
                0,
                "GET",
                "https://app.test/search?q=hello%20world&redirect_uri=https%3A%2F%2Fapp.test%2Fcb&e=",
                query={
                    "q": "hello%20world",
                    "redirect_uri": "https%3A%2F%2Fapp.test%2Fcb",
                    "e": "",
                },
            ),
            _request(
                1,
                "POST",
                "https://app.test/form?tag=a%2Bb",
                query={"tag": "a%2Bb"},
                body="x=1",
                mime_type="application/x-www-form-urlencoded",
            ),
            _request(2, "GET", "https://app.test/plain?name=J%C3%BCrgen"),
        ),
    )
    report = engine.correlate(flow)
    script = _build(flow, report)
    client = _run(script.source, monkeypatch, {}, responses=3)

    assert client.calls[0]["url"] == (
        "/search?q=hello%20world&redirect_uri=https%3A%2F%2Fapp.test%2Fcb&e="
    )
    assert all("params" not in call for call in client.calls)
    assert [urlsplit(call["url"]).query for call in client.calls] == _jmx_queries(
        build_jmx(flow, report, _FIXED)
    )


def test_query_secrets_are_encoded_once(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = Flow(
        name="query-secret",
        source="har",
        requests=(
            _request(
                0,
                "GET",
                "https://app.test/a?api_key=k%2F123456789",
                query={"api_key": "k%2F123456789"},
            ),
        ),
    )
    script = _build(flow)

    assert "123456789" not in script.source
    client = _run(script.source, monkeypatch, {"PERFSAGE_SECRET_API_KEY": "k/live"}, responses=1)
    assert client.calls[0]["url"] == "/a?api_key=k%2Flive"


# --- Minor 6: stress and burst run until the last stage, like the JMX --------


@pytest.mark.parametrize(
    "profile",
    [
        WorkloadProfile.stress(threads=10, ramp_up_seconds=5, duration_seconds=30, loops=3),
        WorkloadProfile.burst(
            threads=2,
            duration_seconds=30,
            burst_threads=6,
            burst_duration_seconds=10,
            loops=3,
        ),
    ],
)
def test_stress_and_burst_ignore_loops_like_the_jmx(profile: WorkloadProfile) -> None:
    assert _constant(_login_script(profile).source, "ITERATIONS") == -1


# --- Minor 7: JSON bodies stay valid whatever the values contain ------------


def test_json_bodies_stay_valid_with_quotes_and_backslashes(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = Flow(
        name="json",
        source="har",
        requests=(
            _request(
                0,
                "POST",
                "https://app.test/login",
                body=json.dumps({"user": "a", "password": "old"}),
                mime_type="application/json",
            ),
        ),
    )
    secret = 'pa"ss\\word\n'
    client = _run(
        _build(flow).source, monkeypatch, {"PERFSAGE_SECRET_PASSWORD": secret}, responses=1
    )

    assert json.loads(client.calls[0]["data"]) == {"user": "a", "password": secret}


def test_extracted_values_with_quotes_keep_json_bodies_valid(fake_locust: None) -> None:
    user = _load(_login_script().source)["FlowUser"]()
    user.client = _FakeClient(
        [
            _FakeResponse(200, '<input type="hidden" name="csrf_token" value="li\\ve">', {}),
            _FakeResponse(200, json.dumps({"token": "t", "session_id": "s"}), {}),
            _FakeResponse(200, json.dumps({"cart_id": "c"}), {}),
            _FakeResponse(201, "{}", {}),
        ]
    )
    user.on_start()
    user.flow()

    assert json.loads(user.client.calls[1]["data"])["csrf_token"] == "li\\ve"


# --- Minor 10: Locust must be able to decode what it asks for ---------------


def test_accept_encoding_drops_codecs_locust_cannot_decode() -> None:
    flow = Flow(
        name="encodings",
        source="har",
        requests=(
            _request(
                0,
                "GET",
                "https://app.test/a",
                headers={"Accept-Encoding": "gzip, deflate, br, zstd"},
            ),
            _request(1, "GET", "https://app.test/b", headers={"accept-encoding": "br, zstd"}),
            _request(
                2, "GET", "https://app.test/c", headers={"Accept-Encoding": "gzip;q=1.0, br;q=0.9"}
            ),
        ),
    )
    steps = _constant(_build(flow).source, "STEPS")

    assert steps[0]["headers"] == {"Accept-Encoding": "gzip, deflate"}
    assert steps[1]["headers"] == {}
    assert steps[2]["headers"] == {"Accept-Encoding": "gzip;q=1.0"}



# --- Re-review 1: non-finite JSON numbers keep the recorded body -------------


@pytest.mark.parametrize("number", ["1e999", "NaN", "-Infinity"])
def test_non_finite_json_numbers_keep_the_recorded_body(
    number: str, fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = '{"password": "hunter22", "amount": ' + number + "}"
    flow = Flow(
        name="inf",
        source="har",
        requests=(
            _request(0, "POST", "https://app.test/pay", body=body, mime_type="application/json"),
            _request(
                1,
                "POST",
                "https://app.test/plain",
                body='{"amount": ' + number + "}",
                mime_type="application/json",
            ),
        ),
    )
    script = _build(flow)

    _assert_inert(script.source)
    assert "hunter22" not in script.source
    client = _run(
        script.source, monkeypatch, {"PERFSAGE_SECRET_PASSWORD": 'n"e\\w'}, responses=2
    )
    assert client.calls[0]["data"] == (
        '{"password": "n\\"e\\\\w", "amount": ' + number + "}"
    ).encode()
    assert client.calls[1]["data"] == ('{"amount": ' + number + "}").encode()


def test_a_numeric_secret_beside_a_non_finite_number_is_rejected() -> None:
    flow = Flow(
        name="inf",
        source="har",
        requests=(
            _request(
                0,
                "POST",
                "https://app.test/pay",
                body='{"pin": 1234, "amount": NaN}',
                mime_type="application/json",
            ),
        ),
    )

    with pytest.raises(errors.ScriptGenerationError, match="non-finite") as caught:
        _build(flow)
    assert caught.value.values["field"] == "pin"
    assert "1234" not in str(caught.value)


def test_a_secret_written_with_escapes_beside_a_non_finite_number_is_rejected() -> None:
    flow = Flow(
        name="inf",
        source="har",
        requests=(
            _request(
                0,
                "POST",
                "https://app.test/pay",
                body='{"password": "hunter\\u0032\\u0032", "amount": NaN}',
                mime_type="application/json",
            ),
        ),
    )

    with pytest.raises(errors.ScriptGenerationError, match="password"):
        _build(flow)


# --- Re-review 2: CDATA, GraphQL arguments and percent-encoded copies --------


def test_xml_cdata_secrets_are_scrubbed(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = "<Login><user>bob</user><password><![CDATA[S3cr<et>!pw]]></password></Login>"
    flow = Flow(
        name="cdata",
        source="har",
        requests=(_request(0, "POST", "https://app.test/ws", body=body, mime_type="text/xml"),),
    )
    script = _build(flow)

    assert "S3cr<et>!pw" not in script.source
    _assert_every_secret_is_required(script)
    client = _run(script.source, monkeypatch, {"PERFSAGE_SECRET_PASSWORD": "a<b"}, responses=1)
    assert client.calls[0]["data"] == (
        b"<Login><user>bob</user><password>a&lt;b</password></Login>"
    )


def test_graphql_inline_credential_arguments_are_scrubbed(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    query = 'mutation { login(user: "bob", password: "Gr4ph-secret") { token } }'
    flow = Flow(
        name="graphql",
        source="har",
        requests=(
            _request(
                0,
                "POST",
                "https://app.test/graphql",
                body=json.dumps({"query": query, "variables": {}}),
                mime_type="application/json",
            ),
        ),
    )
    script = _build(flow)

    assert "Gr4ph-secret" not in script.source
    assert 'user: \\"bob\\"' in script.source or 'user: "bob"' in script.source
    _assert_every_secret_is_required(script)
    client = _run(
        script.source, monkeypatch, {"PERFSAGE_SECRET_PASSWORD": 'q"x\\y'}, responses=1
    )
    sent = json.loads(client.calls[0]["data"])
    assert sent["query"] == 'mutation { login(user: "bob", password: "q\\"x\\\\y") { token } }'


def test_percent_encoded_copies_of_a_secret_are_scrubbed(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "p@ss word!x"
    flow = Flow(
        name="encoded",
        source="har",
        requests=(
            _request(
                0,
                "POST",
                "https://app.test/login",
                body=json.dumps({"password": secret}),
                mime_type="application/json",
            ),
            _request(
                1,
                "GET",
                "https://app.test/cb",
                query={"next": "https%3A%2F%2Fa.test%2F%3Fpw%3Dp%40ss%20word%21x"},
            ),
            _request(
                2,
                "POST",
                "https://app.test/raw",
                body="pw=p%40ss+word%21x;",
                mime_type="text/plain",
            ),
        ),
    )
    script = _build(flow)

    assert "p%40ss" not in script.source
    _assert_every_secret_is_required(script)
    live = "n&w pw/!"
    client = _run(script.source, monkeypatch, {"PERFSAGE_SECRET_PASSWORD": live}, responses=3)
    assert client.calls[1]["url"] == (
        "/cb?next=https%3A%2F%2Fa.test%2F%3Fpw%3D" + quote(live, safe="")
    )
    assert client.calls[2]["data"] == f"pw={quote_plus(live, safe='')};".encode()


# --- Re-review 3: ordinary names and short values are not secrets ------------


def test_short_values_and_descriptor_names_are_not_secrets() -> None:
    flow = Flow(
        name="ordinary",
        source="har",
        requests=(
            _request(
                0,
                "GET",
                "https://app.test/list",
                query={"sort_key": "name", "fields": "name", "q": "name"},
            ),
            _request(
                1,
                "POST",
                "https://app.test/token",
                body=json.dumps({"auth_method": "password", "grant_type": "password"}),
                mime_type="application/json",
            ),
        ),
    )
    script = _build(flow)

    assert script.required_env == ()
    steps = _constant(script.source, "STEPS")
    assert steps[0]["query"] == "sort_key=name&fields=name&q=name"
    assert json.loads(steps[1]["body"]) == {"auth_method": "password", "grant_type": "password"}


@pytest.mark.parametrize(
    "name",
    [
        "sort_key",
        "primary_key",
        "partition_key",
        "idempotency_key",
        "public_key",
        "keyword",
        "monkey",
        "token_type",
        "auth_method",
        "grant_type",
        "key_type",
        "fields",
        "password_policy",
        "session_timeout",
        "author",
    ],
)
def test_names_that_only_describe_a_credential_are_not_secrets(name: str) -> None:
    flow = Flow(
        name="names",
        source="har",
        requests=(
            _request(
                0,
                "POST",
                "https://app.test/a",
                body=json.dumps({name: "recorded-v4lue"}),
                mime_type="application/json",
            ),
        ),
    )
    script = _build(flow)

    assert "recorded-v4lue" in script.source
    assert script.required_env == ()


@pytest.mark.parametrize(
    "name", ["key", "pin_code", "subscription_key", "signing_key", "X-Api-Key", "client_key"]
)
def test_credential_keys_stay_secrets(name: str) -> None:
    flow = Flow(
        name="names",
        source="har",
        requests=(
            _request(
                0,
                "POST",
                "https://app.test/a",
                body=json.dumps({name: "recorded-v4lue"}),
                mime_type="application/json",
            ),
        ),
    )

    assert "recorded-v4lue" not in _build(flow).source


def test_a_descriptor_under_a_credential_object_is_not_a_secret() -> None:
    flow = Flow(
        name="nested",
        source="har",
        requests=(
            _request(
                0,
                "POST",
                "https://app.test/a",
                body=json.dumps({"credentials": {"type": "password", "value": "s3cr3t-v4lue"}}),
                mime_type="application/json",
            ),
        ),
    )
    script = _build(flow)

    assert "s3cr3t-v4lue" not in script.source
    assert _constant(script.source, "STEPS")[0]["body"]["credentials"]["type"] == "password"


# --- Re-review 4: origin variables must be real origins ----------------------


@pytest.mark.parametrize(
    "value",
    [
        "https://cdn.internal:notaport",
        "https://cdn.internal:70000",
        "https://cdn.internal:0",
        "https://cdn.internal/static",
        "http://:8080",
        "https://user@cdn.internal",
    ],
)
def test_origin_variables_with_bad_ports_or_hosts_fail_loudly(
    value: str, fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PERFSAGE_ORIGIN_3", value)

    with pytest.raises(RuntimeError, match="PERFSAGE_ORIGIN_3"):
        _load(_two_origin_script().source)


def test_the_docstring_lists_origins_in_order_of_first_appearance() -> None:
    script = _two_origin_script()
    docstring = ast.get_docstring(ast.parse(script.source))

    assert docstring is not None
    assert "numbered in order of first appearance" in docstring
    assert docstring.index("PERFSAGE_ORIGIN_2 = https://auth.test") < docstring.index(
        "PERFSAGE_ORIGIN_3 = https://cdn.test:8443"
    )
    assert "first used by GET /token" in script.origin_env[0].description


def test_hostile_origins_stay_inside_the_docstring() -> None:
    flow = Flow(
        name="hostile-origin",
        source="har",
        requests=(
            _request(0, "GET", "https://app.test/a"),
            _request(1, "GET", 'https://x"""\\N{X}é__DEFAULTS__.test/b'),
        ),
    )
    source = _build(flow).source

    _assert_inert(source)
    assert _constant(source, "ORIGINS") == {
        "PERFSAGE_ORIGIN_2": 'https://x"""\\N{X}é__DEFAULTS__.test'
    }


# --- Re-review 5: a query taken from the URL is never decoded ----------------


def test_a_query_parsed_from_the_url_goes_out_unchanged_in_both_tools(
    fake_locust: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = Flow(
        name="fallback",
        source="postman",
        requests=(_request(0, "GET", "https://app.test/s?q=a%26b&x=1+2&flag"),),
    )
    report = engine.correlate(flow)
    client = _run(_build(flow, report).source, monkeypatch, {}, responses=1)

    assert client.calls[0]["url"] == "/s?q=a%26b&x=1+2&flag="
    assert _jmx_queries(build_jmx(flow, report, _FIXED)) == ["q=a%26b&x=1+2&flag="]

from __future__ import annotations

import ast
import json
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.correlator import engine
from perfsage_jmeter_mcp.correlator.engine import Correlation, CorrelationReport, Extractor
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
        query={},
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
        "POST /api/cart/${cart_id}/checkout",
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
    assert steps[2]["params"] == [["session_id", "${session_id}"]]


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
    assert steps[0]["params"] == [["api_key", "${PERFSAGE_SECRET_API_KEY}"], ["page", "2"]]
    assert steps[2]["headers"]["Authorization"] == "${PERFSAGE_SECRET_AUTHORIZATION}"
    assert steps[1]["form"] is True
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


def test_other_origins_keep_absolute_urls() -> None:
    flow = Flow(
        name="two-hosts",
        source="har",
        requests=(
            _request(0, "GET", "https://app.test/a"),
            _request(1, "GET", "https://auth.test/token"),
        ),
    )
    steps = _constant(
        build_locustfile(
            flow, engine.correlate(flow), WorkloadProfile.fixed(threads=1, duration_seconds=5)
        ).source,
        "STEPS",
    )

    assert [step["url"] for step in steps] == ["/a", "https://auth.test/token"]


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
    assert calls[2]["params"] == [("session_id", "sess-live-42")]
    assert calls[3]["url"] == "/api/cart/c-777/checkout"
    assert json.loads(calls[3]["data"]) == {"cart_id": "c-777"}
    assert calls[3]["name"] == "POST /api/cart/${cart_id}/checkout"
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
    assert script.required_env[0].name == "PERFSAGE_SECRET_PASS"

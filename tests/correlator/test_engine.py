from __future__ import annotations

from pathlib import Path

from perfsage_jmeter_mcp.correlator import engine
from perfsage_jmeter_mcp.recorder import har
from perfsage_jmeter_mcp.recorder.models import CapturedRequest, CapturedResponse, Flow

FIXTURE = Path(__file__).parents[1] / "recorder" / "fixtures" / "login_flow.har"


def _report() -> engine.CorrelationReport:
    return engine.correlate(har.load_har(FIXTURE))


def test_shape_static_id_reused_only_in_query_stays_out_of_correlations() -> None:
    """Name match alone must not promote shape-static values reused only in query."""
    flow = Flow(
        name="order_query",
        source="synthetic",
        requests=(
            CapturedRequest(
                index=0,
                method="POST",
                url="https://shop.perfsage.test/api/orders",
                headers={},
                query={},
                body=None,
                mime_type=None,
                response=CapturedResponse(
                    status=201,
                    headers={"Content-Type": "application/json"},
                    body='{"order_id":"o-99"}',
                    mime_type="application/json",
                ),
                started_at=0.0,
            ),
            CapturedRequest(
                index=1,
                method="GET",
                url="https://shop.perfsage.test/api/orders/status?order_id=o-99",
                headers={},
                query={"order_id": "o-99"},
                body=None,
                mime_type=None,
                response=CapturedResponse(
                    status=200,
                    headers={"Content-Type": "application/json"},
                    body='{"status":"ok"}',
                    mime_type="application/json",
                ),
                started_at=1.0,
            ),
        ),
    )
    report = engine.correlate(flow)

    assert all(c.variable != "order_id" for c in report.correlations)
    suggestion = next((s for s in report.suggestions if s.variable == "order_id"), None)
    assert suggestion is not None
    assert suggestion.value == "o-99"
    assert suggestion.confidence < 0.6


def test_csrf_token_from_html_is_correlated_with_a_regex_extractor() -> None:
    report = _report()
    csrf = next(c for c in report.correlations if c.variable == "csrf_token")

    assert csrf.source_index == 0
    assert csrf.target_indexes == (1,)
    assert csrf.extractor.kind == "regex"
    assert "csrf_token" in csrf.extractor.expression


def test_bearer_token_from_json_is_correlated_with_a_json_extractor() -> None:
    report = _report()
    token = next(c for c in report.correlations if c.variable == "token")

    assert token.source_index == 1
    assert token.target_indexes == (2, 3)
    assert token.extractor.kind == "json"
    assert token.extractor.expression == "$.token"
    assert "header:Authorization" in token.locations
    assert token.kind == "jwt"


def test_session_id_is_correlated_into_a_query_parameter() -> None:
    report = _report()
    session = next(c for c in report.correlations if c.variable == "session_id")

    assert session.extractor.expression == "$.session_id"
    assert "query:session_id" in session.locations


def test_cart_id_from_a_json_response_is_correlated_into_a_path_segment() -> None:
    report = _report()
    cart = next(c for c in report.correlations if c.variable == "cart_id")

    assert cart.source_index == 2
    assert cart.target_indexes == (3,)
    assert cart.extractor.expression == "$.cart_id"


def test_set_cookie_values_are_delegated_to_the_cookie_manager() -> None:
    report = _report()

    assert "SESSION" in report.cookie_managed
    assert all(c.variable != "SESSION" for c in report.correlations)


def test_static_credentials_are_not_correlated() -> None:
    report = _report()

    assert all(c.value != "demo" for c in report.correlations)


def test_apply_rewrites_every_occurrence_as_a_jmeter_variable() -> None:
    flow = har.load_har(FIXTURE)
    rewritten = engine.apply(flow, engine.correlate(flow))

    cart = rewritten.requests[2]
    checkout = rewritten.requests[3]
    login = rewritten.requests[1]

    assert cart.query["session_id"] == "${session_id}"
    assert cart.headers["Authorization"] == "Bearer ${token}"
    assert "${cart_id}" in checkout.url
    assert login.body is not None and "${csrf_token}" in login.body


def test_apply_leaves_static_values_untouched() -> None:
    flow = har.load_har(FIXTURE)
    rewritten = engine.apply(flow, engine.correlate(flow))

    assert rewritten.requests[1].body is not None
    assert '"user":"demo"' in rewritten.requests[1].body.replace(" ", "")


def test_low_confidence_candidates_are_reported_as_suggestions_not_correlations() -> None:
    report = _report()

    assert all(c.confidence >= 0.6 for c in report.correlations)
    for suggestion in report.suggestions:
        assert suggestion.confidence < 0.6


def test_report_is_json_serialisable() -> None:
    import json

    assert json.dumps(_report().to_dict())

from __future__ import annotations

import pytest

from perfsage_jmeter_mcp.correlator import signatures


@pytest.mark.parametrize(
    ("value", "kind", "confidence"),
    [
        ("550e8400-e29b-41d4-a716-446655440000", signatures.KIND_UUID, 0.99),
        ("550E8400-E29B-41D4-A716-446655440000", signatures.KIND_UUID, 0.99),
        ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.7Hn3", signatures.KIND_JWT, 0.99),
        ("8f14e45fceea167a5a36dedd4bea2543", signatures.KIND_HEX, 0.95),
        ("8f14e45fceea167a", signatures.KIND_HEX, 0.8),
        ("c2Vzc2lvbi10b2tlbi12YWx1ZTEyMw", signatures.KIND_BASE64, 0.75),
        ("sess-key-x9a2", signatures.KIND_OPAQUE, 0.65),
        ("99312", signatures.KIND_NUMERIC_ID, 0.5),
        ("demo", signatures.KIND_STATIC, 0.0),
        ("", signatures.KIND_STATIC, 0.0),
        ("application/json", signatures.KIND_STATIC, 0.0),
        ("hello world 12345", signatures.KIND_STATIC, 0.0),
    ],
)
def test_classification_and_confidence(value: str, kind: str, confidence: float) -> None:
    signature = signatures.classify(value)

    assert signature.kind == kind
    assert signature.confidence == pytest.approx(confidence)


def test_values_at_or_above_the_floor_are_dynamic() -> None:
    assert signatures.is_dynamic("550e8400-e29b-41d4-a716-446655440000") is True
    assert signatures.is_dynamic("sess-key-x9a2") is True


def test_values_below_the_floor_are_not_dynamic() -> None:
    assert signatures.is_dynamic("99312") is False
    assert signatures.is_dynamic("demo") is False


def test_the_floor_is_configurable() -> None:
    assert signatures.is_dynamic("99312", floor=0.4) is True


# ---------------------------------------------------------------------------
# Adversarial probing — real-traffic edge cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "kind", "confidence", "note"),
    [
        # ISO 8601 timestamp: letters (T, Z) + digits, no whitespace, no slash.
        # Classified as opaque because timestamps CAN be server-generated dynamic values
        # (e.g. expiry fields). Task 7 must use name-context to filter further.
        ("2024-01-15T09:30:00Z", signatures.KIND_OPAQUE, 0.65, "timestamp defensibly opaque"),
        # Content-type with semicolon+space: whitespace → rejected by opaque rule → static
        (
            "application/json; charset=utf-8",
            signatures.KIND_STATIC,
            0.0,
            "whitespace prevents opaque",
        ),
        # Locale string: 5 chars, no digits → below every threshold → static
        ("en-US", signatures.KIND_STATIC, 0.0, "too short and no digits"),
        # Two-digit price: all-digits but length 2 < 4 → static
        ("42", signatures.KIND_STATIC, 0.0, "too short for numeric_id"),
        # Four-digit price: all-digits, length 4 → numeric_id
        ("1999", signatures.KIND_NUMERIC_ID, 0.5, "minimum numeric_id"),
        # Email without digits: no digit component → opaque requires digit → static
        ("user@example.com", signatures.KIND_STATIC, 0.0, "no digits blocks opaque"),
        # Hyphenated slug, lowercase only, no digits → static
        ("my-feature-flag", signatures.KIND_STATIC, 0.0, "no digits blocks opaque"),
        # URL path segment: contains '/' → opaque guard rejects it → static.
        # This prevents pointless correlation of structural URL parts.
        ("api/v1/users/profile", signatures.KIND_STATIC, 0.0, "slash excludes from opaque"),
        # 16-char mixed-case token: valid base64 chars but length < 20 → falls to opaque
        ("xK9mP2qRvL8nW4tY", signatures.KIND_OPAQUE, 0.65, "short token → opaque not base64"),
        # 8-char hex: too short for hex branch (< 16) → static
        ("a3f2c1d4", signatures.KIND_STATIC, 0.0, "hex too short"),
        ("deadbeef", signatures.KIND_STATIC, 0.0, "hex too short"),
        # 16-char hex: hits HEX low-confidence branch
        ("deadbeefcafe1234", signatures.KIND_HEX, 0.8, "16-char hex"),
        # 2-segment JWT-like: missing third segment → not JWT; dots not in base64 charset
        # → falls to opaque (length 37, letters+digits, no whitespace, no slash)
        (
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0",
            signatures.KIND_OPAQUE,
            0.65,
            "2-segment JWT → opaque",
        ),
        # Short all-caps word, no digits: < 12 chars → static
        ("CONTENTTYPE", signatures.KIND_STATIC, 0.0, "short all-caps"),
        # Version string: 6 chars → static
        ("v1.2.3", signatures.KIND_STATIC, 0.0, "version string"),
        # Long pure-lowercase: no digit, no uppercase → base64 guard rejects → static
        ("sessionidentifier", signatures.KIND_STATIC, 0.0, "pure lowercase → static"),
        # Whitespace-containing string: opaque guard rejects whitespace → static
        ("token abc123xyz", signatures.KIND_STATIC, 0.0, "whitespace blocks opaque"),
        # CSRF nonce with uppercase+digit, 20+ chars → base64
        ("X9kP2mQrTs8vHwYnZ3Ld", signatures.KIND_BASE64, 0.75, "long mixed-case token"),
    ],
)
def test_adversarial_edge_cases(
    value: str, kind: str, confidence: float, note: str
) -> None:
    signature = signatures.classify(value)

    assert signature.kind == kind, (
        f"[{note}] classify({value!r}) returned kind={signature.kind!r}, "
        f"expected {kind!r} (confidence={signature.confidence})"
    )
    assert signature.confidence == pytest.approx(confidence), (
        f"[{note}] classify({value!r}) returned confidence={signature.confidence}, "
        f"expected {confidence}"
    )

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


# ---------------------------------------------------------------------------
# Fix round 1: standard base64 / path discriminator
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "kind", "confidence", "note"),
    [
        # Standard base64 with '+', '/', and '=' padding — appears in JSON bodies and headers.
        # This is the primary regression the fix must restore: such tokens were silently
        # dropped to static, 0.0 after the base64url-only narrowing.
        ("QWJj+ZGVm/12345678==", signatures.KIND_BASE64, 0.75, "std-b64 +/= in json/header"),
        # Standard base64 with '+' but no '/' — seen in JSON tokens frequently.
        ("QWJjZGVm+Z2hpamtsbW5v", signatures.KIND_BASE64, 0.75, "std-b64 + no /"),
        # Standard base64 with '/' but no '+' or '=' — the hard case.
        # At least one segment must be > 16 chars so the path discriminator passes it through.
        # Segments: "QWJjZGVmZ2hpamtsbW5v" (20) and "cAplcHFyc3R1dld4" (16) — max 20 > 16.
        (
            "QWJjZGVmZ2hpamtsbW5v/cAplcHFyc3R1dld4",
            signatures.KIND_BASE64,
            0.75,
            "std-b64 / no +/= long segment",
        ),
        # Base64url token — existing behaviour must not regress.
        ("c2Vzc2lvbi10b2tlbi12YWx1ZTEyMw", signatures.KIND_BASE64, 0.75, "base64url regression"),
    ],
)
def test_standard_base64_classifies_as_base64(
    value: str, kind: str, confidence: float, note: str
) -> None:
    sig = signatures.classify(value)
    assert sig.kind == kind, (
        f"[{note}] classify({value!r}) → kind={sig.kind!r}, expected {kind!r}"
    )
    assert sig.confidence == pytest.approx(confidence), (
        f"[{note}] classify({value!r}) → confidence={sig.confidence}, expected {confidence}"
    )


@pytest.mark.parametrize(
    ("value", "kind", "confidence", "note"),
    [
        # Typical REST path — lowercase words and version identifier.
        ("api/v1/users/profile", signatures.KIND_STATIC, 0.0, "lowercase path segments"),
        # Path with an uppercase letter and a digit in the last segment — must not be
        # confused with base64 even though it matches the standard-base64 charset.
        ("assets/images/Logo2024", signatures.KIND_STATIC, 0.0, "path with uppercase + digit"),
        # Absolute path with leading '/'.
        ("/api/v1/tokens", signatures.KIND_STATIC, 0.0, "leading-slash absolute path"),
        # Another typical path without unusual chars.
        ("v2/orders/pending", signatures.KIND_STATIC, 0.0, "two-segment path with digit"),
    ],
)
def test_url_paths_are_static(value: str, kind: str, confidence: float, note: str) -> None:
    sig = signatures.classify(value)
    assert sig.kind == kind, (
        f"[{note}] classify({value!r}) → kind={sig.kind!r}, expected {kind!r}"
    )
    assert sig.confidence == pytest.approx(confidence), (
        f"[{note}] classify({value!r}) → confidence={sig.confidence}, expected {confidence}"
    )


def test_std_base64_slash_no_plus_no_padding_short_segments_known_limitation() -> None:
    """Standard base64 with '/' but no '+' or '=' whose every slash-separated segment
    is ≤ 16 chars cannot be distinguished from a URL path without an entropy model.

    Known limitation: this case produces a false negative (classified as static rather
    than base64).  Tokens this short (< ~35 chars) with '/' and no '+' or '=' are
    indistinguishable from path strings using the segment-length heuristic alone.
    False negatives are more damaging than false positives, but sacrificing this narrow
    case is the correct trade-off: real API tokens appearing in JSON bodies or headers
    are typically ≥ 32 chars, making it likely that at least one segment exceeds 16
    chars when a '/' appears.
    """
    # Segments: "QWJjZGVm" (8) and "Z2hpamtsbW5v" (12) — max 12 ≤ 16 → classified as path.
    sig = signatures.classify("QWJjZGVm/Z2hpamtsbW5v")
    assert sig.kind == signatures.KIND_STATIC
    assert sig.confidence == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Fix round 1: minor finding 1 — compact UUID classified as hex (documented)
# ---------------------------------------------------------------------------


def test_compact_uuid_classifies_as_hex_documented_decision() -> None:
    """A 32-hex-char UUID without hyphens matches the hex branch at 0.95.

    The UUID branch requires the canonical RFC 4122 hyphenated form; a hyphen-free
    UUID is indistinguishable from a generic 32-char hex string at the value level.
    Task 7 still correlates it correctly — high-confidence hex and uuid both
    produce extractors.  This test pins the behaviour so the choice is explicit.
    """
    sig = signatures.classify("550e8400e29b41d4a716446655440000")
    assert sig.kind == signatures.KIND_HEX
    assert sig.confidence == pytest.approx(0.95)


# ---------------------------------------------------------------------------
# Fix round 1: minor finding 2 — percent-encoded strings and the opaque branch
# ---------------------------------------------------------------------------


def test_percent_encoded_static_string_is_static() -> None:
    """A percent-encoded user-visible string must not produce a spurious extractor.

    "Hello%20World" contains a literal '%20' sequence. Without a guard it scores
    opaque, 0.65 because '%20' supplies digits and there is no literal whitespace.
    The opaque branch now excludes values that contain any %NN sequence.
    """
    sig = signatures.classify("Hello%20World")
    assert sig.kind == signatures.KIND_STATIC
    assert sig.confidence == pytest.approx(0.0)


def test_token_with_percent_is_static_known_limitation() -> None:
    """A genuine token that literally contains a %NN sequence is misclassified as
    static because the opaque branch guards against all %NN patterns.

    Known limitation: this is an acceptable false negative. API-generated tokens do
    not use raw '%' followed by two hex chars; such a string almost always originates
    from percent-encoding, not from a token generator.  The alternative — not guarding
    — would produce spurious extractors for every percent-encoded static field, which
    is the more common and more visible failure mode.
    """
    sig = signatures.classify("abc123XYZ%AB456def")
    assert sig.kind == signatures.KIND_STATIC
    assert sig.confidence == pytest.approx(0.0)

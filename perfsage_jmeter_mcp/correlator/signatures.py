from __future__ import annotations

import re
from dataclasses import dataclass

KIND_UUID = "uuid"
KIND_JWT = "jwt"
KIND_HEX = "hex"
KIND_BASE64 = "base64"
KIND_OPAQUE = "opaque"
KIND_NUMERIC_ID = "numeric_id"
KIND_STATIC = "static"

CONFIDENCE_FLOOR = 0.6

# Precompiled at module level — classify() is called once per candidate value
# across an entire recorded flow, so compile cost must not recur per call.
_RE_UUID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
# Three dot-separated base64url segments; the token itself must start with "ey"
# (base64url-encoded "{" — always true for JWT header and payload).
_RE_JWT = re.compile(
    r"^ey[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$"
)
_RE_HEX = re.compile(r"^[0-9a-fA-F]+$")
# Base64url only (-_): standard base64 (+/) is excluded because '/' in an HTTP
# parameter value signals a URL path rather than an encoded token, and modern
# APIs always use the URL-safe variant.  Values found in traffic that contain
# raw '+' or '/' will already have been percent-encoded by the browser.
_RE_BASE64 = re.compile(r"^[A-Za-z0-9\-_=]+$")
_RE_NUMERIC = re.compile(r"^\d+$")
_RE_HAS_DIGIT = re.compile(r"\d")
_RE_HAS_UPPER = re.compile(r"[A-Z]")
_RE_HAS_LETTER = re.compile(r"[A-Za-z]")
_RE_WHITESPACE = re.compile(r"\s")


@dataclass(frozen=True)
class ValueSignature:
    kind: str
    confidence: float


def classify(value: str) -> ValueSignature:
    """Classify *value* and return a confidence-scored signature.

    Classification is first-match-wins in the order: uuid → jwt → hex →
    base64 → opaque → numeric_id → static.
    """
    if not value:
        return ValueSignature(kind=KIND_STATIC, confidence=0.0)

    # 1. RFC 4122 UUID
    if _RE_UUID.match(value):
        return ValueSignature(kind=KIND_UUID, confidence=0.99)

    # 2. JWT: three base64url segments, whole token starts with "ey"
    if _RE_JWT.match(value):
        return ValueSignature(kind=KIND_JWT, confidence=0.99)

    # 3. Hex string
    if _RE_HEX.match(value):
        n = len(value)
        if n >= 32:
            return ValueSignature(kind=KIND_HEX, confidence=0.95)
        if n >= 16:
            return ValueSignature(kind=KIND_HEX, confidence=0.8)

    # 4. Base64 / base64url: >= 20 chars, valid charset, mixed-case or has digits.
    #    Pure-lowercase alphabetic strings (e.g. "sessionidentifier") are excluded
    #    by the mixed-case/digit guard — they are not encoded data.
    if (
        len(value) >= 20
        and _RE_BASE64.match(value)
        and (_RE_HAS_DIGIT.search(value) or _RE_HAS_UPPER.search(value))
    ):
        return ValueSignature(kind=KIND_BASE64, confidence=0.75)

    # 5. Opaque token: long enough, has both letters and digits, no whitespace,
    #    no forward-slash (slashes indicate URL paths, not tokens).
    if (
        len(value) >= 12
        and _RE_HAS_LETTER.search(value)
        and _RE_HAS_DIGIT.search(value)
        and not _RE_WHITESPACE.search(value)
        and "/" not in value
    ):
        return ValueSignature(kind=KIND_OPAQUE, confidence=0.65)

    # 6. All-digit ID
    if _RE_NUMERIC.match(value) and len(value) >= 4:
        return ValueSignature(kind=KIND_NUMERIC_ID, confidence=0.5)

    return ValueSignature(kind=KIND_STATIC, confidence=0.0)


def is_dynamic(value: str, floor: float = CONFIDENCE_FLOOR) -> bool:
    """Return True when *value* scores at or above *floor*."""
    return classify(value).confidence >= floor

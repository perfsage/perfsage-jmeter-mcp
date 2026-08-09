from __future__ import annotations

from urllib.parse import urlsplit

from perfsage_jmeter_mcp.recorder.models import CapturedRequest, Flow

STATIC_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".css", ".js", ".mjs", ".png", ".jpg", ".jpeg", ".gif",
        ".svg", ".ico", ".woff", ".woff2", ".ttf", ".eot", ".map",
        ".webp", ".avif",
    }
)

ANALYTICS_HOST_FRAGMENTS: tuple[str, ...] = (
    "google-analytics",
    "googletagmanager",
    "doubleclick",
    "segment.io",
    "hotjar",
    "sentry.io",
    "newrelic",
    "datadoghq",
    "facebook.net",
)


def is_static_asset(request: CapturedRequest) -> bool:
    parsed = urlsplit(request.url)
    host = parsed.hostname or ""
    path = parsed.path

    for fragment in ANALYTICS_HOST_FRAGMENTS:
        if fragment in host:
            return True

    if "/static/" in path:
        return True

    dot = path.rfind(".")
    if dot != -1:
        ext = path[dot:].lower()
        if ext in STATIC_EXTENSIONS:
            return True

    return False


def drop_static_assets(flow: Flow) -> Flow:
    return flow.filtered(lambda r: not is_static_asset(r))

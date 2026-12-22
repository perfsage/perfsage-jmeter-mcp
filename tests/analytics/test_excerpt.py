from __future__ import annotations

import pytest

from perfsage_jmeter_mcp.analytics.excerpt import sanitized_excerpt


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer s3cr3tvalue",
        "{'Authorization': 'Basic s3cr3tvalue'}",
        "sent bearer s3cr3tvalue to host",
        "GET /x?access_token=s3cr3tvalue&a=1",
        "password=s3cr3tvalue",
        'client_secret="s3cr3tvalue"',
        "connect https://ana:s3cr3tvalue@prom.local/api",
        "bad credential rvl_ab12_s3cr3tvalue",
    ],
)
def test_secrets_are_redacted(text: str) -> None:
    excerpt = sanitized_excerpt(text)

    assert "s3cr3tvalue" not in excerpt
    assert "[REDACTED]" in excerpt


def test_ansi_codes_are_stripped_and_plain_text_is_kept() -> None:
    assert sanitized_excerpt(" \x1b[1;31merror:\x1b[0m no rows \n") == "error: no rows"


def test_long_text_is_capped_keeping_both_ends() -> None:
    excerpt = sanitized_excerpt("Traceback " + "x" * 10_000 + " ValueError: boom")

    assert len(excerpt) <= 2_000
    assert excerpt.startswith("Traceback") and excerpt.endswith("ValueError: boom")
    assert "[truncated" in excerpt


def test_a_secret_across_the_cut_is_redacted_before_truncation() -> None:
    excerpt = sanitized_excerpt("x" * 990 + " token=" + "s" * 100 + " " + "y" * 3_000)

    assert "sss" not in excerpt

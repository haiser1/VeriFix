from __future__ import annotations

from typing import Any

from app.ingestion.scrubber import scrub_json, scrub_text

SECRET_TEXT = (
    "Authorization: Bearer abc123def456ghi789 "
    "password=hunter2 api_key=sk_live_4f9a8b7c6d5e "
    "email bob@example.com "
    "aws AKIAIOSFODNN7EXAMPLE "
    "github ghp_1234567890abcdefghijklmnopqrstuvwx "
    "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
    "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
)


def test_scrubs_common_secret_shapes() -> None:
    cleaned = scrub_text(SECRET_TEXT)

    assert "abc123def456ghi789" not in cleaned
    assert "hunter2" not in cleaned
    assert "sk_live_4f9a8b7c6d5e" not in cleaned
    assert "bob@example.com" not in cleaned
    assert "AKIAIOSFODNN7EXAMPLE" not in cleaned
    assert "ghp_1234567890abcdefghijklmnopqrstuvwx" not in cleaned
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
    assert "[REDACTED" in cleaned


def test_scrub_text_is_idempotent() -> None:
    once = scrub_text(SECRET_TEXT)
    twice = scrub_text(once)
    assert once == twice


def test_scrubs_nested_mappings_and_sensitive_keys() -> None:
    payload: dict[str, Any] = {
        "headers": {"Authorization": "Bearer top-secret-token"},
        "password": "hunter2",
        "user": {"email": "alice@example.com", "name": "Alice"},
        "items": [{"api_key": "sk_live_123456"}],
    }

    cleaned = scrub_json(payload)

    assert cleaned["headers"]["Authorization"] == "[REDACTED]"
    assert cleaned["password"] == "[REDACTED]"
    assert cleaned["user"]["email"] == "[REDACTED_EMAIL]"
    assert cleaned["user"]["name"] == "Alice"
    assert cleaned["items"][0]["api_key"] == "[REDACTED]"
    assert scrub_json(cleaned) == cleaned


def test_preserves_non_secret_values() -> None:
    payload = {
        "exception": {"type": "KeyError", "value": "'promo'"},
        "service": "orders-api",
        "count": 3,
        "enabled": True,
    }
    assert scrub_json(payload) == payload

"""Tests for redaction filter."""

import pytest

from gateway.redaction import (
    clear_registered_secrets,
    redact,
    redact_dict,
    redact_string,
    register_secret,
)


@pytest.fixture(autouse=True)
def clean_secrets():
    """Clear registered secrets before and after each test."""
    clear_registered_secrets()
    yield
    clear_registered_secrets()


class TestRedactString:
    """Tests for string redaction."""

    def test_registered_secret_redacted(self):
        """Registered secrets should be redacted."""
        register_secret("my-secret-key-12345")
        result = redact_string("Token is my-secret-key-12345")
        assert "my-secret-key-12345" not in result
        assert "[REDACTED]" in result

    def test_api_key_pattern_redacted(self):
        """API key patterns should be redacted."""
        result = redact_string('api_key: "sk-abc123def456ghij789klmno"')
        assert "sk-abc" not in result
        assert "[REDACTED]" in result

    def test_hex_string_redacted(self):
        """Long hex strings (potential secrets) should be redacted."""
        hex_secret = "a" * 64
        result = redact_string(f"Key: {hex_secret}")
        assert hex_secret not in result

    def test_normal_text_unchanged(self):
        """Normal text without secrets should be unchanged."""
        text = "This is a normal log message"
        result = redact_string(text)
        assert result == text


class TestRedactDict:
    """Tests for dictionary redaction."""

    def test_sensitive_key_redacted(self):
        """Values at sensitive keys should be redacted."""
        data = {
            "username": "user",
            "password": "secret123",
        }
        result = redact_dict(data)
        assert result["username"] == "user"
        assert result["password"] == "[REDACTED]"

    def test_nested_sensitive_key(self):
        """Nested sensitive keys should be redacted."""
        data = {
            "config": {
                "api_key": "secret123",
            }
        }
        result = redact_dict(data)
        assert result["config"]["api_key"] == "[REDACTED]"

    def test_registered_secret_in_value(self):
        """Registered secrets in values should be redacted."""
        register_secret("supersecret12345")
        data = {"message": "Using key supersecret12345"}
        result = redact_dict(data)
        assert "supersecret12345" not in result["message"]

    def test_max_depth(self):
        """Deep nesting should be truncated."""
        data = {"level": 1}
        current = data
        for i in range(15):
            current["nested"] = {"level": i}
            current = current["nested"]

        result = redact_dict(data)
        assert "_truncated" in str(result)


class TestRedact:
    """Tests for generic redact function."""

    def test_redact_string(self):
        """Should redact strings."""
        register_secret("mysecret1234")
        result = redact("Value is mysecret1234")
        assert "mysecret1234" not in result

    def test_redact_dict(self):
        """Should redact dicts."""
        result = redact({"password": "secret"})
        assert result["password"] == "[REDACTED]"

    def test_redact_list(self):
        """Should redact lists."""
        register_secret("listsecret123")
        result = redact(["normal", "has listsecret123"])
        assert "listsecret123" not in result[1]

    def test_redact_non_string(self):
        """Non-string primitives should pass through."""
        assert redact(123) == 123
        assert redact(True) is True
        assert redact(None) is None

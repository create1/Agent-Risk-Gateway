"""Redaction filter for secrets in logs and responses."""

import re
from collections.abc import Callable, MutableMapping
from typing import Any

_REDACTED = "[REDACTED]"

_registered_secrets: set[str] = set()

_SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|apikey)['\"]?\s*[:=]\s*['\"]?([a-zA-Z0-9_\-]{16,})"),
    re.compile(r"(?i)(secret|password|passwd|pwd)['\"]?\s*[:=]\s*['\"]?([^\s'\"]{8,})"),
    re.compile(r"(?i)(token)['\"]?\s*[:=]\s*['\"]?([a-zA-Z0-9_\-\.]{20,})"),
    re.compile(r"(?i)(bearer)\s+([a-zA-Z0-9_\-\.]{20,})"),
    re.compile(r"[a-fA-F0-9]{64}"),
    re.compile(r"(?i)sk-[a-zA-Z0-9]{24,}"),
    re.compile(r"(?i)pk-[a-zA-Z0-9]{24,}"),
]

_SENSITIVE_KEYS = {
    "password",
    "passwd",
    "pwd",
    "secret",
    "api_key",
    "apikey",
    "api-key",
    "token",
    "auth",
    "authorization",
    "credential",
    "private_key",
    "privatekey",
    "secret_key",
    "secretkey",
}


def register_secret(value: str) -> None:
    """
    Register a secret value for redaction.

    Call this at startup for each loaded secret.
    """
    if value and len(value) >= 4:
        _registered_secrets.add(value)


def clear_registered_secrets() -> None:
    """Clear all registered secrets (for testing)."""
    _registered_secrets.clear()


def redact_string(text: str) -> str:
    """
    Redact known secrets and patterns from a string.

    Args:
        text: String to redact

    Returns:
        String with secrets replaced by [REDACTED]
    """
    result = text

    for secret in _registered_secrets:
        if secret in result:
            result = result.replace(secret, _REDACTED)

    for pattern in _SECRET_PATTERNS:
        result = pattern.sub(_REDACTED, result)

    return result


def redact_dict(data: dict[str, Any], depth: int = 0, max_depth: int = 10) -> dict[str, Any]:
    """
    Recursively redact secrets from a dictionary.

    Args:
        data: Dictionary to redact
        depth: Current recursion depth
        max_depth: Maximum recursion depth

    Returns:
        Dictionary with secrets redacted
    """
    if depth > max_depth:
        return {"_truncated": "max depth exceeded"}

    result: dict[str, Any] = {}

    for key, value in data.items():
        key_lower = key.lower()

        if any(s in key_lower for s in _SENSITIVE_KEYS):
            result[key] = _REDACTED
        elif isinstance(value, str):
            result[key] = redact_string(value)
        elif isinstance(value, dict):
            result[key] = redact_dict(value, depth + 1, max_depth)
        elif isinstance(value, list):
            result[key] = redact_list(value, depth + 1, max_depth)
        else:
            result[key] = value

    return result


def redact_list(data: list[Any], depth: int = 0, max_depth: int = 10) -> list[Any]:
    """
    Recursively redact secrets from a list.

    Args:
        data: List to redact
        depth: Current recursion depth
        max_depth: Maximum recursion depth

    Returns:
        List with secrets redacted
    """
    if depth > max_depth:
        return ["_truncated: max depth exceeded"]

    result: list[Any] = []
    for item in data:
        if isinstance(item, str):
            result.append(redact_string(item))
        elif isinstance(item, dict):
            result.append(redact_dict(item, depth + 1, max_depth))
        elif isinstance(item, list):
            result.append(redact_list(item, depth + 1, max_depth))
        else:
            result.append(item)

    return result


def redact(data: Any) -> Any:
    """
    Redact secrets from any data structure.

    Args:
        data: Data to redact (string, dict, list, or other)

    Returns:
        Data with secrets redacted
    """
    if isinstance(data, str):
        return redact_string(data)
    elif isinstance(data, dict):
        return redact_dict(data)
    elif isinstance(data, list):
        return redact_list(data)
    else:
        return data


def redact_processor(
    logger: Any,
    method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    """
    Structlog processor that redacts secrets from log events.

    Add this to the structlog processor chain to automatically
    redact secrets from all log output.

    Example:
        structlog.configure(
            processors=[
                ...,
                redact_processor,
                structlog.dev.ConsoleRenderer(),
            ]
        )
    """
    for key, value in list(event_dict.items()):
        if key in ("event", "logger", "level", "timestamp"):
            continue

        key_lower = key.lower()
        if any(s in key_lower for s in _SENSITIVE_KEYS):
            event_dict[key] = _REDACTED
        elif isinstance(value, str):
            event_dict[key] = redact_string(value)
        elif isinstance(value, dict):
            event_dict[key] = redact_dict(value)
        elif isinstance(value, list):
            event_dict[key] = redact_list(value)

    if "event" in event_dict and isinstance(event_dict["event"], str):
        event_dict["event"] = redact_string(event_dict["event"])

    return event_dict


class RedactingMiddleware:
    """
    ASGI middleware that redacts secrets from responses.

    Wraps response bodies and headers to prevent secret leakage.
    """

    def __init__(self, app: Any) -> None:
        """Initialize middleware with ASGI app."""
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        """Process ASGI request."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def redacting_send(message: dict) -> None:
            if message["type"] == "http.response.body":
                body = message.get("body", b"")
                if body:
                    try:
                        text = body.decode("utf-8")
                        redacted = redact_string(text)
                        message["body"] = redacted.encode("utf-8")
                    except UnicodeDecodeError:
                        pass

            elif message["type"] == "http.response.start":
                headers = message.get("headers", [])
                redacted_headers = []
                for name, value in headers:
                    name_str = (
                        name.decode("utf-8").lower() if isinstance(name, bytes) else name.lower()
                    )
                    if any(s in name_str for s in _SENSITIVE_KEYS):
                        redacted_headers.append((name, b"[REDACTED]"))
                    else:
                        redacted_headers.append((name, value))
                message["headers"] = redacted_headers

            await send(message)

        await self.app(scope, receive, redacting_send)

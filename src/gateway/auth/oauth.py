"""OAuth 2.1 JWT validation for remote MCP/REST endpoints.

The gateway acts as an OAuth resource server, validating JWT access tokens
from a configured issuer.
"""

import time
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, Field

from gateway.logging import get_logger
from gateway.settings import get_settings

logger = get_logger(__name__)


class OAuthConfig(BaseModel):
    """OAuth configuration."""

    enabled: bool = Field(default=False)
    issuer: str = Field(default="")
    audience: str = Field(default="")
    jwks_uri: str = Field(default="")
    required_scopes: list[str] = Field(default_factory=list)


@dataclass
class TokenClaims:
    """Validated JWT claims."""

    sub: str
    iss: str
    aud: str | list[str]
    exp: int
    iat: int
    scopes: list[str]
    raw_claims: dict[str, Any]


class JWKSCache:
    """JWKS key cache with automatic refresh."""

    def __init__(self, jwks_uri: str, refresh_interval: int = 3600) -> None:
        self._jwks_uri = jwks_uri
        self._refresh_interval = refresh_interval
        self._keys: dict[str, Any] = {}
        self._last_refresh: float = 0
        self._client: httpx.AsyncClient | None = None

    async def get_key(self, kid: str) -> dict[str, Any] | None:
        """Get a key by ID, refreshing cache if needed."""
        if time.time() - self._last_refresh > self._refresh_interval:
            await self._refresh()

        return self._keys.get(kid)

    async def _refresh(self) -> None:
        """Refresh the JWKS cache."""
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=10.0)

        try:
            response = await self._client.get(self._jwks_uri)
            response.raise_for_status()
            data = response.json()

            self._keys = {key["kid"]: key for key in data.get("keys", []) if "kid" in key}
            self._last_refresh = time.time()

            logger.info("jwks_refreshed", key_count=len(self._keys))
        except Exception as e:
            logger.warning("jwks_refresh_failed", error=str(e))

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client:
            await self._client.aclose()
            self._client = None


class OAuthError(Exception):
    """OAuth validation error."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class OAuthValidator:
    """OAuth 2.1 JWT token validator."""

    def __init__(self, config: OAuthConfig) -> None:
        self._config = config
        self._jwks_cache: JWKSCache | None = None

        if config.enabled and config.jwks_uri:
            self._jwks_cache = JWKSCache(config.jwks_uri)

    @property
    def enabled(self) -> bool:
        """Check if OAuth is enabled."""
        return self._config.enabled

    async def validate_token(self, token: str) -> TokenClaims:
        """
        Validate a JWT access token.

        Raises OAuthError on validation failure.
        """
        if not self._config.enabled:
            raise OAuthError("oauth_disabled", "OAuth is not enabled")

        try:
            import jwt
        except ImportError as e:
            raise OAuthError("missing_dependency", "PyJWT not installed") from e

        try:
            jwt.decode(token, options={"verify_signature": False})
        except jwt.exceptions.DecodeError as e:
            raise OAuthError("invalid_token", f"Invalid JWT format: {e}") from e

        kid = jwt.get_unverified_header(token).get("kid")
        if not kid:
            raise OAuthError("missing_kid", "Token missing key ID (kid)")

        if self._jwks_cache is None:
            raise OAuthError("jwks_not_configured", "JWKS URI not configured")

        key_data = await self._jwks_cache.get_key(kid)
        if key_data is None:
            raise OAuthError("unknown_key", f"Unknown key ID: {kid}")

        try:
            from jwt import PyJWK

            jwk = PyJWK.from_dict(key_data)

            claims = jwt.decode(
                token,
                jwk.key,
                algorithms=["RS256", "ES256"],
                issuer=self._config.issuer,
                audience=self._config.audience,
                options={
                    "verify_exp": True,
                    "verify_iat": True,
                    "verify_iss": True,
                    "verify_aud": True,
                    "require": ["exp", "iat", "iss", "aud", "sub"],
                },
            )
        except jwt.exceptions.ExpiredSignatureError as e:
            raise OAuthError("token_expired", "Token has expired") from e
        except jwt.exceptions.InvalidIssuerError as e:
            raise OAuthError(
                "invalid_issuer", f"Invalid issuer, expected: {self._config.issuer}"
            ) from e
        except jwt.exceptions.InvalidAudienceError as e:
            raise OAuthError(
                "invalid_audience", f"Invalid audience, expected: {self._config.audience}"
            ) from e
        except jwt.exceptions.InvalidSignatureError as e:
            raise OAuthError("invalid_signature", "Invalid token signature") from e
        except jwt.exceptions.PyJWTError as e:
            raise OAuthError("validation_failed", f"Token validation failed: {e}") from e

        scope_claim = claims.get("scope", "")
        if isinstance(scope_claim, str):
            scopes = scope_claim.split() if scope_claim else []
        elif isinstance(scope_claim, list):
            scopes = scope_claim
        else:
            scopes = []

        for required_scope in self._config.required_scopes:
            if required_scope not in scopes:
                raise OAuthError("insufficient_scope", f"Missing required scope: {required_scope}")

        return TokenClaims(
            sub=claims["sub"],
            iss=claims["iss"],
            aud=claims["aud"],
            exp=claims["exp"],
            iat=claims["iat"],
            scopes=scopes,
            raw_claims=claims,
        )

    async def close(self) -> None:
        """Close the validator."""
        if self._jwks_cache:
            await self._jwks_cache.close()


_oauth_validator: OAuthValidator | None = None


def get_oauth_config() -> OAuthConfig:
    """Get OAuth configuration from settings."""
    settings = get_settings()

    return OAuthConfig(
        enabled=getattr(settings, "oauth_enabled", False),
        issuer=getattr(settings, "oauth_issuer", ""),
        audience=getattr(settings, "oauth_audience", ""),
        jwks_uri=getattr(settings, "oauth_jwks_uri", ""),
        required_scopes=getattr(settings, "oauth_required_scopes", []),
    )


async def get_oauth_validator() -> OAuthValidator:
    """Get the OAuth validator singleton."""
    global _oauth_validator

    if _oauth_validator is None:
        config = get_oauth_config()
        _oauth_validator = OAuthValidator(config)

    return _oauth_validator


async def close_oauth_validator() -> None:
    """Close the OAuth validator."""
    global _oauth_validator

    if _oauth_validator:
        await _oauth_validator.close()
        _oauth_validator = None

"""Secrets providers: OpenBao and encrypted file."""

import base64
import json
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from gateway.logging import get_logger
from gateway.redaction import register_secret

logger = get_logger(__name__)


@dataclass(frozen=True)
class ExchangeCredentials:
    """Exchange API credentials."""

    api_key: str
    secret: str
    password: str | None = None


class SecretsProvider(ABC):
    """Abstract base class for secrets providers."""

    @abstractmethod
    async def get_exchange_credentials(self, secret_ref: str) -> ExchangeCredentials:
        """
        Retrieve exchange credentials by reference.

        Args:
            secret_ref: Path to the secret in the provider

        Returns:
            ExchangeCredentials with API key, secret, and optional password

        Raises:
            SecretsError: If credentials cannot be retrieved
        """
        ...

    @abstractmethod
    async def close(self) -> None:
        """Close provider connections."""
        ...


class SecretsError(Exception):
    """Error retrieving secrets."""

    pass


class OpenBaoProvider(SecretsProvider):
    """
    OpenBao (Vault-compatible) secrets provider.

    Uses AppRole authentication and KV v2 engine.
    Path format: gateway/exchanges/<account-name>
    """

    def __init__(
        self,
        addr: str,
        role_id: str,
        secret_id: str,
        mount_path: str = "secret",
    ) -> None:
        """
        Initialize OpenBao provider.

        Args:
            addr: OpenBao server address
            role_id: AppRole role ID
            secret_id: AppRole secret ID
            mount_path: KV v2 mount path
        """
        self._addr = addr.rstrip("/")
        self._role_id = role_id
        self._secret_id = secret_id
        self._mount_path = mount_path
        self._token: str | None = None
        self._client = httpx.AsyncClient(timeout=10.0)

    async def _authenticate(self) -> str:
        """Authenticate with AppRole and get token."""
        url = f"{self._addr}/v1/auth/approle/login"
        payload = {
            "role_id": self._role_id,
            "secret_id": self._secret_id,
        }

        try:
            response = await self._client.post(url, json=payload)
            response.raise_for_status()
            data = response.json()
            self._token = data["auth"]["client_token"]
            return self._token
        except httpx.HTTPStatusError as e:
            raise SecretsError(f"OpenBao authentication failed: {e.response.status_code}") from e
        except Exception as e:
            raise SecretsError(f"OpenBao authentication error: {e}") from e

    async def _get_token(self) -> str:
        """Get cached token or authenticate."""
        if self._token is None:
            return await self._authenticate()
        return self._token

    async def get_exchange_credentials(self, secret_ref: str) -> ExchangeCredentials:
        """
        Get exchange credentials from OpenBao.

        Args:
            secret_ref: Path like 'gateway/exchanges/kraken-main'

        Returns:
            ExchangeCredentials
        """
        token = await self._get_token()
        url = f"{self._addr}/v1/{self._mount_path}/data/{secret_ref}"
        headers = {"X-Vault-Token": token}

        try:
            response = await self._client.get(url, headers=headers)

            if response.status_code == 403:
                self._token = None
                token = await self._authenticate()
                headers = {"X-Vault-Token": token}
                response = await self._client.get(url, headers=headers)

            response.raise_for_status()
            data = response.json()
            secret_data = data["data"]["data"]

            api_key = secret_data.get("apiKey", "")
            secret = secret_data.get("secret", "")
            password = secret_data.get("password")

            if not api_key or not secret:
                raise SecretsError(f"Missing required fields in {secret_ref}")

            register_secret(api_key)
            register_secret(secret)
            if password:
                register_secret(password)

            return ExchangeCredentials(
                api_key=api_key,
                secret=secret,
                password=password,
            )

        except httpx.HTTPStatusError as e:
            raise SecretsError(
                f"Failed to retrieve {secret_ref}: {e.response.status_code}"
            ) from e
        except KeyError as e:
            raise SecretsError(f"Invalid secret structure at {secret_ref}: {e}") from e
        except Exception as e:
            if isinstance(e, SecretsError):
                raise
            raise SecretsError(f"Error retrieving {secret_ref}: {e}") from e

    async def close(self) -> None:
        """Close HTTP client."""
        await self._client.aclose()


class FileSecretsProvider(SecretsProvider):
    """
    Encrypted file secrets provider for development.

    Uses AES-256-GCM encryption.
    File format: JSON encrypted with the key.
    """

    def __init__(self, file_path: str, encryption_key: str) -> None:
        """
        Initialize file secrets provider.

        Args:
            file_path: Path to encrypted secrets file
            encryption_key: 32-byte hex-encoded encryption key
        """
        self._file_path = Path(file_path)
        try:
            self._key = bytes.fromhex(encryption_key)
            if len(self._key) != 32:
                raise ValueError("Key must be 32 bytes")
        except ValueError as e:
            raise SecretsError(f"Invalid encryption key: {e}") from e

        self._secrets: dict[str, dict[str, Any]] | None = None
        self._cipher = AESGCM(self._key)

    def _load_secrets(self) -> dict[str, dict[str, Any]]:
        """Load and decrypt secrets from file."""
        if self._secrets is not None:
            return self._secrets

        if not self._file_path.exists():
            logger.warning("secrets_file_not_found", path=str(self._file_path))
            self._secrets = {}
            return self._secrets

        try:
            encrypted_data = self._file_path.read_bytes()

            if len(encrypted_data) < 12:
                raise SecretsError("Invalid encrypted file format")

            nonce = encrypted_data[:12]
            ciphertext = encrypted_data[12:]

            plaintext = self._cipher.decrypt(nonce, ciphertext, None)
            self._secrets = json.loads(plaintext.decode("utf-8"))

            return self._secrets

        except json.JSONDecodeError as e:
            raise SecretsError(f"Invalid secrets file format: {e}") from e
        except Exception as e:
            if isinstance(e, SecretsError):
                raise
            raise SecretsError(f"Failed to load secrets: {e}") from e

    async def get_exchange_credentials(self, secret_ref: str) -> ExchangeCredentials:
        """
        Get exchange credentials from encrypted file.

        Args:
            secret_ref: Key in the secrets file (e.g., 'gateway/exchanges/kraken-main')

        Returns:
            ExchangeCredentials
        """
        secrets = self._load_secrets()

        if secret_ref not in secrets:
            raise SecretsError(f"Secret not found: {secret_ref}")

        secret_data = secrets[secret_ref]

        api_key = secret_data.get("apiKey", "")
        secret = secret_data.get("secret", "")
        password = secret_data.get("password")

        if not api_key or not secret:
            raise SecretsError(f"Missing required fields in {secret_ref}")

        register_secret(api_key)
        register_secret(secret)
        if password:
            register_secret(password)

        return ExchangeCredentials(
            api_key=api_key,
            secret=secret,
            password=password,
        )

    async def close(self) -> None:
        """No resources to close."""
        pass

    @staticmethod
    def create_encrypted_file(
        file_path: str,
        encryption_key: str,
        secrets: dict[str, dict[str, Any]],
    ) -> None:
        """
        Create an encrypted secrets file.

        Args:
            file_path: Output file path
            encryption_key: 32-byte hex-encoded key
            secrets: Dictionary of secrets to encrypt
        """
        key = bytes.fromhex(encryption_key)
        if len(key) != 32:
            raise ValueError("Key must be 32 bytes (64 hex chars)")

        cipher = AESGCM(key)
        nonce = os.urandom(12)
        plaintext = json.dumps(secrets).encode("utf-8")
        ciphertext = cipher.encrypt(nonce, plaintext, None)

        Path(file_path).parent.mkdir(parents=True, exist_ok=True)
        Path(file_path).write_bytes(nonce + ciphertext)


def get_secrets_provider() -> SecretsProvider:
    """
    Get the configured secrets provider.

    Returns:
        SecretsProvider based on SECRETS_PROVIDER setting
    """
    from gateway.settings import SecretsProvider as SPEnum
    from gateway.settings import get_settings

    settings = get_settings()

    if settings.secrets_provider == SPEnum.OPENBAO:
        if not settings.openbao_role_id or not settings.openbao_secret_id:
            raise SecretsError("OpenBao credentials not configured")

        return OpenBaoProvider(
            addr=settings.openbao_addr,
            role_id=settings.openbao_role_id,
            secret_id=settings.openbao_secret_id,
        )

    elif settings.secrets_provider == SPEnum.FILE:
        if not settings.secrets_file_key:
            raise SecretsError("File secrets encryption key not configured")

        return FileSecretsProvider(
            file_path=settings.secrets_file_path,
            encryption_key=settings.secrets_file_key,
        )

    else:
        raise SecretsError(f"Unknown secrets provider: {settings.secrets_provider}")

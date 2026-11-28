"""Tests for secrets providers."""

import json
import os
import tempfile
from pathlib import Path

import pytest

from gateway.secrets.providers import (
    ExchangeCredentials,
    FileSecretsProvider,
    SecretsError,
)


class TestFileSecretsProvider:
    """Tests for file secrets provider."""

    def test_create_encrypted_file(self, tmp_path: Path):
        """Test creating an encrypted secrets file."""
        key = os.urandom(32).hex()
        file_path = tmp_path / "secrets.enc"

        secrets = {
            "gateway/exchanges/test-account": {
                "apiKey": "test-api-key-12345",
                "secret": "test-secret-67890",
                "password": "test-pass",
            }
        }

        FileSecretsProvider.create_encrypted_file(
            str(file_path),
            key,
            secrets,
        )

        assert file_path.exists()
        encrypted = file_path.read_bytes()
        assert len(encrypted) >= 12
        assert b"test-api-key" not in encrypted

    @pytest.mark.asyncio
    async def test_get_credentials(self, tmp_path: Path):
        """Test retrieving credentials from encrypted file."""
        key = os.urandom(32).hex()
        file_path = tmp_path / "secrets.enc"

        secrets = {
            "gateway/exchanges/kraken-main": {
                "apiKey": "kraken-api-key-xyz",
                "secret": "kraken-secret-abc",
            }
        }

        FileSecretsProvider.create_encrypted_file(
            str(file_path),
            key,
            secrets,
        )

        provider = FileSecretsProvider(str(file_path), key)
        creds = await provider.get_exchange_credentials("gateway/exchanges/kraken-main")

        assert creds.api_key == "kraken-api-key-xyz"
        assert creds.secret == "kraken-secret-abc"
        assert creds.password is None

    @pytest.mark.asyncio
    async def test_get_credentials_with_password(self, tmp_path: Path):
        """Test retrieving credentials that include password."""
        key = os.urandom(32).hex()
        file_path = tmp_path / "secrets.enc"

        secrets = {
            "gateway/exchanges/coinbase-main": {
                "apiKey": "cb-key",
                "secret": "cb-secret",
                "password": "cb-passphrase",
            }
        }

        FileSecretsProvider.create_encrypted_file(
            str(file_path),
            key,
            secrets,
        )

        provider = FileSecretsProvider(str(file_path), key)
        creds = await provider.get_exchange_credentials("gateway/exchanges/coinbase-main")

        assert creds.api_key == "cb-key"
        assert creds.secret == "cb-secret"
        assert creds.password == "cb-passphrase"

    @pytest.mark.asyncio
    async def test_missing_secret(self, tmp_path: Path):
        """Test error when secret not found."""
        key = os.urandom(32).hex()
        file_path = tmp_path / "secrets.enc"

        secrets = {"gateway/exchanges/existing": {"apiKey": "k", "secret": "s"}}
        FileSecretsProvider.create_encrypted_file(str(file_path), key, secrets)

        provider = FileSecretsProvider(str(file_path), key)

        with pytest.raises(SecretsError, match="Secret not found"):
            await provider.get_exchange_credentials("gateway/exchanges/nonexistent")

    @pytest.mark.asyncio
    async def test_missing_required_fields(self, tmp_path: Path):
        """Test error when apiKey or secret is missing."""
        key = os.urandom(32).hex()
        file_path = tmp_path / "secrets.enc"

        secrets = {"gateway/exchanges/incomplete": {"apiKey": "k"}}
        FileSecretsProvider.create_encrypted_file(str(file_path), key, secrets)

        provider = FileSecretsProvider(str(file_path), key)

        with pytest.raises(SecretsError, match="Missing required fields"):
            await provider.get_exchange_credentials("gateway/exchanges/incomplete")

    def test_invalid_key_length(self, tmp_path: Path):
        """Test error with invalid key length."""
        short_hex_key = "aabbccdd"
        with pytest.raises(SecretsError, match="Key must be 32 bytes"):
            FileSecretsProvider(str(tmp_path / "secrets.enc"), short_hex_key)

    def test_invalid_key_format(self, tmp_path: Path):
        """Test error with non-hex key."""
        with pytest.raises(SecretsError, match="Invalid encryption key"):
            FileSecretsProvider(str(tmp_path / "secrets.enc"), "g" * 64)

    @pytest.mark.asyncio
    async def test_missing_file(self, tmp_path: Path):
        """Test handling missing secrets file."""
        key = os.urandom(32).hex()
        provider = FileSecretsProvider(str(tmp_path / "nonexistent.enc"), key)

        with pytest.raises(SecretsError, match="Secret not found"):
            await provider.get_exchange_credentials("any/path")

    @pytest.mark.asyncio
    async def test_wrong_key(self, tmp_path: Path):
        """Test error with wrong decryption key."""
        key1 = os.urandom(32).hex()
        key2 = os.urandom(32).hex()
        file_path = tmp_path / "secrets.enc"

        secrets = {"test": {"apiKey": "k", "secret": "s"}}
        FileSecretsProvider.create_encrypted_file(str(file_path), key1, secrets)

        provider = FileSecretsProvider(str(file_path), key2)

        with pytest.raises(SecretsError):
            await provider.get_exchange_credentials("test")

    @pytest.mark.asyncio
    async def test_secrets_registered_for_redaction(self, tmp_path: Path):
        """Test that loaded secrets are registered for redaction."""
        from gateway.redaction import _registered_secrets, clear_registered_secrets

        clear_registered_secrets()

        key = os.urandom(32).hex()
        file_path = tmp_path / "secrets.enc"

        secrets = {
            "gateway/exchanges/test": {
                "apiKey": "my-unique-api-key-for-test",
                "secret": "my-unique-secret-for-test",
            }
        }
        FileSecretsProvider.create_encrypted_file(str(file_path), key, secrets)

        provider = FileSecretsProvider(str(file_path), key)
        await provider.get_exchange_credentials("gateway/exchanges/test")

        assert "my-unique-api-key-for-test" in _registered_secrets
        assert "my-unique-secret-for-test" in _registered_secrets

        clear_registered_secrets()

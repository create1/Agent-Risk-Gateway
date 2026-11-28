"""Agent token authentication."""

import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.db.models import Agent, AgentToken

TOKEN_PREFIX = "gw_"
TOKEN_BYTES = 32
DEFAULT_EXPIRY_DAYS = 30

_hasher = PasswordHasher()


@dataclass
class TokenInfo:
    """Information about a validated token."""

    token_id: UUID
    agent_id: UUID
    agent_name: str
    agent_mode: str
    agent_status: str
    scopes: list[str]
    expires_at: datetime


def generate_token() -> tuple[str, str, str]:
    """
    Generate a new agent token.

    Returns:
        Tuple of (full_token, token_hash, prefix)
    """
    raw = secrets.token_urlsafe(TOKEN_BYTES)
    full_token = f"{TOKEN_PREFIX}{raw}"
    prefix = raw[:8]
    token_hash = _hasher.hash(full_token)
    return full_token, token_hash, prefix


async def create_token(
    session: AsyncSession,
    agent_id: UUID,
    scopes: list[Literal["read", "trade"]],
    expiry_days: int = DEFAULT_EXPIRY_DAYS,
) -> tuple[str, AgentToken]:
    """
    Create a new token for an agent.

    Args:
        session: Database session
        agent_id: Agent UUID
        scopes: Token scopes (read, trade)
        expiry_days: Days until expiration

    Returns:
        Tuple of (plaintext_token, AgentToken record)
    """
    full_token, token_hash, prefix = generate_token()
    expires_at = datetime.now(timezone.utc) + timedelta(days=expiry_days)

    token = AgentToken(
        agent_id=agent_id,
        token_hash=token_hash,
        prefix=prefix,
        scopes=list(scopes),
        expires_at=expires_at,
    )
    session.add(token)
    await session.flush()

    return full_token, token


async def validate_token(
    session: AsyncSession,
    token: str,
    required_scope: Literal["read", "trade"] | None = None,
) -> TokenInfo | None:
    """
    Validate an agent token and return token info if valid.

    Uses constant-time comparison to prevent timing attacks.

    Args:
        session: Database session
        token: Token string to validate
        required_scope: Required scope (if any)

    Returns:
        TokenInfo if valid, None if invalid
    """
    if not token.startswith(TOKEN_PREFIX):
        return None

    raw_token = token[len(TOKEN_PREFIX):]
    if len(raw_token) < 8:
        return None

    prefix = raw_token[:8]

    result = await session.execute(
        select(AgentToken, Agent)
        .join(Agent, AgentToken.agent_id == Agent.id)
        .where(AgentToken.prefix == prefix)
        .where(AgentToken.revoked_at.is_(None))
        .where(AgentToken.expires_at > datetime.now(timezone.utc))
    )
    rows = result.all()

    for token_record, agent in rows:
        try:
            _hasher.verify(token_record.token_hash, token)
        except VerifyMismatchError:
            continue

        if _hasher.check_needs_rehash(token_record.token_hash):
            new_hash = _hasher.hash(token)
            await session.execute(
                update(AgentToken)
                .where(AgentToken.id == token_record.id)
                .values(token_hash=new_hash)
            )

        await session.execute(
            update(AgentToken)
            .where(AgentToken.id == token_record.id)
            .values(last_used_at=datetime.now(timezone.utc))
        )

        if required_scope and required_scope not in token_record.scopes:
            return None

        return TokenInfo(
            token_id=token_record.id,
            agent_id=agent.id,
            agent_name=agent.name,
            agent_mode=agent.mode.value if hasattr(agent.mode, "value") else agent.mode,
            agent_status=agent.status.value if hasattr(agent.status, "value") else agent.status,
            scopes=token_record.scopes,
            expires_at=token_record.expires_at,
        )

    return None


async def revoke_token(
    session: AsyncSession,
    token_id: UUID,
) -> bool:
    """
    Revoke a token by ID.

    Args:
        session: Database session
        token_id: Token UUID to revoke

    Returns:
        True if revoked, False if not found
    """
    result = await session.execute(
        update(AgentToken)
        .where(AgentToken.id == token_id)
        .where(AgentToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(timezone.utc))
    )
    return result.rowcount > 0


def constant_time_compare(a: str, b: str) -> bool:
    """Compare two strings in constant time."""
    return hmac.compare_digest(a.encode(), b.encode())

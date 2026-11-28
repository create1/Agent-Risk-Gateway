"""Admin authentication and session management."""

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.db.models import AdminSession, AdminUser
from gateway.logging import get_logger

logger = get_logger(__name__)

SESSION_COOKIE_NAME = "gw_admin_session"
CSRF_HEADER_NAME = "X-CSRF-Token"
CSRF_FORM_FIELD = "csrf_token"
SESSION_EXPIRY_HOURS = 24
SESSION_TOKEN_BYTES = 32
CSRF_TOKEN_BYTES = 32

_hasher = PasswordHasher()


@dataclass
class AdminSessionInfo:
    """Information about an authenticated admin session."""

    session_id: UUID
    admin_user_id: UUID
    username: str
    csrf_token: str
    expires_at: datetime


def hash_password(password: str) -> str:
    """Hash a password using argon2id."""
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Verify a password against a hash. Returns False on mismatch."""
    try:
        _hasher.verify(password_hash, password)
        return True
    except VerifyMismatchError:
        return False


def check_needs_rehash(password_hash: str) -> bool:
    """Check if a password hash needs to be rehashed."""
    return _hasher.check_needs_rehash(password_hash)


def generate_session_token() -> tuple[str, str]:
    """Generate a session token and its hash."""
    token = secrets.token_urlsafe(SESSION_TOKEN_BYTES)
    token_hash = _hasher.hash(token)
    return token, token_hash


def generate_csrf_token() -> str:
    """Generate a CSRF token."""
    return secrets.token_urlsafe(CSRF_TOKEN_BYTES)


async def create_admin_user(
    session: AsyncSession,
    username: str,
    password: str,
) -> AdminUser:
    """Create a new admin user."""
    password_hash = hash_password(password)

    admin_user = AdminUser(
        username=username,
        password_hash=password_hash,
    )
    session.add(admin_user)
    await session.flush()

    return admin_user


async def authenticate_admin(
    session: AsyncSession,
    username: str,
    password: str,
) -> AdminUser | None:
    """Authenticate an admin user. Returns None on failure."""
    result = await session.execute(select(AdminUser).where(AdminUser.username == username))
    admin_user = result.scalar_one_or_none()

    if admin_user is None:
        return None

    if not verify_password(admin_user.password_hash, password):
        return None

    if check_needs_rehash(admin_user.password_hash):
        new_hash = hash_password(password)
        await session.execute(
            update(AdminUser).where(AdminUser.id == admin_user.id).values(password_hash=new_hash)
        )

    await session.execute(
        update(AdminUser)
        .where(AdminUser.id == admin_user.id)
        .values(last_login_at=datetime.now(UTC))
    )

    return admin_user


async def create_session(
    session: AsyncSession,
    admin_user: AdminUser,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> tuple[str, AdminSession]:
    """Create a new admin session. Returns (session_token, session_record)."""
    token, token_hash = generate_session_token()
    csrf_token = generate_csrf_token()

    admin_session = AdminSession(
        admin_user_id=admin_user.id,
        session_hash=token_hash,
        csrf_token=csrf_token,
        expires_at=datetime.now(UTC) + timedelta(hours=SESSION_EXPIRY_HOURS),
        ip_address=ip_address,
        user_agent=user_agent,
    )
    session.add(admin_session)
    await session.flush()

    return token, admin_session


async def validate_session(
    session: AsyncSession,
    session_token: str,
) -> AdminSessionInfo | None:
    """Validate a session token. Returns session info or None."""
    result = await session.execute(
        select(AdminSession, AdminUser)
        .join(AdminUser, AdminSession.admin_user_id == AdminUser.id)
        .where(AdminSession.revoked_at.is_(None))
        .where(AdminSession.expires_at > datetime.now(UTC))
    )
    rows = result.all()

    for admin_session, admin_user in rows:
        try:
            _hasher.verify(admin_session.session_hash, session_token)
        except VerifyMismatchError:
            continue

        if _hasher.check_needs_rehash(admin_session.session_hash):
            new_hash = _hasher.hash(session_token)
            await session.execute(
                update(AdminSession)
                .where(AdminSession.id == admin_session.id)
                .values(session_hash=new_hash)
            )

        return AdminSessionInfo(
            session_id=admin_session.id,
            admin_user_id=admin_user.id,
            username=admin_user.username,
            csrf_token=admin_session.csrf_token,
            expires_at=admin_session.expires_at,
        )

    return None


async def revoke_session(
    session: AsyncSession,
    session_id: UUID,
) -> bool:
    """Revoke a session by ID."""
    result = await session.execute(
        update(AdminSession)
        .where(AdminSession.id == session_id)
        .where(AdminSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    return result.rowcount > 0


async def revoke_all_sessions(
    session: AsyncSession,
    admin_user_id: UUID,
) -> int:
    """Revoke all sessions for an admin user."""
    result = await session.execute(
        update(AdminSession)
        .where(AdminSession.admin_user_id == admin_user_id)
        .where(AdminSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    return result.rowcount


async def get_admin_user(
    session: AsyncSession,
    admin_user_id: UUID,
) -> AdminUser | None:
    """Get an admin user by ID."""
    result = await session.execute(select(AdminUser).where(AdminUser.id == admin_user_id))
    return result.scalar_one_or_none()


async def get_admin_user_by_username(
    session: AsyncSession,
    username: str,
) -> AdminUser | None:
    """Get an admin user by username."""
    result = await session.execute(select(AdminUser).where(AdminUser.username == username))
    return result.scalar_one_or_none()


async def admin_user_exists(session: AsyncSession) -> bool:
    """Check if any admin user exists."""
    result = await session.execute(select(AdminUser.id).limit(1))
    return result.scalar_one_or_none() is not None

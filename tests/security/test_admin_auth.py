"""Security tests for admin authentication."""

import pytest
import pytest_asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker

from gateway.auth.admin import (
    CSRF_FORM_FIELD,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    authenticate_admin,
    create_admin_user,
    create_session,
    admin_user_exists,
    generate_csrf_token,
    generate_session_token,
    hash_password,
    revoke_session,
    validate_session,
    verify_password,
)
from gateway.db.models import AdminSession, AdminUser


@pytest_asyncio.fixture
async def test_engine():
    """Create a test database connection."""
    import os
    
    db_url = os.environ.get(
        "DATABASE_URL",
        "postgresql+asyncpg://gateway:gateway_dev@localhost:5432/gateway"
    )
    
    engine = create_async_engine(db_url, echo=False)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def test_session(test_engine):
    """Create a database session for tests."""
    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        await session.rollback()
        await session.close()


class TestPasswordHashing:
    """Tests for password hashing with argon2id."""

    def test_hash_password_produces_argon2id_hash(self):
        """Password hashing should use argon2id."""
        password = "test_password_123"
        hashed = hash_password(password)
        
        assert hashed.startswith("$argon2id$")

    def test_verify_password_correct(self):
        """Correct password should verify."""
        password = "test_password_123"
        hashed = hash_password(password)
        
        assert verify_password(hashed, password) is True

    def test_verify_password_incorrect(self):
        """Incorrect password should not verify."""
        password = "test_password_123"
        hashed = hash_password(password)
        
        assert verify_password(hashed, "wrong_password") is False

    def test_different_passwords_different_hashes(self):
        """Different passwords should produce different hashes."""
        hash1 = hash_password("password1")
        hash2 = hash_password("password2")
        
        assert hash1 != hash2

    def test_same_password_different_hashes_due_to_salt(self):
        """Same password should produce different hashes (salt)."""
        password = "same_password"
        hash1 = hash_password(password)
        hash2 = hash_password(password)
        
        assert hash1 != hash2


class TestSessionTokens:
    """Tests for session token generation."""

    def test_session_token_format(self):
        """Session tokens should be URL-safe base64."""
        token, token_hash = generate_session_token()
        
        assert len(token) > 0
        assert all(c.isalnum() or c in '-_' for c in token)
        
        assert token_hash.startswith("$argon2id$")

    def test_session_tokens_unique(self):
        """Each session token should be unique."""
        tokens = [generate_session_token()[0] for _ in range(100)]
        
        assert len(set(tokens)) == 100


class TestCSRFTokens:
    """Tests for CSRF token generation."""

    def test_csrf_token_format(self):
        """CSRF tokens should be URL-safe base64."""
        token = generate_csrf_token()
        
        assert len(token) > 0
        assert all(c.isalnum() or c in '-_' for c in token)

    def test_csrf_tokens_unique(self):
        """Each CSRF token should be unique."""
        tokens = [generate_csrf_token() for _ in range(100)]
        
        assert len(set(tokens)) == 100


class TestAdminUserCreation:
    """Tests for admin user creation."""

    async def test_create_admin_user(self, test_session: AsyncSession):
        """Should create admin user with hashed password."""
        username = f"test_admin_{uuid4().hex[:8]}"
        password = "secure_password_123"
        
        admin = await create_admin_user(test_session, username, password)
        await test_session.commit()
        
        assert admin.id is not None
        assert admin.username == username
        assert admin.password_hash.startswith("$argon2id$")
        assert admin.password_hash != password

    async def test_admin_user_exists(self, test_session: AsyncSession):
        """Should check if admin user exists."""
        username = f"test_admin_{uuid4().hex[:8]}"
        
        exists_before = await admin_user_exists(test_session)
        
        await create_admin_user(test_session, username, "password")
        await test_session.commit()
        
        exists_after = await admin_user_exists(test_session)
        
        assert exists_after is True


class TestAdminAuthentication:
    """Tests for admin authentication."""

    async def test_authenticate_success(self, test_session: AsyncSession):
        """Should authenticate with correct credentials."""
        username = f"test_admin_{uuid4().hex[:8]}"
        password = "secure_password_123"
        
        await create_admin_user(test_session, username, password)
        await test_session.commit()
        
        admin = await authenticate_admin(test_session, username, password)
        
        assert admin is not None
        assert admin.username == username

    async def test_authenticate_wrong_password(self, test_session: AsyncSession):
        """Should reject wrong password."""
        username = f"test_admin_{uuid4().hex[:8]}"
        password = "secure_password_123"
        
        await create_admin_user(test_session, username, password)
        await test_session.commit()
        
        admin = await authenticate_admin(test_session, username, "wrong_password")
        
        assert admin is None

    async def test_authenticate_unknown_user(self, test_session: AsyncSession):
        """Should reject unknown username."""
        admin = await authenticate_admin(test_session, "nonexistent_user", "password")
        
        assert admin is None


class TestSessionManagement:
    """Tests for session management."""

    async def test_create_session(self, test_session: AsyncSession):
        """Should create a session with token and CSRF."""
        username = f"test_admin_{uuid4().hex[:8]}"
        
        admin = await create_admin_user(test_session, username, "password")
        await test_session.commit()
        
        token, session = await create_session(test_session, admin)
        await test_session.commit()
        
        assert len(token) > 0
        assert session.csrf_token is not None
        assert session.expires_at > datetime.now(UTC)

    async def test_validate_session_valid(self, test_session: AsyncSession):
        """Should validate a valid session."""
        username = f"test_admin_{uuid4().hex[:8]}"
        
        admin = await create_admin_user(test_session, username, "password")
        await test_session.commit()
        
        token, session = await create_session(test_session, admin)
        await test_session.commit()
        
        session_info = await validate_session(test_session, token)
        
        assert session_info is not None
        assert session_info.username == username
        assert session_info.csrf_token == session.csrf_token

    async def test_validate_session_revoked(self, test_session: AsyncSession):
        """Should reject revoked sessions."""
        username = f"test_admin_{uuid4().hex[:8]}"
        
        admin = await create_admin_user(test_session, username, "password")
        await test_session.commit()
        
        token, session = await create_session(test_session, admin)
        await test_session.commit()
        
        await revoke_session(test_session, session.id)
        await test_session.commit()
        
        session_info = await validate_session(test_session, token)
        
        assert session_info is None

    async def test_validate_session_invalid_token(self, test_session: AsyncSession):
        """Should reject invalid tokens."""
        session_info = await validate_session(test_session, "invalid_token")
        
        assert session_info is None


class TestSessionCookieProperties:
    """Tests for session cookie security properties."""

    def test_session_cookie_name(self):
        """Session cookie name should be appropriate."""
        assert SESSION_COOKIE_NAME == "gw_admin_session"

    def test_csrf_header_name(self):
        """CSRF header name should be appropriate."""
        assert CSRF_HEADER_NAME == "X-CSRF-Token"

    def test_csrf_form_field_name(self):
        """CSRF form field name should be appropriate."""
        assert CSRF_FORM_FIELD == "csrf_token"


class TestTimingAttacks:
    """Tests for timing attack resistance."""

    def test_password_verification_constant_time(self):
        """Password verification should take similar time for valid and invalid."""
        import time
        
        password = "test_password_123"
        hashed = hash_password(password)
        
        iterations = 10
        correct_times = []
        incorrect_times = []
        
        for _ in range(iterations):
            start = time.perf_counter()
            verify_password(hashed, password)
            correct_times.append(time.perf_counter() - start)
            
            start = time.perf_counter()
            verify_password(hashed, "wrong_password")
            incorrect_times.append(time.perf_counter() - start)
        
        avg_correct = sum(correct_times) / iterations
        avg_incorrect = sum(incorrect_times) / iterations
        
        ratio = avg_correct / avg_incorrect if avg_incorrect > 0 else 1
        assert 0.5 < ratio < 2.0, "Timing should be similar"

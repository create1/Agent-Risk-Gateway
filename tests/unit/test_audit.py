"""Tests for audit log with hash chain.

NOTE: These tests require PostgreSQL because they use ARRAY types.
They are skipped when running against SQLite.
"""

import pytest
import pytest_asyncio
from sqlalchemy import text

from gateway.audit.writer import AuditWriter, write_audit_entry, GENESIS_HASH
from gateway.audit.verifier import verify_audit_chain
from gateway.db.models import ActorType, AuditLog


def _using_sqlite():
    try:
        from gateway.db.session import DATABASE_URL
        return "sqlite" in DATABASE_URL
    except Exception:
        return True


pytestmark = pytest.mark.skipif(
    _using_sqlite(),
    reason="Audit tests require PostgreSQL (ARRAY type not supported in SQLite)",
)


class TestAuditWriter:
    """Tests for audit log writer."""

    @pytest.mark.asyncio
    async def test_first_entry_uses_genesis_hash(self, db_session):
        """First entry should have genesis hash as prev_hash."""
        entry = await write_audit_entry(
            db_session,
            ActorType.SYSTEM,
            "test",
            "test_event",
            {"key": "value"},
        )
        await db_session.commit()

        assert entry.prev_hash == GENESIS_HASH
        assert entry.hash is not None
        assert len(entry.hash) == 32

    @pytest.mark.asyncio
    async def test_chain_links_correctly(self, db_session):
        """Entries should be hash-chained."""
        entry1 = await write_audit_entry(
            db_session,
            ActorType.SYSTEM,
            "test",
            "event1",
            {"n": 1},
        )

        entry2 = await write_audit_entry(
            db_session,
            ActorType.SYSTEM,
            "test",
            "event2",
            {"n": 2},
        )

        entry3 = await write_audit_entry(
            db_session,
            ActorType.SYSTEM,
            "test",
            "event3",
            {"n": 3},
        )
        await db_session.commit()

        assert entry2.prev_hash == entry1.hash
        assert entry3.prev_hash == entry2.hash

    @pytest.mark.asyncio
    async def test_payload_included_in_hash(self, db_session):
        """Different payloads should produce different hashes."""
        entry1 = await write_audit_entry(
            db_session,
            ActorType.SYSTEM,
            "test",
            "event",
            {"data": "first"},
        )

        entry2 = await write_audit_entry(
            db_session,
            ActorType.SYSTEM,
            "test",
            "event",
            {"data": "second"},
        )
        await db_session.commit()

        assert entry1.hash != entry2.hash


class TestAuditVerifier:
    """Tests for audit log verifier."""

    @pytest.mark.asyncio
    async def test_empty_log_valid(self, db_session):
        """Empty log should verify as valid."""
        result = await verify_audit_chain(db_session)
        assert result.valid
        assert result.total_entries == 0

    @pytest.mark.asyncio
    async def test_valid_chain_verifies(self, db_session):
        """Valid chain should verify successfully."""
        for i in range(5):
            await write_audit_entry(
                db_session,
                ActorType.SYSTEM,
                "test",
                f"event_{i}",
                {"n": i},
            )
        await db_session.commit()

        result = await verify_audit_chain(db_session)
        assert result.valid
        assert result.verified_entries == 5

    @pytest.mark.asyncio
    async def test_tampered_payload_detected(self, db_session):
        """Tampering with payload should be detected."""
        for i in range(3):
            await write_audit_entry(
                db_session,
                ActorType.SYSTEM,
                "test",
                f"event_{i}",
                {"n": i},
            )
        await db_session.flush()

        await db_session.execute(
            text("UPDATE audit_log SET payload = '{\"tampered\": true}' WHERE seq = 2")
        )
        await db_session.commit()

        result = await verify_audit_chain(db_session)
        assert not result.valid
        assert result.first_broken_seq == 2
        assert "hash mismatch" in result.error_message

    @pytest.mark.asyncio
    async def test_tampered_prev_hash_detected(self, db_session):
        """Tampering with prev_hash should be detected."""
        for i in range(3):
            await write_audit_entry(
                db_session,
                ActorType.SYSTEM,
                "test",
                f"event_{i}",
                {"n": i},
            )
        await db_session.flush()

        await db_session.execute(
            text("UPDATE audit_log SET prev_hash = x'0000000000000000000000000000000000000000000000000000000000000001' WHERE seq = 2")
        )
        await db_session.commit()

        result = await verify_audit_chain(db_session)
        assert not result.valid
        assert result.first_broken_seq == 2
        assert "prev_hash mismatch" in result.error_message

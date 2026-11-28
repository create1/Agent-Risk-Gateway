"""Append-only, hash-chained audit log writer."""

import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.db.models import ActorType, AuditLog


def _canonical_json(data: dict[str, Any]) -> bytes:
    """Produce canonical JSON for hashing (sorted keys, no extra whitespace)."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def _compute_hash(prev_hash: bytes, entry_data: dict[str, Any]) -> bytes:
    """Compute SHA-256 hash of prev_hash concatenated with canonical JSON of entry."""
    canonical = _canonical_json(entry_data)
    return hashlib.sha256(prev_hash + canonical).digest()


GENESIS_HASH = b"\x00" * 32


class AuditWriter:
    """
    Writes entries to the append-only, hash-chained audit log.

    The writer uses a Postgres advisory lock to serialize writes,
    ensuring the hash chain remains linear.
    """

    ADVISORY_LOCK_ID = 0x41554449544C4F47  # "AUDITLOG" in hex

    def __init__(self, session: AsyncSession) -> None:
        """Initialize the audit writer with a database session."""
        self._session = session

    async def _acquire_lock(self) -> None:
        """Acquire the advisory lock for serialized writes."""
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": self.ADVISORY_LOCK_ID},
        )

    async def _get_prev_hash(self) -> bytes:
        """Get the hash of the last audit log entry, or genesis hash if empty."""
        result = await self._session.execute(
            select(AuditLog.hash).order_by(AuditLog.seq.desc()).limit(1)
        )
        row = result.scalar_one_or_none()
        return row if row is not None else GENESIS_HASH

    async def write(
        self,
        actor_type: ActorType,
        actor_id: str | UUID,
        event_type: str,
        payload: dict[str, Any],
    ) -> AuditLog:
        """
        Write an entry to the audit log.

        Acquires an advisory lock to serialize writes, computes the hash chain,
        and inserts the entry.

        Args:
            actor_type: Type of actor (agent, admin, system)
            actor_id: ID of the actor
            event_type: Type of event being logged
            payload: Event payload (must be JSON-serializable, already redacted)

        Returns:
            The created AuditLog entry
        """
        await self._acquire_lock()

        prev_hash = await self._get_prev_hash()
        ts = datetime.now(timezone.utc)
        actor_id_str = str(actor_id)

        entry_data = {
            "ts": ts.isoformat(),
            "actor_type": actor_type.value,
            "actor_id": actor_id_str,
            "event_type": event_type,
            "payload": payload,
        }
        entry_hash = _compute_hash(prev_hash, entry_data)

        entry = AuditLog(
            ts=ts,
            actor_type=actor_type,
            actor_id=actor_id_str,
            event_type=event_type,
            payload=payload,
            prev_hash=prev_hash,
            hash=entry_hash,
        )
        self._session.add(entry)
        await self._session.flush()

        return entry


async def write_audit_entry(
    session: AsyncSession,
    actor_type: ActorType,
    actor_id: str | UUID,
    event_type: str,
    payload: dict[str, Any],
) -> AuditLog:
    """
    Convenience function to write an audit entry.

    Use this for simple cases. For multiple writes in a transaction,
    create an AuditWriter instance directly.
    """
    writer = AuditWriter(session)
    return await writer.write(actor_type, actor_id, event_type, payload)

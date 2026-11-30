"""Audit log chain verification."""

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.db.models import AuditLog

GENESIS_HASH = b"\x00" * 32


def _canonical_json(data: dict[str, Any]) -> bytes:
    """Produce canonical JSON for hashing (sorted keys, no extra whitespace)."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def _compute_hash(prev_hash: bytes, entry_data: dict[str, Any]) -> bytes:
    """Compute SHA-256 hash of prev_hash concatenated with canonical JSON of entry."""
    canonical = _canonical_json(entry_data)
    return hashlib.sha256(prev_hash + canonical).digest()


@dataclass
class VerificationResult:
    """Result of audit log chain verification."""

    valid: bool
    total_entries: int
    verified_entries: int
    first_broken_seq: int | None = None
    error_message: str | None = None


async def verify_audit_chain(
    session: AsyncSession,
    batch_size: int = 1000,
) -> VerificationResult:
    """
    Verify the integrity of the audit log hash chain.

    Reads entries in batches and verifies each entry's hash matches
    the computed hash from prev_hash + entry data.

    Args:
        session: Database session
        batch_size: Number of entries to process per batch

    Returns:
        VerificationResult with verification status
    """
    total_count_result = await session.execute(
        select(AuditLog.seq).order_by(AuditLog.seq.desc()).limit(1)
    )
    last_seq = total_count_result.scalar_one_or_none()

    if last_seq is None:
        return VerificationResult(valid=True, total_entries=0, verified_entries=0)

    verified = 0
    expected_prev_hash = GENESIS_HASH
    offset = 0

    while True:
        result = await session.execute(
            select(AuditLog).order_by(AuditLog.seq).offset(offset).limit(batch_size)
        )
        entries = result.scalars().all()

        if not entries:
            break

        for entry in entries:
            if entry.prev_hash != expected_prev_hash:
                return VerificationResult(
                    valid=False,
                    total_entries=last_seq,
                    verified_entries=verified,
                    first_broken_seq=entry.seq,
                    error_message=f"prev_hash mismatch at seq {entry.seq}",
                )

            actor_type = (
                entry.actor_type.value
                if hasattr(entry.actor_type, "value")
                else str(entry.actor_type)
            )
            entry_data = {
                "ts": entry.ts.isoformat(),
                "actor_type": actor_type,
                "actor_id": entry.actor_id,
                "event_type": entry.event_type,
                "payload": entry.payload,
            }
            computed_hash = _compute_hash(entry.prev_hash, entry_data)

            if entry.hash != computed_hash:
                return VerificationResult(
                    valid=False,
                    total_entries=last_seq,
                    verified_entries=verified,
                    first_broken_seq=entry.seq,
                    error_message=f"hash mismatch at seq {entry.seq}",
                )

            expected_prev_hash = entry.hash
            verified += 1

        offset += batch_size

    return VerificationResult(
        valid=True,
        total_entries=verified,
        verified_entries=verified,
    )

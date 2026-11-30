"""Audit log export functionality."""

import csv
import io
import json
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.db.models import AuditLog


async def export_audit_log(
    session: AsyncSession,
    from_seq: int | None = None,
    to_seq: int | None = None,
    from_ts: datetime | None = None,
    to_ts: datetime | None = None,
    from_date: datetime | None = None,
    to_date: datetime | None = None,
    output_format: Literal["jsonl", "csv"] = "jsonl",
    batch_size: int = 1000,
) -> AsyncIterator[str]:
    """
    Export audit log entries in the specified format.

    Args:
        session: Database session
        from_seq: Start sequence number (inclusive)
        to_seq: End sequence number (inclusive)
        from_ts: Start timestamp (inclusive)
        to_ts: End timestamp (inclusive)
        from_date: Start date (alias for from_ts)
        to_date: End date (alias for to_ts)
        output_format: Output format (jsonl or csv)
        batch_size: Number of entries per batch

    Yields:
        Lines of exported data
    """
    if from_date is not None and from_ts is None:
        from_ts = from_date
    if to_date is not None and to_ts is None:
        to_ts = to_date
    query = select(AuditLog).order_by(AuditLog.seq)

    if from_seq is not None:
        query = query.where(AuditLog.seq >= from_seq)
    if to_seq is not None:
        query = query.where(AuditLog.seq <= to_seq)
    if from_ts is not None:
        query = query.where(AuditLog.ts >= from_ts)
    if to_ts is not None:
        query = query.where(AuditLog.ts <= to_ts)

    if output_format == "csv":
        yield "seq,ts,actor_type,actor_id,event_type,payload,prev_hash,hash\n"

    offset = 0
    while True:
        result = await session.execute(query.offset(offset).limit(batch_size))
        entries = result.scalars().all()

        if not entries:
            break

        for entry in entries:
            if output_format == "jsonl":
                data = {
                    "seq": entry.seq,
                    "ts": entry.ts.isoformat(),
                    "actor_type": entry.actor_type.value,
                    "actor_id": entry.actor_id,
                    "event_type": entry.event_type,
                    "payload": entry.payload,
                    "prev_hash": entry.prev_hash.hex(),
                    "hash": entry.hash.hex(),
                }
                yield json.dumps(data, separators=(",", ":")) + "\n"
            else:
                output = io.StringIO()
                writer = csv.writer(output)
                writer.writerow(
                    [
                        entry.seq,
                        entry.ts.isoformat(),
                        entry.actor_type.value,
                        entry.actor_id,
                        entry.event_type,
                        json.dumps(entry.payload, separators=(",", ":")),
                        entry.prev_hash.hex(),
                        entry.hash.hex(),
                    ]
                )
                yield output.getvalue()

        offset += batch_size

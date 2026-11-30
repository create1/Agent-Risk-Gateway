"""Webhook notification service."""

import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.db.models import Webhook
from gateway.logging import get_logger
from gateway.settings import get_settings

logger = get_logger(__name__)


class WebhookService:
    """Service for sending webhook notifications."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._settings = get_settings()

    async def trigger_event(
        self,
        event_type: str,
        payload: dict[str, Any],
    ) -> dict[str, bool]:
        """
        Trigger webhooks for an event.

        Returns a dict of webhook_id -> success status.
        """
        result = await self._session.execute(
            select(Webhook).where(
                Webhook.enabled.is_(True),
            )
        )
        webhooks = result.scalars().all()

        results: dict[str, bool] = {}

        for webhook in webhooks:
            if event_type not in webhook.events:
                continue

            success = await self._send_webhook(webhook, event_type, payload)
            results[str(webhook.id)] = success

        return results

    async def _send_webhook(
        self,
        webhook: Webhook,
        event_type: str,
        payload: dict[str, Any],
    ) -> bool:
        """Send a single webhook notification."""
        body = {
            "event": event_type,
            "timestamp": datetime.now(UTC).isoformat(),
            "payload": payload,
        }
        body_json = json.dumps(body, sort_keys=True)

        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "User-Agent": "Agent-Risk-Gateway/0.1.0",
            "X-Gateway-Event": event_type,
        }

        if webhook.secret:
            signature = hmac.new(
                webhook.secret.encode(),
                body_json.encode(),
                hashlib.sha256,
            ).hexdigest()
            headers["X-Gateway-Signature"] = f"sha256={signature}"

        last_status_code: int | None = None
        success = False

        for attempt in range(self._settings.webhook_retry_count + 1):
            try:
                async with httpx.AsyncClient(
                    timeout=self._settings.webhook_timeout_seconds
                ) as client:
                    response = await client.post(
                        webhook.url,
                        content=body_json,
                        headers=headers,
                    )
                    last_status_code = response.status_code

                    if 200 <= response.status_code < 300:
                        success = True
                        break

                    logger.warning(
                        "webhook_non_2xx",
                        webhook_id=str(webhook.id),
                        webhook_name=webhook.name,
                        status_code=response.status_code,
                        attempt=attempt + 1,
                    )

            except httpx.TimeoutException:
                logger.warning(
                    "webhook_timeout",
                    webhook_id=str(webhook.id),
                    webhook_name=webhook.name,
                    attempt=attempt + 1,
                )
                last_status_code = None
            except httpx.RequestError as e:
                logger.warning(
                    "webhook_error",
                    webhook_id=str(webhook.id),
                    webhook_name=webhook.name,
                    error=str(e),
                    attempt=attempt + 1,
                )
                last_status_code = None

        await self._session.execute(
            update(Webhook)
            .where(Webhook.id == webhook.id)
            .values(
                last_triggered_at=datetime.now(UTC),
                last_status_code=last_status_code,
            )
        )

        if success:
            logger.info(
                "webhook_sent",
                webhook_id=str(webhook.id),
                webhook_name=webhook.name,
                event_type=event_type,
            )
        else:
            logger.error(
                "webhook_failed",
                webhook_id=str(webhook.id),
                webhook_name=webhook.name,
                event_type=event_type,
                last_status_code=last_status_code,
            )

        return success


async def create_webhook(
    session: AsyncSession,
    name: str,
    url: str,
    events: list[str],
    secret: str | None = None,
) -> Webhook:
    """Create a new webhook configuration."""
    webhook = Webhook(
        name=name,
        url=url,
        events=events,
        secret=secret,
        enabled=True,
    )
    session.add(webhook)
    await session.flush()
    return webhook


async def get_webhook(
    session: AsyncSession,
    webhook_id: UUID,
) -> Webhook | None:
    """Get a webhook by ID."""
    result = await session.execute(select(Webhook).where(Webhook.id == webhook_id))
    return result.scalar_one_or_none()


async def list_webhooks(session: AsyncSession) -> list[Webhook]:
    """List all webhooks."""
    result = await session.execute(select(Webhook).order_by(Webhook.name))
    return list(result.scalars().all())


async def update_webhook(
    session: AsyncSession,
    webhook_id: UUID,
    name: str | None = None,
    url: str | None = None,
    events: list[str] | None = None,
    secret: str | None = None,
    enabled: bool | None = None,
) -> bool:
    """Update a webhook. Returns True if updated."""
    values: dict[str, Any] = {}

    if name is not None:
        values["name"] = name
    if url is not None:
        values["url"] = url
    if events is not None:
        values["events"] = events
    if secret is not None:
        values["secret"] = secret
    if enabled is not None:
        values["enabled"] = enabled

    if not values:
        return False

    result = await session.execute(update(Webhook).where(Webhook.id == webhook_id).values(**values))
    return result.rowcount > 0


async def delete_webhook(
    session: AsyncSession,
    webhook_id: UUID,
) -> bool:
    """Delete a webhook. Returns True if deleted."""
    from sqlalchemy import delete

    result = await session.execute(delete(Webhook).where(Webhook.id == webhook_id))
    return result.rowcount > 0

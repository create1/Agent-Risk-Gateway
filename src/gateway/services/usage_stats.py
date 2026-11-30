"""Anonymous usage statistics collection.

This module implements opt-in anonymous usage statistics for the Agent Risk Gateway.

PRIVACY PRINCIPLES:
- OFF by default (requires explicit opt-in via USAGE_STATS_ENABLED=true)
- Counts only: orders checked, denials by violation code
- NO symbols, amounts, prices, or any trading data
- NO exchange keys or secrets
- NO agent identifiers beyond anonymous counts
- Data stored locally only; no external transmission in this version

The purpose is to help improve the gateway by understanding:
- How many orders are processed
- Which policy rules trigger denials most often
- Error rates by category

This information helps prioritize which rules need better UX or documentation.
"""

import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from gateway.logging import get_logger

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


logger = get_logger(__name__)


@dataclass
class UsageCounters:
    """Thread-safe counters for usage statistics.

    All counters are anonymous and contain no identifying information.
    """

    # Order processing counts
    orders_checked: int = 0
    orders_allowed: int = 0
    orders_denied: int = 0
    orders_pending_approval: int = 0

    # Denial reasons (by violation code only, no details)
    denial_counts_by_code: dict[str, int] = field(default_factory=lambda: defaultdict(int))

    # Error counts
    policy_unavailable_count: int = 0
    exchange_error_count: int = 0

    # Approval outcomes
    approvals_approved: int = 0
    approvals_denied: int = 0
    approvals_expired: int = 0

    # Kill switch
    kill_switch_engaged_count: int = 0

    # Last reset timestamp
    period_start: datetime = field(default_factory=lambda: datetime.now(UTC))

    def to_dict(self) -> dict[str, object]:
        """Convert counters to a dictionary for storage/display."""
        return {
            "orders_checked": self.orders_checked,
            "orders_allowed": self.orders_allowed,
            "orders_denied": self.orders_denied,
            "orders_pending_approval": self.orders_pending_approval,
            "denial_counts_by_code": dict(self.denial_counts_by_code),
            "policy_unavailable_count": self.policy_unavailable_count,
            "exchange_error_count": self.exchange_error_count,
            "approvals_approved": self.approvals_approved,
            "approvals_denied": self.approvals_denied,
            "approvals_expired": self.approvals_expired,
            "kill_switch_engaged_count": self.kill_switch_engaged_count,
            "period_start": self.period_start.isoformat(),
            "period_end": datetime.now(UTC).isoformat(),
        }

    def reset(self) -> dict[str, object]:
        """Reset counters and return the final values."""
        final = self.to_dict()

        self.orders_checked = 0
        self.orders_allowed = 0
        self.orders_denied = 0
        self.orders_pending_approval = 0
        self.denial_counts_by_code = defaultdict(int)
        self.policy_unavailable_count = 0
        self.exchange_error_count = 0
        self.approvals_approved = 0
        self.approvals_denied = 0
        self.approvals_expired = 0
        self.kill_switch_engaged_count = 0
        self.period_start = datetime.now(UTC)

        return final


class UsageStatsService:
    """Service for collecting anonymous usage statistics.

    This service is a singleton that collects anonymous counts about gateway
    usage. It is OFF by default and must be explicitly enabled.

    Privacy guarantees:
    - No symbols, amounts, prices, or trading specifics
    - No agent names or identifiers
    - No exchange keys or secrets
    - Counts only, no raw data
    """

    _instance: "UsageStatsService | None" = None
    _lock = asyncio.Lock()

    def __init__(self, enabled: bool = False) -> None:
        """Initialize the usage stats service.

        Args:
            enabled: Whether stats collection is enabled. OFF by default.
        """
        self._enabled = enabled
        self._counters = UsageCounters()
        self._counters_lock = asyncio.Lock()

    @classmethod
    async def get_instance(cls) -> "UsageStatsService":
        """Get the singleton instance."""
        async with cls._lock:
            if cls._instance is None:
                from gateway.settings import get_settings

                settings = get_settings()
                enabled = getattr(settings, "usage_stats_enabled", False)
                cls._instance = cls(enabled=enabled)
                if enabled:
                    logger.info("usage_stats_enabled", status="on")
                else:
                    logger.debug("usage_stats_disabled")
            return cls._instance

    @property
    def enabled(self) -> bool:
        """Whether stats collection is enabled."""
        return self._enabled

    async def record_order_checked(self) -> None:
        """Record that an order was checked by the policy engine."""
        if not self._enabled:
            return
        async with self._counters_lock:
            self._counters.orders_checked += 1

    async def record_order_allowed(self) -> None:
        """Record that an order was allowed."""
        if not self._enabled:
            return
        async with self._counters_lock:
            self._counters.orders_allowed += 1

    async def record_order_denied(self, violation_codes: list[str]) -> None:
        """Record that an order was denied.

        Args:
            violation_codes: List of violation codes (e.g., 'max_order_notional').
                             Only the codes are stored, not any details or amounts.
        """
        if not self._enabled:
            return
        async with self._counters_lock:
            self._counters.orders_denied += 1
            for code in violation_codes:
                self._counters.denial_counts_by_code[code] += 1

    async def record_order_pending_approval(self) -> None:
        """Record that an order requires approval."""
        if not self._enabled:
            return
        async with self._counters_lock:
            self._counters.orders_pending_approval += 1

    async def record_policy_unavailable(self) -> None:
        """Record that the policy engine was unavailable."""
        if not self._enabled:
            return
        async with self._counters_lock:
            self._counters.policy_unavailable_count += 1

    async def record_exchange_error(self) -> None:
        """Record that an exchange error occurred."""
        if not self._enabled:
            return
        async with self._counters_lock:
            self._counters.exchange_error_count += 1

    async def record_approval_approved(self) -> None:
        """Record that an approval was approved."""
        if not self._enabled:
            return
        async with self._counters_lock:
            self._counters.approvals_approved += 1

    async def record_approval_denied(self) -> None:
        """Record that an approval was denied."""
        if not self._enabled:
            return
        async with self._counters_lock:
            self._counters.approvals_denied += 1

    async def record_approval_expired(self) -> None:
        """Record that an approval expired."""
        if not self._enabled:
            return
        async with self._counters_lock:
            self._counters.approvals_expired += 1

    async def record_kill_switch_engaged(self) -> None:
        """Record that the kill switch was engaged."""
        if not self._enabled:
            return
        async with self._counters_lock:
            self._counters.kill_switch_engaged_count += 1

    async def get_counters(self) -> dict[str, object]:
        """Get current counter values.

        Returns:
            Dictionary of anonymous counter values.
        """
        async with self._counters_lock:
            return self._counters.to_dict()

    async def reset_counters(self) -> dict[str, object]:
        """Reset counters and return the final values.

        Returns:
            Dictionary of counter values before reset.
        """
        async with self._counters_lock:
            return self._counters.reset()

    async def persist_counters(self, session: "AsyncSession") -> None:
        """Persist current counters to the database.

        This stores the anonymous counter data in the usage_stats table.
        No identifying information is stored.

        Args:
            session: Database session for persistence.
        """
        if not self._enabled:
            return

        from gateway.db.models import UsageStats

        async with self._counters_lock:
            stats = UsageStats(
                orders_checked=self._counters.orders_checked,
                orders_allowed=self._counters.orders_allowed,
                orders_denied=self._counters.orders_denied,
                orders_pending_approval=self._counters.orders_pending_approval,
                denial_counts_by_code=dict(self._counters.denial_counts_by_code),
                policy_unavailable_count=self._counters.policy_unavailable_count,
                exchange_error_count=self._counters.exchange_error_count,
                approvals_approved=self._counters.approvals_approved,
                approvals_denied=self._counters.approvals_denied,
                approvals_expired=self._counters.approvals_expired,
                kill_switch_engaged_count=self._counters.kill_switch_engaged_count,
                period_start=self._counters.period_start,
            )
            session.add(stats)

        logger.info("usage_stats_persisted")


async def get_usage_stats() -> UsageStatsService:
    """Get the usage stats service instance.

    Returns:
        The singleton UsageStatsService instance.
    """
    return await UsageStatsService.get_instance()

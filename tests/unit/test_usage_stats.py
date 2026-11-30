"""Tests for anonymous usage statistics service."""

import pytest

from gateway.services.usage_stats import UsageCounters, UsageStatsService


class TestUsageCounters:
    """Tests for UsageCounters data class."""

    def test_initial_state(self) -> None:
        """Counters should start at zero."""
        counters = UsageCounters()
        
        assert counters.orders_checked == 0
        assert counters.orders_allowed == 0
        assert counters.orders_denied == 0
        assert counters.orders_pending_approval == 0
        assert len(counters.denial_counts_by_code) == 0

    def test_to_dict(self) -> None:
        """to_dict should return all counter values."""
        counters = UsageCounters()
        counters.orders_checked = 10
        counters.orders_allowed = 8
        counters.orders_denied = 2
        counters.denial_counts_by_code["max_order_notional"] = 2
        
        result = counters.to_dict()
        
        assert result["orders_checked"] == 10
        assert result["orders_allowed"] == 8
        assert result["orders_denied"] == 2
        assert result["denial_counts_by_code"]["max_order_notional"] == 2
        assert "period_start" in result
        assert "period_end" in result

    def test_reset(self) -> None:
        """reset should return values and reset all counters."""
        counters = UsageCounters()
        counters.orders_checked = 10
        counters.denial_counts_by_code["rate_limit"] = 5
        
        result = counters.reset()
        
        # Should return the final values
        assert result["orders_checked"] == 10
        assert result["denial_counts_by_code"]["rate_limit"] == 5
        
        # Counters should be reset
        assert counters.orders_checked == 0
        assert len(counters.denial_counts_by_code) == 0


class TestUsageStatsService:
    """Tests for UsageStatsService."""

    @pytest.fixture
    def disabled_service(self) -> UsageStatsService:
        """Create a disabled usage stats service."""
        return UsageStatsService(enabled=False)

    @pytest.fixture
    def enabled_service(self) -> UsageStatsService:
        """Create an enabled usage stats service."""
        return UsageStatsService(enabled=True)

    async def test_disabled_service_no_recording(
        self, disabled_service: UsageStatsService
    ) -> None:
        """Disabled service should not record anything."""
        await disabled_service.record_order_checked()
        await disabled_service.record_order_allowed()
        await disabled_service.record_order_denied(["test_code"])
        
        counters = await disabled_service.get_counters()
        
        assert counters["orders_checked"] == 0
        assert counters["orders_allowed"] == 0
        assert counters["orders_denied"] == 0

    async def test_enabled_service_records_orders(
        self, enabled_service: UsageStatsService
    ) -> None:
        """Enabled service should record order counts."""
        await enabled_service.record_order_checked()
        await enabled_service.record_order_checked()
        await enabled_service.record_order_allowed()
        
        counters = await enabled_service.get_counters()
        
        assert counters["orders_checked"] == 2
        assert counters["orders_allowed"] == 1

    async def test_records_denial_codes(
        self, enabled_service: UsageStatsService
    ) -> None:
        """Service should record denial counts by code."""
        await enabled_service.record_order_denied(["max_order_notional"])
        await enabled_service.record_order_denied(["max_order_notional", "rate_limit"])
        
        counters = await enabled_service.get_counters()
        
        assert counters["orders_denied"] == 2
        assert counters["denial_counts_by_code"]["max_order_notional"] == 2
        assert counters["denial_counts_by_code"]["rate_limit"] == 1

    async def test_records_pending_approval(
        self, enabled_service: UsageStatsService
    ) -> None:
        """Service should record pending approvals."""
        await enabled_service.record_order_pending_approval()
        await enabled_service.record_order_pending_approval()
        
        counters = await enabled_service.get_counters()
        
        assert counters["orders_pending_approval"] == 2

    async def test_records_policy_unavailable(
        self, enabled_service: UsageStatsService
    ) -> None:
        """Service should record policy unavailable errors."""
        await enabled_service.record_policy_unavailable()
        
        counters = await enabled_service.get_counters()
        
        assert counters["policy_unavailable_count"] == 1

    async def test_records_exchange_error(
        self, enabled_service: UsageStatsService
    ) -> None:
        """Service should record exchange errors."""
        await enabled_service.record_exchange_error()
        
        counters = await enabled_service.get_counters()
        
        assert counters["exchange_error_count"] == 1

    async def test_records_approvals(
        self, enabled_service: UsageStatsService
    ) -> None:
        """Service should record approval outcomes."""
        await enabled_service.record_approval_approved()
        await enabled_service.record_approval_denied()
        await enabled_service.record_approval_expired()
        
        counters = await enabled_service.get_counters()
        
        assert counters["approvals_approved"] == 1
        assert counters["approvals_denied"] == 1
        assert counters["approvals_expired"] == 1

    async def test_records_kill_switch(
        self, enabled_service: UsageStatsService
    ) -> None:
        """Service should record kill switch engagements."""
        await enabled_service.record_kill_switch_engaged()
        
        counters = await enabled_service.get_counters()
        
        assert counters["kill_switch_engaged_count"] == 1

    async def test_reset_counters(
        self, enabled_service: UsageStatsService
    ) -> None:
        """reset_counters should return values and reset."""
        await enabled_service.record_order_checked()
        await enabled_service.record_order_allowed()
        
        result = await enabled_service.reset_counters()
        
        # Should return the values before reset
        assert result["orders_checked"] == 1
        assert result["orders_allowed"] == 1
        
        # Counters should be reset
        counters = await enabled_service.get_counters()
        assert counters["orders_checked"] == 0
        assert counters["orders_allowed"] == 0


class TestUsageStatsPrivacy:
    """Tests to ensure privacy guarantees are met."""

    async def test_no_symbols_in_denial(self) -> None:
        """Denial recording should not store symbols."""
        service = UsageStatsService(enabled=True)
        
        # This should only record the code, not any symbol info
        await service.record_order_denied(["symbol_not_allowed"])
        
        counters = await service.get_counters()
        
        # Only the code should be stored
        assert "denial_counts_by_code" in counters
        assert counters["denial_counts_by_code"]["symbol_not_allowed"] == 1
        
        # No other fields should contain symbol info
        for key, value in counters.items():
            if key != "denial_counts_by_code":
                assert "BTC" not in str(value)
                assert "ETH" not in str(value)

    def test_enabled_property(self) -> None:
        """enabled property should reflect initialization."""
        disabled = UsageStatsService(enabled=False)
        enabled = UsageStatsService(enabled=True)
        
        assert disabled.enabled is False
        assert enabled.enabled is True

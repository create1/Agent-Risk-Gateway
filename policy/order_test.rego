# Tests for order policy rules

package gateway.order_test

import data.gateway.order
import rego.v1

# Base valid input for tests
base_input := {
	"now": "2026-11-28T14:00:00Z",
	"agent": {"id": "agent-1", "mode": "paper"},
	"approved": false,
	"policy": {
		"allocation_usd": "2000",
		"rules": {
			"allowed_symbols": ["BTC/USD", "ETH/USD"],
			"allowed_sides": ["buy", "sell"],
			"allowed_order_types": ["limit", "market"],
			"max_order_notional_usd": "500",
			"daily_notional_cap_usd": "2000",
			"daily_realized_loss_cap_usd": "100",
			"max_open_orders": 5,
			"max_orders_per_minute": 6,
			"max_position_notional_usd": "1000",
			"max_price_deviation_bps": 100,
			"trading_hours_utc": {"days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "start": "00:00", "end": "23:59"},
			"require_approval_above_usd": "400",
			"allow_short": false,
		},
	},
	"order": {
		"symbol": "BTC/USD",
		"side": "buy",
		"type": "limit",
		"amount": "0.01",
		"price": "60000",
		"notional_usd": "100",
		"mid_price": "60000",
	},
	"state": {
		"daily_notional_usd": "0",
		"daily_realized_pnl_usd": "0",
		"open_orders": 0,
		"orders_last_minute": 0,
		"position_notional_usd": "0",
		"allocation_used_usd": "0",
		"position_qty": "0",
	},
}

# Test: Valid order is allowed
test_valid_order_allowed if {
	result := order.decision with input as base_input
	result.result == "allow"
	count(result.violations) == 0
}

# Test: Symbol not allowed - denied
test_symbol_not_allowed if {
	modified := object.union(base_input, {"order": object.union(base_input.order, {"symbol": "DOGE/USD"})})
	result := order.decision with input as modified
	result.result == "deny"
	some v in result.violations
	v.code == "symbol_not_allowed"
}

# Test: Symbol allowed - passes
test_symbol_allowed if {
	result := order.decision with input as base_input
	result.result == "allow"
}

# Test: Side not allowed - denied
test_side_not_allowed if {
	policy := object.union(base_input.policy, {"rules": object.union(base_input.policy.rules, {"allowed_sides": ["buy"]})})
	modified := object.union(base_input, {"policy": policy, "order": object.union(base_input.order, {"side": "sell"})})
	result := order.decision with input as modified
	result.result == "deny"
	some v in result.violations
	v.code == "side_not_allowed"
}

# Test: Side allowed - passes
test_side_allowed if {
	result := order.decision with input as base_input
	result.result == "allow"
}

# Test: Order type not allowed - denied
test_order_type_not_allowed if {
	policy := object.union(base_input.policy, {"rules": object.union(base_input.policy.rules, {"allowed_order_types": ["limit"]})})
	modified := object.union(base_input, {"policy": policy, "order": object.union(base_input.order, {"type": "market"})})
	result := order.decision with input as modified
	result.result == "deny"
	some v in result.violations
	v.code == "order_type_not_allowed"
}

# Test: Order type allowed - passes
test_order_type_allowed if {
	result := order.decision with input as base_input
	result.result == "allow"
}

# Test: Max order notional exceeded - denied
test_max_order_notional_exceeded if {
	modified := object.union(base_input, {"order": object.union(base_input.order, {"notional_usd": "600"})})
	result := order.decision with input as modified
	result.result == "deny"
	some v in result.violations
	v.code == "max_order_notional"
}

# Test: Max order notional not exceeded - passes
test_max_order_notional_ok if {
	result := order.decision with input as base_input
	result.result == "allow"
}

# Test: Daily notional cap exceeded - denied
test_daily_notional_cap_exceeded if {
	modified := object.union(base_input, {
		"state": object.union(base_input.state, {"daily_notional_usd": "1950"}),
		"order": object.union(base_input.order, {"notional_usd": "100"}),
	})
	result := order.decision with input as modified
	result.result == "deny"
	some v in result.violations
	v.code == "daily_notional_cap"
}

# Test: Daily notional cap not exceeded - passes
test_daily_notional_cap_ok if {
	result := order.decision with input as base_input
	result.result == "allow"
}

# Test: Daily loss cap reached - denied
test_daily_loss_cap_reached if {
	modified := object.union(base_input, {"state": object.union(base_input.state, {"daily_realized_pnl_usd": "-100"})})
	result := order.decision with input as modified
	result.result == "deny"
	some v in result.violations
	v.code == "daily_loss_cap"
}

# Test: Daily loss cap not reached - passes
test_daily_loss_cap_ok if {
	result := order.decision with input as base_input
	result.result == "allow"
}

# Test: Max open orders exceeded - denied
test_max_open_orders_exceeded if {
	modified := object.union(base_input, {"state": object.union(base_input.state, {"open_orders": 5})})
	result := order.decision with input as modified
	result.result == "deny"
	some v in result.violations
	v.code == "max_open_orders"
}

# Test: Max open orders not exceeded - passes
test_max_open_orders_ok if {
	result := order.decision with input as base_input
	result.result == "allow"
}

# Test: Rate limit exceeded - denied
test_rate_limit_exceeded if {
	modified := object.union(base_input, {"state": object.union(base_input.state, {"orders_last_minute": 6})})
	result := order.decision with input as modified
	result.result == "deny"
	some v in result.violations
	v.code == "rate_limit"
}

# Test: Rate limit not exceeded - passes
test_rate_limit_ok if {
	result := order.decision with input as base_input
	result.result == "allow"
}

# Test: Allocation exceeded - denied
test_allocation_exceeded if {
	modified := object.union(base_input, {
		"state": object.union(base_input.state, {"allocation_used_usd": "1950"}),
		"order": object.union(base_input.order, {"notional_usd": "100"}),
	})
	result := order.decision with input as modified
	result.result == "deny"
	some v in result.violations
	v.code == "allocation_exceeded"
}

# Test: Allocation not exceeded - passes
test_allocation_ok if {
	result := order.decision with input as base_input
	result.result == "allow"
}

# Test: Short not allowed - denied
test_short_not_allowed if {
	modified := object.union(base_input, {
		"order": object.union(base_input.order, {"side": "sell", "amount": "1.0"}),
		"state": object.union(base_input.state, {"position_qty": "0.5"}),
	})
	result := order.decision with input as modified
	result.result == "deny"
	some v in result.violations
	v.code == "short_not_allowed"
}

# Test: Sell within position - passes
test_sell_within_position if {
	modified := object.union(base_input, {
		"order": object.union(base_input.order, {"side": "sell", "amount": "0.5"}),
		"state": object.union(base_input.state, {"position_qty": "1.0"}),
	})
	result := order.decision with input as modified
	result.result == "allow"
}

# Test: Max position notional exceeded - denied
test_max_position_notional_exceeded if {
	modified := object.union(base_input, {
		"state": object.union(base_input.state, {"position_notional_usd": "950"}),
		"order": object.union(base_input.order, {"notional_usd": "100"}),
	})
	result := order.decision with input as modified
	result.result == "deny"
	some v in result.violations
	v.code == "max_position_notional"
}

# Test: Max position notional not exceeded - passes
test_max_position_notional_ok if {
	result := order.decision with input as base_input
	result.result == "allow"
}

# Test: Price deviation exceeded - denied
test_price_deviation_exceeded if {
	modified := object.union(base_input, {"order": object.union(base_input.order, {"price": "61000", "mid_price": "60000"})})
	result := order.decision with input as modified
	result.result == "deny"
	some v in result.violations
	v.code == "price_deviation"
}

# Test: Price deviation ok - passes
test_price_deviation_ok if {
	result := order.decision with input as base_input
	result.result == "allow"
}

# Test: Missing rule - denied (remove multiple rules to trigger)
test_missing_rule if {
	minimal_rules := {
		"allowed_symbols": ["BTC/USD"],
		"allowed_sides": ["buy"],
		"allowed_order_types": ["limit"],
	}
	modified := {
		"now": "2026-11-28T14:00:00Z",
		"agent": {"id": "agent-1", "mode": "paper"},
		"approved": false,
		"policy": {
			"allocation_usd": "2000",
			"rules": minimal_rules,
		},
		"order": base_input.order,
		"state": base_input.state,
	}
	result := order.decision with input as modified
	result.result == "deny"
	count([v | some v in result.violations; v.code == "missing_rule"]) > 0
}

# Test: Missing notional - should still work (notional computed from price/amount)
# The gateway always provides notional_usd, but if missing we deny
test_missing_notional if {
	order_bad_notional := object.union(object.remove(base_input.order, ["notional_usd"]), {"notional_usd": "not_a_number"})
	modified := object.union(base_input, {"order": order_bad_notional})
	result := order.decision with input as modified
	result.result == "deny"
}

# Test: Approval required - requires_approval
test_approval_required if {
	modified := object.union(base_input, {"order": object.union(base_input.order, {"notional_usd": "450"})})
	result := order.decision with input as modified
	result.result == "require_approval"
	count(result.violations) == 0
}

# Test: Approved order skips approval threshold
test_approved_skips_threshold if {
	modified := object.union(base_input, {
		"approved": true,
		"order": object.union(base_input.order, {"notional_usd": "450"}),
	})
	result := order.decision with input as modified
	result.result == "allow"
}

# Test: Approved order still checks other rules
test_approved_still_checks_rules if {
	modified := object.union(base_input, {
		"approved": true,
		"order": object.union(base_input.order, {"notional_usd": "600"}),
	})
	result := order.decision with input as modified
	result.result == "deny"
	some v in result.violations
	v.code == "max_order_notional"
}

# Test: Trading hours - Thursday at 14:00 UTC (allowed)
test_trading_hours_allowed if {
	result := order.decision with input as base_input
	result.result == "allow"
}

# Test: Trading hours - restricted to weekdays only, Saturday denied
test_trading_hours_weekend_denied if {
	policy := object.union(base_input.policy, {"rules": object.union(base_input.policy.rules, {"trading_hours_utc": {"days": ["mon", "tue", "wed", "thu", "fri"], "start": "00:00", "end": "23:59"}})})
	modified := object.union(base_input, {
		"now": "2026-11-28T14:00:00Z",
		"policy": policy,
	})
	result := order.decision with input as modified
	result.result == "deny"
	some v in result.violations
	v.code == "outside_trading_hours"
}

# Test: Empty allowed_symbols with order - passes (empty list means all allowed)
test_empty_allowed_symbols if {
	policy := object.union(base_input.policy, {"rules": object.union(base_input.policy.rules, {"allowed_symbols": []})})
	modified := object.union(base_input, {"policy": policy})
	result := order.decision with input as modified
	result.result == "allow"
}

# Test: Numeric notional works
test_numeric_notional if {
	modified := object.union(base_input, {"order": object.union(base_input.order, {"notional_usd": 100})})
	result := order.decision with input as modified
	result.result == "allow"
}

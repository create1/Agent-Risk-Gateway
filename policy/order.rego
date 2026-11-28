# Policy rules for order validation
# Package: gateway.order

package gateway.order

import rego.v1

# Aliases for readability
r := input.policy.rules

o := input.order

s := input.state

# Parse notional as number
notional := to_number(o.notional_usd) if {
	o.notional_usd
	is_string(o.notional_usd)
}

notional := o.notional_usd if {
	is_number(o.notional_usd)
}

# Required rule keys that must be present
required_rules := {
	"allowed_symbols", "allowed_sides", "allowed_order_types",
	"max_order_notional_usd", "daily_notional_cap_usd", "daily_realized_loss_cap_usd",
	"max_open_orders", "max_orders_per_minute", "max_position_notional_usd",
	"max_price_deviation_bps", "trading_hours_utc", "require_approval_above_usd", "allow_short",
}

# Violations set - each rule adds to this if violated
violations contains {"code": "missing_rule", "detail": k} if {
	some k in required_rules
	not k in object.keys(r)
}

violations contains {"code": "missing_notional", "detail": "order notional_usd missing or not numeric"} if {
	not notional
}

violations contains {"code": "missing_notional", "detail": "order notional_usd missing or not numeric"} if {
	notional
	not is_number(notional)
}

violations contains {"code": "missing_allocation", "detail": "allocation_usd"} if {
	not input.policy.allocation_usd
}

# Symbol not in allowed list
violations contains {"code": "symbol_not_allowed", "detail": o.symbol} if {
	count(r.allowed_symbols) > 0
	not o.symbol in r.allowed_symbols
}

# Side not in allowed list
violations contains {"code": "side_not_allowed", "detail": o.side} if {
	count(r.allowed_sides) > 0
	not o.side in r.allowed_sides
}

# Order type not in allowed list
violations contains {"code": "order_type_not_allowed", "detail": o.type} if {
	count(r.allowed_order_types) > 0
	not o.type in r.allowed_order_types
}

# Single order notional exceeds max
violations contains {"code": "max_order_notional", "detail": sprintf("%v > %v", [notional, r.max_order_notional_usd])} if {
	is_number(notional)
	to_number(r.max_order_notional_usd) > 0
	notional > to_number(r.max_order_notional_usd)
}

# Daily notional cap would be exceeded
violations contains {"code": "daily_notional_cap", "detail": "cap reached"} if {
	is_number(notional)
	to_number(r.daily_notional_cap_usd) > 0
	to_number(s.daily_notional_usd) + notional > to_number(r.daily_notional_cap_usd)
}

# Daily realized loss cap reached
violations contains {"code": "daily_loss_cap", "detail": "realized loss cap reached"} if {
	to_number(r.daily_realized_loss_cap_usd) > 0
	to_number(s.daily_realized_pnl_usd) <= 0 - to_number(r.daily_realized_loss_cap_usd)
}

# Too many open orders
violations contains {"code": "max_open_orders", "detail": "too many open orders"} if {
	r.max_open_orders > 0
	s.open_orders >= r.max_open_orders
}

# Rate limit: too many orders per minute
violations contains {"code": "rate_limit", "detail": "too many orders per minute"} if {
	r.max_orders_per_minute > 0
	s.orders_last_minute >= r.max_orders_per_minute
}

# Allocation exceeded on buy
violations contains {"code": "allocation_exceeded", "detail": "agent allocation exceeded"} if {
	is_number(notional)
	o.side == "buy"
	to_number(s.allocation_used_usd) + notional > to_number(input.policy.allocation_usd)
}

# Short selling not allowed
violations contains {"code": "short_not_allowed", "detail": "sell exceeds position"} if {
	o.side == "sell"
	not r.allow_short
	to_number(o.amount) > to_number(s.position_qty)
}

# Position notional would exceed max
violations contains {"code": "max_position_notional", "detail": "position notional cap exceeded"} if {
	is_number(notional)
	o.side == "buy"
	to_number(r.max_position_notional_usd) > 0
	to_number(s.position_notional_usd) + notional > to_number(r.max_position_notional_usd)
}

# Price deviation check for limit orders
violations contains {"code": "price_deviation", "detail": sprintf("limit price deviates more than %v bps from mid", [r.max_price_deviation_bps])} if {
	o.type == "limit"
	o.price
	o.mid_price
	r.max_price_deviation_bps > 0
	mid := to_number(o.mid_price)
	mid > 0
	price := to_number(o.price)
	deviation_bps := abs((price - mid) / mid * 10000)
	deviation_bps > r.max_price_deviation_bps
}

# Trading hours check
violations contains {"code": "outside_trading_hours", "detail": "order placed outside allowed trading hours"} if {
	r.trading_hours_utc
	r.trading_hours_utc.days
	r.trading_hours_utc.start
	r.trading_hours_utc.end
	not in_trading_hours
}

# Helper: check if current time is within trading hours
in_trading_hours if {
	now_ns := time.parse_rfc3339_ns(input.now)
	weekday := time.weekday(now_ns)
	weekday_lower := lower(weekday)
	weekday_short := substring(weekday_lower, 0, 3)
	weekday_short in r.trading_hours_utc.days
	clock := time.clock(now_ns)
	hour := clock[0]
	minute := clock[1]
	current_minutes := hour * 60 + minute
	start_parts := split(r.trading_hours_utc.start, ":")
	start_minutes := to_number(start_parts[0]) * 60 + to_number(start_parts[1])
	end_parts := split(r.trading_hours_utc.end, ":")
	end_minutes := to_number(end_parts[0]) * 60 + to_number(end_parts[1])
	current_minutes >= start_minutes
	current_minutes <= end_minutes
}

# Default decision: deny with explanation
default decision := {"result": "deny", "violations": [{"code": "no_decision", "detail": "default deny"}]}

# If there are violations, deny
decision := {"result": "deny", "violations": to_array(violations)} if {
	count(violations) > 0
}

# Check if approval is needed
needs_approval if {
	is_number(notional)
	not input.approved
	to_number(r.require_approval_above_usd) > 0
	notional > to_number(r.require_approval_above_usd)
}

# Require approval if no violations but above threshold
decision := {"result": "require_approval", "violations": []} if {
	count(violations) == 0
	needs_approval
}

# Allow if no violations and no approval needed
decision := {"result": "allow", "violations": []} if {
	count(violations) == 0
	not needs_approval
}

# Helper to convert set to array
to_array(s) := [x | some x in s]

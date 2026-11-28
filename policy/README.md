# Agent Risk Gateway Policy

This directory contains the OPA (Open Policy Agent) Rego policies for order validation.

## Files

- `order.rego` - Main policy rules for order validation
- `order_test.rego` - Test cases for the policy rules
- `examples/` - Example policy configurations

## Running Tests

```bash
# Run all tests
opa test policy/ -v

# Run with coverage
opa test policy/ -v --coverage
```

## Policy Rules

The order policy checks the following rules:

| Rule | Violation Code | Description |
|------|---------------|-------------|
| Allowed symbols | `symbol_not_allowed` | Order symbol must be in allowed list |
| Allowed sides | `side_not_allowed` | Order side (buy/sell) must be in allowed list |
| Allowed order types | `order_type_not_allowed` | Order type (market/limit) must be in allowed list |
| Max order notional | `max_order_notional` | Single order notional cannot exceed limit |
| Daily notional cap | `daily_notional_cap` | Daily total notional cannot exceed limit |
| Daily loss cap | `daily_loss_cap` | Daily realized loss cannot exceed limit |
| Max open orders | `max_open_orders` | Cannot exceed maximum open orders |
| Rate limit | `rate_limit` | Cannot exceed orders per minute limit |
| Allocation | `allocation_exceeded` | Cannot exceed agent allocation |
| Short selling | `short_not_allowed` | Cannot sell more than position (if shorts disabled) |
| Position notional | `max_position_notional` | Position notional cannot exceed limit |
| Price deviation | `price_deviation` | Limit price cannot deviate too far from mid |
| Trading hours | `outside_trading_hours` | Must be within allowed trading hours |

## Decision Results

The policy returns one of three results:

- `allow` - Order passes all checks
- `deny` - Order violates one or more rules
- `require_approval` - Order exceeds approval threshold

## Fail-Closed Design

The policy is designed to fail closed:

- Missing required rules → deny
- Missing notional value → deny
- Missing allocation → deny
- Default decision → deny

If any rule key is missing from the policy or any required value is missing from the order, the order is denied.

# Smoke Test: Live Exchange Integration

This document describes the manual smoke test for verifying live exchange integration with the Agent Risk Gateway. This test should be run by a human operator, not automated in CI.

## Prerequisites

1. **Exchange Account**: A Kraken or Coinbase account with:
   - API keys with trading permissions ONLY (no withdrawal permissions)
   - Withdrawals disabled on the API key
   - Small balance for testing (~$20-50 USD recommended)

2. **Gateway Setup**: Running gateway with:
   - Docker Compose services up (postgres, redis, opa, gateway)
   - Database initialized (`gw init`)
   - Exchange credentials stored in secrets

## Test Procedure

### Step 1: Configure Exchange Account

```bash
# Create encrypted secrets file (if using file provider)
# Key should be 32 bytes (64 hex chars)
export SECRETS_KEY=$(openssl rand -hex 32)

# Store the key securely - you'll need it in .env
echo "SECRETS_FILE_KEY=${SECRETS_KEY}" >> .env
```

Create the secrets file with your exchange credentials:

```python
# Run this Python script to create the encrypted secrets file
from gateway.secrets.providers import FileSecretsProvider

key = "your-64-char-hex-key"  # Same as SECRETS_FILE_KEY
secrets = {
    "gateway/exchanges/kraken-smoke": {
        "apiKey": "your-kraken-api-key",
        "secret": "your-kraken-api-secret",
    }
}
FileSecretsProvider.create_encrypted_file("secrets/secrets.enc", key, secrets)
```

### Step 2: Create Exchange Account in Database

```bash
# Using psql or the gateway admin API
INSERT INTO exchange_accounts (id, name, exchange_id, secret_ref, withdrawals_disabled_attested, sandbox)
VALUES (
    gen_random_uuid(),
    'kraken-smoke',
    'kraken',
    'gateway/exchanges/kraken-smoke',
    true,  -- You MUST verify withdrawals are disabled at the exchange
    false
);
```

### Step 3: Create Test Agent

```bash
gw agent create smoke-test --mode live
```

Create policy file `config/agents/smoke-test.yaml`:

```yaml
agent: smoke-test
mode: live
exchange_account: kraken-smoke
allocation_usd: "50"
rules:
  allowed_symbols: ["BTC/USD"]
  allowed_sides: ["buy", "sell"]
  allowed_order_types: ["limit"]
  max_order_notional_usd: "20"
  daily_notional_cap_usd: "50"
  daily_realized_loss_cap_usd: "10"
  max_open_orders: 1
  max_orders_per_minute: 2
  max_position_notional_usd: "50"
  max_price_deviation_bps: 500
  trading_hours_utc:
    days: [mon, tue, wed, thu, fri, sat, sun]
    start: "00:00"
    end: "23:59"
  require_approval_above_usd: "15"
  allow_short: false
promotion:
  min_paper_days: 0
  min_paper_trades: 0
  max_paper_drawdown_pct: 100
```

Apply the policy:

```bash
gw agent apply config/agents/smoke-test.yaml
```

### Step 4: Issue Token

```bash
gw token issue smoke-test
# Save the displayed token
export AGENT_TOKEN="gw_..."
```

### Step 5: Place Test Order

Place a limit buy order **far below current market price** (e.g., 50% below):

```bash
# Using curl
curl -X POST http://localhost:8000/v1/agent/orders \
  -H "Authorization: Bearer ${AGENT_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "symbol": "BTC/USD",
    "side": "buy",
    "type": "limit",
    "amount": "0.0001",
    "price": "45000",
    "reason": "Smoke test - will cancel immediately"
  }'
```

**Expected Result**: Order returns status `open` with an `order_id` and `exchange_order_id`.

### Step 6: Verify Order on Exchange

Check the Kraken web interface or app:
- Order should appear in open orders
- Amount should be 0.0001 BTC
- Price should be $45,000 (or your test price)

### Step 7: Cancel Order

```bash
# Get the order_id from step 5
curl -X POST http://localhost:8000/v1/agent/orders/{order_id}/cancel \
  -H "Authorization: Bearer ${AGENT_TOKEN}"
```

**Expected Result**: Order cancellation returns success.

### Step 8: Verify Cancellation on Exchange

Check the Kraken web interface:
- Order should no longer appear in open orders
- Order should appear in order history as cancelled

### Step 9: Test Kill Switch

Place another test order:

```bash
curl -X POST http://localhost:8000/v1/agent/orders \
  -H "Authorization: Bearer ${AGENT_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "symbol": "BTC/USD",
    "side": "buy",
    "type": "limit",
    "amount": "0.0001",
    "price": "45000",
    "reason": "Kill switch test - will be cancelled"
  }'
```

Then engage the kill switch:

```bash
gw kill --agent smoke-test --reason "Smoke test"
```

**Expected Result**:
- Kill switch engages
- Existing open order is cancelled on the exchange
- New orders are blocked

### Step 10: Verify Audit Log

```bash
gw audit verify
gw audit export --format jsonl | tail -20
```

**Expected Result**:
- Audit log verifies successfully
- Events include: `token_issued`, `decision`, `order_submitted`, `order_canceled`, `kill_engaged`

## Cleanup

```bash
# Release kill switch
gw unkill --agent smoke-test --reason "Smoke test complete"

# Optionally disable agent
# (no need to delete - it can be reused for future tests)
```

## Success Criteria

✅ Startup checks pass (withdrawals_disabled_attested)
✅ Limit order placed successfully via gateway
✅ Order visible on exchange
✅ Order cancelled successfully via gateway
✅ Kill switch engages and cancels open orders
✅ New orders blocked while kill switch engaged
✅ Audit log intact and verifiable
✅ No secrets appear in logs or responses

## Troubleshooting

### "API key has withdraw permission"

Your API key was created with withdrawal permissions. Create a new key at the exchange with only trading permissions.

### "Account not attested"

Set `withdrawals_disabled_attested: true` in the exchange_accounts table after verifying your API key cannot withdraw.

### "Secret not found"

Check that:
- The `secret_ref` in `exchange_accounts` matches the key in your secrets file
- The secrets file is encrypted with the correct key
- The `SECRETS_FILE_KEY` env var matches

### Order fails with "POLICY_DENIED"

Check the violations in the response. Common causes:
- Price too far from market (max_price_deviation_bps)
- Amount too large (max_order_notional_usd)
- Outside trading hours

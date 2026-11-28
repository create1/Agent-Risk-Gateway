# Agent Risk Gateway

A self-hosted, non-custodial gateway that sits between AI trading agents and crypto exchange accounts. Agents connect via MCP or REST. Every order is checked against policy, logged, and only then sent to the exchange. Agents never see exchange API keys.

## Core Promises

1. **No order reaches an exchange without a recorded policy decision**
2. **Agents cannot read exchange keys**
3. **No code path can move funds off an exchange** (no withdrawals, transfers, deposit addresses)
4. **One action stops everything**: kill switch halts new orders and cancels open ones
5. **Every request, decision, and result is in an append-only, tamper-evident audit log**

## What This Is NOT

- Not custody, holding funds, matching orders, or liquidity provision
- No withdrawals, transfers, fiat on-ramps, or any value movement
- No trading signals, strategies, recommendations, or investment advice
- No token
- No hosted multi-tenant SaaS (single-tenant, self-hosted only)

## Security Model

- Exchange keys live only in the secrets store (OpenBao or encrypted file)
- Keys are loaded into memory and never serialized, logged, or returned
- Redaction filter scrubs secrets from all logs and responses
- Gateway tokens are separate from exchange keys; agents cannot access exchange credentials
- Trust boundary: agents are untrusted; everything from agents is untrusted input

## Quick Start (Paper Trading)

```bash
# Start services
docker compose up -d

# Initialize database
gw init --admin-password your-admin-password

# Create an agent
gw agent create my-bot --mode paper

# Apply a policy
gw agent apply config/agents/example-agent.yaml

# Issue a token
gw token issue my-bot
```

## Going Live Checklist

1. **Trade-only keys**: Create API keys with trading permissions only, withdrawals disabled
2. **Withdrawals disabled**: Attest that withdrawal permission is disabled at the exchange
3. **IP allowlist**: Configure IP restrictions on exchange API keys where supported
4. **Separate containers**: Run agents in a separate container/user from the gateway
5. **OpenBao**: Use OpenBao for secrets in production (not file provider)

## Kill Switch

```bash
# Engage global kill switch
gw kill --reason "Emergency stop"

# Engage per-agent kill switch
gw kill --agent my-bot --reason "Agent misbehaving"

# Release kill switch
gw unkill --reason "Issue resolved"
```

## Audit Verification

```bash
# Verify audit log chain integrity
gw audit verify

# Export audit log
gw audit export --format jsonl --output audit.jsonl
```

## License

Apache 2.0

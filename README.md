# Agent Risk Gateway

A self-hosted, non-custodial gateway that sits between AI trading agents and crypto exchange accounts. Every order is policy-checked, logged, and controlled before reaching an exchange.

## What It Is

- **Policy Enforcement**: Every order checked against configurable rules (position limits, rate limits, approval thresholds)
- **Non-Custodial**: Your exchange keys stay in your secrets store; agents never see them
- **Audit Trail**: Tamper-evident, hash-chained log of every decision and action
- **Kill Switch**: One button stops all trading and cancels open orders
- **Paper Trading**: Test agents with live market data before going live

## What It Is NOT

- Not custody (we never hold funds)
- Not a trading signal or strategy provider
- Not investment advice
- Not a hosted service (self-hosted only)
- Not capable of withdrawals or transfers (by design)

## Security Model

### Core Guarantees

1. **No order reaches an exchange without a recorded policy decision.**
2. **Agents cannot read exchange API keys.** Keys are isolated in a secrets store.
3. **No code path can move funds off an exchange.** No withdrawals, transfers, or deposit addresses.
4. **One action stops everything.** The kill switch halts new orders and cancels open ones.
5. **Every request, decision, and result is in an append-only, tamper-evident audit log.**

### Trust Boundary

The agent is **untrusted**. Everything from the agent (MCP tools, REST calls, stdio transport) is validated and policy-checked before action.

### Key Isolation

- Exchange keys live only in OpenBao (or encrypted file for dev)
- Only the exchange adapter module can access secrets
- Redaction filter removes keys from all logs and responses
- MCP stdio transport has no access to database or secrets credentials

### Authentication

- **Agents**: Gateway tokens (Bearer), scoped (read/trade)
- **Admins**: Session cookie (HttpOnly, SameSite=Strict) + CSRF token
- **Remote Access**: OAuth 2.1 JWT validation (when ALLOW_REMOTE=true)

## Quickstart (Paper Trading)

### Option 1: Automated Install

```bash
curl -sSL https://raw.githubusercontent.com/create1/Agent-Risk-Gateway/main/install.sh | bash
```

The install script will:
- Check prerequisites (Docker, git)
- Clone the repository
- Generate secure configuration
- Start services
- Initialize the gateway

### Option 2: Manual Setup

```bash
# 1. Clone and start services
git clone https://github.com/create1/Agent-Risk-Gateway.git
cd Agent-Risk-Gateway
docker compose up -d

# 2. Initialize gateway
gw init --admin-password <your-password>

# 3. Create an agent
gw agent create my-bot

# 4. Apply a policy
cp config/agents/example-agent.yaml config/agents/my-bot.yaml
# Edit the policy file to set allowed symbols, limits, etc.
gw agent apply config/agents/my-bot.yaml

# 5. Issue a token
gw token issue my-bot
# Save this token! It's shown only once.

# 6. Access the dashboard
open http://localhost:8000/dashboard
```

## Free tier (paper only)

Someone who can open the gateway can create a paper agent without an admin account. There is no billing, no live trading, and nowhere to enter an exchange key.

1. Open [http://localhost:8000/signup](http://localhost:8000/signup).
2. Enter a name. The gateway creates a paper-mode agent for BTC/USD and ETH/USD with a $25 maximum order and a $100 daily notional cap.
3. Copy the token on the next page. It is shown once. The gateway stores only a hash, so it cannot be shown again.
4. Open [http://localhost:8000/account](http://localhost:8000/account) and paste the token. The page shows that agent's mode, limits, and recent orders or decisions. It does not ask for an admin login.

The same token is the Bearer token for the agent API. The gateway still binds to localhost unless remote access is configured. Anyone who can open the signup page can create a paper agent. Repeated signups from one address are throttled.

## Going Live Checklist

Before promoting an agent from paper to live:

1. **Exchange API Key**:
   - Create a trade-only key (no withdrawals)
   - Enable IP allowlisting if the exchange supports it
   - Attest `withdrawals_disabled_attested: true` in the account config

2. **Secrets Store**:
   - Use OpenBao in production (not file provider)
   - Store keys at `gateway/exchanges/<account-name>`

3. **Promotion Criteria**:
   - Meet minimum paper trading days
   - Meet minimum paper trades
   - Stay within drawdown limit

4. **Process Isolation**:
   - Run agents in separate containers from the gateway
   - Agents should not have filesystem access to gateway files

5. **Network Security**:
   - Gateway binds to localhost by default
   - For remote access, enable OAuth and use HTTPS

## Diagnostics

Run `gw doctor` to check system health:

```bash
gw doctor
```

This checks:
- Python and dependency versions
- Database, Redis, and OPA connectivity
- Secrets provider configuration
- Kill switch state
- Audit log integrity
- Network binding security

## Kill Switch Usage

### Dashboard
Click the red "Engage Kill Switch" button on the overview page.

### CLI
```bash
# Global kill
gw kill --reason "Emergency stop"

# Agent-specific kill
gw kill --agent my-bot --reason "Agent misbehaving"

# Release
gw unkill --reason "Issue resolved"
```

### API
```bash
curl -X POST http://localhost:8000/v1/admin/kill/global \
  -H "Authorization: Bearer <session-token>" \
  -H "X-CSRF-Token: <csrf-token>" \
  -d '{"reason": "Emergency"}'
```

## Audit Log

### Verify Chain Integrity
```bash
gw audit verify
```

### Export
```bash
# JSONL format
gw audit export --format jsonl -o audit.jsonl

# CSV format with date range
gw audit export --from 2026-11-01 --to 2026-11-30 --format csv -o audit.csv
```

## Configuration

### Gateway Config (`config/gateway.example.yaml`)

```yaml
# See config/gateway.example.yaml for all options
```

### Agent Policy (`config/agents/<name>.yaml`)

```yaml
agent: my-bot
mode: paper
exchange_account: kraken-main
allocation_usd: "2000"

rules:
  allowed_symbols: ["BTC/USD", "ETH/USD"]
  allowed_sides: ["buy", "sell"]
  allowed_order_types: ["limit", "market"]
  max_order_notional_usd: "250"
  daily_notional_cap_usd: "2000"
  daily_realized_loss_cap_usd: "100"
  max_open_orders: 5
  max_orders_per_minute: 6
  max_position_notional_usd: "1000"
  require_approval_above_usd: "150"

promotion:
  min_paper_days: 7
  min_paper_trades: 20
  max_paper_drawdown_pct: 10
```

## MCP Agent Integration

### Streamable HTTP
```json
{
  "mcpServers": {
    "risk-gateway": {
      "url": "http://localhost:8000/mcp",
      "headers": {
        "Authorization": "Bearer gw_<token>"
      }
    }
  }
}
```

### stdio
```bash
export AGENT_TOKEN="gw_<token>"
gateway-mcp-stdio --token-env AGENT_TOKEN
```

## Development

```bash
# Install dependencies
pip install -e ".[dev]"

# Run tests
pytest

# Type checking
mypy --strict src/

# Linting
ruff check src/
ruff format src/

# Policy tests
opa test policy/
```

## Usage Statistics (Opt-in)

The gateway can collect anonymous usage statistics to help improve the product. This is **OFF by default** and must be explicitly enabled.

### What is collected (counts only)
- Orders checked, allowed, denied, pending approval
- Denial counts by violation code (e.g., "max_order_notional": 5)
- Policy unavailable and exchange error counts
- Approval and kill switch usage counts

### What is NOT collected
- No symbols, prices, or amounts
- No agent names or identifiers
- No exchange keys or secrets
- No IP addresses or user information

### Enable (opt-in)

```bash
# In .env or environment
USAGE_STATS_ENABLED=true
```

## Feedback

Found a bug or have a feature request?

- **GitHub Issues**: https://github.com/create1/Agent-Risk-Gateway/issues
- **Dashboard**: Click "Report Issue / Feedback" in the footer

## License

Apache 2.0

---

**Security Contact**: For security issues, please open a private security advisory on GitHub.

# Deployment Guide

A complete guide to deploying the Agent Risk Gateway and News Trading Bot on a VPS.

## Table of Contents

1. [Infrastructure Setup](#1-infrastructure-setup)
2. [Gateway Deployment](#2-gateway-deployment)
3. [Exchange Account Setup](#3-exchange-account-setup)
4. [News Bot Setup](#4-news-bot-setup)
5. [Running Paper Trading](#5-running-paper-trading)
6. [Going Live](#6-going-live)
7. [Troubleshooting](#7-troubleshooting)

---

## 1. Infrastructure Setup

### VPS Recommendations

The gateway is lightweight but needs stable uptime for trading. Here are recommended options:

| Provider | Plan | Specs | Price | Notes |
|----------|------|-------|-------|-------|
| **DigitalOcean** | Basic Droplet | 2 vCPU, 2 GB RAM, 50 GB SSD | ~$18/mo | Easy setup, good docs |
| **Hetzner** | CX22 | 2 vCPU, 4 GB RAM, 40 GB SSD | ~$5/mo | Best value, EU datacenters |
| **AWS Lightsail** | 2 GB | 1 vCPU, 2 GB RAM, 60 GB SSD | ~$10/mo | AWS ecosystem |
| **Vultr** | Cloud Compute | 1 vCPU, 2 GB RAM, 55 GB SSD | ~$12/mo | Global locations |

**Minimum requirements:**
- 1 vCPU (2 recommended)
- 2 GB RAM
- 20 GB storage
- Ubuntu 22.04 or 24.04 LTS

### Initial Server Setup

SSH into your new server and run initial setup:

```bash
# Update system
sudo apt update && sudo apt upgrade -y

# Create a non-root user (if not already done)
sudo adduser gateway
sudo usermod -aG sudo gateway

# Switch to new user
su - gateway
```

### Install Docker

Docker is required for running the gateway services.

```bash
# Install Docker using the official script
curl -fsSL https://get.docker.com | sudo sh

# Add your user to the docker group
sudo usermod -aG docker $USER

# Apply group changes (or log out and back in)
newgrp docker

# Verify installation
docker --version
docker compose version
```

### Install Python (for the news bot)

The news bot requires Python 3.12+.

```bash
# Install Python 3.12 and pip
sudo apt install -y python3.12 python3.12-venv python3-pip

# Install uv (fast Python package manager)
curl -LsSf https://astral.sh/uv/install.sh | sh
source $HOME/.local/bin/env

# Verify
python3.12 --version
uv --version
```

### Domain and SSL Setup (Optional but Recommended)

If you want remote dashboard access with HTTPS:

**1. Point your domain to your server:**
- Add an A record: `gateway.yourdomain.com` → your server IP

**2. Install Caddy (automatic HTTPS):**

```bash
sudo apt install -y debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt update
sudo apt install caddy
```

**3. Configure Caddy:**

```bash
sudo tee /etc/caddy/Caddyfile << 'EOF'
gateway.yourdomain.com {
    reverse_proxy localhost:8000
}
EOF

sudo systemctl restart caddy
```

Caddy automatically obtains and renews SSL certificates from Let's Encrypt.

---

## 2. Gateway Deployment

### Option A: Automated Install (Recommended)

The install script handles everything:

```bash
# Download and run the installer
curl -sSL https://raw.githubusercontent.com/create1/Agent-Risk-Gateway/main/install.sh | bash
```

The script will:
1. Check prerequisites (Docker, git)
2. Clone the repository to `~/agent-risk-gateway`
3. Generate secure `.env` configuration
4. Start all services with Docker Compose
5. Prompt you to create an admin password
6. Initialize the database

### Option B: Manual Install

If you prefer manual control:

```bash
# 1. Clone the repository
git clone https://github.com/create1/Agent-Risk-Gateway.git ~/agent-risk-gateway
cd ~/agent-risk-gateway

# 2. Generate secure configuration
cat > .env << EOF
# Database
POSTGRES_PASSWORD=$(openssl rand -base64 24 | tr -dc 'a-zA-Z0-9' | head -c 32)

# Secrets encryption key
SECRETS_FILE_KEY=$(openssl rand -hex 32)

# Logging
LOG_LEVEL=INFO

# Usage Statistics (opt-in)
USAGE_STATS_ENABLED=false
EOF

# 3. Create required directories
mkdir -p secrets config/agents

# 4. Start services
docker compose up -d

# 5. Wait for services to be healthy
docker compose ps

# 6. Initialize the gateway
docker compose exec gateway gw init --admin-password YOUR_SECURE_PASSWORD
```

### Verify Installation

Check that all services are running:

```bash
cd ~/agent-risk-gateway
docker compose ps
```

You should see:
```
NAME                    STATUS          PORTS
gateway                 Up (healthy)    127.0.0.1:8000->8000/tcp
postgres                Up (healthy)    127.0.0.1:5432->5432/tcp
redis                   Up (healthy)    127.0.0.1:6379->6379/tcp
opa                     Up (healthy)    127.0.0.1:8181->8181/tcp
```

### Access the Dashboard

**Local access (SSH tunnel):**

```bash
# From your local machine
ssh -L 8000:localhost:8000 gateway@your-server-ip

# Then open in browser
open http://localhost:8000/dashboard
```

**Remote access (with domain/SSL):**

Open `https://gateway.yourdomain.com/dashboard`

Log in with:
- Username: `admin`
- Password: (the password you set during init)

---

## 3. Exchange Account Setup

The gateway needs API credentials for exchanges. For security, create trade-only keys with **no withdrawal permissions**.

### Kraken Setup

**1. Create API Key:**

- Log into [Kraken](https://www.kraken.com)
- Go to **Security** → **API**
- Click **Create Key**
- Name it something like `gateway-trading`
- Under **Permissions**, enable ONLY:
  - ✅ Query Funds
  - ✅ Query Open Orders & Trades
  - ✅ Query Closed Orders & Trades
  - ✅ Create & Modify Orders
  - ✅ Cancel/Close Orders
- **DO NOT enable:**
  - ❌ Withdraw Funds
  - ❌ Query/Create Deposit Addresses
  - ❌ Query Withdraw Information
- Click **Generate Key**
- Save the API Key and Private Key securely

**2. Add to Gateway:**

```bash
cd ~/agent-risk-gateway

# Create exchange account config
cat > config/accounts/kraken-main.yaml << EOF
name: kraken-main
exchange: kraken
withdrawals_disabled_attested: true
EOF

# Add credentials to secrets (the gateway encrypts these)
docker compose exec gateway gw account add kraken-main \
  --api-key "YOUR_KRAKEN_API_KEY" \
  --api-secret "YOUR_KRAKEN_SECRET"
```

> **Important**: Setting `withdrawals_disabled_attested: true` means you attest that the API key cannot perform withdrawals. This is a safety requirement before going live.

### Coinbase Advanced Trade Setup

**1. Create API Key:**

- Log into [Coinbase Advanced](https://www.coinbase.com/advanced-trade)
- Go to **Settings** → **API**
- Click **New API Key**
- Name: `gateway-trading`
- Select the portfolio to trade
- Under **API Restrictions**:
  - ✅ View
  - ✅ Trade
- **DO NOT enable:**
  - ❌ Transfer
- Click **Create**
- Save the API Key and Secret

**2. Add to Gateway:**

```bash
cat > config/accounts/coinbase-main.yaml << EOF
name: coinbase-main
exchange: coinbase
withdrawals_disabled_attested: true
EOF

docker compose exec gateway gw account add coinbase-main \
  --api-key "YOUR_COINBASE_API_KEY" \
  --api-secret "YOUR_COINBASE_SECRET"
```

### Verify Account

```bash
docker compose exec gateway gw account list
```

---

## 4. News Bot Setup

The news trading bot monitors crypto news and places trades based on LLM sentiment analysis.

### Install the Bot

```bash
cd ~/agent-risk-gateway/bots/news-trader

# Create virtual environment and install dependencies
uv sync
```

### Get a CryptoPanic API Key

CryptoPanic aggregates crypto news from multiple sources.

1. Go to [CryptoPanic API](https://cryptopanic.com/developers/api/)
2. Click **Get Free API Key**
3. Sign up or log in
4. Copy your API key

### Get an LLM API Key

The bot uses an LLM to analyze news sentiment. Choose one:

**Anthropic (Claude) - Recommended:**
1. Go to [Anthropic Console](https://console.anthropic.com/)
2. Create account and add billing
3. Go to **API Keys** → **Create Key**
4. Copy the key (starts with `sk-ant-`)

**OpenAI:**
1. Go to [OpenAI Platform](https://platform.openai.com/)
2. Create account and add billing
3. Go to **API Keys** → **Create new secret key**
4. Copy the key (starts with `sk-`)

### Create a Gateway Agent for the Bot

```bash
cd ~/agent-risk-gateway

# Create the agent in paper mode
docker compose exec gateway gw agent create news-trader --mode paper

# Create a policy file
cat > config/agents/news-trader.yaml << EOF
agent: news-trader
mode: paper
exchange_account: kraken-main
allocation_usd: "1000"

rules:
  allowed_symbols:
    - "BTC/USD"
    - "ETH/USD"
  allowed_sides:
    - "buy"
    - "sell"
  allowed_order_types:
    - "market"
  max_order_notional_usd: "100"
  daily_notional_cap_usd: "500"
  daily_realized_loss_cap_usd: "50"
  max_open_orders: 3
  max_orders_per_minute: 2
  max_position_notional_usd: "300"
  require_approval_above_usd: "75"

promotion:
  min_paper_days: 7
  min_paper_trades: 20
  max_paper_drawdown_pct: 10
EOF

# Apply the policy
docker compose exec gateway gw agent apply config/agents/news-trader.yaml

# Issue a token for the bot
docker compose exec gateway gw token issue news-trader
```

**Save the token!** It's shown only once and looks like `gw_abc123...`

### Configure the Bot

Create the bot's environment file:

```bash
cd ~/agent-risk-gateway/bots/news-trader

cat > .env << EOF
# Gateway connection
NEWS_TRADER_GATEWAY_URL=http://127.0.0.1:8000
NEWS_TRADER_AGENT_TOKEN=gw_YOUR_TOKEN_HERE

# News sources
NEWS_TRADER_CRYPTOPANIC_API_KEY=YOUR_CRYPTOPANIC_KEY

# LLM for sentiment analysis (choose one)
NEWS_TRADER_LLM_PROVIDER=anthropic
NEWS_TRADER_ANTHROPIC_API_KEY=sk-ant-YOUR_KEY_HERE
# Or for OpenAI:
# NEWS_TRADER_LLM_PROVIDER=openai
# NEWS_TRADER_OPENAI_API_KEY=sk-YOUR_KEY_HERE

# Trading settings (conservative defaults)
NEWS_TRADER_SYMBOLS=["BTC/USD", "ETH/USD"]
NEWS_TRADER_POLL_INTERVAL_SECONDS=60
NEWS_TRADER_CONFIDENCE_THRESHOLD_BUY=0.75
NEWS_TRADER_CONFIDENCE_THRESHOLD_SELL=0.75
NEWS_TRADER_BASE_POSITION_SIZE_USD=50
NEWS_TRADER_MAX_POSITION_SIZE_USD=200
NEWS_TRADER_COOLDOWN_SECONDS=600
EOF
```

---

## 5. Running Paper Trading

Paper trading simulates real trades without risking money. **Always start here.**

### Start the Bot

```bash
cd ~/agent-risk-gateway/bots/news-trader

# Run the bot
uv run python -m news_trader
```

You should see output like:
```
2026-11-29 12:00:00 INFO     Starting news trader bot
2026-11-29 12:00:00 INFO     Gateway connected: http://127.0.0.1:8000
2026-11-29 12:00:00 INFO     Mode: paper
2026-11-29 12:00:00 INFO     Monitoring symbols: BTC/USD, ETH/USD
2026-11-29 12:00:01 INFO     Fetched 15 news articles
2026-11-29 12:00:02 INFO     Analyzing: "Bitcoin ETF sees record inflows"
2026-11-29 12:00:03 INFO     Sentiment: BULLISH (confidence: 0.82)
2026-11-29 12:00:03 INFO     Placing order: BUY 0.0012 BTC/USD @ market
2026-11-29 12:00:03 INFO     Order accepted (paper): ord_abc123
```

### Run as a Background Service

For persistent operation, run the bot as a systemd service:

```bash
# Create service file
sudo tee /etc/systemd/system/news-trader.service << EOF
[Unit]
Description=News Trading Bot
After=network.target docker.service

[Service]
Type=simple
User=$USER
WorkingDirectory=$HOME/agent-risk-gateway/bots/news-trader
ExecStart=$HOME/.local/bin/uv run python -m news_trader
Restart=always
RestartSec=10
Environment=PATH=$HOME/.local/bin:/usr/local/bin:/usr/bin

[Install]
WantedBy=multi-user.target
EOF

# Enable and start
sudo systemctl daemon-reload
sudo systemctl enable news-trader
sudo systemctl start news-trader

# View logs
sudo journalctl -u news-trader -f
```

### Monitor in the Dashboard

Open the gateway dashboard and check:

1. **Overview**: See recent orders and agent status
2. **Orders**: Filter by agent `news-trader` to see all placed orders
3. **Agents**: Check the news-trader agent's stats:
   - Paper trades count
   - Total notional traded
   - P&L (paper)
   - Drawdown percentage

### What to Look For

**Good signs:**
- Orders being placed and filled
- Mix of buys and sells based on news
- Reasonable position sizes
- Cooldowns preventing rapid-fire trading

**Warning signs:**
- Too many denied orders → Check policy limits
- All orders same direction → Bot may be biased
- No orders at all → Check news source connectivity
- LLM errors → Verify API key

### Tuning Parameters

Adjust in `.env` based on observations:

| Setting | Lower = | Higher = |
|---------|---------|----------|
| `CONFIDENCE_THRESHOLD_*` | More trades, lower quality | Fewer trades, higher quality |
| `POLL_INTERVAL_SECONDS` | More responsive, more API calls | Less responsive, cheaper |
| `BASE_POSITION_SIZE_USD` | Smaller positions | Larger positions |
| `COOLDOWN_SECONDS` | Trade same symbol faster | Avoid overtrading |

---

## 6. Going Live

After successful paper trading, you can promote the agent to live mode.

### Pre-Live Checklist

Before going live, verify:

- [ ] At least 7 days of paper trading
- [ ] At least 20 paper trades
- [ ] Paper drawdown under 10%
- [ ] Exchange API key has NO withdrawal permissions
- [ ] `withdrawals_disabled_attested: true` in account config
- [ ] Comfortable with the bot's behavior
- [ ] Emergency kill switch tested

### Promote the Agent

**Option 1: Dashboard**

1. Go to **Agents** → **news-trader**
2. Review the promotion criteria (all must be met)
3. Click **Promote to Live**
4. Confirm the action

**Option 2: CLI**

```bash
cd ~/agent-risk-gateway

# Update the policy file to live mode
sed -i 's/mode: paper/mode: live/' config/agents/news-trader.yaml

# Apply the updated policy
docker compose exec gateway gw agent apply config/agents/news-trader.yaml
```

### Start with Conservative Limits

For initial live trading, use tighter limits:

```yaml
# In config/agents/news-trader.yaml
rules:
  max_order_notional_usd: "50"      # Start small
  daily_notional_cap_usd: "200"     # Limit daily exposure
  daily_realized_loss_cap_usd: "25" # Tight loss limit
  max_position_notional_usd: "100"  # Cap total position
```

### Restart the Bot

```bash
# If running as a service
sudo systemctl restart news-trader

# Or if running manually
uv run python -m news_trader
```

Verify in logs that it shows `Mode: live`.

### Monitoring and Alerts

**Dashboard monitoring:**
- Check the dashboard regularly
- Review all live orders
- Monitor P&L and drawdown

**Set up alerts (optional):**

```bash
# Simple webhook on kill switch (add to your monitoring)
curl -X POST https://your-webhook.example.com/alert \
  -d "Gateway kill switch engaged"
```

**Log monitoring:**

```bash
# Watch bot logs
sudo journalctl -u news-trader -f

# Watch gateway logs
docker compose logs -f gateway
```

### Emergency Stop

If anything goes wrong:

**Dashboard:** Click the red **Engage Kill Switch** button

**CLI:**
```bash
cd ~/agent-risk-gateway
docker compose exec gateway gw kill --reason "Emergency stop"
```

This immediately:
- Stops all new orders
- Attempts to cancel open orders
- Logs the action with timestamp

To resume:
```bash
docker compose exec gateway gw unkill --reason "Issue resolved"
```

---

## 7. Troubleshooting

### Run Diagnostics

The `gw doctor` command checks system health:

```bash
cd ~/agent-risk-gateway
docker compose exec gateway gw doctor
```

This checks:
- Python version
- MCP SDK version
- Database connectivity
- Redis connectivity
- OPA policy engine
- Secrets provider
- Kill switch state
- Audit log integrity
- Network binding

### Common Issues

#### Bot can't connect to gateway

```
ERROR: Connection refused to http://127.0.0.1:8000
```

**Fix:** Ensure gateway is running:
```bash
docker compose ps
docker compose up -d
```

#### Token authentication failed

```
ERROR: 401 Unauthorized
```

**Fix:** Check the token is correct and not expired:
```bash
# Verify token exists
docker compose exec gateway gw token list

# Issue new token if needed
docker compose exec gateway gw token issue news-trader
```

#### Policy denials

```
INFO: Order denied: max_order_notional_exceeded
```

**Fix:** Adjust policy limits in `config/agents/news-trader.yaml`:
```bash
# Edit the file, then reapply
docker compose exec gateway gw agent apply config/agents/news-trader.yaml
```

#### CryptoPanic API errors

```
ERROR: CryptoPanic returned 401
```

**Fix:** Verify API key in `.env`:
```bash
# Test the key directly
curl "https://cryptopanic.com/api/v1/posts/?auth_token=YOUR_KEY"
```

#### LLM API errors

```
ERROR: Anthropic API error: invalid_api_key
```

**Fix:** Check the API key:
```bash
# For Anthropic
curl https://api.anthropic.com/v1/messages \
  -H "x-api-key: $NEWS_TRADER_ANTHROPIC_API_KEY" \
  -H "content-type: application/json" \
  -d '{"model":"claude-sonnet-4-20250514","max_tokens":10,"messages":[{"role":"user","content":"Hi"}]}'
```

#### Database connection issues

```
ERROR: Connection to postgres failed
```

**Fix:** Check PostgreSQL container:
```bash
docker compose logs postgres
docker compose restart postgres
```

#### Services not starting

```bash
# Check all container logs
docker compose logs

# Rebuild if needed
docker compose down
docker compose up -d --build
```

### Log Locations

| Component | Location |
|-----------|----------|
| Gateway | `docker compose logs gateway` |
| PostgreSQL | `docker compose logs postgres` |
| Redis | `docker compose logs redis` |
| OPA | `docker compose logs opa` |
| News Bot (service) | `journalctl -u news-trader` |
| News Bot (manual) | stdout/stderr |

### Audit Log Verification

Verify the tamper-evident audit log:

```bash
docker compose exec gateway gw audit verify
```

Export audit logs for review:

```bash
# Export to JSONL
docker compose exec gateway gw audit export -o /tmp/audit.jsonl

# Copy from container
docker compose cp gateway:/tmp/audit.jsonl ./audit.jsonl
```

### Reset and Start Fresh

If you need to reset everything:

```bash
cd ~/agent-risk-gateway

# Stop services
docker compose down

# Remove data (WARNING: destroys all data)
docker volume rm agent-risk-gateway_postgres_data
docker volume rm agent-risk-gateway_redis_data

# Start fresh
docker compose up -d
docker compose exec gateway gw init --admin-password NEW_PASSWORD
```

### Getting Help

- **GitHub Issues**: [Report bugs or feature requests](https://github.com/create1/Agent-Risk-Gateway/issues)
- **Dashboard**: Click "Report Issue / Feedback" in the footer
- **Logs**: Always include relevant log output when reporting issues

---

## Quick Reference

### Common Commands

```bash
# Start services
docker compose up -d

# Stop services
docker compose down

# View logs
docker compose logs -f

# Run diagnostics
docker compose exec gateway gw doctor

# List agents
docker compose exec gateway gw agent list

# Create agent
docker compose exec gateway gw agent create NAME --mode paper

# Apply policy
docker compose exec gateway gw agent apply config/agents/NAME.yaml

# Issue token
docker compose exec gateway gw token issue NAME

# Kill switch
docker compose exec gateway gw kill --reason "Reason"
docker compose exec gateway gw unkill --reason "Resolved"

# Audit
docker compose exec gateway gw audit verify
docker compose exec gateway gw audit export -o audit.jsonl
```

### Bot Commands

```bash
cd ~/agent-risk-gateway/bots/news-trader

# Run bot
uv run python -m news_trader

# Run tests
uv run pytest

# Check config
uv run python -c "from news_trader.config import get_settings; print(get_settings())"
```

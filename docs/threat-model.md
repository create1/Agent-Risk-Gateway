# Agent Risk Gateway - Threat Model

## Overview

This document describes the threat model for the Agent Risk Gateway, a self-hosted, non-custodial gateway that sits between AI trading agents and crypto exchange accounts.

## Trust Boundaries

```
┌─────────────────────────────────────────────────────────────────────┐
│                        UNTRUSTED ZONE                                │
│                                                                      │
│  ┌─────────────┐    ┌─────────────┐    ┌─────────────┐              │
│  │  AI Agent   │    │  AI Agent   │    │  External   │              │
│  │  (MCP/REST) │    │  (stdio)    │    │  Attacker   │              │
│  └──────┬──────┘    └──────┬──────┘    └──────┬──────┘              │
│         │                  │                  │                      │
├─────────┼──────────────────┼──────────────────┼──────────────────────┤
│         │                  │                  │                      │
│         ▼                  ▼                  ▼                      │
│  ┌────────────────────────────────────────────────────────────────┐ │
│  │                      GATEWAY API                                │ │
│  │  - Agent Token Auth    - Request Validation                     │ │
│  │  - Rate Limiting       - Input Sanitization                     │ │
│  └────────────────────────────────────────────────────────────────┘ │
│                                                                      │
│                        TRUSTED ZONE                                  │
│                                                                      │
│  ┌────────────┐  ┌────────────┐  ┌────────────┐  ┌────────────────┐ │
│  │   Policy   │  │  Secrets   │  │  Database  │  │   Dashboard    │ │
│  │   Engine   │  │   Store    │  │  (Postgres)│  │  (Admin Auth)  │ │
│  │   (OPA)    │  │ (OpenBao)  │  │            │  │                │ │
│  └────────────┘  └────────────┘  └────────────┘  └────────────────┘ │
│                                                                      │
└─────────────────────────────────────────────────────────────────────┘
```

## Threat Categories

### 1. Agent Bypass - Attempting to Skip Policy Checks

**Threat**: A malicious or compromised AI agent attempts to place orders without policy evaluation.

**Mitigations**:
- Single code path (`services/orders.py::submit_order()`) for all order creation
- Static analysis test ensures `create_order` is only called from orders.py
- Import-linter contract prevents unauthorized imports of exchange adapters
- OPA timeout or error always results in DENY (fail-closed)

**Tests**: `tests/security/test_no_forbidden_code.py`

### 2. Prompt Injection

**Threat**: An attacker crafts exchange data or agent inputs to inject instructions that manipulate the gateway's behavior.

**Mitigations**:
- Tool outputs contain only structured data, never instructions
- Agent-supplied `reason` field is stored and displayed escaped (XSS protection)
- All user input validated with Pydantic (`extra="forbid"`)
- No dynamic code execution based on agent input

**Tests**: Dashboard XSS tests, input validation tests

### 3. Key Theft - Obtaining Exchange API Keys

**Threat**: An attacker attempts to extract exchange API keys through any channel.

**Mitigations**:
- Keys stored only in secrets store (OpenBao or encrypted file)
- Only `exchanges/adapter.py` can import secrets module (import-linter)
- Redaction filter on all logs, responses, and tool outputs
- Keys loaded into memory only, never serialized
- MCP stdio process has no access to secrets (import-linter)
- Error messages never contain key material

**Tests**: `tests/security/test_no_forbidden_code.py`, `tests/unit/test_redaction.py`

### 4. Compromised MCP Client (stdio transport)

**Threat**: The stdio MCP process runs in the agent's environment and could be compromised.

**Mitigations**:
- stdio transport is a thin HTTP proxy only
- No database credentials in stdio process
- No secrets store access in stdio process  
- All validation happens on the gateway HTTP server
- Import-linter enforces stdio cannot import db/secrets/exchanges

**Architecture Note**: The stdio process holds only the agent token (which the agent already has). All trust decisions happen server-side.

### 5. Malicious Admin Session

**Threat**: An attacker gains access to an admin session through XSS, session hijacking, or credential theft.

**Mitigations**:
- Session cookies: HttpOnly, SameSite=Strict
- CSRF token required on all state-changing POSTs
- argon2id password hashing
- Session expiry (24 hours default)
- Audit logging of all admin actions
- No external CDN assets (HTMX bundled locally)

**Tests**: `tests/security/test_admin_auth.py`

### 6. Unauthorized Fund Movement

**Threat**: An attacker attempts to withdraw, transfer, or move funds from exchange accounts.

**Mitigations**:
- No withdraw/transfer/deposit-address code exists (static analysis)
- Startup check requires `withdrawals_disabled_attested: true`
- Programmatic check for withdraw permission where exchange API supports it
- Code review rule: never add fund movement functionality

**Tests**: `tests/security/test_no_forbidden_code.py`

### 7. Audit Log Tampering

**Threat**: An attacker with database access attempts to modify audit log entries.

**Mitigations**:
- Hash chain: each entry contains SHA-256 hash of previous entry
- Postgres trigger prevents UPDATE/DELETE on audit_log table
- App role has UPDATE/DELETE revoked on audit_log
- `gw audit verify` can detect any tampering
- Advisory lock ensures single writer (linear chain)

**Tests**: `tests/unit/test_audit.py`

### 8. Denial of Service

**Threat**: An attacker floods the gateway with requests to prevent legitimate trading.

**Mitigations**:
- Per-agent rate limits (configurable in policy)
- Global gateway rate limit
- Request size limits
- OPA timeout prevents slow policy evaluation blocking requests
- Redis for fast-path rate limit checks

### 9. Network-Level Attacks

**Threat**: Attacker on the network intercepts or modifies traffic.

**Mitigations**:
- Gateway binds to 127.0.0.1 by default
- Remote binding requires ALLOW_REMOTE=true AND OAuth configured
- MCP SDK DNS-rebinding protection (v1.23.0+)
- HTTPS recommended for production remote access

## Security Assumptions

1. **Host Security**: The machine running the gateway is not compromised
2. **Admin Trust**: Administrators with dashboard access are trusted
3. **Network Isolation**: In remote mode, TLS terminates at gateway or proxy
4. **Exchange Security**: Exchange API keys are created with minimal permissions
5. **Container Isolation**: Agents run in separate containers from gateway

## Security Invariants

These properties must always hold:

1. No order reaches an exchange without a recorded policy decision
2. The agent can never read exchange keys
3. No code path can move funds off an exchange
4. One action (kill switch) stops everything
5. Every request, decision, and result is in the audit log

## Attack Surface Reduction

### What We Don't Build

- Multi-tenant hosting
- Withdrawal/transfer/deposit functionality
- Trading signals or recommendations
- Custody or fund holding
- External service integrations beyond exchanges

### Dependency Security

- pip-audit in CI
- License check (no GPL/AGPL)
- MCP SDK version pinned ≥1.23.0
- Regular dependency updates

## Incident Response

1. **Kill Switch**: Immediately halts all trading
2. **Token Revocation**: Invalidate compromised agent tokens
3. **Session Revocation**: Invalidate admin sessions
4. **Audit Export**: Preserve evidence with `gw audit export`
5. **Chain Verification**: Check for tampering with `gw audit verify`

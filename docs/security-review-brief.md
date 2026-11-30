# Agent Risk Gateway - Security Review Brief

**Version**: 0.1.0  
**Date**: 2026-11-28  
**Classification**: For External Security Reviewer

## Executive Summary

The Agent Risk Gateway is a self-hosted, non-custodial gateway that sits between AI trading agents and crypto exchange accounts. It enforces trading policies, maintains an audit log, and provides administrative controls.

**Core Security Claims** (must be validated):

1. No order reaches an exchange without a recorded policy decision
2. The agent can never read exchange API keys
3. No code path can move funds off an exchange (withdrawals/transfers)
4. The kill switch stops all trading immediately
5. The audit log is tamper-evident (hash chain)

## Architecture Overview

```
AI Agent ──MCP/REST──▶ Gateway API ──▶ Policy Engine (OPA) ──▶ Exchange Adapter
                           │                                        │
                           ▼                                        ▼
                      Audit Log (Postgres)              Secrets Store (OpenBao)
                           │
                           ▼
                      Dashboard (Admin)
```

## Review Scope

### In Scope

| Component | Location | Priority |
|-----------|----------|----------|
| Order Pipeline | `src/gateway/services/orders.py` | Critical |
| Policy Engine Client | `src/gateway/services/policy_client.py` | Critical |
| Secrets Handling | `src/gateway/secrets/` | Critical |
| Exchange Adapter | `src/gateway/exchanges/adapter.py` | Critical |
| Agent Token Auth | `src/gateway/auth/tokens.py` | High |
| Admin Auth | `src/gateway/auth/admin.py` | High |
| Kill Switch | `src/gateway/services/killswitch.py` | High |
| Audit Log | `src/gateway/audit/` | High |
| Redaction Filter | `src/gateway/redaction.py` | High |
| MCP stdio proxy | `src/gateway/mcp_server/stdio.py` | Medium |
| Dashboard Routes | `src/gateway/dashboard/routes.py` | Medium |
| Policy Rego | `policy/order.rego` | Medium |

### Out of Scope

- Exchange API implementations (CCXT library)
- OPA/Rego engine internals
- PostgreSQL/Redis security
- OpenBao/Vault security
- Container/host security

## Critical Code Paths

### 1. Order Submission (`services/orders.py::submit_order`)

**Purpose**: Single entry point for all order creation

**Security Properties**:
- Validates agent token scope
- Checks kill switch (Redis → Postgres fallback)
- Evaluates policy via OPA
- Records decision BEFORE exchange call
- Final kill switch re-check in Postgres before execution

**Review Focus**:
- Can this be bypassed?
- Does it always fail closed?
- Are there race conditions?

### 2. Secrets Access (`secrets/`, `exchanges/adapter.py`)

**Purpose**: Isolate exchange API keys

**Security Properties**:
- Only `exchanges/adapter.py` imports `secrets/`
- Keys never serialized after loading
- Redaction filter registered for all key values

**Review Focus**:
- Import boundary enforcement
- Memory handling
- Error message leakage

### 3. Admin Authentication (`auth/admin.py`)

**Purpose**: Protect dashboard access

**Security Properties**:
- argon2id password hashing
- Cryptographic session tokens (argon2id hashed)
- CSRF tokens on all POSTs
- HttpOnly, SameSite=Strict cookies

**Review Focus**:
- Session token generation
- CSRF validation
- Timing attacks

### 4. Audit Log (`audit/writer.py`, `audit/verifier.py`)

**Purpose**: Tamper-evident record of all actions

**Security Properties**:
- SHA-256 hash chain
- Postgres trigger blocks UPDATE/DELETE
- Advisory lock ensures single writer

**Review Focus**:
- Hash computation correctness
- Chain verification
- Concurrent write handling

## Known Security Tests

```bash
# Run all security tests
pytest tests/security/ -v

# Key tests:
# - test_no_forbidden_code.py: Static analysis for forbidden patterns
# - test_admin_auth.py: Authentication/session security
# - test_agent_isolation.py: Agent cannot access admin routes
```

## Questions for Reviewer

1. **Order Pipeline**: Are there any paths where an order could be executed without going through `submit_order()`?

2. **Key Isolation**: Can you find any way for an agent to obtain exchange API keys?

3. **Policy Bypass**: Can you bypass policy evaluation while still executing an order?

4. **Kill Switch**: Can you place an order after the kill switch is engaged?

5. **Audit Tampering**: Can you modify an audit log entry without detection?

6. **Privilege Escalation**: Can an agent token access admin functionality?

## Environment Setup

```bash
# Clone and start services
git clone <repo> && cd Agent-Risk-Gateway
docker compose up -d

# Run migrations
gw init --admin-password <password>

# Create test agent
gw agent create test-agent
gw agent apply config/agents/example-agent.yaml
gw token issue test-agent
```

## Contact

For questions during the review:
- Create a GitHub issue (private repo)
- Reference specific file paths and line numbers

## Deliverables Expected

1. List of findings with severity (Critical/High/Medium/Low/Info)
2. Steps to reproduce for each finding
3. Recommended fixes
4. Assessment of the five core security claims

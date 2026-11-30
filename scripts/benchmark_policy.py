#!/usr/bin/env python3
"""
Benchmark script for policy check overhead.

Measures p95 latency of pipeline steps 3-8 (kill switch check through OPA decision),
excluding the actual exchange call.

Usage:
    python scripts/benchmark_policy.py [--iterations 1000]
"""

import argparse
import asyncio
import os
import statistics
import time
from decimal import Decimal
from uuid import uuid4

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://gateway:gateway_dev@localhost:5432/gateway")
os.environ.setdefault("OPA_URL", "http://localhost:8181")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")


async def run_benchmark(iterations: int) -> None:
    """Run the policy check benchmark."""
    from gateway.db.session import get_session, init_db
    from gateway.services.policy_client import OPAClient, get_opa_client
    from gateway.services.state import StateService
    from gateway.services.killswitch import KillSwitchService
    from gateway.db.models import AgentMode
    
    print(f"Running {iterations} policy check iterations...")
    print()
    
    await init_db()
    
    opa_client = await get_opa_client()
    
    sample_policy = {
        "agent": "benchmark-agent",
        "mode": "paper",
        "exchange_account": "benchmark-account",
        "allocation_usd": "10000",
        "rules": {
            "allowed_symbols": ["BTC/USD", "ETH/USD"],
            "allowed_sides": ["buy", "sell"],
            "allowed_order_types": ["limit", "market"],
            "max_order_notional_usd": "500",
            "daily_notional_cap_usd": "5000",
            "daily_realized_loss_cap_usd": "500",
            "max_open_orders": 10,
            "max_orders_per_minute": 20,
            "max_position_notional_usd": "2000",
            "max_price_deviation_bps": 100,
            "trading_hours_utc": {
                "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                "start": "00:00",
                "end": "23:59",
            },
            "require_approval_above_usd": "400",
            "allow_short": False,
        },
    }
    
    sample_order = {
        "symbol": "BTC/USD",
        "side": "buy",
        "type": "market",
        "amount": "0.001",
        "price": None,
        "notional_usd": "60",
        "mid_price": "60000",
    }
    
    sample_state = {
        "daily_notional_usd": "1000",
        "daily_realized_pnl_usd": "-50",
        "open_orders": 2,
        "orders_last_minute": 3,
        "position_notional_usd": "500",
        "allocation_used_usd": "1500",
        "position_qty": "0.01",
    }
    
    latencies = []
    
    async with get_session() as session:
        killswitch = KillSwitchService(session, None)
        agent_id = uuid4()
        
        for i in range(iterations):
            start = time.perf_counter()
            
            await killswitch.is_engaged(agent_id)
            
            decision = await opa_client.evaluate_order(
                agent_id=str(agent_id),
                agent_mode="paper",
                policy=sample_policy,
                order=sample_order,
                state=sample_state,
                approved=False,
            )
            
            end = time.perf_counter()
            latencies.append((end - start) * 1000)
            
            if (i + 1) % 100 == 0:
                print(f"  Completed {i + 1}/{iterations} iterations...")
    
    await opa_client.close()
    
    latencies.sort()
    
    p50 = latencies[int(len(latencies) * 0.50)]
    p90 = latencies[int(len(latencies) * 0.90)]
    p95 = latencies[int(len(latencies) * 0.95)]
    p99 = latencies[int(len(latencies) * 0.99)]
    
    print()
    print("=" * 50)
    print("Policy Check Benchmark Results")
    print("=" * 50)
    print()
    print(f"Iterations: {iterations}")
    print()
    print(f"Min:    {min(latencies):.2f} ms")
    print(f"Max:    {max(latencies):.2f} ms")
    print(f"Mean:   {statistics.mean(latencies):.2f} ms")
    print(f"StdDev: {statistics.stdev(latencies):.2f} ms")
    print()
    print("Percentiles:")
    print(f"  p50:  {p50:.2f} ms")
    print(f"  p90:  {p90:.2f} ms")
    print(f"  p95:  {p95:.2f} ms  <-- Target metric")
    print(f"  p99:  {p99:.2f} ms")
    print()
    
    if p95 < 10:
        print("Status: EXCELLENT (p95 < 10ms)")
    elif p95 < 50:
        print("Status: GOOD (p95 < 50ms)")
    elif p95 < 100:
        print("Status: ACCEPTABLE (p95 < 100ms)")
    else:
        print("Status: NEEDS OPTIMIZATION (p95 >= 100ms)")


def main():
    parser = argparse.ArgumentParser(description="Benchmark policy check overhead")
    parser.add_argument("--iterations", type=int, default=1000, help="Number of iterations")
    args = parser.parse_args()
    
    asyncio.run(run_benchmark(args.iterations))


if __name__ == "__main__":
    main()

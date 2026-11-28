"""OPA policy engine client."""

import hashlib
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import httpx

from gateway.logging import get_logger
from gateway.settings import get_settings

logger = get_logger(__name__)


@dataclass
class PolicyDecision:
    """Result of a policy evaluation."""

    result: str
    violations: list[dict[str, str]]
    input_hash: str
    latency_ms: int


class OPAClient:
    """Client for Open Policy Agent."""

    def __init__(
        self,
        base_url: str | None = None,
        timeout_ms: int | None = None,
    ) -> None:
        """
        Initialize the OPA client.

        Args:
            base_url: OPA server URL (defaults to settings)
            timeout_ms: Request timeout in milliseconds (defaults to settings)
        """
        settings = get_settings()
        self._base_url = (base_url or settings.opa_url).rstrip("/")
        self._timeout_ms = timeout_ms or settings.opa_timeout_ms
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout_ms / 1000,
        )

    async def close(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()

    async def health_check(self) -> bool:
        """Check if OPA is healthy."""
        try:
            response = await self._client.get("/health")
            return response.status_code == 200
        except httpx.RequestError:
            return False

    async def evaluate_order(
        self,
        agent_id: str,
        agent_mode: str,
        policy: dict[str, Any],
        order: dict[str, Any],
        state: dict[str, Any],
        approved: bool = False,
    ) -> PolicyDecision:
        """
        Evaluate an order against the agent's policy.

        Args:
            agent_id: Agent UUID
            agent_mode: Agent mode (paper/live)
            policy: Agent policy (from to_opa_policy())
            order: Order details
            state: Current agent state
            approved: Whether the order has been approved

        Returns:
            PolicyDecision with result and violations

        Raises:
            PolicyUnavailableError: If OPA is unreachable or returns invalid response
        """
        opa_input = {
            "now": datetime.now(timezone.utc).isoformat(),
            "agent": {
                "id": agent_id,
                "mode": agent_mode,
            },
            "approved": approved,
            "policy": policy,
            "order": self._serialize_order(order),
            "state": self._serialize_state(state),
        }

        input_json = json.dumps(opa_input, sort_keys=True, separators=(",", ":"))
        input_hash = hashlib.sha256(input_json.encode()).hexdigest()

        start = time.monotonic()
        try:
            response = await self._client.post(
                "/v1/data/gateway/order/decision",
                json={"input": opa_input},
            )
            latency_ms = int((time.monotonic() - start) * 1000)

            if response.status_code != 200:
                logger.error(
                    "opa_error",
                    status_code=response.status_code,
                    body=response.text[:500],
                )
                raise PolicyUnavailableError(f"OPA returned status {response.status_code}")

            data = response.json()

            if "result" not in data:
                logger.error("opa_invalid_response", response=data)
                raise PolicyUnavailableError("OPA returned invalid response (no result)")

            result = data["result"]
            if not isinstance(result, dict) or "result" not in result:
                logger.error("opa_invalid_decision", result=result)
                raise PolicyUnavailableError("OPA returned invalid decision structure")

            return PolicyDecision(
                result=result.get("result", "deny"),
                violations=result.get("violations", []),
                input_hash=input_hash,
                latency_ms=latency_ms,
            )

        except httpx.RequestError as e:
            latency_ms = int((time.monotonic() - start) * 1000)
            logger.error("opa_request_error", error=str(e), latency_ms=latency_ms)
            raise PolicyUnavailableError(f"OPA request failed: {e}") from e

    def _serialize_order(self, order: dict[str, Any]) -> dict[str, Any]:
        """Serialize order values to strings for OPA."""
        return {
            "symbol": str(order.get("symbol", "")),
            "side": str(order.get("side", "")),
            "type": str(order.get("type", "")),
            "amount": str(order.get("amount", "0")),
            "price": str(order.get("price", "0")) if order.get("price") else None,
            "notional_usd": str(order.get("notional_usd", "0")),
            "mid_price": str(order.get("mid_price", "0")) if order.get("mid_price") else None,
        }

    def _serialize_state(self, state: dict[str, Any]) -> dict[str, Any]:
        """Serialize state values to strings for OPA."""

        def to_str(v: Any) -> str:
            if isinstance(v, Decimal):
                return str(v)
            return str(v) if v is not None else "0"

        return {
            "daily_notional_usd": to_str(state.get("daily_notional_usd", 0)),
            "daily_realized_pnl_usd": to_str(state.get("daily_realized_pnl_usd", 0)),
            "open_orders": state.get("open_orders", 0),
            "orders_last_minute": state.get("orders_last_minute", 0),
            "position_notional_usd": to_str(state.get("position_notional_usd", 0)),
            "allocation_used_usd": to_str(state.get("allocation_used_usd", 0)),
            "position_qty": to_str(state.get("position_qty", 0)),
        }


class PolicyUnavailableError(Exception):
    """Raised when the policy engine is unavailable or returns invalid data."""

    pass


_client: OPAClient | None = None


async def get_opa_client() -> OPAClient:
    """Get the shared OPA client instance."""
    global _client
    if _client is None:
        _client = OPAClient()
    return _client


async def close_opa_client() -> None:
    """Close the shared OPA client."""
    global _client
    if _client is not None:
        await _client.close()
        _client = None

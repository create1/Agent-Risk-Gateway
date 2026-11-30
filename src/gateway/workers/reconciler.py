"""Reconciler worker for order status updates."""

import asyncio
from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.audit.writer import write_audit_entry
from gateway.db.models import (
    ActorType,
    Agent,
    AgentMode,
    Fill,
    Order,
    OrderStatus,
    OrderType,
    Position,
    enum_value,
)
from gateway.db.session import get_session
from gateway.exchanges.paper import PaperEngine
from gateway.logging import get_logger
from gateway.services.killswitch import KillSwitchService
from gateway.settings import get_settings

logger = get_logger(__name__)


class Reconciler:
    """
    Background worker that reconciles orders with exchange state.

    For paper mode: checks limit orders against market prices.
    For live mode: fetches order status from exchange.
    """

    def __init__(self) -> None:
        """Initialize the reconciler."""
        self._settings = get_settings()
        self._running = False
        self._paper_engines: dict[str, PaperEngine] = {}

    async def start(self) -> None:
        """Start the reconciler loop."""
        self._running = True
        logger.info("reconciler_started")

        while self._running:
            try:
                await self._reconcile_cycle()
            except Exception:
                logger.exception("reconciler_error")

            await asyncio.sleep(float(self._settings.reconciler_interval_seconds))

    async def stop(self) -> None:
        """Stop the reconciler."""
        self._running = False
        for engine in self._paper_engines.values():
            await engine.close()
        self._paper_engines.clear()
        logger.info("reconciler_stopped")

    async def _reconcile_cycle(self) -> None:
        """Run one reconciliation cycle."""
        async with get_session() as session:
            open_orders = await self._get_open_orders(session)

            by_agent: dict[UUID, list[Order]] = {}
            for order in open_orders:
                by_agent.setdefault(order.agent_id, []).append(order)

            for agent_id, orders in by_agent.items():
                agent = await self._get_agent(session, agent_id)
                if agent is None:
                    continue

                mode = agent.mode.value if hasattr(agent.mode, "value") else agent.mode

                if mode == "paper":
                    await self._reconcile_paper_orders(session, agent, orders)

            await session.commit()

    async def _get_open_orders(self, session: AsyncSession) -> list[Order]:
        """Get all open orders."""
        result = await session.execute(
            select(Order).where(
                Order.status.in_(
                    [
                        OrderStatus.SUBMITTED.value,
                        OrderStatus.OPEN.value,
                        OrderStatus.PARTIALLY_FILLED.value,
                    ]
                )
            )
        )
        return list(result.scalars().all())

    async def _get_agent(self, session: AsyncSession, agent_id: UUID) -> Agent | None:
        """Get agent by ID."""
        result = await session.execute(select(Agent).where(Agent.id == agent_id))
        return result.scalar_one_or_none()

    async def _reconcile_paper_orders(
        self,
        session: AsyncSession,
        agent: Agent,
        orders: list[Order],
    ) -> None:
        """Reconcile paper trading orders."""
        agent_key = str(agent.id)
        if agent_key not in self._paper_engines:
            self._paper_engines[agent_key] = PaperEngine("kraken", agent_key)

        engine = self._paper_engines[agent_key]

        for order in orders:
            if enum_value(order.type) != OrderType.LIMIT:
                continue

            if order.exchange_order_id is None:
                continue

            try:
                filled_ids = await engine.check_and_fill_limit_orders()

                if order.exchange_order_id in filled_ids:
                    order_status = await engine.fetch_order(order.exchange_order_id)

                    if order_status.status == "closed":
                        order.status = OrderStatus.FILLED
                        order.filled_amount = order_status.filled_amount
                        order.avg_fill_price = order_status.avg_fill_price
                        order.fee_usd = order_status.fee

                        for trade in order_status.trades:
                            fill = Fill(
                                order_id=order.id,
                                amount=trade.amount,
                                price=trade.price,
                                fee=trade.fee,
                                fee_currency=trade.fee_currency,
                                ts=trade.timestamp,
                                exchange_trade_id=trade.trade_id,
                            )
                            session.add(fill)

                        await self._update_position(session, agent, order)

                        await write_audit_entry(
                            session,
                            ActorType.SYSTEM,
                            "reconciler",
                            "order_update",
                            {
                                "order_id": str(order.id),
                                "status": "filled",
                                "filled_amount": str(order.filled_amount),
                                "avg_fill_price": str(order.avg_fill_price),
                            },
                        )

            except Exception as e:
                logger.warning(
                    "reconcile_order_error",
                    order_id=str(order.id),
                    error=str(e),
                )

    async def _update_position(
        self,
        session: AsyncSession,
        agent: Agent,
        order: Order,
    ) -> None:
        """Update position after a fill."""
        today = date.today()
        mode = agent.mode.value if hasattr(agent.mode, "value") else agent.mode

        result = await session.execute(
            select(Position).where(
                Position.agent_id == agent.id,
                Position.mode == mode,
                Position.symbol == order.symbol,
                Position.day == today,
            )
        )
        position = result.scalar_one_or_none()

        filled = order.filled_amount
        fill_price = order.avg_fill_price or Decimal("0")
        side = order.side.value if hasattr(order.side, "value") else order.side

        if position is None:
            position = Position(
                agent_id=agent.id,
                mode=AgentMode(mode),
                symbol=order.symbol,
                qty=Decimal("0"),
                avg_cost=Decimal("0"),
                realized_pnl_usd_today=Decimal("0"),
                realized_pnl_usd_total=Decimal("0"),
                day=today,
            )
            session.add(position)

        if side == "buy":
            old_qty = position.qty
            old_cost = position.avg_cost
            new_qty = old_qty + filled
            if new_qty > 0:
                position.avg_cost = (old_qty * old_cost + filled * fill_price) / new_qty
            position.qty = new_qty

        else:
            if position.qty > 0 and position.avg_cost > 0:
                realized_pnl = (fill_price - position.avg_cost) * min(filled, position.qty)
                position.realized_pnl_usd_today += realized_pnl
                position.realized_pnl_usd_total += realized_pnl

                await self._check_loss_cap(session, agent, position.realized_pnl_usd_today)

            position.qty = max(Decimal("0"), position.qty - filled)

    async def _check_loss_cap(
        self,
        session: AsyncSession,
        agent: Agent,
        daily_pnl: Decimal,
    ) -> None:
        """Check if daily loss cap is breached and auto-kill if so."""
        from gateway.db.models import AgentPolicy
        from gateway.services.policy_loader import load_policy_from_dict

        result = await session.execute(
            select(AgentPolicy)
            .where(AgentPolicy.agent_id == agent.id)
            .where(AgentPolicy.version == agent.policy_version)
        )
        policy_record = result.scalar_one_or_none()

        if policy_record is None:
            return

        policy = load_policy_from_dict(policy_record.policy_json)
        loss_cap = policy.rules.daily_realized_loss_cap_usd

        if loss_cap > 0 and daily_pnl <= -loss_cap:
            ks = KillSwitchService(session, None)
            await ks.engage(
                agent.id,
                f"Daily loss cap breached: {daily_pnl}",
                "system",
            )
            logger.warning(
                "loss_cap_auto_kill",
                agent_id=str(agent.id),
                daily_pnl=str(daily_pnl),
                cap=str(loss_cap),
            )


async def run_reconciler() -> None:
    """Run the reconciler as a standalone process."""
    reconciler = Reconciler()
    try:
        await reconciler.start()
    except asyncio.CancelledError:
        await reconciler.stop()

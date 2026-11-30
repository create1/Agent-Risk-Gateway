"""Agent promotion service (paper -> live)."""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.audit.writer import write_audit_entry
from gateway.db.models import (
    ActorType,
    Agent,
    AgentMode,
    AgentPolicy,
    ExchangeAccount,
    Order,
    OrderStatus,
    Position,
)
from gateway.logging import get_logger
from gateway.services.free_tier import FREE_TIER_ACTOR

logger = get_logger(__name__)


@dataclass
class PromotionCriteria:
    """Promotion criteria status for an agent."""

    agent_id: UUID
    agent_name: str
    current_mode: str

    min_paper_days: int
    actual_paper_days: int
    paper_days_met: bool

    min_paper_trades: int
    actual_paper_trades: int
    paper_trades_met: bool

    max_paper_drawdown_pct: Decimal
    actual_drawdown_pct: Decimal
    drawdown_met: bool

    exchange_account_valid: bool
    exchange_account_name: str | None

    all_criteria_met: bool


class PromotionError(Exception):
    """Base class for promotion errors."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class PromotionService:
    """Service for agent paper -> live promotion."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_promotion_criteria(self, agent_id: UUID) -> PromotionCriteria | None:
        """Get promotion criteria status for an agent."""
        result = await self._session.execute(
            select(Agent, AgentPolicy)
            .join(
                AgentPolicy,
                and_(
                    AgentPolicy.agent_id == Agent.id,
                    AgentPolicy.version == Agent.policy_version,
                ),
            )
            .where(Agent.id == agent_id)
        )
        row = result.one_or_none()

        if row is None:
            return None

        agent, policy = row
        policy_json = policy.policy_json
        promotion_config = policy_json.get("promotion", {})

        min_paper_days = int(promotion_config.get("min_paper_days", 7))
        min_paper_trades = int(promotion_config.get("min_paper_trades", 20))
        max_drawdown_pct = Decimal(str(promotion_config.get("max_paper_drawdown_pct", "10")))

        actual_days = await self._calculate_paper_days(agent_id)
        actual_trades = await self._calculate_paper_trades(agent_id)
        actual_drawdown = await self._calculate_drawdown(agent_id)

        exchange_account_name = policy_json.get("exchange_account")
        exchange_account_valid = False

        if exchange_account_name:
            account_result = await self._session.execute(
                select(ExchangeAccount).where(ExchangeAccount.name == exchange_account_name)
            )
            account = account_result.scalar_one_or_none()
            if account and account.withdrawals_disabled_attested:
                exchange_account_valid = True

        paper_days_met = actual_days >= min_paper_days
        paper_trades_met = actual_trades >= min_paper_trades
        drawdown_met = actual_drawdown <= max_drawdown_pct

        current_mode = agent.mode.value if hasattr(agent.mode, "value") else agent.mode

        return PromotionCriteria(
            agent_id=agent.id,
            agent_name=agent.name,
            current_mode=current_mode,
            min_paper_days=min_paper_days,
            actual_paper_days=actual_days,
            paper_days_met=paper_days_met,
            min_paper_trades=min_paper_trades,
            actual_paper_trades=actual_trades,
            paper_trades_met=paper_trades_met,
            max_paper_drawdown_pct=max_drawdown_pct,
            actual_drawdown_pct=actual_drawdown,
            drawdown_met=drawdown_met,
            exchange_account_valid=exchange_account_valid,
            exchange_account_name=exchange_account_name,
            all_criteria_met=(
                paper_days_met and paper_trades_met and drawdown_met and exchange_account_valid
            ),
        )

    async def promote_to_live(
        self,
        agent_id: UUID,
        promoted_by: str,
    ) -> bool:
        """
        Promote an agent from paper to live mode.

        Returns True if promoted, False if already live.
        Raises PromotionError if criteria are not met.
        Free-tier agents stay in paper mode.
        """
        policy_result = await self._session.execute(
            select(AgentPolicy)
            .join(Agent, AgentPolicy.agent_id == Agent.id)
            .where(Agent.id == agent_id)
            .where(AgentPolicy.version == Agent.policy_version)
        )
        active_policy = policy_result.scalar_one_or_none()
        if active_policy is not None and active_policy.created_by == FREE_TIER_ACTOR:
            raise PromotionError("PAPER_ONLY", "Free-tier agents stay in paper mode")

        criteria = await self.get_promotion_criteria(agent_id)

        if criteria is None:
            raise PromotionError("NOT_FOUND", f"Agent not found: {agent_id}")

        if criteria.current_mode == "live":
            return False

        if not criteria.all_criteria_met:
            reasons = []
            if not criteria.paper_days_met:
                reasons.append(
                    f"Paper days: {criteria.actual_paper_days}/{criteria.min_paper_days}"
                )
            if not criteria.paper_trades_met:
                reasons.append(
                    f"Paper trades: {criteria.actual_paper_trades}/{criteria.min_paper_trades}"
                )
            if not criteria.drawdown_met:
                reasons.append(
                    f"Drawdown: {criteria.actual_drawdown_pct}% > {criteria.max_paper_drawdown_pct}%"
                )
            if not criteria.exchange_account_valid:
                reasons.append(f"Exchange account not valid: {criteria.exchange_account_name}")

            raise PromotionError(
                "CRITERIA_NOT_MET", f"Promotion criteria not met: {'; '.join(reasons)}"
            )

        await self._session.execute(
            update(Agent).where(Agent.id == agent_id).values(mode=AgentMode.LIVE)
        )
        await self._session.flush()

        await write_audit_entry(
            self._session,
            ActorType.ADMIN,
            promoted_by,
            "mode_promoted",
            {
                "agent_id": str(agent_id),
                "agent_name": criteria.agent_name,
                "from_mode": "paper",
                "to_mode": "live",
            },
        )

        logger.info(
            "agent_promoted",
            agent_id=str(agent_id),
            agent_name=criteria.agent_name,
            promoted_by=promoted_by,
        )

        return True

    async def demote_to_paper(
        self,
        agent_id: UUID,
        demoted_by: str,
    ) -> bool:
        """
        Demote an agent from live to paper mode.

        Returns True if demoted, False if already paper.
        """
        result = await self._session.execute(select(Agent).where(Agent.id == agent_id))
        agent = result.scalar_one_or_none()

        if agent is None:
            raise PromotionError("NOT_FOUND", f"Agent not found: {agent_id}")

        current_mode = agent.mode.value if hasattr(agent.mode, "value") else agent.mode
        if current_mode == "paper":
            return False

        await self._session.execute(
            update(Agent).where(Agent.id == agent_id).values(mode=AgentMode.PAPER)
        )
        await self._session.flush()

        await write_audit_entry(
            self._session,
            ActorType.ADMIN,
            demoted_by,
            "mode_promoted",
            {
                "agent_id": str(agent_id),
                "agent_name": agent.name,
                "from_mode": "live",
                "to_mode": "paper",
            },
        )

        logger.info(
            "agent_demoted",
            agent_id=str(agent_id),
            agent_name=agent.name,
            demoted_by=demoted_by,
        )

        return True

    async def _calculate_paper_days(self, agent_id: UUID) -> int:
        """Calculate the number of days with paper trading activity."""
        result = await self._session.execute(
            select(func.count(func.distinct(func.date(Order.created_at))))
            .where(Order.agent_id == agent_id)
            .where(Order.mode == AgentMode.PAPER)
            .where(
                Order.status.in_(
                    [
                        OrderStatus.FILLED,
                        OrderStatus.PARTIALLY_FILLED,
                        OrderStatus.OPEN,
                        OrderStatus.SUBMITTED,
                    ]
                )
            )
        )
        count = result.scalar()
        return count or 0

    async def _calculate_paper_trades(self, agent_id: UUID) -> int:
        """Calculate the number of filled paper trades."""
        result = await self._session.execute(
            select(func.count())
            .select_from(Order)
            .where(Order.agent_id == agent_id)
            .where(Order.mode == AgentMode.PAPER)
            .where(
                Order.status.in_(
                    [
                        OrderStatus.FILLED,
                        OrderStatus.PARTIALLY_FILLED,
                    ]
                )
            )
        )
        count = result.scalar()
        return count or 0

    async def _calculate_drawdown(self, agent_id: UUID) -> Decimal:
        """
        Calculate the maximum drawdown percentage.

        For simplicity, we calculate as: max daily loss / initial allocation * 100
        """
        result = await self._session.execute(
            select(AgentPolicy.policy_json)
            .join(
                Agent,
                and_(
                    AgentPolicy.agent_id == Agent.id,
                    AgentPolicy.version == Agent.policy_version,
                ),
            )
            .where(Agent.id == agent_id)
        )
        policy_json = result.scalar_one_or_none()

        if policy_json is None:
            return Decimal("0")

        allocation = Decimal(str(policy_json.get("allocation_usd", "1")))
        if allocation == 0:
            return Decimal("0")

        result = await self._session.execute(
            select(func.min(Position.realized_pnl_usd_today))
            .where(Position.agent_id == agent_id)
            .where(Position.mode == AgentMode.PAPER)
        )
        min_daily_pnl = result.scalar()

        if min_daily_pnl is None or min_daily_pnl >= 0:
            return Decimal("0")

        drawdown_pct = (abs(min_daily_pnl) / allocation) * 100
        return drawdown_pct.quantize(Decimal("0.01"))

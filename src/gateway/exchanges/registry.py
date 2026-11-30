"""Exchange adapter registry."""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.db.models import Agent, AgentMode, AgentPolicy, ExchangeAccount
from gateway.exchanges.adapter import ExchangeAdapter
from gateway.exchanges.live import LiveAdapter
from gateway.exchanges.paper import PaperEngine
from gateway.logging import get_logger
from gateway.secrets import SecretsError, get_secrets_provider
from gateway.services.policy_loader import load_policy_from_dict
from gateway.settings import get_settings

logger = get_logger(__name__)


class RegistryError(Exception):
    """Registry error."""

    pass


class StartupCheckError(RegistryError):
    """Startup check failed."""

    pass


class ExchangeRegistry:
    """
    Registry for exchange adapters.

    Manages adapter instances per agent/account.
    """

    def __init__(self) -> None:
        """Initialize registry."""
        self._adapters: dict[str, ExchangeAdapter] = {}
        self._settings = get_settings()

    async def get_adapter(
        self,
        session: AsyncSession,
        agent: Agent,
    ) -> ExchangeAdapter:
        """
        Get or create adapter for an agent.

        Args:
            session: Database session
            agent: Agent to get adapter for

        Returns:
            ExchangeAdapter instance
        """
        mode = agent.mode.value if hasattr(agent.mode, "value") else str(agent.mode)
        agent_key = str(agent.id)

        if agent_key in self._adapters:
            return self._adapters[agent_key]

        policy_record = await self._get_agent_policy(session, agent)
        if policy_record is None:
            raise RegistryError(f"No policy for agent {agent.name}")

        policy = load_policy_from_dict(policy_record.policy_json)

        account = await self._get_exchange_account(session, policy.exchange_account)
        if account is None:
            raise RegistryError(f"Exchange account not found: {policy.exchange_account}")

        if mode == "paper":
            adapter = await self._create_paper_adapter(agent, policy)
        else:
            adapter = await self._create_live_adapter(agent, account)

        self._adapters[agent_key] = adapter
        return adapter

    async def _get_agent_policy(
        self,
        session: AsyncSession,
        agent: Agent,
    ) -> AgentPolicy | None:
        """Get active policy for agent."""
        result = await session.execute(
            select(AgentPolicy)
            .where(AgentPolicy.agent_id == agent.id)
            .where(AgentPolicy.version == agent.policy_version)
        )
        return result.scalar_one_or_none()

    async def _get_exchange_account(
        self,
        session: AsyncSession,
        account_name: str,
    ) -> ExchangeAccount | None:
        """Get exchange account by name."""
        result = await session.execute(
            select(ExchangeAccount).where(ExchangeAccount.name == account_name)
        )
        return result.scalar_one_or_none()

    async def _create_paper_adapter(
        self,
        agent: Agent,
        policy: "AgentPolicy",
    ) -> PaperEngine:
        """Create paper trading adapter."""
        initial_balances = {"USD": policy.allocation_usd}

        return PaperEngine(
            exchange_id="kraken",
            agent_id=str(agent.id),
            initial_balances=initial_balances,
        )

    async def _create_live_adapter(
        self,
        agent: Agent,
        account: ExchangeAccount,
    ) -> LiveAdapter:
        """Create live trading adapter with startup checks."""
        await self._run_startup_checks(account)

        provider = get_secrets_provider()
        try:
            credentials = await provider.get_exchange_credentials(account.secret_ref)
        finally:
            await provider.close()

        adapter = LiveAdapter(
            exchange_id=account.exchange_id,
            credentials=credentials,
            sandbox=account.sandbox,
        )

        permissions = await adapter.check_key_permissions()
        if permissions.get("withdraw"):
            await adapter.close()
            raise StartupCheckError(
                f"API key for {account.name} has withdraw permission enabled. "
                "Create a trade-only key with withdrawals disabled."
            )

        return adapter

    async def _run_startup_checks(self, account: ExchangeAccount) -> None:
        """Run startup checks for live account."""
        if not account.withdrawals_disabled_attested:
            raise StartupCheckError(
                f"Account {account.name} has not attested withdrawals_disabled. "
                "Set withdrawals_disabled_attested: true after confirming the API key "
                "was created with withdrawal permissions disabled at the exchange."
            )

        settings = self._settings

        if settings.secrets_provider.value == "file" and not settings.allow_file_secrets_live:
            raise StartupCheckError(
                "File secrets provider not allowed for live trading. "
                "Use OpenBao or set ALLOW_FILE_SECRETS_LIVE=true (not recommended)."
            )

    async def close_all(self) -> None:
        """Close all adapters."""
        for adapter in self._adapters.values():
            try:
                await adapter.close()
            except Exception:
                logger.exception("adapter_close_error")
        self._adapters.clear()

    async def close_adapter(self, agent_id: str) -> None:
        """Close adapter for specific agent."""
        if agent_id in self._adapters:
            await self._adapters[agent_id].close()
            del self._adapters[agent_id]


_registry: ExchangeRegistry | None = None


def get_registry() -> ExchangeRegistry:
    """Get the global exchange registry."""
    global _registry
    if _registry is None:
        _registry = ExchangeRegistry()
    return _registry

"""Gateway startup checks."""

import sys
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.audit.writer import write_audit_entry
from gateway.db.models import ActorType, ExchangeAccount
from gateway.exchanges.live import LiveAdapter
from gateway.logging import get_logger
from gateway.secrets import SecretsError, get_secrets_provider
from gateway.settings import get_settings

logger = get_logger(__name__)


@dataclass
class StartupCheckResult:
    """Result of a startup check."""

    name: str
    passed: bool
    message: str


class StartupChecks:
    """
    Runs startup checks before gateway begins serving requests.

    Checks:
    - Gateway binds to 127.0.0.1 by default
    - MCP SDK version >= 1.23.0
    - For each live exchange account:
      - withdrawals_disabled_attested is true
      - API key does not have withdraw permission (where API supports checking)
    """

    def __init__(self, session: AsyncSession) -> None:
        """Initialize startup checks."""
        self._session = session
        self._settings = get_settings()

    async def run_all(self) -> list[StartupCheckResult]:
        """
        Run all startup checks.

        Returns:
            List of check results
        """
        results: list[StartupCheckResult] = []

        results.append(await self._check_bind_address())
        results.append(await self._check_mcp_version())
        results.extend(await self._check_live_accounts())

        for result in results:
            await write_audit_entry(
                self._session,
                ActorType.SYSTEM,
                "gateway",
                "startup_check",
                {
                    "check": result.name,
                    "passed": result.passed,
                    "message": result.message,
                },
            )

            if result.passed:
                logger.info(
                    "startup_check_passed",
                    check=result.name,
                    message=result.message,
                )
            else:
                logger.error(
                    "startup_check_failed",
                    check=result.name,
                    message=result.message,
                )

        return results

    async def _check_bind_address(self) -> StartupCheckResult:
        """Check that gateway binds to localhost by default."""
        host = self._settings.host
        allow_remote = self._settings.allow_remote

        if host == "127.0.0.1" or host == "localhost":
            return StartupCheckResult(
                name="bind_address",
                passed=True,
                message=f"Gateway binds to {host}",
            )

        if allow_remote:
            return StartupCheckResult(
                name="bind_address",
                passed=True,
                message=f"Gateway binds to {host} with ALLOW_REMOTE=true",
            )

        return StartupCheckResult(
            name="bind_address",
            passed=False,
            message=f"Gateway must bind to 127.0.0.1 unless ALLOW_REMOTE=true (got {host})",
        )

    async def _check_mcp_version(self) -> StartupCheckResult:
        """Check MCP SDK version >= 1.23.0."""
        try:
            import mcp

            version = getattr(mcp, "__version__", "0.0.0")
            parts = version.split(".")
            major = int(parts[0]) if len(parts) > 0 else 0
            minor = int(parts[1]) if len(parts) > 1 else 0

            if major > 1 or (major == 1 and minor >= 23):
                return StartupCheckResult(
                    name="mcp_version",
                    passed=True,
                    message=f"MCP SDK version {version} >= 1.23.0",
                )
            else:
                return StartupCheckResult(
                    name="mcp_version",
                    passed=False,
                    message=f"MCP SDK version {version} < 1.23.0 (DNS rebinding protection required)",
                )

        except ImportError:
            return StartupCheckResult(
                name="mcp_version",
                passed=False,
                message="MCP SDK not installed",
            )

    async def _check_live_accounts(self) -> list[StartupCheckResult]:
        """Check all live exchange accounts."""
        results: list[StartupCheckResult] = []

        result = await self._session.execute(select(ExchangeAccount))
        accounts = list(result.scalars().all())

        for account in accounts:
            results.append(await self._check_account_attestation(account))

            permission_result = await self._check_account_permissions(account)
            if permission_result:
                results.append(permission_result)

        return results

    async def _check_account_attestation(
        self,
        account: ExchangeAccount,
    ) -> StartupCheckResult:
        """Check that account has withdrawals_disabled_attested."""
        if account.withdrawals_disabled_attested:
            return StartupCheckResult(
                name=f"attestation:{account.name}",
                passed=True,
                message=f"Account {account.name} has withdrawals_disabled_attested=true",
            )

        return StartupCheckResult(
            name=f"attestation:{account.name}",
            passed=False,
            message=f"Account {account.name} requires withdrawals_disabled_attested=true",
        )

    async def _check_account_permissions(
        self,
        account: ExchangeAccount,
    ) -> StartupCheckResult | None:
        """Check API key permissions where supported."""
        if account.sandbox:
            return None

        try:
            provider = get_secrets_provider()
            credentials = await provider.get_exchange_credentials(account.secret_ref)
            await provider.close()

            adapter = LiveAdapter(
                exchange_id=account.exchange_id,
                credentials=credentials,
                sandbox=False,
            )

            permissions = await adapter.check_key_permissions()
            await adapter.close()

            if permissions.get("withdraw"):
                return StartupCheckResult(
                    name=f"permissions:{account.name}",
                    passed=False,
                    message=f"API key for {account.name} has withdraw permission enabled",
                )

            return StartupCheckResult(
                name=f"permissions:{account.name}",
                passed=True,
                message=f"API key for {account.name} does not have withdraw permission",
            )

        except SecretsError:
            return None
        except Exception as e:
            logger.warning(
                "permission_check_failed",
                account=account.name,
                error=str(e),
            )
            return None


async def run_startup_checks(session: AsyncSession) -> bool:
    """
    Run all startup checks and return whether they passed.

    Args:
        session: Database session

    Returns:
        True if all checks passed
    """
    checker = StartupChecks(session)
    results = await checker.run_all()

    failed = [r for r in results if not r.passed]
    if failed:
        for r in failed:
            logger.error("startup_check_failed", check=r.name, message=r.message)
        return False

    return True

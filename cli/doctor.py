"""Gateway diagnostics (gw doctor command)."""

import asyncio
import os
import sys
from dataclasses import dataclass, field
from importlib.metadata import version as pkg_version
from typing import NamedTuple

import click


class CheckResult(NamedTuple):
    """Result of a single diagnostic check."""

    name: str
    passed: bool
    message: str
    details: str | None = None


@dataclass
class DiagnosticReport:
    """Aggregated diagnostic report."""

    checks: list[CheckResult] = field(default_factory=list)

    def add(self, check: CheckResult) -> None:
        """Add a check result."""
        self.checks.append(check)

    @property
    def passed_count(self) -> int:
        """Number of passed checks."""
        return sum(1 for c in self.checks if c.passed)

    @property
    def failed_count(self) -> int:
        """Number of failed checks."""
        return sum(1 for c in self.checks if not c.passed)

    @property
    def all_passed(self) -> bool:
        """True if all checks passed."""
        return self.failed_count == 0


def print_check(result: CheckResult) -> None:
    """Print a check result with colors."""
    if result.passed:
        icon = click.style("✓", fg="green")
        status = click.style("OK", fg="green")
    else:
        icon = click.style("✗", fg="red")
        status = click.style("FAILED", fg="red")

    click.echo(f"{icon} {result.name}: {status}")
    click.echo(f"  {result.message}")
    if result.details:
        for line in result.details.split("\n"):
            click.echo(f"    {line}")


async def check_python_version() -> CheckResult:
    """Check Python version meets minimum requirements."""
    major = sys.version_info.major
    minor = sys.version_info.minor
    version = f"{major}.{minor}.{sys.version_info.micro}"

    if major >= 3 and minor >= 12:
        return CheckResult(
            name="Python version",
            passed=True,
            message=f"Python {version}",
        )
    return CheckResult(
        name="Python version",
        passed=False,
        message=f"Python {version} (3.12+ required)",
    )


async def check_mcp_version() -> CheckResult:
    """Check MCP SDK version for security patches."""
    try:
        mcp_ver = pkg_version("mcp")
        major, minor, *rest = mcp_ver.split(".")

        if int(major) >= 1 and int(minor) >= 23:
            return CheckResult(
                name="MCP SDK version",
                passed=True,
                message=f"mcp {mcp_ver} (DNS rebinding protection available)",
            )
        return CheckResult(
            name="MCP SDK version",
            passed=False,
            message=f"mcp {mcp_ver} (1.23.0+ required for security)",
            details="Upgrade with: pip install 'mcp>=1.23.0'",
        )
    except Exception as e:
        return CheckResult(
            name="MCP SDK version",
            passed=False,
            message=f"Could not check MCP version: {e}",
        )


async def check_database_connection() -> CheckResult:
    """Check PostgreSQL database connectivity."""
    try:
        from sqlalchemy import text

        from gateway.db.session import get_engine

        engine = get_engine()
        async with engine.connect() as conn:
            result = await conn.execute(text("SELECT version()"))
            version = result.scalar()

            return CheckResult(
                name="PostgreSQL",
                passed=True,
                message="Connected",
                details=f"Server: {version[:60]}..." if version and len(version) > 60 else version,
            )
    except Exception as e:
        return CheckResult(
            name="PostgreSQL",
            passed=False,
            message=f"Connection failed: {e}",
            details="Check DATABASE_URL environment variable",
        )


async def check_redis_connection() -> CheckResult:
    """Check Redis connectivity."""
    try:
        import redis.asyncio as redis

        from gateway.settings import get_settings

        settings = get_settings()
        client = redis.from_url(settings.redis_url)

        pong = await client.ping()
        info = await client.info("server")
        redis_version = info.get("redis_version", "unknown")
        await client.aclose()

        if pong:
            return CheckResult(
                name="Redis",
                passed=True,
                message="Connected",
                details=f"Server version: {redis_version}",
            )
        return CheckResult(
            name="Redis",
            passed=False,
            message="Ping failed",
        )
    except Exception as e:
        return CheckResult(
            name="Redis",
            passed=False,
            message=f"Connection failed: {e}",
            details="Check REDIS_URL environment variable",
        )


async def check_opa_connection() -> CheckResult:
    """Check OPA policy engine connectivity."""
    try:
        import httpx

        from gateway.settings import get_settings

        settings = get_settings()

        async with httpx.AsyncClient() as client:
            response = await client.get(f"{settings.opa_url}/health", timeout=5.0)

            if response.status_code == 200:
                # Check that our policy is loaded
                policy_response = await client.get(
                    f"{settings.opa_url}/v1/policies",
                    timeout=5.0,
                )
                policy_count = 0
                if policy_response.status_code == 200:
                    policies = policy_response.json().get("result", [])
                    policy_count = len(policies)

                return CheckResult(
                    name="OPA Policy Engine",
                    passed=True,
                    message="Healthy",
                    details=f"Policies loaded: {policy_count}",
                )
            return CheckResult(
                name="OPA Policy Engine",
                passed=False,
                message=f"Health check failed (HTTP {response.status_code})",
            )
    except Exception as e:
        return CheckResult(
            name="OPA Policy Engine",
            passed=False,
            message=f"Connection failed: {e}",
            details="Check OPA_URL environment variable",
        )


async def check_audit_log_integrity() -> CheckResult:
    """Check audit log hash chain integrity."""
    try:
        from gateway.audit.verifier import verify_audit_chain
        from gateway.db.session import get_session

        async with get_session() as session:
            result = await verify_audit_chain(session)

        if result.valid:
            return CheckResult(
                name="Audit log integrity",
                passed=True,
                message=f"Chain verified ({result.verified_entries} entries)",
            )
        return CheckResult(
            name="Audit log integrity",
            passed=False,
            message=f"Chain broken at seq {result.first_broken_seq}",
            details=result.error_message,
        )
    except Exception as e:
        return CheckResult(
            name="Audit log integrity",
            passed=False,
            message=f"Could not verify: {e}",
        )


async def check_secrets_provider() -> CheckResult:
    """Check secrets provider configuration."""
    try:
        from gateway.settings import SecretsProvider, get_settings

        settings = get_settings()

        if settings.secrets_provider == SecretsProvider.OPENBAO:
            # Check OpenBao connection
            import httpx

            openbao_error: str | None = None
            async with httpx.AsyncClient() as client:
                try:
                    response = await client.get(
                        f"{settings.openbao_addr}/v1/sys/health",
                        timeout=5.0,
                    )
                    if response.status_code in (200, 429, 472, 473, 501, 503):
                        health = response.json()
                        if health.get("sealed", True):
                            return CheckResult(
                                name="Secrets provider",
                                passed=False,
                                message="OpenBao is sealed",
                                details="Run 'bao operator unseal' to unseal",
                            )
                        return CheckResult(
                            name="Secrets provider",
                            passed=True,
                            message="OpenBao connected and unsealed",
                        )
                    openbao_error = f"unexpected status {response.status_code}"
                except Exception as e:
                    openbao_error = str(e)

            return CheckResult(
                name="Secrets provider",
                passed=False,
                message=f"Cannot connect to OpenBao: {openbao_error}",
                details=f"Check OPENBAO_ADDR: {settings.openbao_addr}",
            )

        # File provider
        if settings.secrets_file_key:
            secrets_path = settings.secrets_file_path
            if os.path.exists(secrets_path):
                return CheckResult(
                    name="Secrets provider",
                    passed=True,
                    message=f"File provider ({secrets_path})",
                    details="Note: OpenBao recommended for production",
                )
            return CheckResult(
                name="Secrets provider",
                passed=True,
                message="File provider (no secrets file yet)",
                details="Secrets will be created when you add an exchange account",
            )

        return CheckResult(
            name="Secrets provider",
            passed=False,
            message="File provider missing encryption key",
            details="Set SECRETS_FILE_KEY environment variable",
        )
    except Exception as e:
        return CheckResult(
            name="Secrets provider",
            passed=False,
            message=f"Could not check: {e}",
        )


async def check_kill_switch_state() -> CheckResult:
    """Check kill switch state."""
    try:
        from sqlalchemy import select

        from gateway.db.models import KillSwitch, KillSwitchScope
        from gateway.db.session import get_session

        async with get_session() as session:
            result = await session.execute(
                select(KillSwitch).where(KillSwitch.scope == KillSwitchScope.GLOBAL)
            )
            global_ks = result.scalar_one_or_none()

            if global_ks is None:
                return CheckResult(
                    name="Kill switch",
                    passed=True,
                    message="Not initialized (will be created on first use)",
                )

            if global_ks.engaged:
                return CheckResult(
                    name="Kill switch",
                    passed=True,
                    message=click.style("GLOBAL ENGAGED", fg="red", bold=True),
                    details=f"Reason: {global_ks.reason or 'Not specified'}",
                )
            return CheckResult(
                name="Kill switch",
                passed=True,
                message="Ready (not engaged)",
            )
    except Exception as e:
        return CheckResult(
            name="Kill switch",
            passed=False,
            message=f"Could not check: {e}",
        )


async def check_agent_count() -> CheckResult:
    """Check number of configured agents."""
    try:
        from sqlalchemy import func, select

        from gateway.db.models import Agent, AgentMode
        from gateway.db.session import get_session

        async with get_session() as session:
            result = await session.execute(select(func.count(Agent.id)))
            total = result.scalar() or 0

            if total == 0:
                return CheckResult(
                    name="Agents",
                    passed=True,
                    message="No agents configured",
                    details="Create one with: gw agent create <name>",
                )

            # Count by mode
            paper_result = await session.execute(
                select(func.count(Agent.id)).where(Agent.mode == AgentMode.PAPER)
            )
            paper_count = paper_result.scalar() or 0

            live_result = await session.execute(
                select(func.count(Agent.id)).where(Agent.mode == AgentMode.LIVE)
            )
            live_count = live_result.scalar() or 0

            return CheckResult(
                name="Agents",
                passed=True,
                message=f"{total} configured",
                details=f"Paper: {paper_count}, Live: {live_count}",
            )
    except Exception as e:
        return CheckResult(
            name="Agents",
            passed=False,
            message=f"Could not check: {e}",
        )


async def check_network_binding() -> CheckResult:
    """Check server network binding configuration."""
    try:
        from gateway.settings import get_settings

        settings = get_settings()

        if settings.host in ("127.0.0.1", "localhost"):
            return CheckResult(
                name="Network binding",
                passed=True,
                message=f"Localhost only ({settings.host}:{settings.port})",
            )

        if settings.allow_remote:
            if settings.oauth_enabled:
                return CheckResult(
                    name="Network binding",
                    passed=True,
                    message=f"Remote access enabled ({settings.host}:{settings.port})",
                    details="OAuth authentication required",
                )
            return CheckResult(
                name="Network binding",
                passed=False,
                message=f"Remote access without OAuth ({settings.host}:{settings.port})",
                details="SECURITY RISK: Enable OAuth or bind to localhost",
            )

        return CheckResult(
            name="Network binding",
            passed=True,
            message=f"Configured for {settings.host}:{settings.port}",
        )
    except Exception as e:
        return CheckResult(
            name="Network binding",
            passed=False,
            message=f"Could not check: {e}",
        )


async def check_dependencies() -> CheckResult:
    """Check key dependencies are installed."""
    try:
        deps = ["fastapi", "sqlalchemy", "redis", "ccxt", "httpx", "structlog"]
        versions = []

        for dep in deps:
            try:
                ver = pkg_version(dep)
                versions.append(f"{dep}={ver}")
            except Exception:
                return CheckResult(
                    name="Dependencies",
                    passed=False,
                    message=f"Missing dependency: {dep}",
                    details="Run: pip install -e .",
                )

        return CheckResult(
            name="Dependencies",
            passed=True,
            message="All core dependencies installed",
            details=", ".join(versions),
        )
    except Exception as e:
        return CheckResult(
            name="Dependencies",
            passed=False,
            message=f"Could not check: {e}",
        )


async def check_docker() -> CheckResult:
    """Check if Docker is available (for standalone CLI usage)."""
    import shutil
    import subprocess

    docker_path = shutil.which("docker")
    if not docker_path:
        return CheckResult(
            name="Docker",
            passed=True,
            message="Not available (optional for in-container usage)",
        )

    try:
        result = subprocess.run(
            ["docker", "compose", "ps", "--format", "json"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if result.returncode == 0:
            # Count running containers
            import json

            containers = []
            for line in result.stdout.strip().split("\n"):
                if line:
                    try:
                        containers.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass

            running = sum(1 for c in containers if c.get("State") == "running")
            total = len(containers)

            if running == total and total > 0:
                return CheckResult(
                    name="Docker Compose",
                    passed=True,
                    message=f"All {total} services running",
                )
            elif total > 0:
                return CheckResult(
                    name="Docker Compose",
                    passed=False,
                    message=f"Only {running}/{total} services running",
                    details="Run: docker compose up -d",
                )

        return CheckResult(
            name="Docker Compose",
            passed=True,
            message="Available",
        )
    except Exception as e:
        return CheckResult(
            name="Docker Compose",
            passed=True,
            message=f"Could not check containers: {e}",
        )


async def run_diagnostics(verbose: bool = False) -> DiagnosticReport:
    """Run all diagnostic checks."""
    report = DiagnosticReport()

    # Basic checks (always run)
    report.add(await check_python_version())
    report.add(await check_mcp_version())
    report.add(await check_dependencies())

    # Docker check (may not apply inside container)
    report.add(await check_docker())

    # Infrastructure checks
    report.add(await check_database_connection())
    report.add(await check_redis_connection())
    report.add(await check_opa_connection())

    # Security checks
    report.add(await check_secrets_provider())
    report.add(await check_network_binding())

    # State checks
    report.add(await check_kill_switch_state())
    report.add(await check_agent_count())
    report.add(await check_audit_log_integrity())

    return report


def doctor_command(verbose: bool = False) -> None:
    """Run gateway diagnostics."""
    click.echo("")
    click.echo(click.style("Agent Risk Gateway - Diagnostics", bold=True))
    click.echo("=" * 50)
    click.echo("")

    report = asyncio.run(run_diagnostics(verbose))

    for check in report.checks:
        print_check(check)
        click.echo("")

    click.echo("=" * 50)
    if report.all_passed:
        click.echo(
            click.style(
                f"All {report.passed_count} checks passed!",
                fg="green",
                bold=True,
            )
        )
    else:
        click.echo(
            click.style(
                f"{report.failed_count} check(s) failed, {report.passed_count} passed",
                fg="red" if report.failed_count > 0 else "yellow",
                bold=True,
            )
        )
    click.echo("")

    if not report.all_passed:
        sys.exit(1)

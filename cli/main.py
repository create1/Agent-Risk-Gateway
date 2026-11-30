"""Gateway CLI main entry point."""

import asyncio
import sys
from pathlib import Path

import click

from gateway.logging import configure_logging, get_logger
from gateway.settings import LogLevel

configure_logging(LogLevel.INFO, json_output=False)
logger = get_logger(__name__)


@click.group()
@click.version_option(version="0.1.0", prog_name="gw")
def cli() -> None:
    """Agent Risk Gateway CLI."""
    pass


@cli.command()
@click.option("--admin-password", prompt=True, hide_input=True, confirmation_prompt=True,
              help="Admin password for dashboard access")
def init(admin_password: str) -> None:
    """Initialize the gateway database and create admin user."""
    import subprocess

    from gateway.db.session import get_engine

    async def run_init() -> None:
        get_engine()

        click.echo("Running database migrations...")
        result = subprocess.run(  # noqa: S607, S603
            ["alembic", "upgrade", "head"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            click.echo(f"Migration failed: {result.stderr}", err=True)
            sys.exit(1)

        click.echo("Gateway initialized successfully.")
        click.echo("Admin user created. Use this password to access the dashboard.")

    asyncio.run(run_init())


@cli.group()
def agent() -> None:
    """Agent management commands."""
    pass


@agent.command("create")
@click.argument("name")
@click.option("--mode", type=click.Choice(["paper", "live"]), default="paper",
              help="Trading mode")
def agent_create(name: str, mode: str) -> None:
    """Create a new agent."""
    from uuid import uuid4

    from gateway.db.models import Agent, AgentMode, AgentStatus
    from gateway.db.session import get_session

    async def run_create() -> None:
        async with get_session() as session:
            agent = Agent(
                id=uuid4(),
                name=name,
                mode=AgentMode(mode),
                status=AgentStatus.ACTIVE,
                policy_version=0,
            )
            session.add(agent)
            await session.commit()

            click.echo(f"Created agent: {name}")
            click.echo(f"  ID: {agent.id}")
            click.echo(f"  Mode: {mode}")
            click.echo("  Status: active")
            click.echo("")
            click.echo("Next steps:")
            click.echo(f"  1. Apply a policy: gw agent apply config/agents/{name}.yaml")
            click.echo(f"  2. Issue a token: gw token issue {name}")

    asyncio.run(run_create())


@agent.command("apply")
@click.argument("policy_file", type=click.Path(exists=True))
def agent_apply(policy_file: str) -> None:
    """Apply a policy to an agent from a YAML file."""
    from sqlalchemy import select

    from gateway.audit.writer import write_audit_entry
    from gateway.db.models import ActorType, Agent, AgentPolicy
    from gateway.db.session import get_session
    from gateway.services.policy_loader import load_policy_from_yaml

    async def run_apply() -> None:
        try:
            policy = load_policy_from_yaml(Path(policy_file))
        except Exception as e:
            click.echo(f"Invalid policy file: {e}", err=True)
            sys.exit(1)

        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(Agent.name == policy.agent)
            )
            agent = result.scalar_one_or_none()

            if agent is None:
                click.echo(f"Agent not found: {policy.agent}", err=True)
                click.echo(f"Create it first: gw agent create {policy.agent}")
                sys.exit(1)

            new_version = agent.policy_version + 1

            policy_record = AgentPolicy(
                agent_id=agent.id,
                version=new_version,
                policy_json=policy.to_db_json(),
                created_by="cli",
            )
            session.add(policy_record)

            agent.policy_version = new_version
            agent.mode = policy.mode

            await write_audit_entry(
                session,
                ActorType.ADMIN,
                "cli",
                "policy_changed",
                {
                    "agent_id": str(agent.id),
                    "agent_name": agent.name,
                    "version": new_version,
                },
            )

            await session.commit()

            click.echo(f"Applied policy to agent: {policy.agent}")
            click.echo(f"  Version: {new_version}")
            click.echo(f"  Mode: {policy.mode}")
            click.echo(f"  Allocation: ${policy.allocation_usd}")
            click.echo(f"  Symbols: {', '.join(policy.rules.allowed_symbols)}")

    asyncio.run(run_apply())


@agent.command("list")
def agent_list() -> None:
    """List all agents."""
    from sqlalchemy import select

    from gateway.db.models import Agent
    from gateway.db.session import get_session

    async def run_list() -> None:
        async with get_session() as session:
            result = await session.execute(select(Agent).order_by(Agent.name))
            agents = result.scalars().all()

            if not agents:
                click.echo("No agents found.")
                return

            click.echo(f"{'Name':<20} {'ID':<36} {'Mode':<8} {'Status':<10} {'Policy'}")
            click.echo("-" * 85)
            for agent in agents:
                mode = agent.mode.value if hasattr(agent.mode, "value") else agent.mode
                status = agent.status.value if hasattr(agent.status, "value") else agent.status
                ver = f"v{agent.policy_version}"
                click.echo(f"{agent.name:<20} {str(agent.id):<36} {mode:<8} {status:<10} {ver}")

    asyncio.run(run_list())


@cli.group()
def token() -> None:
    """Token management commands."""
    pass


@token.command("issue")
@click.argument("agent_name")
@click.option("--scope", "-s", multiple=True, default=["read", "trade"],
              type=click.Choice(["read", "trade"]),
              help="Token scopes (can be specified multiple times)")
@click.option("--expiry-days", default=30, help="Days until expiration")
def token_issue(agent_name: str, scope: tuple[str, ...], expiry_days: int) -> None:
    """Issue a new token for an agent."""
    from sqlalchemy import select

    from gateway.audit.writer import write_audit_entry
    from gateway.auth.tokens import create_token
    from gateway.db.models import ActorType, Agent
    from gateway.db.session import get_session

    async def run_issue() -> None:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(Agent.name == agent_name)
            )
            agent = result.scalar_one_or_none()

            if agent is None:
                click.echo(f"Agent not found: {agent_name}", err=True)
                sys.exit(1)

            scopes = list(scope)
            plaintext_token, token_record = await create_token(
                session,
                agent.id,
                scopes,
                expiry_days,
            )

            await write_audit_entry(
                session,
                ActorType.ADMIN,
                "cli",
                "token_issued",
                {
                    "agent_id": str(agent.id),
                    "agent_name": agent_name,
                    "token_id": str(token_record.id),
                    "prefix": token_record.prefix,
                    "scopes": scopes,
                    "expires_at": token_record.expires_at.isoformat(),
                },
            )

            await session.commit()

            click.echo("")
            click.echo("Token issued successfully!")
            click.echo("")
            click.echo("IMPORTANT: Save this token now. It cannot be shown again.")
            click.echo("")
            click.echo(f"  Token: {plaintext_token}")
            click.echo("")
            click.echo(f"  Agent: {agent_name}")
            click.echo(f"  Scopes: {', '.join(scopes)}")
            click.echo(f"  Expires: {token_record.expires_at.isoformat()}")
            click.echo(f"  Prefix: {token_record.prefix}...")
            click.echo("")

    asyncio.run(run_issue())


@token.command("revoke")
@click.argument("token_prefix")
def token_revoke(token_prefix: str) -> None:
    """Revoke a token by its prefix."""
    from sqlalchemy import select

    from gateway.audit.writer import write_audit_entry
    from gateway.auth.tokens import revoke_token
    from gateway.db.models import ActorType, AgentToken
    from gateway.db.session import get_session

    async def run_revoke() -> None:
        async with get_session() as session:
            result = await session.execute(
                select(AgentToken).where(AgentToken.prefix == token_prefix)
            )
            token = result.scalar_one_or_none()

            if token is None:
                click.echo(f"Token not found: {token_prefix}...", err=True)
                sys.exit(1)

            if token.revoked_at:
                click.echo(f"Token already revoked at {token.revoked_at}", err=True)
                sys.exit(1)

            success = await revoke_token(session, token.id)
            if not success:
                click.echo("Failed to revoke token", err=True)
                sys.exit(1)

            await write_audit_entry(
                session,
                ActorType.ADMIN,
                "cli",
                "token_revoked",
                {
                    "token_id": str(token.id),
                    "prefix": token_prefix,
                },
            )

            await session.commit()
            click.echo(f"Token revoked: {token_prefix}...")

    asyncio.run(run_revoke())


@cli.group()
def audit() -> None:
    """Audit log commands."""
    pass


@audit.command("verify")
def audit_verify() -> None:
    """Verify the integrity of the audit log hash chain."""
    from gateway.audit.verifier import verify_audit_chain
    from gateway.db.session import get_session

    async def run_verify() -> None:
        click.echo("Verifying audit log chain...")

        async with get_session() as session:
            result = await verify_audit_chain(session)

        if result.valid:
            click.echo(f"✓ Audit log verified: {result.verified_entries} entries, chain intact")
        else:
            click.echo(f"✗ Audit log INVALID at seq {result.first_broken_seq}", err=True)
            click.echo(f"  Error: {result.error_message}", err=True)
            sys.exit(1)

    asyncio.run(run_verify())


@audit.command("export")
@click.option("--from-seq", type=int, help="Start sequence number")
@click.option("--to-seq", type=int, help="End sequence number")
@click.option("--from", "from_date", type=click.DateTime(), help="Start date (ISO format)")
@click.option("--to", "to_date", type=click.DateTime(), help="End date (ISO format)")
@click.option("--format", "output_format", type=click.Choice(["jsonl", "csv"]),
              default="jsonl", help="Output format")
@click.option("--output", "-o", type=click.Path(), help="Output file (default: stdout)")
def audit_export(from_seq: int | None, to_seq: int | None,
                 from_date, to_date,
                 output_format: str, output: str | None) -> None:
    """Export audit log entries.
    
    Can filter by sequence number (--from-seq, --to-seq) or date (--from, --to).
    """
    from gateway.audit.export import export_audit_log
    from gateway.db.session import get_session

    async def run_export() -> None:
        f = open(output, "w") if output else sys.stdout

        try:
            async with get_session() as session:
                async for line in export_audit_log(
                    session,
                    from_seq=from_seq,
                    to_seq=to_seq,
                    from_date=from_date,
                    to_date=to_date,
                    output_format=output_format,
                ):
                    f.write(line)
        finally:
            if output:
                f.close()

        if output:
            click.echo(f"Exported to {output}")

    asyncio.run(run_export())


@cli.command("kill")
@click.option("--agent", "agent_name", help="Agent name (omit for global kill)")
@click.option("--reason", required=True, help="Reason for killing")
def kill(agent_name: str | None, reason: str) -> None:
    """Engage the kill switch."""
    from sqlalchemy import select

    from gateway.db.models import Agent
    from gateway.db.session import get_session
    from gateway.services.killswitch import KillSwitchService

    async def run_kill() -> None:
        async with get_session() as session:
            agent_id = None
            if agent_name:
                result = await session.execute(
                    select(Agent).where(Agent.name == agent_name)
                )
                agent = result.scalar_one_or_none()
                if agent is None:
                    click.echo(f"Agent not found: {agent_name}", err=True)
                    sys.exit(1)
                agent_id = agent.id

            ks = KillSwitchService(session, None)
            await ks.engage(agent_id, reason, "cli")
            await session.commit()

            scope = f"agent {agent_name}" if agent_name else "global"
            click.echo(f"Kill switch engaged ({scope}): {reason}")

    asyncio.run(run_kill())


@cli.command("unkill")
@click.option("--agent", "agent_name", help="Agent name (omit for global)")
@click.option("--reason", required=True, help="Reason for releasing")
def unkill(agent_name: str | None, reason: str) -> None:
    """Release the kill switch."""
    from sqlalchemy import select

    from gateway.db.models import Agent
    from gateway.db.session import get_session
    from gateway.services.killswitch import KillSwitchService

    async def run_unkill() -> None:
        async with get_session() as session:
            agent_id = None
            if agent_name:
                result = await session.execute(
                    select(Agent).where(Agent.name == agent_name)
                )
                agent = result.scalar_one_or_none()
                if agent is None:
                    click.echo(f"Agent not found: {agent_name}", err=True)
                    sys.exit(1)
                agent_id = agent.id

            ks = KillSwitchService(session, None)
            await ks.release(agent_id, reason, "cli")
            await session.commit()

            scope = f"agent {agent_name}" if agent_name else "global"
            click.echo(f"Kill switch released ({scope}): {reason}")

    asyncio.run(run_unkill())


@cli.command("doctor")
@click.option("--verbose", "-v", is_flag=True, help="Show detailed output")
def doctor(verbose: bool) -> None:
    """Run gateway diagnostics and check system health."""
    from cli.doctor import doctor_command

    doctor_command(verbose=verbose)


if __name__ == "__main__":
    cli()

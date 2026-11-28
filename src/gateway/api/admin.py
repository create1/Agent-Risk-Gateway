"""Admin REST API endpoints."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.auth.admin import (
    CSRF_HEADER_NAME,
    AdminSessionInfo,
    admin_user_exists,
    authenticate_admin,
    create_admin_user,
    create_session,
    revoke_session,
    validate_session,
)
from gateway.auth.oauth import OAuthError, get_oauth_validator
from gateway.db.models import (
    Agent,
    AgentPolicy,
    AuditLog,
    KillSwitch,
    KillSwitchScope,
)
from gateway.db.session import get_session
from gateway.logging import get_logger
from gateway.services.approvals import ApprovalService
from gateway.services.killswitch import KillSwitchService
from gateway.services.promotion import PromotionService
from gateway.services.webhooks import (
    create_webhook,
    delete_webhook,
    list_webhooks,
)

logger = get_logger(__name__)

router = APIRouter()


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    session_token: str
    csrf_token: str
    expires_at: str


class KillSwitchRequest(BaseModel):
    reason: str


class ApprovalDecisionRequest(BaseModel):
    note: str | None = None


class WebhookCreateRequest(BaseModel):
    name: str
    url: str
    events: list[str]
    secret: str | None = None


async def get_db() -> AsyncSession:
    """Get database session dependency."""
    async with get_session() as session:
        yield session


async def get_admin_from_header(
    authorization: Annotated[str | None, Header()] = None,
    db: AsyncSession = Depends(get_db),
) -> AdminSessionInfo:
    """Get admin from Authorization header (session token or OAuth)."""
    if not authorization:
        raise HTTPException(status_code=401, detail="Authorization header required")

    if authorization.startswith("Bearer "):
        token = authorization[7:]

        oauth = await get_oauth_validator()
        if oauth.enabled:
            try:
                claims = await oauth.validate_token(token)
                return AdminSessionInfo(
                    session_id=UUID(int=0),
                    admin_user_id=UUID(int=0),
                    username=claims.sub,
                    csrf_token="",
                    expires_at=datetime.fromtimestamp(claims.exp, tz=UTC),
                )
            except OAuthError:
                pass

        session_info = await validate_session(db, token)
        if session_info:
            return session_info

    raise HTTPException(status_code=401, detail="Invalid authorization")


def verify_csrf(
    admin: AdminSessionInfo,
    csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
) -> None:
    """Verify CSRF token for state-changing operations."""
    if admin.csrf_token and csrf_token != admin.csrf_token:
        raise HTTPException(status_code=403, detail="Invalid CSRF token")


@router.post("/auth/login", response_model=LoginResponse)
async def login(
    request: LoginRequest,
    db: AsyncSession = Depends(get_db),
):
    """Authenticate and get session token."""
    has_admin = await admin_user_exists(db)

    if not has_admin:
        admin_user = await create_admin_user(db, request.username, request.password)
        await db.commit()
    else:
        admin_user = await authenticate_admin(db, request.username, request.password)

    if admin_user is None:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    session_token, session = await create_session(db, admin_user)
    await db.commit()

    return LoginResponse(
        session_token=session_token,
        csrf_token=session.csrf_token,
        expires_at=session.expires_at.isoformat(),
    )


@router.post("/auth/logout")
async def logout(
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    db: AsyncSession = Depends(get_db),
):
    """Logout and invalidate session."""
    await revoke_session(db, admin.session_id)
    await db.commit()
    return {"status": "ok"}


@router.get("/agents")
async def list_agents(
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    db: AsyncSession = Depends(get_db),
):
    """List all agents."""
    result = await db.execute(
        select(Agent, AgentPolicy)
        .outerjoin(
            AgentPolicy,
            (AgentPolicy.agent_id == Agent.id) & (AgentPolicy.version == Agent.policy_version),
        )
        .order_by(Agent.name)
    )

    agents = []
    for agent, policy in result.all():
        result2 = await db.execute(
            select(KillSwitch).where(
                KillSwitch.scope == KillSwitchScope.AGENT,
                KillSwitch.agent_id == agent.id,
            )
        )
        kill = result2.scalar_one_or_none()

        agents.append(
            {
                "id": str(agent.id),
                "name": agent.name,
                "mode": agent.mode.value if hasattr(agent.mode, "value") else agent.mode,
                "status": agent.status.value if hasattr(agent.status, "value") else agent.status,
                "killed": kill.engaged if kill else False,
                "policy_version": agent.policy_version,
                "has_policy": policy is not None,
            }
        )

    return {"agents": agents}


@router.get("/agents/{agent_id}")
async def get_agent(
    agent_id: UUID,
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    db: AsyncSession = Depends(get_db),
):
    """Get agent details."""
    result = await db.execute(
        select(Agent, AgentPolicy)
        .outerjoin(
            AgentPolicy,
            (AgentPolicy.agent_id == Agent.id) & (AgentPolicy.version == Agent.policy_version),
        )
        .where(Agent.id == agent_id)
    )
    row = result.one_or_none()

    if row is None:
        raise HTTPException(status_code=404, detail="Agent not found")

    agent, policy = row

    result2 = await db.execute(
        select(KillSwitch).where(
            KillSwitch.scope == KillSwitchScope.AGENT,
            KillSwitch.agent_id == agent.id,
        )
    )
    kill = result2.scalar_one_or_none()

    promotion_service = PromotionService(db)
    criteria = await promotion_service.get_promotion_criteria(agent_id)

    return {
        "id": str(agent.id),
        "name": agent.name,
        "mode": agent.mode.value if hasattr(agent.mode, "value") else agent.mode,
        "status": agent.status.value if hasattr(agent.status, "value") else agent.status,
        "killed": kill.engaged if kill else False,
        "policy_version": agent.policy_version,
        "policy": policy.policy_json if policy else None,
        "promotion_criteria": {
            "paper_days": {
                "actual": criteria.actual_paper_days,
                "required": criteria.min_paper_days,
                "met": criteria.paper_days_met,
            },
            "paper_trades": {
                "actual": criteria.actual_paper_trades,
                "required": criteria.min_paper_trades,
                "met": criteria.paper_trades_met,
            },
            "drawdown": {
                "actual": str(criteria.actual_drawdown_pct),
                "max": str(criteria.max_paper_drawdown_pct),
                "met": criteria.drawdown_met,
            },
            "exchange_account_valid": criteria.exchange_account_valid,
            "all_met": criteria.all_criteria_met,
        }
        if criteria
        else None,
    }


@router.post("/agents/{agent_id}/kill")
async def kill_agent(
    agent_id: UUID,
    request: KillSwitchRequest,
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
    db: AsyncSession = Depends(get_db),
):
    """Engage agent kill switch."""
    verify_csrf(admin, csrf_token)

    killswitch = KillSwitchService(db, None)
    await killswitch.engage(agent_id, request.reason, admin.username)
    await db.commit()

    return {"status": "engaged", "agent_id": str(agent_id)}


@router.post("/agents/{agent_id}/unkill")
async def unkill_agent(
    agent_id: UUID,
    request: KillSwitchRequest,
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
    db: AsyncSession = Depends(get_db),
):
    """Release agent kill switch."""
    verify_csrf(admin, csrf_token)

    killswitch = KillSwitchService(db, None)
    await killswitch.release(agent_id, request.reason, admin.username)
    await db.commit()

    return {"status": "released", "agent_id": str(agent_id)}


@router.post("/agents/{agent_id}/promote")
async def promote_agent(
    agent_id: UUID,
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
    db: AsyncSession = Depends(get_db),
):
    """Promote agent to live mode."""
    verify_csrf(admin, csrf_token)

    promotion_service = PromotionService(db)

    try:
        promoted = await promotion_service.promote_to_live(agent_id, admin.username)
        await db.commit()
        return {"status": "promoted" if promoted else "already_live", "agent_id": str(agent_id)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.post("/agents/{agent_id}/demote")
async def demote_agent(
    agent_id: UUID,
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
    db: AsyncSession = Depends(get_db),
):
    """Demote agent to paper mode."""
    verify_csrf(admin, csrf_token)

    promotion_service = PromotionService(db)

    try:
        demoted = await promotion_service.demote_to_paper(agent_id, admin.username)
        await db.commit()
        return {"status": "demoted" if demoted else "already_paper", "agent_id": str(agent_id)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.post("/kill/global")
async def kill_global(
    request: KillSwitchRequest,
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
    db: AsyncSession = Depends(get_db),
):
    """Engage global kill switch."""
    verify_csrf(admin, csrf_token)

    killswitch = KillSwitchService(db, None)
    await killswitch.engage(None, request.reason, admin.username)
    await db.commit()

    return {"status": "engaged", "scope": "global"}


@router.post("/unkill/global")
async def unkill_global(
    request: KillSwitchRequest,
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
    db: AsyncSession = Depends(get_db),
):
    """Release global kill switch."""
    verify_csrf(admin, csrf_token)

    killswitch = KillSwitchService(db, None)
    await killswitch.release(None, request.reason, admin.username)
    await db.commit()

    return {"status": "released", "scope": "global"}


@router.get("/approvals")
async def list_approvals(
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    db: AsyncSession = Depends(get_db),
):
    """List pending approvals."""
    approval_service = ApprovalService(db)
    approvals = await approval_service.get_pending_approvals()
    return {"approvals": approvals}


@router.post("/approvals/{approval_id}/approve")
async def approve_order(
    approval_id: UUID,
    request: ApprovalDecisionRequest,
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
    db: AsyncSession = Depends(get_db),
):
    """Approve an order."""
    verify_csrf(admin, csrf_token)

    approval_service = ApprovalService(db)

    try:
        result = await approval_service.approve(approval_id, admin.username, request.note)
        await db.commit()
        return result
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.post("/approvals/{approval_id}/deny")
async def deny_order(
    approval_id: UUID,
    request: ApprovalDecisionRequest,
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
    db: AsyncSession = Depends(get_db),
):
    """Deny an order."""
    verify_csrf(admin, csrf_token)

    approval_service = ApprovalService(db)

    try:
        result = await approval_service.deny(approval_id, admin.username, request.note)
        await db.commit()
        return result
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.get("/audit")
async def list_audit_entries(
    event_type: str | None = None,
    limit: int = Query(default=100, le=1000),
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    db: AsyncSession = Depends(get_db),
):
    """List audit log entries."""
    query = select(AuditLog).order_by(AuditLog.seq.desc()).limit(limit)

    if event_type:
        query = query.where(AuditLog.event_type == event_type)

    result = await db.execute(query)
    entries = result.scalars().all()

    return {
        "entries": [
            {
                "seq": e.seq,
                "ts": e.ts.isoformat(),
                "actor_type": e.actor_type.value
                if hasattr(e.actor_type, "value")
                else e.actor_type,
                "actor_id": e.actor_id,
                "event_type": e.event_type,
                "payload": e.payload,
            }
            for e in entries
        ]
    }


@router.get("/audit/export")
async def export_audit(
    from_seq: int | None = None,
    to_seq: int | None = None,
    format: str = Query(default="jsonl", pattern="^(jsonl|csv)$"),
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    db: AsyncSession = Depends(get_db),
):
    """Export audit log."""
    from gateway.audit.export import export_audit_log

    async def generate():
        async for line in export_audit_log(db, from_seq, to_seq, format):
            yield line

    media_type = "application/x-ndjson" if format == "jsonl" else "text/csv"
    filename = f"audit_export_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}.{format}"

    return StreamingResponse(
        generate(),
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/audit/verify")
async def verify_audit(
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    db: AsyncSession = Depends(get_db),
):
    """Verify audit log chain integrity."""
    from gateway.audit.verifier import verify_audit_chain

    result = await verify_audit_chain(db)

    return {
        "valid": result.valid,
        "verified_entries": result.verified_entries,
        "first_broken_seq": result.first_broken_seq,
        "error_message": result.error_message,
    }


@router.get("/webhooks")
async def get_webhooks(
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    db: AsyncSession = Depends(get_db),
):
    """List webhooks."""
    webhooks = await list_webhooks(db)

    return {
        "webhooks": [
            {
                "id": str(w.id),
                "name": w.name,
                "url": w.url,
                "events": w.events,
                "enabled": w.enabled,
                "last_triggered_at": w.last_triggered_at.isoformat()
                if w.last_triggered_at
                else None,
                "last_status_code": w.last_status_code,
            }
            for w in webhooks
        ]
    }


@router.post("/webhooks")
async def create_webhook_route(
    request: WebhookCreateRequest,
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
    db: AsyncSession = Depends(get_db),
):
    """Create a webhook."""
    verify_csrf(admin, csrf_token)

    webhook = await create_webhook(db, request.name, request.url, request.events, request.secret)
    await db.commit()

    return {
        "id": str(webhook.id),
        "name": webhook.name,
        "url": webhook.url,
        "events": webhook.events,
        "enabled": webhook.enabled,
    }


@router.delete("/webhooks/{webhook_id}")
async def delete_webhook_route(
    webhook_id: UUID,
    admin: AdminSessionInfo = Depends(get_admin_from_header),
    csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
    db: AsyncSession = Depends(get_db),
):
    """Delete a webhook."""
    verify_csrf(admin, csrf_token)

    deleted = await delete_webhook(db, webhook_id)
    await db.commit()

    if not deleted:
        raise HTTPException(status_code=404, detail="Webhook not found")

    return {"status": "deleted"}

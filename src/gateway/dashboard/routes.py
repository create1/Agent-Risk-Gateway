"""Dashboard routes with Jinja2 templates and HTMX."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.auth.admin import (
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    AdminSessionInfo,
    admin_user_exists,
    authenticate_admin,
    create_admin_user,
    create_session,
    revoke_session,
    validate_session,
)
from gateway.db.models import (
    Agent,
    AgentPolicy,
    AgentToken,
    Approval,
    ApprovalStatus,
    AuditLog,
    Decision,
    DecisionResult,
    ExchangeAccount,
    KillSwitch,
    KillSwitchScope,
    Order,
    OrderStatus,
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
    update_webhook,
)
from gateway.settings import get_settings

logger = get_logger(__name__)

_settings = get_settings()

router = APIRouter()

TEMPLATES_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def format_datetime(dt: datetime | None) -> str:
    """Format datetime for display."""
    if dt is None:
        return "-"
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC")


def format_decimal(d: Decimal | None, places: int = 2) -> str:
    """Format decimal for display."""
    if d is None:
        return "-"
    return f"{d:,.{places}f}"


def at_most(
    value: Decimal | int | float, ceiling: int | float | Decimal = 100
) -> Decimal | int | float:
    """Cap a scalar. Jinja's min filter iterates its input and cannot cap a Decimal."""
    if value <= ceiling:
        return value
    return ceiling


templates.env.filters["format_datetime"] = format_datetime
templates.env.filters["format_decimal"] = format_decimal
templates.env.filters["at_most"] = at_most


async def get_db() -> AsyncSession:
    """Get database session dependency."""
    async with get_session() as session:
        yield session


async def get_current_admin(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> AdminSessionInfo | None:
    """Get current admin session from cookie."""
    session_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not session_token:
        return None

    return await validate_session(db, session_token)


async def require_admin(
    request: Request,
    admin: AdminSessionInfo | None = Depends(get_current_admin),
) -> AdminSessionInfo:
    """Require admin authentication, redirect to login if not authenticated."""
    if admin is None:
        raise HTTPException(status_code=302, headers={"Location": "/dashboard/login"})
    return admin


def verify_csrf(request: Request, admin: AdminSessionInfo, form_csrf: str | None = None) -> None:
    """Verify CSRF token from header or form."""
    csrf_token = request.headers.get(CSRF_HEADER_NAME) or form_csrf
    if not csrf_token or csrf_token != admin.csrf_token:
        raise HTTPException(status_code=403, detail="Invalid CSRF token")


@router.get("/login", response_class=HTMLResponse)
async def login_page(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Show login page."""
    has_admin = await admin_user_exists(db)

    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "request": request,
            "is_setup": not has_admin,
            "error": None,
            "feedback_url": _settings.feedback_url,
        },
    )


@router.post("/login")
async def login_submit(
    request: Request,
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
    db: AsyncSession = Depends(get_db),
):
    """Handle login form submission."""
    has_admin = await admin_user_exists(db)

    if not has_admin:
        admin_user = await create_admin_user(db, username, password)
        await db.commit()
    else:
        admin_user = await authenticate_admin(db, username, password)

    if admin_user is None:
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "request": request,
                "is_setup": False,
                "error": "Invalid username or password",
                "feedback_url": _settings.feedback_url,
            },
            status_code=401,
        )

    ip_address = request.client.host if request.client else None
    user_agent = request.headers.get("User-Agent")

    session_token, session = await create_session(db, admin_user, ip_address, user_agent)
    await db.commit()

    response = RedirectResponse(url="/dashboard", status_code=302)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_token,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        max_age=86400,
    )

    return response


@router.post("/logout")
async def logout(
    request: Request,
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Handle logout."""
    await revoke_session(db, admin.session_id)
    await db.commit()

    response = RedirectResponse(url="/dashboard/login", status_code=302)
    response.delete_cookie(SESSION_COOKIE_NAME)

    return response


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
async def overview(
    request: Request,
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Dashboard overview page."""
    result = await db.execute(
        select(KillSwitch).where(
            KillSwitch.scope == KillSwitchScope.GLOBAL,
            KillSwitch.agent_id.is_(None),
        )
    )
    global_kill = result.scalar_one_or_none()
    global_kill_engaged = global_kill.engaged if global_kill else False

    result = await db.execute(
        select(Agent, AgentPolicy)
        .outerjoin(
            AgentPolicy,
            (AgentPolicy.agent_id == Agent.id) & (AgentPolicy.version == Agent.policy_version),
        )
        .order_by(Agent.name)
    )
    agent_rows = result.all()

    agents_data = []
    for agent, policy in agent_rows:
        result = await db.execute(
            select(func.sum(Order.notional_usd_est))
            .where(Order.agent_id == agent.id)
            .where(func.date(Order.created_at) == datetime.now(UTC).date())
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
        today_notional = result.scalar() or Decimal("0")

        policy_json = policy.policy_json if policy else {}
        daily_cap = Decimal(str(policy_json.get("rules", {}).get("daily_notional_cap_usd", "0")))
        loss_cap = Decimal(
            str(policy_json.get("rules", {}).get("daily_realized_loss_cap_usd", "0"))
        )
        allocation = Decimal(str(policy_json.get("allocation_usd", "0")))

        result = await db.execute(
            select(func.count())
            .select_from(Order)
            .where(Order.agent_id == agent.id)
            .where(Order.status.in_([OrderStatus.OPEN, OrderStatus.PENDING_APPROVAL]))
        )
        open_orders = result.scalar() or 0

        result = await db.execute(
            select(KillSwitch).where(
                KillSwitch.scope == KillSwitchScope.AGENT,
                KillSwitch.agent_id == agent.id,
            )
        )
        agent_kill = result.scalar_one_or_none()
        agent_killed = agent_kill.engaged if agent_kill else False

        agents_data.append(
            {
                "id": str(agent.id),
                "name": agent.name,
                "mode": agent.mode.value if hasattr(agent.mode, "value") else agent.mode,
                "status": agent.status.value if hasattr(agent.status, "value") else agent.status,
                "killed": agent_killed,
                "today_notional": today_notional,
                "daily_cap": daily_cap,
                "loss_cap": loss_cap,
                "allocation": allocation,
                "open_orders": open_orders,
                "pnl_today": Decimal("0"),
            }
        )

    result = await db.execute(
        select(func.count()).select_from(Approval).where(Approval.status == ApprovalStatus.PENDING)
    )
    pending_approvals = result.scalar() or 0

    return templates.TemplateResponse(
        request,
        "overview.html",
        {
            "request": request,
            "admin": admin,
            "global_kill_engaged": global_kill_engaged,
            "agents": agents_data,
            "pending_approvals": pending_approvals,
            "feedback_url": _settings.feedback_url,
        },
    )


@router.post("/kill/global")
async def kill_global(
    request: Request,
    reason: Annotated[str, Form()],
    csrf_token: Annotated[str, Form()],
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Engage global kill switch."""
    verify_csrf(request, admin, csrf_token)

    killswitch = KillSwitchService(db, None)
    await killswitch.engage(None, reason, admin.username)
    await db.commit()

    return RedirectResponse(url="/dashboard", status_code=302)


@router.post("/unkill/global")
async def unkill_global(
    request: Request,
    reason: Annotated[str, Form()],
    csrf_token: Annotated[str, Form()],
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Release global kill switch."""
    verify_csrf(request, admin, csrf_token)

    killswitch = KillSwitchService(db, None)
    await killswitch.release(None, reason, admin.username)
    await db.commit()

    return RedirectResponse(url="/dashboard", status_code=302)


@router.get("/approvals", response_class=HTMLResponse)
async def approvals_page(
    request: Request,
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Approvals page."""
    approval_service = ApprovalService(db)
    approvals = await approval_service.get_pending_approvals()

    return templates.TemplateResponse(
        request,
        "approvals.html",
        {
            "request": request,
            "admin": admin,
            "approvals": approvals,
            "feedback_url": _settings.feedback_url,
        },
    )


@router.post("/approvals/{approval_id}/approve")
async def approve_order(
    request: Request,
    approval_id: UUID,
    note: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Approve an order."""
    verify_csrf(request, admin, csrf_token)

    approval_service = ApprovalService(db)

    try:
        await approval_service.approve(approval_id, admin.username, note or None)
        await db.commit()
    except Exception as e:
        logger.warning("approval_failed", approval_id=str(approval_id), error=str(e))

    return RedirectResponse(url="/dashboard/approvals", status_code=302)


@router.post("/approvals/{approval_id}/deny")
async def deny_order(
    request: Request,
    approval_id: UUID,
    note: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Deny an order."""
    verify_csrf(request, admin, csrf_token)

    approval_service = ApprovalService(db)

    try:
        await approval_service.deny(approval_id, admin.username, note or None)
        await db.commit()
    except Exception as e:
        logger.warning("denial_failed", approval_id=str(approval_id), error=str(e))

    return RedirectResponse(url="/dashboard/approvals", status_code=302)


@router.get("/agents", response_class=HTMLResponse)
async def agents_page(
    request: Request,
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Agents list page."""
    result = await db.execute(
        select(Agent, AgentPolicy)
        .outerjoin(
            AgentPolicy,
            (AgentPolicy.agent_id == Agent.id) & (AgentPolicy.version == Agent.policy_version),
        )
        .order_by(Agent.name)
    )
    agent_rows = result.all()

    agents_data = []
    for agent, policy in agent_rows:
        result = await db.execute(
            select(KillSwitch).where(
                KillSwitch.scope == KillSwitchScope.AGENT,
                KillSwitch.agent_id == agent.id,
            )
        )
        agent_kill = result.scalar_one_or_none()

        agents_data.append(
            {
                "id": str(agent.id),
                "name": agent.name,
                "mode": agent.mode.value if hasattr(agent.mode, "value") else agent.mode,
                "status": agent.status.value if hasattr(agent.status, "value") else agent.status,
                "killed": agent_kill.engaged if agent_kill else False,
                "policy_version": agent.policy_version,
                "has_policy": policy is not None,
            }
        )

    return templates.TemplateResponse(
        request,
        "agents.html",
        {
            "request": request,
            "admin": admin,
            "agents": agents_data,
            "feedback_url": _settings.feedback_url,
        },
    )


@router.get("/agents/{agent_id}", response_class=HTMLResponse)
async def agent_detail(
    request: Request,
    agent_id: UUID,
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Agent detail page."""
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

    result = await db.execute(
        select(KillSwitch).where(
            KillSwitch.scope == KillSwitchScope.AGENT,
            KillSwitch.agent_id == agent.id,
        )
    )
    agent_kill = result.scalar_one_or_none()

    result = await db.execute(
        select(AgentToken)
        .where(AgentToken.agent_id == agent.id)
        .where(AgentToken.revoked_at.is_(None))
        .order_by(AgentToken.created_at.desc())
    )
    tokens = list(result.scalars().all())

    promotion_service = PromotionService(db)
    promotion_criteria = await promotion_service.get_promotion_criteria(agent_id)

    import yaml

    policy_yaml = yaml.dump(policy.policy_json, default_flow_style=False) if policy else ""

    return templates.TemplateResponse(
        request,
        "agent_detail.html",
        {
            "request": request,
            "admin": admin,
            "agent": {
                "id": str(agent.id),
                "name": agent.name,
                "mode": agent.mode.value if hasattr(agent.mode, "value") else agent.mode,
                "status": agent.status.value if hasattr(agent.status, "value") else agent.status,
                "killed": agent_kill.engaged if agent_kill else False,
                "policy_version": agent.policy_version,
            },
            "policy_yaml": policy_yaml,
            "tokens": [
                {
                    "id": str(t.id),
                    "prefix": t.prefix,
                    "scopes": t.scopes,
                    "expires_at": t.expires_at,
                    "last_used_at": t.last_used_at,
                }
                for t in tokens
            ],
            "promotion_criteria": promotion_criteria,
            "feedback_url": _settings.feedback_url,
        },
    )


@router.post("/agents/{agent_id}/kill")
async def kill_agent(
    request: Request,
    agent_id: UUID,
    reason: Annotated[str, Form()],
    csrf_token: Annotated[str, Form()],
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Engage agent kill switch."""
    verify_csrf(request, admin, csrf_token)

    killswitch = KillSwitchService(db, None)
    await killswitch.engage(agent_id, reason, admin.username)
    await db.commit()

    return RedirectResponse(url=f"/dashboard/agents/{agent_id}", status_code=302)


@router.post("/agents/{agent_id}/unkill")
async def unkill_agent(
    request: Request,
    agent_id: UUID,
    reason: Annotated[str, Form()],
    csrf_token: Annotated[str, Form()],
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Release agent kill switch."""
    verify_csrf(request, admin, csrf_token)

    killswitch = KillSwitchService(db, None)
    await killswitch.release(agent_id, reason, admin.username)
    await db.commit()

    return RedirectResponse(url=f"/dashboard/agents/{agent_id}", status_code=302)


@router.post("/agents/{agent_id}/promote")
async def promote_agent(
    request: Request,
    agent_id: UUID,
    csrf_token: Annotated[str, Form()],
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Promote agent to live mode."""
    verify_csrf(request, admin, csrf_token)

    promotion_service = PromotionService(db)

    try:
        await promotion_service.promote_to_live(agent_id, admin.username)
        await db.commit()
    except Exception as e:
        logger.warning("promotion_failed", agent_id=str(agent_id), error=str(e))

    return RedirectResponse(url=f"/dashboard/agents/{agent_id}", status_code=302)


@router.post("/agents/{agent_id}/demote")
async def demote_agent(
    request: Request,
    agent_id: UUID,
    csrf_token: Annotated[str, Form()],
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Demote agent to paper mode."""
    verify_csrf(request, admin, csrf_token)

    promotion_service = PromotionService(db)

    try:
        await promotion_service.demote_to_paper(agent_id, admin.username)
        await db.commit()
    except Exception as e:
        logger.warning("demotion_failed", agent_id=str(agent_id), error=str(e))

    return RedirectResponse(url=f"/dashboard/agents/{agent_id}", status_code=302)


@router.get("/activity", response_class=HTMLResponse)
async def activity_page(
    request: Request,
    agent: str | None = None,
    result_filter: str | None = None,
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Activity feed page."""
    query = (
        select(Decision, Agent)
        .join(Agent, Decision.agent_id == Agent.id)
        .order_by(Decision.created_at.desc())
        .limit(100)
    )

    if agent:
        query = query.where(Agent.name == agent)

    if result_filter:
        query = query.where(Decision.result == DecisionResult(result_filter))

    result = await db.execute(query)
    decision_rows = result.all()

    result = await db.execute(select(Agent.name).distinct())
    agent_names = [r[0] for r in result.all()]

    decisions_data = []
    for decision, ag in decision_rows:
        decisions_data.append(
            {
                "id": str(decision.id),
                "agent_name": ag.name,
                "result": decision.result.value
                if hasattr(decision.result, "value")
                else decision.result,
                "violations": decision.violations,
                "latency_ms": decision.latency_ms,
                "created_at": decision.created_at,
                "order_request": decision.order_request_json,
            }
        )

    return templates.TemplateResponse(
        request,
        "activity.html",
        {
            "request": request,
            "admin": admin,
            "decisions": decisions_data,
            "agent_names": agent_names,
            "current_agent": agent,
            "current_result": result_filter,
            "feedback_url": _settings.feedback_url,
        },
    )


@router.get("/audit", response_class=HTMLResponse)
async def audit_page(
    request: Request,
    event_type: str | None = None,
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Audit log page."""
    from gateway.audit.verifier import verify_audit_chain

    query = select(AuditLog).order_by(AuditLog.seq.desc()).limit(100)

    if event_type:
        query = query.where(AuditLog.event_type == event_type)

    result = await db.execute(query)
    audit_entries = list(result.scalars().all())

    result = await db.execute(select(AuditLog.event_type).distinct())
    event_types = [r[0] for r in result.all()]

    verification = await verify_audit_chain(db)

    return templates.TemplateResponse(
        request,
        "audit.html",
        {
            "request": request,
            "admin": admin,
            "entries": [
                {
                    "seq": e.seq,
                    "ts": e.ts,
                    "actor_type": e.actor_type.value
                    if hasattr(e.actor_type, "value")
                    else e.actor_type,
                    "actor_id": e.actor_id,
                    "event_type": e.event_type,
                    "payload": e.payload,
                }
                for e in audit_entries
            ],
            "event_types": event_types,
            "current_event_type": event_type,
            "verification": {
                "valid": verification.valid,
                "verified_entries": verification.verified_entries,
                "error": verification.error_message,
            },
            "feedback_url": _settings.feedback_url,
        },
    )


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(
    request: Request,
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Settings page."""
    result = await db.execute(select(ExchangeAccount).order_by(ExchangeAccount.name))
    accounts = list(result.scalars().all())

    webhooks_list = await list_webhooks(db)

    return templates.TemplateResponse(
        request,
        "settings.html",
        {
            "request": request,
            "admin": admin,
            "accounts": [
                {
                    "id": str(a.id),
                    "name": a.name,
                    "exchange_id": a.exchange_id,
                    "withdrawals_disabled_attested": a.withdrawals_disabled_attested,
                    "sandbox": a.sandbox,
                }
                for a in accounts
            ],
            "webhooks": [
                {
                    "id": str(w.id),
                    "name": w.name,
                    "url": w.url,
                    "events": w.events,
                    "enabled": w.enabled,
                    "last_triggered_at": w.last_triggered_at,
                    "last_status_code": w.last_status_code,
                }
                for w in webhooks_list
            ],
            "feedback_url": _settings.feedback_url,
        },
    )


@router.post("/settings/webhooks")
async def create_webhook_route(
    request: Request,
    name: Annotated[str, Form()],
    url: Annotated[str, Form()],
    events: Annotated[str, Form()],
    secret: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Create a webhook."""
    verify_csrf(request, admin, csrf_token)

    event_list = [e.strip() for e in events.split(",") if e.strip()]

    await create_webhook(db, name, url, event_list, secret or None)
    await db.commit()

    return RedirectResponse(url="/dashboard/settings", status_code=302)


@router.post("/settings/webhooks/{webhook_id}/delete")
async def delete_webhook_route(
    request: Request,
    webhook_id: UUID,
    csrf_token: Annotated[str, Form()],
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Delete a webhook."""
    verify_csrf(request, admin, csrf_token)

    await delete_webhook(db, webhook_id)
    await db.commit()

    return RedirectResponse(url="/dashboard/settings", status_code=302)


@router.post("/settings/webhooks/{webhook_id}/toggle")
async def toggle_webhook_route(
    request: Request,
    webhook_id: UUID,
    csrf_token: Annotated[str, Form()],
    admin: AdminSessionInfo = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Toggle webhook enabled state."""
    verify_csrf(request, admin, csrf_token)

    from gateway.services.webhooks import get_webhook

    webhook = await get_webhook(db, webhook_id)
    if webhook:
        await update_webhook(db, webhook_id, enabled=not webhook.enabled)
        await db.commit()

    return RedirectResponse(url="/dashboard/settings", status_code=302)

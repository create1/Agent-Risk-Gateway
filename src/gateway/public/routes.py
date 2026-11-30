"""Public signup and the customer page.

Signup creates a paper agent and shows the token once.
The customer page accepts that token and does not require an admin session.
"""

from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import urlparse

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from gateway.auth.tokens import validate_token
from gateway.dashboard.routes import templates
from gateway.db.session import get_session
from gateway.logging import get_logger
from gateway.redaction import register_secret
from gateway.services.free_tier import (
    SignupError,
    SignupResult,
    enforce_signup_rate,
    free_tier_limits,
    load_customer_account,
    normalize_agent_name,
    signup_free_agent,
)
from gateway.settings import get_settings

logger = get_logger(__name__)

router = APIRouter()

ACCOUNT_COOKIE = "gw_account_token"
_SIGNUP_STATUS = {
    "INVALID_NAME": 400,
    "NAME_TAKEN": 409,
    "RATE_LIMITED": 429,
}


def reject_cross_site(request: Request) -> None:
    """Refuse a form post whose Origin or Referer is a different host.

    Missing Origin and Referer are allowed so same-host clients that do not
    send them still work. A present value that does not match Host is refused.
    """
    host = request.headers.get("host")
    if not host:
        raise HTTPException(status_code=403, detail="Cross-site request blocked")

    origin = request.headers.get("origin")
    if origin is not None:
        if urlparse(origin).netloc != host:
            raise HTTPException(status_code=403, detail="Cross-site request blocked")
        return

    referer = request.headers.get("referer")
    if referer and urlparse(referer).netloc != host:
        raise HTTPException(status_code=403, detail="Cross-site request blocked")


def _client_key(request: Request) -> str:
    """Return the direct client address. Forwarded headers are not trusted."""
    if request.client is None or not request.client.host:
        return "unknown"
    return request.client.host


def _no_store(response: Response) -> Response:
    """Mark a response so a token is not cached or sent as a referrer."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _set_account_cookie(
    response: Response,
    request: Request,
    token: str,
    expires_at: datetime,
) -> None:
    """Store the agent token in an HttpOnly cookie. Later pages do not repeat it."""
    remaining = int((expires_at - datetime.now(UTC)).total_seconds())
    response.set_cookie(
        key=ACCOUNT_COOKIE,
        value=token,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        max_age=max(remaining, 0),
        path="/account",
    )


def _clear_account_cookie(response: Response, request: Request) -> None:
    """Remove the customer cookie using the same attributes it was set with."""
    response.delete_cookie(
        key=ACCOUNT_COOKIE,
        path="/account",
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
    )


def _feedback_url() -> str:
    """Return the configured feedback link."""
    return get_settings().feedback_url


def _signup_page(request: Request, error: str | None, status_code: int = 200) -> Response:
    """Render the signup form."""
    return templates.TemplateResponse(
        request,
        "signup.html",
        {
            "request": request,
            "error": error,
            "limits": free_tier_limits(),
            "feedback_url": _feedback_url(),
        },
        status_code=status_code,
    )


def _login_page(request: Request, error: str | None, status_code: int = 200) -> Response:
    """Render the token form. No admin username or password is asked for."""
    return _no_store(
        templates.TemplateResponse(
            request,
            "account_login.html",
            {
                "request": request,
                "error": error,
                "feedback_url": _feedback_url(),
            },
            status_code=status_code,
        )
    )


def _presented_token(request: Request) -> tuple[str, str] | None:
    """Return ``(source, token)`` from the Authorization header or the cookie.

    The query string is ignored. A non-Bearer Authorization header is invalid.
    """
    header = request.headers.get("authorization")
    if header is not None:
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "bearer" or not value.strip():
            return ("bearer", "")
        return ("bearer", value.strip())

    cookie = request.cookies.get(ACCOUNT_COOKIE)
    if cookie:
        return ("cookie", cookie)
    return None


@router.get("/signup")
async def signup_form(request: Request) -> Response:
    """Show the signup form."""
    return _signup_page(request, None)


@router.post("/signup")
async def signup_submit(
    request: Request,
    name: Annotated[str, Form()],
) -> Response:
    """Create a paper agent and show its token once."""
    reject_cross_site(request)
    try:
        normalize_agent_name(name)
        enforce_signup_rate(_client_key(request))
    except SignupError as exc:
        return _signup_page(request, exc.message, _SIGNUP_STATUS.get(exc.code, 400))

    async with get_session() as db:
        try:
            result = await signup_free_agent(db, name)
        except SignupError as exc:
            await db.rollback()
            return _signup_page(request, exc.message, _SIGNUP_STATUS.get(exc.code, 400))

        register_secret(result.token)
        logger.info(
            "free_tier_signup",
            agent_id=str(result.agent_id),
            agent_name=result.agent_name,
            token_prefix=result.token_prefix,
        )
        response = _done_page(request, result)
        _set_account_cookie(response, request, result.token, result.expires_at)
        return response


def _done_page(request: Request, result: SignupResult) -> Response:
    """Render the one-time token page."""
    response = templates.TemplateResponse(
        request,
        "signup_done.html",
        {
            "request": request,
            "token": result.token,
            "agent_name": result.agent_name,
            "token_prefix": result.token_prefix,
            "expires_at": result.expires_at,
            "limits": free_tier_limits(),
            "feedback_url": _feedback_url(),
        },
    )
    return _no_store(response)


@router.get("/account")
async def account_page(request: Request) -> Response:
    """Show the customer page for the presented token, or the token form."""
    if "token" in request.query_params:
        return _login_page(
            request,
            "Put the token in the form or the Authorization header. "
            "It cannot be passed in the URL.",
            status_code=400,
        )

    presented = _presented_token(request)
    if presented is None:
        return _login_page(request, None)

    source, raw = presented
    async with get_session() as db:
        info = await validate_token(db, raw, required_scope="read")
        if info is None:
            response = _login_page(request, "That token is invalid or expired.", status_code=401)
            if source == "cookie":
                _clear_account_cookie(response, request)
            return response

        try:
            account = await load_customer_account(db, info)
        except SignupError:
            response = _login_page(request, "That token is invalid or expired.", status_code=401)
            if source == "cookie":
                _clear_account_cookie(response, request)
            return response

        response = templates.TemplateResponse(
            request,
            "account.html",
            {
                "request": request,
                "account": account,
                "limits": account.limits,
                "feedback_url": _feedback_url(),
            },
        )
        return _no_store(response)


@router.post("/account")
async def account_login(
    request: Request,
    token: Annotated[str, Form()],
) -> Response:
    """Accept a pasted token and start the customer session."""
    reject_cross_site(request)
    raw = token.strip()
    async with get_session() as db:
        info = await validate_token(db, raw, required_scope="read")
        if info is None:
            await db.rollback()
            return _login_page(request, "That token is invalid or expired.", status_code=401)

        response = RedirectResponse(url="/account", status_code=303)
        _set_account_cookie(response, request, raw, info.expires_at)
        return response


@router.post("/account/logout")
async def account_logout(request: Request) -> Response:
    """Clear the customer cookie. The token itself stays valid."""
    reject_cross_site(request)
    response = RedirectResponse(url="/account", status_code=303)
    _clear_account_cookie(response, request)
    return response

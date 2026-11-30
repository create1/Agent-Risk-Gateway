"""Free-tier policy, signup validation, and public pages that do not touch the database."""

import inspect
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.requests import Request

from gateway.public.routes import reject_cross_site, router
from gateway.services.free_tier import (
    FREE_TIER_EXCHANGE_ACCOUNT,
    SignupError,
    enforce_signup_rate,
    free_tier_limits,
    free_tier_policy,
    limits_from_policy,
    normalize_agent_name,
    reset_signup_rates,
    signup_free_agent,
)
from gateway.services.policy_loader import load_policy_from_yaml

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _reset_rates() -> None:
    reset_signup_rates()


def test_free_tier_policy_is_paper_with_tight_caps() -> None:
    """Signup policy is paper, two symbols, and tighter than the example agent."""
    example = load_policy_from_yaml(ROOT / "config" / "agents" / "example-agent.yaml")
    policy = free_tier_policy("Ada-1")

    assert policy.agent == "ada-1"
    assert policy.mode == "paper"
    assert policy.exchange_account == FREE_TIER_EXCHANGE_ACCOUNT
    assert policy.rules.allowed_symbols == ["BTC/USD", "ETH/USD"]
    assert policy.rules.allowed_sides == ["buy", "sell"]
    assert policy.rules.allow_short is False
    assert policy.allocation_usd == Decimal("100")
    assert policy.rules.max_order_notional_usd == Decimal("25")
    assert policy.rules.daily_notional_cap_usd == Decimal("100")
    assert policy.rules.daily_realized_loss_cap_usd == Decimal("20")
    assert policy.rules.max_position_notional_usd == Decimal("50")
    assert policy.rules.max_open_orders == 2
    assert policy.rules.max_orders_per_minute == 2
    assert policy.rules.max_order_notional_usd < example.rules.max_order_notional_usd
    assert policy.rules.daily_notional_cap_usd < example.rules.daily_notional_cap_usd
    assert policy.allocation_usd < example.allocation_usd
    assert policy.rules.max_position_notional_usd < example.rules.max_position_notional_usd
    assert limits_from_policy(policy) == free_tier_limits()
    assert "mode" not in inspect.signature(signup_free_agent).parameters
    assert list(inspect.signature(free_tier_policy).parameters) == ["agent_name"]


@pytest.mark.parametrize(
    "name",
    ["ab", "paper-bot", "A1", "a" * 32, "Ada-Bot"],
)
def test_accepts_simple_names(name: str) -> None:
    """A short letter-led name is stored in lowercase."""
    assert normalize_agent_name(name) == name.strip().lower()


@pytest.mark.parametrize(
    "name",
    ["", " ", "a", "a" * 33, "1bot", "has space", "../x", "<script>", "a-", "admin", "system"],
)
def test_rejects_unsafe_names(name: str) -> None:
    """Names that are empty, reserved, or not plain labels are refused."""
    with pytest.raises(SignupError) as caught:
        normalize_agent_name(name)
    assert caught.value.code == "INVALID_NAME"


def test_signup_rate_limit_is_per_address() -> None:
    """One address is capped. A different address is not."""
    enforce_signup_rate("203.0.113.5")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("gateway.services.free_tier.FREE_TIER_SIGNUPS_PER_HOUR", 1)
        with pytest.raises(SignupError) as caught:
            enforce_signup_rate("203.0.113.5")
        assert caught.value.code == "RATE_LIMITED"
        enforce_signup_rate("203.0.113.6")


def test_signup_tracker_fails_closed_when_full() -> None:
    """A full tracker refuses a new address instead of forgetting the cap."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("gateway.services.free_tier.MAX_TRACKED_SIGNUP_KEYS", 1)
        enforce_signup_rate("one")
        with pytest.raises(SignupError) as caught:
            enforce_signup_rate("two")
    assert caught.value.code == "RATE_LIMITED"


def _request(headers: dict[str, str]) -> Request:
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/signup",
        "raw_path": b"/signup",
        "query_string": b"",
        "headers": [(key.lower().encode(), value.encode()) for key, value in headers.items()],
        "client": ("127.0.0.1", 9),
        "server": ("testserver", 80),
    }
    return Request(scope)


def test_cross_site_form_posts_are_refused() -> None:
    """A foreign Origin or Referer is blocked. A missing one is allowed."""
    with pytest.raises(HTTPException) as foreign:
        reject_cross_site(_request({"host": "testserver", "origin": "https://evil.example"}))
    assert foreign.value.status_code == 403

    with pytest.raises(HTTPException) as referred:
        reject_cross_site(
            _request({"host": "testserver", "referer": "https://evil.example/signup"})
        )
    assert referred.value.status_code == 403

    with pytest.raises(HTTPException) as missing_host:
        reject_cross_site(_request({}))
    assert missing_host.value.status_code == 403

    reject_cross_site(_request({"host": "testserver", "origin": "http://testserver"}))
    reject_cross_site(_request({"host": "testserver"}))


def test_public_routes_are_only_signup_and_account() -> None:
    """The public router has no billing, key, or live-trading endpoints."""
    paths = {route.path for route in router.routes if isinstance(route, APIRoute)}
    assert paths == {"/signup", "/account", "/account/logout"}
    text = (ROOT / "src" / "gateway" / "public" / "routes.py").read_text()
    text += (ROOT / "src" / "gateway" / "services" / "free_tier.py").read_text()
    for name in ("signup.html", "signup_done.html", "account.html", "account_login.html"):
        text += (ROOT / "src" / "gateway" / "dashboard" / "templates" / name).read_text()
    lowered = text.lower()
    for banned in ("stripe", "billing", "card_number", "api_key", "deposit_address"):
        assert banned not in lowered


def test_signup_form_collects_only_a_name() -> None:
    """The signup page shows the caps and has no mode, key, or payment field."""
    from gateway.main import app

    with TestClient(app) as client:
        page = client.get("/signup")

    assert page.status_code == 200
    assert "BTC/USD" in page.text
    assert "ETH/USD" in page.text
    assert "$25.00" in page.text
    assert "$100.00" in page.text
    assert "$20.00" in page.text
    assert "$50.00" in page.text
    assert 'name="name"' in page.text
    assert 'name="mode"' not in page.text
    assert 'class="badge badge-live"' not in page.text
    names = set(re.findall(r"<input[^>]*name=\"([^\"]+)\"", page.text))
    assert names == {"name"}


def test_invalid_signup_and_cross_site_post_do_not_need_a_stored_agent() -> None:
    """Bad names and foreign posts are refused before a database write."""
    from gateway.main import app

    with TestClient(app) as client:
        invalid = client.post(
            "/signup",
            data={"name": "../x"},
            headers={"origin": "http://testserver"},
        )
        foreign = client.post(
            "/signup",
            data={"name": "ab"},
            headers={"origin": "https://evil.example"},
        )
        account = client.get("/account")
        leaked = "gw_this-must-not-appear-in-the-page"
        query = client.get("/account", params={"token": leaked})
        logout = client.post("/account/logout", follow_redirects=False)
        foreign_login = client.post(
            "/account",
            data={"token": "gw_not-real"},
            headers={"origin": "https://evil.example"},
        )
        foreign_logout = client.post(
            "/account/logout",
            headers={"origin": "https://evil.example"},
            follow_redirects=False,
        )

    assert invalid.status_code == 400
    assert "2-32 characters" in invalid.text
    assert foreign.status_code == 403
    assert account.status_code == 200
    assert 'name="token"' in account.text
    assert 'name="username"' not in account.text
    assert 'name="password"' not in account.text
    assert "/dashboard/login" not in account.headers.get("location", "")
    assert query.status_code == 400
    assert leaked not in query.text
    assert logout.status_code == 303
    assert logout.headers["location"] == "/account"
    assert foreign_login.status_code == 403
    assert foreign_logout.status_code == 403


def test_route_rate_limit_refuses_before_creating_an_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """A capped address gets the signup form back and no token."""
    from gateway.main import app

    monkeypatch.setattr("gateway.services.free_tier.FREE_TIER_SIGNUPS_PER_HOUR", 0)
    with TestClient(app) as client:
        page = client.post("/signup", data={"name": "ab"})

    assert page.status_code == 429
    assert "Too many signups" in page.text
    assert 'id="agent-token"' not in page.text


def test_token_page_shows_the_token_and_the_account_page_does_not() -> None:
    """The one-time template contains the token. The customer template does not."""
    from gateway.dashboard.routes import templates
    from gateway.services.free_tier import CustomerAccount, LimitView

    request = SimpleNamespace(url=SimpleNamespace(path="/signup"))
    token = "gw_unit_test_token_value_shown_once"
    done = templates.get_template("signup_done.html").render(
        request=request,
        token=token,
        agent_name="ada",
        token_prefix="unit_tes",
        expires_at=datetime.now(UTC) + timedelta(days=30),
        limits=free_tier_limits(),
        feedback_url="https://example.test/feedback",
    )
    account = CustomerAccount(
        agent_id="agent-1",
        agent_name="ada",
        mode="paper",
        status="active",
        policy_version=1,
        policy_available=True,
        limits=LimitView(
            symbols=["BTC/USD", "ETH/USD"],
            allocation_usd=Decimal("100"),
            max_order_notional_usd=Decimal("25"),
            daily_notional_cap_usd=Decimal("100"),
            daily_realized_loss_cap_usd=Decimal("20"),
            max_position_notional_usd=Decimal("50"),
            max_open_orders=2,
            max_orders_per_minute=2,
            allow_short=False,
        ),
        token_prefix="unit_tes",
        token_expires_at=datetime.now(UTC) + timedelta(days=30),
        orders=[],
        decisions=[],
    )
    page = templates.get_template("account.html").render(
        request=SimpleNamespace(url=SimpleNamespace(path="/account")),
        account=account,
        limits=account.limits,
        feedback_url="https://example.test/feedback",
    )

    assert "Save this token now. It cannot be shown again." in done
    assert token in done
    assert ">paper<" in done
    assert token not in page
    assert "No orders yet" in page
    assert "No decisions yet" in page
    assert "Promote" not in page
    assert 'name="api_key"' not in page

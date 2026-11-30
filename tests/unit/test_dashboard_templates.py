"""Dashboard template call shape and Decimal percentage bars."""

import ast
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from starlette.requests import Request

from gateway.dashboard.routes import templates

ROOT = Path(__file__).resolve().parents[2]


def _is_template_response(func: ast.expr) -> bool:
    if isinstance(func, ast.Attribute):
        return func.attr == "TemplateResponse"
    if isinstance(func, ast.Name):
        return func.id == "TemplateResponse"
    return False


def _request(path: str) -> Request:
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
    )


def _render(template_name: str, **context: object) -> str:
    request = SimpleNamespace(url=SimpleNamespace(path=context.pop("_path", "/dashboard")))
    admin = SimpleNamespace(username="ops", csrf_token="test-csrf")
    context.setdefault("request", request)
    context.setdefault("admin", admin)
    context.setdefault("feedback_url", "https://example.test/feedback")
    return templates.get_template(template_name).render(context)


def test_template_response_calls_pass_request_then_name():
    """Every TemplateResponse call is (request, template name, context)."""
    offenders: list[str] = []
    calls = 0
    for path in ROOT.rglob("*.py"):
        if any(part in {".venv", "site-packages", "__pycache__"} for part in path.parts):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not _is_template_response(node.func):
                continue
            calls += 1
            first = node.args[0] if node.args else None
            second = node.args[1] if len(node.args) > 1 else None
            name_ok = isinstance(first, ast.Name) and first.id == "request"
            template_ok = (
                isinstance(second, ast.Constant)
                and isinstance(second.value, str)
                and second.value.endswith(".html")
            )
            if not name_ok or not template_ok:
                offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")

    assert calls >= 9
    assert offenders == []


def test_login_template_renders_with_request_first():
    """Rendering login.html with the current Starlette signature succeeds."""
    request = _request("/dashboard/login")
    response = templates.TemplateResponse(
        request,
        "login.html",
        {
            "request": request,
            "is_setup": True,
            "error": None,
            "feedback_url": "https://example.test/feedback",
        },
    )
    body = response.body.decode()
    assert response.status_code == 200
    assert "Setup Admin Account" in body

    failed = templates.TemplateResponse(
        request,
        "login.html",
        {
            "request": request,
            "is_setup": False,
            "error": "Invalid username or password",
            "feedback_url": "https://example.test/feedback",
        },
        status_code=401,
    )
    assert failed.status_code == 401
    assert "Invalid username or password" in failed.body.decode()


def test_overview_caps_decimal_notional_bar_without_iterating() -> None:
    """Today's notional and the daily cap are Decimals.

    Jinja's min filter iterates its input, so pct|min(100) raised
    TypeError: 'decimal.Decimal' object is not iterable and the overview
    page returned HTTP 500 {"error":{"code":"INTERNAL",...}}.
    """
    html = _render(
        "overview.html",
        global_kill_engaged=False,
        pending_approvals=0,
        agents=[
            {
                "id": "agent-over",
                "name": "over-cap",
                "mode": "paper",
                "status": "active",
                "killed": False,
                "today_notional": Decimal("2500"),
                "daily_cap": Decimal("2000"),
                "allocation": Decimal("10000"),
                "open_orders": 1,
            },
            {
                "id": "agent-under",
                "name": "under-cap",
                "mode": "paper",
                "status": "active",
                "killed": False,
                "today_notional": Decimal("500"),
                "daily_cap": Decimal("2000"),
                "allocation": Decimal("10000"),
                "open_orders": 0,
            },
            {
                "id": "agent-zero",
                "name": "zero-cap",
                "mode": "paper",
                "status": "active",
                "killed": False,
                "today_notional": Decimal("0"),
                "daily_cap": Decimal("0"),
                "allocation": Decimal("500"),
                "open_orders": 0,
            },
        ],
    )

    assert "$2,500.00 / $2,000.00" in html
    assert "$500.00 / $2,000.00" in html
    assert "$0.00 / $0.00" in html
    assert "Allocation: $10,000.00" in html
    assert "Allocation: $500.00" in html
    assert 'style="width: 100%"' in html
    assert 'style="width: 25.00%"' in html
    assert 'style="width: 0%"' in html


def test_agent_detail_promotion_bars_do_not_iterate_percentages() -> None:
    """Promotion progress bars must render when the ratio exceeds 100."""
    criteria = SimpleNamespace(
        paper_days_met=True,
        actual_paper_days=10,
        min_paper_days=7,
        paper_trades_met=False,
        actual_paper_trades=5,
        min_paper_trades=20,
        drawdown_met=True,
        actual_drawdown_pct=Decimal("1.5"),
        max_paper_drawdown_pct=Decimal("10"),
        exchange_account_valid=True,
        all_criteria_met=False,
    )
    html = _render(
        "agent_detail.html",
        _path="/dashboard/agents/agent-1",
        agent={
            "id": "agent-1",
            "name": "paper-bot",
            "mode": "paper",
            "status": "active",
            "killed": False,
            "policy_version": 1,
        },
        policy_yaml="allocation_usd: '2000'\n",
        tokens=[],
        promotion_criteria=criteria,
    )

    assert "10 / 7" in html
    assert "5 / 20" in html
    assert "1.5% / 10%" in html
    assert 'style="width: 100%"' in html
    assert 'style="width: 25.0%"' in html

"""Regression tests for dashboard templates that display policy money."""

from decimal import Decimal
from types import SimpleNamespace

from gateway.dashboard.routes import templates


def _render(template_name: str, **context: object) -> str:
    request = SimpleNamespace(url=SimpleNamespace(path=context.pop("_path", "/dashboard")))
    admin = SimpleNamespace(username="ops", csrf_token="test-csrf")
    context.setdefault("request", request)
    context.setdefault("admin", admin)
    context.setdefault("feedback_url", "https://example.test/feedback")
    return templates.get_template(template_name).render(context)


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

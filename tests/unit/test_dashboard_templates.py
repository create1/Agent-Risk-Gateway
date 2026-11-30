"""Dashboard templates must use Starlette's (request, name, context) call shape."""

import ast
from pathlib import Path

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

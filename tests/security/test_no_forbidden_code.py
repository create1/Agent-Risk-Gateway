"""Security tests for forbidden code patterns."""

import ast
import os
from pathlib import Path

import pytest


SRC_DIR = Path(__file__).parent.parent.parent / "src"


def get_python_files(directory: Path) -> list[Path]:
    """Get all Python files in directory recursively."""
    return list(directory.rglob("*.py"))


class TestNoForbiddenPatterns:
    """Tests that forbidden patterns are not present in source code."""

    def test_no_withdraw_methods(self):
        """No withdraw/transfer/deposit methods should be called."""
        forbidden_patterns = [
            r"\.withdraw\(",
            r"\.transfer\(",
            r"\.fetch_deposit_address\(",
            r"\.fetchDepositAddress\(",
            r"\.create_deposit_address\(",
            r"\.createDepositAddress\(",
        ]

        import re
        violations = []

        for py_file in get_python_files(SRC_DIR):
            content = py_file.read_text()
            for pattern in forbidden_patterns:
                if re.search(pattern, content):
                    violations.append(f"{py_file}: matches '{pattern}'")

        if violations:
            pytest.fail(
                f"Forbidden patterns found:\n" + "\n".join(violations)
            )

    def test_create_order_only_in_orders_service(self):
        """create_order should only be called in services/orders.py."""
        allowed_files = [
            "services/orders.py",
            "exchanges/paper.py",
            "exchanges/adapter.py",
        ]

        violations = []

        for py_file in get_python_files(SRC_DIR):
            relative = str(py_file.relative_to(SRC_DIR / "gateway"))

            if any(allowed in relative for allowed in allowed_files):
                continue

            content = py_file.read_text()

            if "create_order(" in content and "def create_order" not in content:
                violations.append(f"{py_file}: calls create_order()")

        if violations:
            pytest.fail(
                f"create_order() called outside allowed modules:\n" + "\n".join(violations)
            )

    def test_no_print_statements(self):
        """No print statements in production code."""
        violations = []

        for py_file in get_python_files(SRC_DIR):
            try:
                tree = ast.parse(py_file.read_text())
                for node in ast.walk(tree):
                    if isinstance(node, ast.Call):
                        if isinstance(node.func, ast.Name) and node.func.id == "print":
                            violations.append(f"{py_file}:{node.lineno}: print()")
            except SyntaxError:
                pass

        if violations:
            pytest.fail(
                f"print() statements found:\n" + "\n".join(violations)
            )

    def test_no_bare_except(self):
        """No bare except clauses."""
        violations = []

        for py_file in get_python_files(SRC_DIR):
            try:
                tree = ast.parse(py_file.read_text())
                for node in ast.walk(tree):
                    if isinstance(node, ast.ExceptHandler):
                        if node.type is None:
                            violations.append(f"{py_file}:{node.lineno}: bare except")
            except SyntaxError:
                pass

        if violations:
            pytest.fail(
                f"Bare except clauses found:\n" + "\n".join(violations)
            )


class TestStdioImportSafety:
    """Tests that stdio module doesn't import sensitive modules."""

    def test_stdio_no_db_import(self):
        """stdio module must not import db."""
        stdio_file = SRC_DIR / "gateway" / "mcp_server" / "stdio.py"
        if not stdio_file.exists():
            pytest.skip("stdio.py not found")

        content = stdio_file.read_text()

        forbidden_imports = [
            "from gateway.db",
            "import gateway.db",
            "from gateway.secrets",
            "import gateway.secrets",
            "from gateway.exchanges",
            "import gateway.exchanges",
        ]

        violations = []
        for imp in forbidden_imports:
            if imp in content:
                violations.append(imp)

        if violations:
            pytest.fail(
                f"stdio.py imports forbidden modules:\n" + "\n".join(violations)
            )

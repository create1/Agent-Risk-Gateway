"""Tests for gw doctor diagnostics."""

import pytest

from cli.doctor import CheckResult, DiagnosticReport


class TestCheckResult:
    """Tests for CheckResult."""

    def test_passed_result(self) -> None:
        """Passed result should have correct attributes."""
        result = CheckResult(
            name="Test Check",
            passed=True,
            message="All good",
        )
        
        assert result.name == "Test Check"
        assert result.passed is True
        assert result.message == "All good"
        assert result.details is None

    def test_failed_result_with_details(self) -> None:
        """Failed result can include details."""
        result = CheckResult(
            name="Database",
            passed=False,
            message="Connection failed",
            details="Check DATABASE_URL",
        )
        
        assert result.passed is False
        assert result.details == "Check DATABASE_URL"


class TestDiagnosticReport:
    """Tests for DiagnosticReport."""

    def test_empty_report(self) -> None:
        """Empty report should show all passed."""
        report = DiagnosticReport()
        
        assert report.passed_count == 0
        assert report.failed_count == 0
        assert report.all_passed is True

    def test_add_checks(self) -> None:
        """Adding checks should update counts."""
        report = DiagnosticReport()
        
        report.add(CheckResult("Check 1", True, "OK"))
        report.add(CheckResult("Check 2", True, "OK"))
        report.add(CheckResult("Check 3", False, "Failed"))
        
        assert report.passed_count == 2
        assert report.failed_count == 1
        assert report.all_passed is False

    def test_all_passed(self) -> None:
        """all_passed should be True when no failures."""
        report = DiagnosticReport()
        
        report.add(CheckResult("Check 1", True, "OK"))
        report.add(CheckResult("Check 2", True, "OK"))
        
        assert report.all_passed is True

    def test_checks_list(self) -> None:
        """checks should contain all added results."""
        report = DiagnosticReport()
        
        check1 = CheckResult("Check 1", True, "OK")
        check2 = CheckResult("Check 2", False, "Failed")
        
        report.add(check1)
        report.add(check2)
        
        assert len(report.checks) == 2
        assert check1 in report.checks
        assert check2 in report.checks


class TestDoctorChecks:
    """Tests for individual doctor checks."""

    async def test_python_version_check(self) -> None:
        """Python version check should pass on 3.12+."""
        from cli.doctor import check_python_version
        
        result = await check_python_version()
        
        # We're running on 3.12+, so this should pass
        assert result.passed is True
        assert "Python" in result.message

    async def test_mcp_version_check(self) -> None:
        """MCP version check should verify minimum version."""
        from cli.doctor import check_mcp_version
        
        result = await check_mcp_version()
        
        # MCP is installed, so we should get some result
        assert result.name == "MCP SDK version"
        # Result depends on installed version

    async def test_dependencies_check(self) -> None:
        """Dependencies check should find installed packages."""
        from cli.doctor import check_dependencies
        
        result = await check_dependencies()
        
        assert result.name == "Dependencies"
        # Should pass if all deps are installed
        assert result.passed is True
        assert "fastapi" in result.details.lower()

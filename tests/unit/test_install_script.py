"""Tests for install.sh script validation."""

import subprocess
from pathlib import Path

import pytest


class TestInstallScript:
    """Tests for install.sh."""

    @pytest.fixture
    def install_script(self) -> Path:
        """Get path to install script."""
        return Path(__file__).parent.parent.parent / "install.sh"

    def test_script_exists(self, install_script: Path) -> None:
        """Install script should exist."""
        assert install_script.exists()

    def test_script_is_executable(self, install_script: Path) -> None:
        """Install script should be executable."""
        import os
        import stat
        
        mode = os.stat(install_script).st_mode
        assert mode & stat.S_IXUSR  # Owner can execute

    def test_script_syntax_valid(self, install_script: Path) -> None:
        """Install script should have valid bash syntax."""
        result = subprocess.run(
            ["bash", "-n", str(install_script)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, f"Syntax error: {result.stderr}"

    def test_script_has_shebang(self, install_script: Path) -> None:
        """Install script should have proper shebang."""
        content = install_script.read_text()
        assert content.startswith("#!/bin/bash")

    def test_script_uses_set_e(self, install_script: Path) -> None:
        """Install script should use set -e for error handling."""
        content = install_script.read_text()
        assert "set -e" in content

    def test_help_option(self, install_script: Path) -> None:
        """Install script should support --help."""
        result = subprocess.run(
            ["bash", str(install_script), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0
        assert "Usage" in result.stdout

    def test_script_checks_prerequisites(self, install_script: Path) -> None:
        """Install script should check for required tools."""
        content = install_script.read_text()
        
        # Should check for git
        assert "git" in content
        # Should check for docker
        assert "docker" in content

    def test_script_generates_secrets(self, install_script: Path) -> None:
        """Install script should generate secure secrets."""
        content = install_script.read_text()
        
        # Should use openssl for secret generation
        assert "openssl rand" in content

    def test_no_hardcoded_passwords(self, install_script: Path) -> None:
        """Install script should not contain hardcoded passwords."""
        content = install_script.read_text()
        
        # Should not have example passwords in final version
        # Allow "password" as variable name or prompt text
        lines = content.split("\n")
        for line in lines:
            # Skip comments and variable names
            if line.strip().startswith("#"):
                continue
            # Check for suspicious hardcoded values
            assert "password123" not in line.lower()
            assert "secret123" not in line.lower()

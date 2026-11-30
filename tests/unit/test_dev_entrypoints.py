"""Locked development entry points."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_gw_script_points_at_cli_package():
    """The console script must import the installed cli package."""
    text = (ROOT / "pyproject.toml").read_text()
    assert 'gw = "cli.main:cli"' in text


def test_compose_opa_image_ignores_example_documents():
    """OPA must use a published tag and skip conflicting example YAML."""
    text = (ROOT / "docker-compose.yml").read_text()
    assert "image: openpolicyagent/opa:0.70.0" in text
    assert "--ignore=examples" in text
    assert '"/opa", "eval", "--fail", "true"' in text

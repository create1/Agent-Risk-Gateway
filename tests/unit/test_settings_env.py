"""Unknown environment values must not stop gateway startup."""

from gateway.settings import Settings


def test_unknown_env_values_are_ignored(monkeypatch, tmp_path):
    """POSTGRES_PASSWORD from the process and an env file is not a setting."""
    monkeypatch.setenv("POSTGRES_PASSWORD", "placeholder-not-used")
    env_file = tmp_path / "gateway.env"
    env_file.write_text("POSTGRES_PASSWORD=placeholder-not-used\n", encoding="utf-8")

    settings = Settings(_env_file=env_file)

    assert Settings.model_config.get("extra") == "ignore"
    assert "postgres_password" not in Settings.model_fields
    extra_keys = set((settings.model_extra or {}).keys())
    assert "postgres_password" not in extra_keys
    assert extra_keys == set()

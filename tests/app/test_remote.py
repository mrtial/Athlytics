import pytest

from app.main import create_app
from app.remote import RemoteConfig, RemoteConfigError, load_remote_config

KEY = "k" * 32
PASSWORD = "correct-horse-12"


def _env(data_dir, **overrides):
    env = {
        "ATHLYTICS_PUBLIC_URL": "https://x.fly.dev",
        "ATHLYTICS_MCP_API_KEY": KEY,
        "ATHLYTICS_ADMIN_USERNAME": "athlete",
        "ATHLYTICS_ADMIN_PASSWORD": PASSWORD,
        "ATHLYTICS_DB_PATH": str(data_dir / "athlytics.db"),
    }
    env.update(overrides)
    return {name: value for name, value in env.items() if value is not None}


@pytest.fixture
def remote_config(tmp_path):
    return load_remote_config(_env(tmp_path / "data"), tmp_path / "data")


@pytest.mark.parametrize("env", [{}, {"ATHLYTICS_PUBLIC_URL": ""}, {"ATHLYTICS_MCP_API_KEY": KEY}])
def test_remote_mode_is_off_without_a_public_url(env, tmp_path):
    assert load_remote_config(env, tmp_path) is None


def test_valid_settings_are_loaded(tmp_path):
    config = load_remote_config(_env(tmp_path, ATHLYTICS_PUBLIC_URL="https://x.fly.dev/"), tmp_path)

    assert config == RemoteConfig("https://x.fly.dev", KEY, "athlete", PASSWORD)


def test_admin_settings_are_optional(tmp_path):
    config = load_remote_config(
        _env(tmp_path, ATHLYTICS_ADMIN_USERNAME=None, ATHLYTICS_ADMIN_PASSWORD=None), tmp_path
    )

    assert config.admin_username is None
    assert config.admin_password is None


def test_whitespace_around_a_pasted_key_is_ignored(tmp_path):
    config = load_remote_config(_env(tmp_path, ATHLYTICS_MCP_API_KEY=f"  {KEY}\n"), tmp_path)

    assert config.mcp_api_key == KEY


@pytest.mark.parametrize("name, value", [
    ("ATHLYTICS_PUBLIC_URL", "http://insecure.example"),
    ("ATHLYTICS_PUBLIC_URL", "https://x.fly.dev/some-path"),
    ("ATHLYTICS_PUBLIC_URL", "https://x.fly.dev?query=1"),
    ("ATHLYTICS_PUBLIC_URL", "https://someone:secret@x.fly.dev"),
    ("ATHLYTICS_PUBLIC_URL", "https://[broken"),
    ("ATHLYTICS_PUBLIC_URL", "https://"),
    ("ATHLYTICS_MCP_API_KEY", None),
    ("ATHLYTICS_MCP_API_KEY", "s" * 31),
    ("ATHLYTICS_MCP_API_KEY", " " * 40),
    ("ATHLYTICS_MCP_API_KEY", "é" * 40),  # can't be sent in a header
    ("ATHLYTICS_MCP_API_KEY", "two words " * 5),
    ("ATHLYTICS_ADMIN_PASSWORD", "elevenchars"),
    ("ATHLYTICS_ADMIN_PASSWORD", None),
    ("ATHLYTICS_ADMIN_USERNAME", None),
    ("ATHLYTICS_DB_PATH", None),
    ("ATHLYTICS_DB_PATH", "/somewhere/else.db"),
])
def test_unsafe_settings_are_refused_by_name_without_showing_the_value(name, value, tmp_path):
    with pytest.raises(RemoteConfigError) as error:
        load_remote_config(_env(tmp_path, **{name: value}), tmp_path)

    assert name in str(error.value)
    if value:
        assert value.strip() == "" or value.strip() not in str(error.value)


def test_secrets_are_not_in_the_repr(remote_config):
    assert KEY not in repr(remote_config)
    assert PASSWORD not in repr(remote_config)


def test_remote_mode_forces_secure_cookies(remote_config, tmp_path, monkeypatch):
    monkeypatch.setenv("ATHLYTICS_SECURE_COOKIES", "false")

    assert create_app(tmp_path / "data", remote=remote_config).state.secure_cookies is True


def test_the_production_app_reads_remote_settings_from_the_environment(tmp_path, monkeypatch):
    from app.main import create_production_app

    monkeypatch.setenv("ATHLYTICS_DATA_DIR", str(tmp_path))
    for name, value in _env(tmp_path, ATHLYTICS_MCP_API_KEY="short").items():
        monkeypatch.setenv(name, value)

    with pytest.raises(RemoteConfigError, match="ATHLYTICS_MCP_API_KEY"):
        create_production_app()

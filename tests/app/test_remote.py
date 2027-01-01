import dataclasses

import pytest
from fastapi.testclient import TestClient

from app.auth import admin_exists, authenticate_admin, create_admin, create_admin_without_password
from app.db import ensure_app_schema
from app.main import create_app
from app.remote import RemoteConfig, RemoteConfigError, apply_admin_credentials, load_remote_config
from app.session import create_session, is_valid_session
from core.storage.db import connect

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


@pytest.mark.parametrize("env", [{}, {"ATHLYTICS_PUBLIC_URL": ""}, {"ATHLYTICS_MCP_API_KEY": " "}])
def test_remote_mode_is_off_without_a_public_url(env, tmp_path):
    assert load_remote_config(env, tmp_path) is None


@pytest.mark.parametrize("name", ["ATHLYTICS_MCP_API_KEY", "ATHLYTICS_ADMIN_USERNAME", "ATHLYTICS_ADMIN_PASSWORD"])
@pytest.mark.parametrize("url", [{}, {"ATHLYTICS_PUBLIC_URL": "  "}])
def test_a_forgotten_public_url_does_not_start_an_open_local_install(name, url, tmp_path):
    # Local mode can have no password, so falling back to it would publish the data.
    with pytest.raises(RemoteConfigError) as error:
        load_remote_config({name: "some-secret-value", **url}, tmp_path)

    assert "ATHLYTICS_PUBLIC_URL" in str(error.value)
    assert name in str(error.value)
    assert "some-secret-value" not in str(error.value)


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
    ("ATHLYTICS_PUBLIC_URL", "https:///"),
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


# --- Admin password -------------------------------------------------------


@pytest.fixture
def conn(tmp_path):
    conn = connect(tmp_path / "admin.db")
    ensure_app_schema(conn)
    yield conn
    conn.close()


def test_passwordless_admin_gets_the_password_and_old_sessions_end(conn, remote_config):
    create_admin_without_password(conn)
    old_session = create_session(conn)

    apply_admin_credentials(conn, remote_config)

    assert authenticate_admin(conn, "athlete", PASSWORD)
    assert not is_valid_session(conn, old_session)


def test_a_new_install_gets_its_admin(conn, remote_config):
    apply_admin_credentials(conn, remote_config)

    assert authenticate_admin(conn, "athlete", PASSWORD)


def test_restarting_with_the_same_password_keeps_sessions(conn, remote_config):
    apply_admin_credentials(conn, remote_config)
    session = create_session(conn)

    apply_admin_credentials(conn, remote_config)

    assert is_valid_session(conn, session)


@pytest.mark.parametrize("change", [{"admin_password": "another-horse-34"}, {"admin_username": "renamed"}])
def test_changed_credentials_replace_the_old_ones_and_end_sessions(change, conn, remote_config):
    apply_admin_credentials(conn, remote_config)
    session = create_session(conn)

    changed = dataclasses.replace(remote_config, **change)
    apply_admin_credentials(conn, changed)

    assert authenticate_admin(conn, changed.admin_username, changed.admin_password)
    assert not authenticate_admin(conn, "athlete", PASSWORD)
    assert not is_valid_session(conn, session)


def test_without_credentials_a_protected_admin_is_left_alone(conn, remote_config):
    create_admin(conn, "someone", "their-own-password")
    session = create_session(conn)

    apply_admin_credentials(conn, dataclasses.replace(remote_config, admin_username=None, admin_password=None))

    assert authenticate_admin(conn, "someone", "their-own-password")
    assert is_valid_session(conn, session)


@pytest.mark.parametrize("passwordless_admin", [True, False])
def test_without_credentials_an_unprotected_install_is_refused(passwordless_admin, conn, remote_config):
    if passwordless_admin:
        create_admin_without_password(conn)

    with pytest.raises(RemoteConfigError) as error:
        apply_admin_credentials(conn, dataclasses.replace(remote_config, admin_username=None, admin_password=None))

    assert "ATHLYTICS_ADMIN_USERNAME" in str(error.value)
    assert "ATHLYTICS_ADMIN_PASSWORD" in str(error.value)
    assert admin_exists(conn) is passwordless_admin


# --- The running app --------------------------------------------------------


@pytest.fixture
def remote_client(tmp_path, remote_config):
    # https, or the client would drop the secure session cookie.
    with TestClient(create_app(tmp_path / "data", remote=remote_config), base_url="https://x.fly.dev") as client:
        yield client


def _login(client, password):
    return client.post("/login", data={"username": "athlete", "password": password}, follow_redirects=False)


def test_a_stranger_cannot_claim_a_new_remote_install(remote_client):
    assert remote_client.post("/onboarding/admin", data={"protect": "no"}).status_code == 400
    response = remote_client.get("/dashboard", follow_redirects=False)
    assert response.headers["location"] == "/login"
    assert remote_client.get("/login", follow_redirects=False).status_code == 200


def test_first_login_on_a_new_remote_install_continues_onboarding(remote_client):
    response = remote_client.post("/login", data={"username": "athlete", "password": PASSWORD})

    assert response.status_code == 200
    assert response.url.path == "/onboarding/profile"


def test_ten_wrong_passwords_lock_login_but_not_existing_sessions(remote_client, tmp_path):
    assert _login(remote_client, PASSWORD).status_code == 303
    stranger = TestClient(remote_client.app, base_url="https://x.fly.dev")
    for _ in range(10):
        assert _login(stranger, "wrong-password").status_code == 401

    locked = _login(stranger, PASSWORD)

    assert locked.status_code == 429
    assert "Too many failed attempts. Try again in 15 minutes." in locked.text
    assert remote_client.get("/onboarding/profile", follow_redirects=False).status_code == 200


def test_local_mode_has_no_login_lock(tmp_path):
    client = TestClient(create_app(tmp_path / "local"))
    client.post("/onboarding/admin", data={"username": "athlete", "password": PASSWORD})
    for _ in range(11):
        assert _login(client, "wrong-password").status_code == 401

"""Remote mode: settings for running Athlytics on a public server.

Setting ATHLYTICS_PUBLIC_URL turns it on. Without it nothing here applies and
the app behaves as a local install. Error messages name the variable at
fault and never include its value, since they end up in server logs.
"""
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

from app.auth import authenticate_admin, get_admin, set_admin_password

PUBLIC_URL_VAR = "ATHLYTICS_PUBLIC_URL"
API_KEY_VAR = "ATHLYTICS_MCP_API_KEY"
USERNAME_VAR = "ATHLYTICS_ADMIN_USERNAME"
PASSWORD_VAR = "ATHLYTICS_ADMIN_PASSWORD"
DB_PATH_VAR = "ATHLYTICS_DB_PATH"

MIN_API_KEY_LENGTH = 32
MIN_PASSWORD_LENGTH = 12


class RemoteConfigError(RuntimeError):
    """Remote mode is on but its settings are missing or unsafe."""


@dataclass(frozen=True)
class RemoteConfig:
    public_url: str
    mcp_api_key: str = field(repr=False)
    admin_username: str | None = field(repr=False)
    admin_password: str | None = field(repr=False)


def load_remote_config(env: Mapping[str, str], data_dir: Path) -> RemoteConfig | None:
    """Returns None in local mode. Raises RemoteConfigError if remote mode is
    on and any setting is missing or unsafe, or if it looks like remote mode
    was meant: local mode can have no password, so a forgotten address would
    put an open install on the internet."""
    public_url = env.get(PUBLIC_URL_VAR, "").strip()
    if not public_url:
        for name in (API_KEY_VAR, USERNAME_VAR, PASSWORD_VAR):
            if env.get(name, "").strip():
                raise RemoteConfigError(
                    f"{name} is set but {PUBLIC_URL_VAR} is not. Set both to host Athlytics online, or neither to run it locally"
                )
        return None
    username, password = _admin_credentials(env)
    config = RemoteConfig(_checked_url(public_url), _checked_key(env), username, password)
    _check_db_path(env, data_dir)
    return config


def _checked_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        valid = (
            parts.scheme == "https" and parts.hostname and parts.path in ("", "/")
            and not (parts.query or parts.fragment or parts.username or parts.password)
        )
    except ValueError:
        valid = False
    if not valid:
        raise RemoteConfigError(
            f"{PUBLIC_URL_VAR} must be just an https:// address with no path, like https://your-app.fly.dev"
        )
    return url.rstrip("/")


def _checked_key(env: Mapping[str, str]) -> str:
    key = env.get(API_KEY_VAR, "").strip()
    if len(key) < MIN_API_KEY_LENGTH:
        raise RemoteConfigError(
            f"{API_KEY_VAR} must be at least {MIN_API_KEY_LENGTH} characters. Create one with: openssl rand -hex 32"
        )
    if not key.isascii() or not key.isprintable() or " " in key:
        raise RemoteConfigError(f"{API_KEY_VAR} must use plain letters, digits and symbols, with no spaces")
    return key


def _admin_credentials(env: Mapping[str, str]) -> tuple[str | None, str | None]:
    username = env.get(USERNAME_VAR, "").strip() or None
    password = env.get(PASSWORD_VAR, "").strip("\r\n") or None
    if (username is None) != (password is None):
        raise RemoteConfigError(f"Set both {USERNAME_VAR} and {PASSWORD_VAR}, or neither")
    if password is not None and len(password) < MIN_PASSWORD_LENGTH:
        raise RemoteConfigError(f"{PASSWORD_VAR} must be at least {MIN_PASSWORD_LENGTH} characters")
    return username, password


def _check_db_path(env: Mapping[str, str], data_dir: Path) -> None:
    # The MCP tools find the database through this variable, the web app
    # through its data folder. If they differ, Claude sees an empty database.
    db_path = env.get(DB_PATH_VAR, "")
    if not db_path or Path(db_path).resolve() != (Path(data_dir) / "athlytics.db").resolve():
        raise RemoteConfigError(f"{DB_PATH_VAR} must be athlytics.db inside the ATHLYTICS_DATA_DIR folder")


def apply_admin_credentials(conn: sqlite3.Connection, config: RemoteConfig) -> None:
    """Makes sure the admin has a password before the app takes requests.
    Setting different values later replaces the password, which is also how
    to reset a forgotten one."""
    if config.admin_username is None or config.admin_password is None:
        admin = get_admin(conn)
        if admin is None or not admin.password_protected:
            raise RemoteConfigError(f"The admin has no password yet. Set {USERNAME_VAR} and {PASSWORD_VAR}")
        return
    # A passwordless admin has an empty username, so it never authenticates.
    if not authenticate_admin(conn, config.admin_username, config.admin_password):
        set_admin_password(conn, config.admin_username, config.admin_password)

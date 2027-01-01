import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DOCKERFILE_PATH = PROJECT_ROOT / "Dockerfile"


def _dockerfile_text() -> str:
    return DOCKERFILE_PATH.read_text()


def test_dockerfile_exists():
    assert DOCKERFILE_PATH.is_file()


def test_dockerfile_uses_a_python_311_or_newer_base_image():
    text = _dockerfile_text()
    assert "FROM python:3.11" in text or "FROM python:3.12" in text


def test_dockerfile_exposes_port_8000():
    assert "EXPOSE 8000" in _dockerfile_text()


def test_dockerfile_default_command_runs_the_fastapi_app_via_uvicorn_factory():
    text = _dockerfile_text()
    assert "uvicorn" in text
    assert "app.main:create_production_app" in text
    assert "--factory" in text


def test_dockerfile_declares_a_healthcheck_against_an_unauthenticated_route():
    text = _dockerfile_text()
    assert "HEALTHCHECK" in text
    # /healthz, not /login: GET /login issues a new session for a
    # passwordless admin, so probing it every 30s bloated the session table.
    probe = text[text.index("HEALTHCHECK"):].split("\n\n", 1)[0]
    assert "/healthz" in probe
    assert "/login" not in probe


def test_dockerfile_does_not_start_the_mcp_server_as_the_default_command():
    # Design doc: the MCP server is launched on demand by the user's AI
    # client, never as a long-lived compose/container service.
    text = _dockerfile_text()
    cmd_lines = [line for line in text.splitlines() if line.startswith("CMD")]
    assert len(cmd_lines) == 1
    assert "mcp_server" not in cmd_lines[0]


def test_dockerignore_excludes_private_files():
    # COPY . . puts everything not listed here into the image. Docker matches
    # a plain "*.enc" in the top folder only, hence the "**/" prefixes.
    lines = (PROJECT_ROOT / ".dockerignore").read_text().splitlines()
    for entry in (
        "seed/", "data/", "docs/", ".claude/", "**/.garmin_tokens/", "**/garmin_tokens/",
        "**/fly.toml", "**/fly.secrets", "**/.env", "**/.env.*", "**/*.enc", "**/*.zip",
        # SQLite keeps recent rows in -wal/-shm files beside the database.
        "**/*.db", "**/*.db-*", "**/*.sqlite*", "**/*.sql", "**/*.sql.*",
    ):
        assert entry in lines, f"{entry} is missing from .dockerignore"


@pytest.mark.parametrize("path", [
    "fly.toml", "fly.secrets", ".env", ".env.local", "garmin_tokens/garmin_tokens.json", "x/garmin_credentials.enc",
    "athlytics.db", "athlytics.db-wal", "backup_20270101.sql",
])
def test_gitignore_excludes_private_files(path):
    result = subprocess.run(["git", "check-ignore", "--no-index", "-q", path], cwd=PROJECT_ROOT)
    assert result.returncode == 0, f"git would let {path} be committed"


def test_gitignore_keeps_the_example_env_file():
    result = subprocess.run(["git", "check-ignore", "--no-index", "-q", ".env.example"], cwd=PROJECT_ROOT)
    assert result.returncode == 1


def test_ci_fails_when_the_lock_file_is_out_of_date():
    # --frozen would ignore a pyproject.toml change that never reached uv.lock.
    workflow = (PROJECT_ROOT / ".github" / "workflows" / "tests.yml").read_text()
    assert "uv sync --locked" in workflow


def test_dockerfile_installs_from_the_lock_file():
    text = _dockerfile_text()
    assert "uv sync --frozen" in text
    assert "pip install --no-cache-dir ." not in text


def _docker_daemon_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        res = subprocess.run(["docker", "info"], capture_output=True, timeout=5)
        return res.returncode == 0
    except Exception:
        return False


@pytest.mark.skipif(not _docker_daemon_available(), reason="Docker daemon is not available in this environment")
def test_docker_build_succeeds():
    result = subprocess.run(
        ["docker", "build", "-t", "athlytics:test", str(PROJECT_ROOT)],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 0, result.stderr

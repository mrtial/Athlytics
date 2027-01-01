import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.remote import RemoteConfig
from app.settings import generate_api_token, set_api_token
from core.storage.db import connect

PASSWORD = "correct-horse-12"
KEY = "test-key-" + "k" * 32
CONFIG = RemoteConfig("https://x.fly.dev", KEY, "athlete", PASSWORD)
METRICS = "/api/data-sources/apple-health/metrics"
IMPORTS = ["/api/data-sources/apple-health/import", "/api/data-sources/strava/import"]
MB = 1024 * 1024


class _Upload:
    """A streamed request body that counts how much of it the app reads."""

    def __init__(self, megabytes, prefix=b""):
        self.megabytes, self.prefix, self.sent = megabytes, prefix, 0

    def __iter__(self):
        yield self.prefix
        for _ in range(self.megabytes):
            self.sent += 1
            yield b"a" * MB


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path, remote=CONFIG)


@pytest.fixture
def anonymous(app):
    return TestClient(app, base_url="https://x.fly.dev")


@pytest.fixture
def signed_in(app):
    client = TestClient(app, base_url="https://x.fly.dev")
    client.post("/login", data={"username": "athlete", "password": PASSWORD}, follow_redirects=False)
    return client


@pytest.mark.parametrize("with_length", [True, False])
def test_strangers_cannot_send_large_bodies(with_length, anonymous):
    headers = {"Content-Type": "application/json"}
    body = b"a" * (3 * MB) if with_length else iter(_Upload(3))

    assert anonymous.post(METRICS, content=body, headers=headers).status_code == 413


@pytest.mark.parametrize("path", IMPORTS)
def test_strangers_cannot_upload_files(path, anonymous):
    prefix = b'--b\r\nContent-Disposition: form-data; name="export_file"; filename="x.zip"\r\n\r\n'
    headers = {"Content-Type": "multipart/form-data; boundary=b"}

    assert anonymous.post(path, content=iter(_Upload(3, prefix)), headers=headers).status_code == 413


@pytest.mark.anyio
async def test_reading_stops_at_the_limit(app):
    reads, statuses = [], []

    async def receive():
        reads.append(1)
        return {"type": "http.request", "body": b"a" * MB, "more_body": len(reads) < 50}

    async def send(message):
        if message["type"] == "http.response.start":
            statuses.append(message["status"])

    await app({
        "type": "http", "method": "POST", "path": METRICS, "raw_path": METRICS.encode(), "query_string": b"",
        "headers": [(b"content-type", b"application/json")], "scheme": "https", "server": ("x", 443),
        "client": ("1", 1), "http_version": "1.1", "root_path": "",
    }, receive, send)

    assert statuses == [413]
    assert len(reads) == 2


@pytest.mark.parametrize("path", IMPORTS)
def test_the_athlete_can_still_upload_a_large_export(path, signed_in):
    response = signed_in.post(path, files={"export_file": ("x.zip", b"a" * (3 * MB))})

    assert response.status_code == 400  # read in full, then refused as not a real export


def test_the_iphone_shortcut_can_still_send_a_large_payload(app, anonymous, tmp_path):
    conn = connect(tmp_path / "athlytics.db")
    token = generate_api_token()
    set_api_token(conn, token)
    conn.close()

    response = anonymous.post(
        METRICS, content=b"a" * (3 * MB), headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 422  # read in full, then refused as not JSON


def test_an_unreadable_token_is_refused_not_a_server_error(anonymous, tmp_path):
    conn = connect(tmp_path / "athlytics.db")
    set_api_token(conn, generate_api_token())
    conn.close()

    response = anonymous.post(
        METRICS, content=b"a" * (3 * MB), headers={"Content-Type": "application/json", "Authorization": "Bearer é".encode()}
    )

    assert response.status_code == 413


def test_small_anonymous_requests_still_get_the_usual_answer(anonymous):
    assert anonymous.post(METRICS, json={}).status_code == 401
    assert anonymous.post("/login", data={"username": "a", "password": "b"}).status_code == 401


def test_local_mode_has_no_limit(tmp_path):
    client = TestClient(create_app(tmp_path / "local"))

    response = client.post(METRICS, content=b"a" * (3 * MB), headers={"Content-Type": "application/json"})

    assert response.status_code == 422

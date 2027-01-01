import logging
import threading
import time

import pytest
from fastapi.testclient import TestClient

import mcp_server.server as server
from app.main import create_app
from app.remote import RemoteConfig

KEY = "test-key-" + "k" * 32
WRONG_KEY = "wrong-key-" + "w" * 32
CONFIG = RemoteConfig("https://x.fly.dev", KEY, "athlete", "correct-horse-12")
ACCEPT = {"Accept": "application/json, text/event-stream"}
BEARER = {"Authorization": f"Bearer {KEY}"}


def _remote_app(data_dir):
    return TestClient(create_app(data_dir, remote=CONFIG), base_url="https://x.fly.dev")


@pytest.fixture
def remote(tmp_path, monkeypatch):
    monkeypatch.setenv("ATHLYTICS_DB_PATH", str(tmp_path / "athlytics.db"))
    with _remote_app(tmp_path) as client:
        yield client


def _call(client, method, params=None, headers=BEARER):
    return client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers={**ACCEPT, **headers}, follow_redirects=False,
    )


def test_local_mode_has_no_mcp_endpoint(client):
    assert _call(client, "tools/list").status_code == 404


@pytest.mark.parametrize("headers", [
    {},
    {"Authorization": f"Bearer {WRONG_KEY}"},
    {"Authorization": "Bearer "},
    {"Authorization": f"Basic {KEY}"},
    {"X-API-Key": WRONG_KEY},
    {"X-API-Key": "é".encode()},
    {"Authorization": f"Bearer {WRONG_KEY}", "X-API-Key": WRONG_KEY},
])
def test_requests_without_the_key_are_refused(headers, remote):
    response = _call(remote, "tools/list", headers=headers)

    assert response.status_code == 401
    assert "list_metrics" not in response.text


@pytest.mark.parametrize("headers", [BEARER, {"Authorization": f"bearer {KEY}"}, {"X-API-Key": KEY}])
def test_the_key_gives_access_to_every_tool(headers, remote):
    response = _call(remote, "tools/list", headers=headers)

    assert response.status_code == 200
    assert len(response.json()["result"]["tools"]) == len(server.mcp._tool_manager.list_tools())


def test_a_full_client_handshake_and_tool_call(remote):
    hello = _call(remote, "initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"},
    })
    assert hello.json()["result"]["serverInfo"]["name"] == "Athlytics"

    result = _call(remote, "tools/call", {"name": "list_metrics", "arguments": {}}).json()["result"]
    assert result.get("isError") is not True


def test_requests_from_claudes_website_are_accepted(remote):
    assert _call(remote, "tools/list", headers={**BEARER, "Origin": "https://claude.ai"}).status_code == 200


def test_get_is_refused_instead_of_opening_an_endless_stream(remote):
    assert remote.get("/mcp", headers={**ACCEPT, **BEARER}).status_code == 405


def test_the_mcp_key_does_not_open_the_dashboard_api(remote):
    assert remote.get("/api/sync-status", headers=BEARER).status_code == 401


def test_two_apps_in_one_process_both_work(tmp_path, monkeypatch):
    monkeypatch.setenv("ATHLYTICS_DB_PATH", str(tmp_path / "athlytics.db"))
    for name in ("first", "second"):
        with _remote_app(tmp_path / name) as client:
            assert _call(client, "tools/list").status_code == 200


def test_a_slow_tool_does_not_block_the_rest_of_the_app(remote, monkeypatch):
    started = threading.Event()

    def _slow(*args, **kwargs):
        started.set()
        time.sleep(1)

    monkeypatch.setattr(server, "_connection", lambda: _SlowConnection(_slow))
    call = threading.Thread(target=_call, args=(remote, "tools/call", {"name": "list_metrics", "arguments": {}}))
    call.start()
    assert started.wait(timeout=2)

    before = time.monotonic()
    assert remote.get("/healthz").status_code == 200
    assert time.monotonic() - before < 0.5
    call.join(timeout=5)


class _SlowConnection:
    def __init__(self, wait):
        self._wait = wait

    def __enter__(self):
        self._wait()
        raise RuntimeError("slow tool finished")

    def __exit__(self, *exc):
        return False


def test_keys_are_never_logged(remote, caplog):
    caplog.set_level(logging.DEBUG)
    _call(remote, "tools/list")
    _call(remote, "tools/list", headers={"Authorization": f"Bearer {WRONG_KEY}"})
    _call(remote, "tools/call", {"name": "no_such_tool", "arguments": {}}, headers={"X-API-Key": KEY})

    assert KEY not in caplog.text
    assert WRONG_KEY not in caplog.text

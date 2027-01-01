from urllib.parse import parse_qs, urlsplit

import httpx
import pytest


def _admin_client(client):
    client.post("/onboarding/admin", data={"username": "athlete", "password": "hunter2hunter2"})
    return client


def _start_oauth(client) -> str:
    """Start a sign-in and return the `state` sent to Strava."""
    response = client.post(
        "/oauth/strava/authorize",
        data={"client_id": "12345", "client_secret": "shh"},
        follow_redirects=False,
    )
    return parse_qs(urlsplit(response.headers["location"]).query)["state"][0]


@pytest.fixture
def token_requests(app):
    """Fake Strava; returns the list of token requests it received.

    Only token requests are recorded: a successful callback also triggers the
    background sync, which calls Strava through this same client at any moment.
    Those calls get a 401 so the sync stops instead of backfilling for years.
    """
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/oauth/token":
            return httpx.Response(401)
        requests.append(request)
        return httpx.Response(200, json={
            "token_type": "Bearer", "access_token": "tok-abc", "refresh_token": "ref-xyz",
            "expires_at": 9999999999, "expires_in": 21600,
        })

    app.state.strava_http_client_factory = lambda: httpx.Client(
        base_url="https://www.strava.com", transport=httpx.MockTransport(handler)
    )
    return requests


def test_authorize_redirects_to_strava_with_client_id(client):
    _admin_client(client)

    response = client.post(
        "/oauth/strava/authorize",
        data={"client_id": "12345", "client_secret": "shh"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("https://www.strava.com/oauth/authorize")
    assert "client_id=12345" in location
    assert "scope=read%2Cactivity%3Aread_all" in location or "activity" in location


def test_authorize_sends_a_different_state_each_time(client):
    _admin_client(client)

    first = _start_oauth(client)
    second = _start_oauth(client)

    assert len(first) >= 32
    assert first != second


def test_callback_exchanges_code_and_saves_credentials(app, client, token_requests):
    _admin_client(client)
    state = _start_oauth(client)

    response = client.get(
        "/oauth/strava/callback", params={"code": "auth-code", "state": state}, follow_redirects=False
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/dashboard"
    assert len(token_requests) == 1
    saved = app.state.strava_credential_store.load()
    assert saved["access_token"] == "tok-abc"
    assert saved["client_id"] == "12345"


@pytest.mark.parametrize("bad_state", [
    pytest.param({}, id="missing"),
    pytest.param({"state": ""}, id="empty"),
    pytest.param({"state": "forged"}, id="wrong"),
    pytest.param({"state": "st\u00e4te-\u2603"}, id="non-ascii"),
])
def test_callback_with_bad_state_is_rejected_without_cancelling_the_real_sign_in(
    app, client, token_requests, bad_state
):
    _admin_client(client)
    state = _start_oauth(client)

    forged = client.get("/oauth/strava/callback", params={"code": "forged-code", **bad_state})

    assert forged.status_code == 400
    assert "could not be verified" in forged.json()["detail"]
    assert token_requests == []
    assert app.state.strava_credential_store.load() is None

    real = client.get(
        "/oauth/strava/callback", params={"code": "auth-code", "state": state}, follow_redirects=False
    )

    assert real.status_code == 303
    assert len(token_requests) == 1
    assert b"forged-code" not in token_requests[0].content


def test_callback_state_cannot_be_replayed(client, token_requests):
    _admin_client(client)
    params = {"code": "auth-code", "state": _start_oauth(client)}
    client.get("/oauth/strava/callback", params=params, follow_redirects=False)

    replayed = client.get("/oauth/strava/callback", params=params, follow_redirects=False)

    assert replayed.status_code == 400
    assert len(token_requests) == 1


def test_callback_state_from_a_superseded_sign_in_is_rejected(client, token_requests):
    _admin_client(client)
    old_state = _start_oauth(client)
    _start_oauth(client)

    response = client.get("/oauth/strava/callback", params={"code": "auth-code", "state": old_state})

    assert response.status_code == 400
    assert token_requests == []


def test_callback_without_pending_oauth_state_fails(client, token_requests):
    _admin_client(client)

    response = client.get("/oauth/strava/callback", params={"code": "auth-code", "state": "anything"})

    assert response.status_code == 400
    assert token_requests == []


@pytest.mark.parametrize("params, expected_detail", [
    pytest.param({"error": "access_denied"}, "access_denied", id="cancelled"),
    pytest.param({}, "missing authorization code", id="missing-code"),
])
def test_callback_cancelled_or_without_code_ends_the_sign_in(client, token_requests, params, expected_detail):
    _admin_client(client)
    state = _start_oauth(client)

    response = client.get("/oauth/strava/callback", params={"state": state, **params})

    assert response.status_code == 400
    assert expected_detail in response.json()["detail"]
    retried = client.get("/oauth/strava/callback", params={"code": "auth-code", "state": state})
    assert retried.status_code == 400
    assert token_requests == []


def test_callback_with_forged_error_does_not_cancel_the_real_sign_in(client, token_requests):
    _admin_client(client)
    state = _start_oauth(client)

    forged = client.get("/oauth/strava/callback", params={"error": "access_denied"})
    assert forged.status_code == 400

    real = client.get(
        "/oauth/strava/callback", params={"code": "auth-code", "state": state}, follow_redirects=False
    )
    assert real.status_code == 303

"""What happens when connecting Garmin or Tonal fails: nothing is saved, and
the page says why. No test here contacts either service."""
import re

import httpx
import pytest
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)
from garminconnect.client import Client as GarminHttpClient

from core.providers.tonal_client import TonalClient

LOGIN = {"email": "athlete@example.com", "password": "hunter2-secret"}
WORKING = {"email": "old@example.com", "password": "still-works"}


@pytest.fixture
def signed_in(app, client):
    client.post("/onboarding/admin", data={"username": "athlete", "password": "hunter2hunter2"})
    app.state.triggered = []
    app.state.sync_scheduler.trigger = lambda: app.state.triggered.append(True)
    return client


def _garmin_login_raises(monkeypatch, error):
    # Replaces only the network step, so the library's own error translation
    # still runs: it turns some rate limits into connection errors.
    def login(self, *args, **kwargs):
        raise error

    monkeypatch.setattr(GarminHttpClient, "login", login)


def _connect(client, source="garmin", page="connections"):
    return client.post(f"/api/data-sources/{source}/connect", data={**LOGIN, "page": page})


GARMIN_FAILURES = {
    "wrong-password": (GarminConnectAuthenticationError("401 for athlete@example.com"), "didn't accept that login"),
    "rate-limited": (GarminConnectTooManyRequestsError("All login strategies rate limited (429)."), "too many attempts"),
    "last-try-rate-limited": (GarminConnectConnectionError("exhausted: returned 429"), "too many attempts"),
    "unreachable": (GarminConnectConnectionError("exhausted: HTML challenge"), "couldn't log in to Garmin"),
    "unexpected": (RuntimeError("socket closed"), "couldn't log in to Garmin"),
}


@pytest.mark.parametrize("error,message", GARMIN_FAILURES.values(), ids=GARMIN_FAILURES)
def test_failed_garmin_connect_explains_itself_and_saves_nothing(app, signed_in, monkeypatch, error, message):
    _garmin_login_raises(monkeypatch, error)

    response = _connect(signed_in)

    assert response.status_code == 200
    assert response.url.path == "/connections"
    assert message in response.text.replace("&#39;", "'")
    assert 'action="/api/data-sources/garmin/connect"' in response.text
    assert LOGIN["email"] not in response.text
    assert LOGIN["password"] not in response.text
    assert app.state.credential_store.load() is None
    assert app.state.triggered == []


def test_failed_garmin_connect_keeps_a_login_that_was_already_working(app, signed_in, monkeypatch):
    app.state.credential_store.save(WORKING)
    _garmin_login_raises(monkeypatch, GarminConnectAuthenticationError("bad credentials"))

    _connect(signed_in)

    assert app.state.credential_store.load() == WORKING


def test_failed_connect_during_setup_returns_to_setup(signed_in, monkeypatch):
    _garmin_login_raises(monkeypatch, GarminConnectTooManyRequestsError("429"))

    response = _connect(signed_in, page="onboarding")

    assert response.url.path == "/onboarding/connect"
    assert "too many attempts" in response.text


@pytest.mark.parametrize("page", ["connections", "onboarding"])
def test_connect_forms_say_which_page_they_are_on(signed_in, page):
    response = signed_in.get("/connections" if page == "connections" else "/onboarding/connect")

    assert response.text.count(f'<input type="hidden" name="page" value="{page}">') == 2


def test_failed_connect_never_redirects_to_another_site(signed_in, monkeypatch):
    _garmin_login_raises(monkeypatch, GarminConnectTooManyRequestsError("429"))

    response = signed_in.post(
        "/api/data-sources/garmin/connect",
        data={**LOGIN, "page": "https://evil.example"},
        follow_redirects=False,
    )

    assert response.headers["location"].startswith("/connections?")


def test_error_page_opens_the_source_that_failed(app, signed_in):
    # A connected source is listed first and would otherwise be the open one.
    app.state.credential_store.save(WORKING)

    response = signed_in.get("/connections?connect_error=tonal_login")

    assert 'class="connect-picker-panel is-active" data-source="tonal"' in response.text
    assert response.text.count("connect-picker-panel is-active") == 1


@pytest.mark.parametrize("path", ["/connections", "/onboarding/connect"])
def test_unknown_error_codes_are_ignored(signed_in, path):
    response = signed_in.get(f"{path}?connect_error=<script>alert(1)</script>")

    assert response.status_code == 200
    assert "alert(1)" not in response.text
    assert "error-banner" not in response.text


class _MfaClient:
    error = None

    def __init__(self, email, password, return_on_mfa=False):
        self.client = self

    def login(self, tokenstore=None):
        return ("needs_mfa", {"pending": "state"})

    def resume_login(self, client_state, mfa_code):
        if self.error:
            raise self.error
        return (None, None)

    def dump(self, path):
        pass


def test_garmin_login_is_saved_only_after_the_code_is_accepted(app, signed_in):
    app.state.garmin_client_factory = _MfaClient

    response = _connect(signed_in)
    assert response.url.path == "/onboarding/connect/mfa"
    assert app.state.credential_store.load() is None

    signed_in.post("/api/data-sources/garmin/mfa", data={"mfa_code": "123456"})
    assert app.state.credential_store.load() == LOGIN
    assert app.state.triggered == [True]


def test_an_uploaded_garmin_session_connects_without_a_new_login(app, signed_in, monkeypatch):
    # The self-hosting guide's way around a Garmin block.
    _garmin_login_raises(monkeypatch, GarminConnectTooManyRequestsError("429"))
    _save_garmin_session(app)
    answers = {"displayName": "athlete", "userData": {"measurementSystem": "metric"}}
    monkeypatch.setattr(GarminHttpClient, "connectapi", lambda self, path, **kwargs: answers)

    _connect(signed_in)

    assert app.state.credential_store.load() == LOGIN


MFA_FAILURES = {
    "wrong-code": (GarminConnectAuthenticationError("invalid MFA code"), "didn't accept that code"),
    "rate-limited": (GarminConnectTooManyRequestsError("MFA 429"), "too many attempts"),
    "unreachable": (GarminConnectConnectionError("down"), "couldn't log in to Garmin"),
    "network": (ConnectionResetError("reset"), "couldn't log in to Garmin"),
}


@pytest.mark.parametrize("error,message", MFA_FAILURES.values(), ids=MFA_FAILURES)
def test_failed_code_explains_itself_and_can_be_retried(app, signed_in, monkeypatch, error, message):
    app.state.garmin_client_factory = _MfaClient
    _connect(signed_in)
    monkeypatch.setattr(_MfaClient, "error", error)

    response = signed_in.post("/api/data-sources/garmin/mfa", data={"mfa_code": "000000"})

    assert response.status_code == 200
    assert response.url.path == "/onboarding/connect/mfa"
    assert message in response.text.replace("&#39;", "'")
    assert app.state.credential_store.load() is None

    monkeypatch.setattr(_MfaClient, "error", None)
    signed_in.post("/api/data-sources/garmin/mfa", data={"mfa_code": "123456"})
    assert app.state.credential_store.load() == LOGIN


def test_starting_again_forgets_the_earlier_unfinished_login(app, signed_in, monkeypatch):
    app.state.garmin_client_factory = _MfaClient
    _connect(signed_in)
    monkeypatch.setattr(_MfaClient, "login", lambda self, tokenstore=None: (None, None))

    _connect(signed_in)

    assert app.state.pending_garmin_mfa is None


def _tonal_client(app, auth, api=None):
    def factory(store):
        return TonalClient(
            store,
            auth_http_client=httpx.Client(transport=httpx.MockTransport(auth), base_url="https://auth.test"),
            http_client=httpx.Client(transport=httpx.MockTransport(api or auth), base_url="https://api.test"),
        )

    app.state.tonal_client_factory = factory


def _unreachable(request):
    raise httpx.ConnectError("no route", request=request)


def _tokens(request):
    return httpx.Response(200, json={"id_token": "a.b.c", "refresh_token": "r"})


TONAL_FAILURES = {
    "wrong-password": (lambda r: httpx.Response(403, text="bad athlete@example.com"), None, "didn't accept that login"),
    "unreachable": (_unreachable, None, "couldn't log in to Tonal"),
    "rate-limited": (lambda r: httpx.Response(429), None, "too many requests"),
    "login-down": (lambda r: httpx.Response(503), None, "couldn't log in to Tonal"),
    "maintenance-page": (lambda r: httpx.Response(200, text="<html>"), None, "couldn't log in to Tonal"),
    "no-token": (lambda r: httpx.Response(200, json={}), None, "couldn't log in to Tonal"),
    "no-user-id": (_tokens, lambda r: httpx.Response(204), "couldn't log in to Tonal"),
    "rate-limited-after-login": (_tokens, lambda r: httpx.Response(429), "too many requests"),
    "server-error-after-login": (_tokens, lambda r: httpx.Response(500), "couldn't log in to Tonal"),
}


@pytest.mark.parametrize("auth,api,message", TONAL_FAILURES.values(), ids=TONAL_FAILURES)
def test_failed_tonal_connect_explains_itself_and_saves_nothing(app, signed_in, auth, api, message):
    app.state.credential_store.save(WORKING)
    _tonal_client(app, auth, api)

    response = _connect(signed_in, "tonal")

    assert response.status_code == 200
    assert response.url.path == "/connections"
    assert message in response.text.replace("&#39;", "'")
    assert LOGIN["email"] not in response.text
    assert app.state.tonal_credential_store.load() is None
    assert app.state.credential_store.load() == WORKING
    assert app.state.triggered == []


def test_successful_tonal_connect_saves_the_login_with_its_session(app, signed_in):
    _tonal_client(app, _tokens, lambda r: httpx.Response(200, json={"id": "tonal-user-1"}))

    _connect(signed_in, "tonal")

    saved = app.state.tonal_credential_store.load()
    assert saved["email"] == LOGIN["email"] and saved["password"] == LOGIN["password"]
    assert saved["id_token"] == "a.b.c" and saved["refresh_token"] == "r"
    assert saved["user_id"] == "tonal-user-1"


@pytest.mark.parametrize("path", ["/connections", "/onboarding/connect"])
@pytest.mark.parametrize("query,source", [("", "garmin"), ("?connect_error=tonal_login", "tonal")])
def test_exactly_one_source_is_highlighted(signed_in, path, query, source):
    page = signed_in.get(path + query).text

    highlighted = re.findall(r'connect-picker-item is-active" for="\w+-radio-(\w+)"', page)
    checked = re.findall(r'value="(\w+)"\s+checked', page)
    assert highlighted == checked == [source]


class _Reply:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self.body = body

    def json(self):
        if self.body is None:
            raise ValueError("not JSON")
        return self.body


class _GarminCodeSession:
    """Answers the library's two code-checking requests in order."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.cookies = type("Cookies", (), {"jar": []})()

    def post(self, *args, **kwargs):
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def get(self, *args, **kwargs):
        return _Reply()


WRONG_CODE = _Reply(body={"responseStatus": {"type": "INVALID_MFA_CODE"}})
CODE_REPLIES = {
    "wrong-code": ([WRONG_CODE, WRONG_CODE], "didn't accept that code"),
    "wrong-code-then-429": ([WRONG_CODE, _Reply(429)], "didn't accept that code"),
    "offline": ([OSError("offline"), OSError("offline")], "couldn't log in to Garmin"),
    "html-challenge": ([_Reply(403), _Reply(403)], "couldn't log in to Garmin"),
    "one-429": ([_Reply(429), _Reply(403)], "too many attempts"),
    "both-429": ([_Reply(429), _Reply(429)], "too many attempts"),
    "server-error": ([_Reply(500, {"error": {"status-code": "500"}})] * 2, "couldn't log in to Garmin"),
    "right-code-then-no-session": (
        [_Reply(body={"responseStatus": {"type": "SUCCESSFUL"}, "serviceTicketId": "t"})], "couldn't log in to Garmin",
    ),
    "odd-json": ([_Reply(body={"error": None})] * 2, "couldn't log in to Garmin"),
}


@pytest.mark.parametrize("replies,message", CODE_REPLIES.values(), ids=CODE_REPLIES)
def test_code_step_blames_the_code_only_when_garmin_rejected_it(app, signed_in, monkeypatch, replies, message):
    def login(self, *args, **kwargs):
        self._mfa_flow, self._mfa_session = "portal", _GarminCodeSession(*replies)
        self._mfa_login_params = self._mfa_post_headers = {}
        return "needs_mfa", None

    monkeypatch.setattr(GarminHttpClient, "login", login)
    monkeypatch.setattr(GarminHttpClient, "_http_post", lambda self, url, **kwargs: _Reply(429))
    _connect(signed_in)

    response = signed_in.post("/api/data-sources/garmin/mfa", data={"mfa_code": "123456"})

    assert response.status_code == 200
    assert message in response.text.replace("&#39;", "'")
    assert app.state.credential_store.load() is None


def test_a_code_with_no_login_waiting_explains_itself(signed_in):
    response = signed_in.post("/api/data-sources/garmin/mfa", data={"mfa_code": "123456"})

    assert response.status_code == 200
    assert response.url.path == "/connections"
    assert "no longer waiting for a code" in response.text


@pytest.mark.parametrize("page,path", [("connections", "/connections"), ("onboarding", "/onboarding/connect")])
def test_start_over_returns_to_the_page_the_login_began_on(app, signed_in, page, path):
    app.state.garmin_client_factory = _MfaClient

    response = _connect(signed_in, page=page)

    assert f'<a href="{path}"' in response.text


def _save_garmin_session(app):
    session = app.state.token_cache_dir / "garmin_tokens.json"
    session.parent.mkdir(parents=True, exist_ok=True)
    session.write_text('{"di_token": "a.b.c", "di_refresh_token": null, "di_client_id": "c"}')
    return session


def test_reconnecting_after_disconnect_checks_the_new_password(app, signed_in, monkeypatch):
    app.state.credential_store.save(WORKING)
    session = _save_garmin_session(app)
    answers = {"displayName": "athlete", "userData": {"measurementSystem": "metric"}}
    monkeypatch.setattr(GarminHttpClient, "connectapi", lambda self, path, **kwargs: answers)
    _garmin_login_raises(monkeypatch, GarminConnectAuthenticationError("bad credentials"))

    signed_in.post("/api/data-sources/garmin/disconnect")
    assert not session.exists()
    response = _connect(signed_in)

    assert "didn't accept that login" in response.text.replace("&#39;", "'")
    assert app.state.credential_store.load() is None


def test_an_unusable_saved_session_is_not_blamed_on_the_password(app, signed_in, monkeypatch):
    _save_garmin_session(app)

    def unavailable(self, path, **kwargs):
        raise GarminConnectConnectionError("API Error 503")

    monkeypatch.setattr(GarminHttpClient, "connectapi", unavailable)
    monkeypatch.setattr("garminconnect.time.sleep", lambda seconds: None)

    response = _connect(signed_in)

    assert "couldn't log in to Garmin" in response.text.replace("&#39;", "'")

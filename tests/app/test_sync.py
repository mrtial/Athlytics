import threading
import time
from datetime import date

import pytest
from cryptography.fernet import Fernet

from app.db import ensure_app_schema
from app.sync import (
    BackgroundSyncScheduler,
    _run_provider_sync,
    get_sync_status,
    perform_sync_pass,
    record_metric_statuses,
    record_sync_run,
)
from core.security.credentials import CredentialStore
from core.storage.db import connect


@pytest.fixture(autouse=True)
def _no_pacing(monkeypatch):
    # The real one-second pause between chunks exists for provider rate
    # limits. A ten-year backfill of three metrics would sleep for minutes.
    monkeypatch.setattr("app.sync.SYNC_PACE_SECONDS", 0.0)


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "test.db")
    ensure_app_schema(c)
    return c


def test_record_and_get_sync_run_status_roundtrips(conn):
    record_sync_run(conn, "garmin", auth_error=None)

    status = get_sync_status(conn)

    assert status["auth_error"] is None
    assert status["last_run_at"] is not None


def test_record_sync_run_persists_auth_error(conn):
    record_sync_run(conn, "garmin", auth_error="Garmin requires an MFA code")

    status = get_sync_status(conn)

    assert status["auth_error"] == "Garmin requires an MFA code"


def test_record_sync_run_overwrites_previous_run(conn):
    record_sync_run(conn, "garmin", auth_error="first error")
    record_sync_run(conn, "garmin", auth_error=None)

    assert get_sync_status(conn)["auth_error"] is None


def test_record_and_get_metric_statuses(conn):
    record_metric_statuses(conn, "garmin", {"steps": "complete", "resting_hr": "failed"})

    status = get_sync_status(conn)

    metrics = {m["metric_type"]: m["status"] for m in status["metrics"]}
    assert metrics == {"steps": "complete", "resting_hr": "failed"}


def test_record_metric_statuses_upserts_existing_metric_type(conn):
    record_metric_statuses(conn, "garmin", {"steps": "failed"})
    record_metric_statuses(conn, "garmin", {"steps": "complete"})

    metrics = {m["metric_type"]: m["status"] for m in get_sync_status(conn)["metrics"]}
    assert metrics == {"steps": "complete"}


def test_get_sync_status_before_any_run_has_no_run_and_no_metrics(conn):
    status = get_sync_status(conn)

    assert status["last_run_at"] is None
    assert status["auth_error"] is None
    assert status["metrics"] == []


def test_sync_run_status_is_source_scoped(tmp_path):
    from app.db import ensure_app_schema
    from core.storage.db import connect

    conn = connect(tmp_path / "test.db")
    ensure_app_schema(conn)

    record_sync_run(conn, "garmin", auth_error="garmin failed")
    record_sync_run(conn, "strava", auth_error=None)

    garmin_status = get_sync_status(conn, "garmin")
    strava_status = get_sync_status(conn, "strava")

    assert garmin_status["auth_error"] == "garmin failed"
    assert strava_status["auth_error"] is None


def test_sync_metric_status_is_source_scoped(tmp_path):
    from app.db import ensure_app_schema
    from core.storage.db import connect

    conn = connect(tmp_path / "test.db")
    ensure_app_schema(conn)

    record_metric_statuses(conn, "garmin", {"activity_duration": "complete"})
    record_metric_statuses(conn, "strava", {"activity_duration": "failed"})

    garmin_metrics = {m["metric_type"]: m["status"] for m in get_sync_status(conn, "garmin")["metrics"]}
    strava_metrics = {m["metric_type"]: m["status"] for m in get_sync_status(conn, "strava")["metrics"]}

    assert garmin_metrics["activity_duration"] == "complete"
    assert strava_metrics["activity_duration"] == "failed"


class _StubGarminClient:
    def __init__(self, email, password, return_on_mfa=False):
        self.email = email
        self.password = password

    def login(self, tokenstore=None):
        return (False, None)

    def get_rhr_daily(self, start, end):
        return []

    def get_sleep_data(self, date_str):
        # perform_sync_pass's Garmin branch now always calls
        # provider.sync_hydration after _run_provider_sync (see
        # GarminProvider.sync_hydration) -- with no garmin_sleep_detail
        # checkpoint yet, hydrate_since falls back to backfill_start
        # (~10 years ago per BACKFILL_LOOKBACK_DAYS), so hydrate_recent_sleep
        # walks that entire window day by day. Returning {} (the real "no
        # sleep recorded" case) keeps every test that doesn't care about
        # sleep-detail hydration on the fast no-op path instead of hitting
        # AttributeError on every single day and paying for a warning-level
        # traceback format each time.
        return {}


def test_perform_sync_pass_is_noop_when_no_credentials_saved(tmp_path):
    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()
    credential_store = CredentialStore(Fernet.generate_key(), tmp_path / "creds.enc")

    perform_sync_pass(db_path, credential_store, tmp_path / "tokens", garmin_client_factory=_StubGarminClient)

    conn = connect(db_path)
    status = get_sync_status(conn)
    assert status["last_run_at"] is None
    assert status["metrics"] == []


class _MfaRequiredClient(_StubGarminClient):
    def login(self, tokenstore=None):
        return (True, None)


def test_perform_sync_pass_records_auth_error_on_mfa_challenge(tmp_path):
    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()
    credential_store = CredentialStore(Fernet.generate_key(), tmp_path / "creds.enc")
    credential_store.save({"email": "a@example.com", "password": "x"})

    perform_sync_pass(db_path, credential_store, tmp_path / "tokens", garmin_client_factory=_MfaRequiredClient)

    conn = connect(db_path)
    status = get_sync_status(conn)
    assert status["auth_error"] is not None
    assert "MFA" in status["auth_error"]
    assert status["metrics"] == []


class _OneMetricClient(_StubGarminClient):
    """A stub whose GarminProvider only ever registers resting_hr."""


def test_perform_sync_pass_calls_sync_all_metrics_and_records_results(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()
    credential_store = CredentialStore(Fernet.generate_key(), tmp_path / "creds.enc")
    credential_store.save({"email": "a@example.com", "password": "x"})

    def fake_sync_all_metrics(conn, provider, backfill_start, end, chunk_days=30, pace_seconds=0.0, **kwargs):
        return {"resting_hr": "complete"}

    monkeypatch.setattr("app.sync.sync_all_metrics", fake_sync_all_metrics)

    perform_sync_pass(db_path, credential_store, tmp_path / "tokens", garmin_client_factory=_OneMetricClient)

    conn = connect(db_path)
    status = get_sync_status(conn)
    assert status["auth_error"] is None
    assert status["last_run_at"] is not None
    metrics = {m["metric_type"]: m["status"] for m in status["metrics"]}
    # The Garmin branch now also runs GarminProvider.sync_hydration after
    # sync_all_metrics (see test_perform_sync_pass_hydrates_garmin_sleep_detail_when_connected
    # for a dedicated test of that value) -- this test only cares that
    # sync_all_metrics's own "resting_hr" result survives untouched.
    assert metrics["resting_hr"] == "complete"
    assert "garmin_sleep_detail" in metrics


def test_perform_sync_pass_forwards_force_full_backfill_to_sync_all_metrics(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()
    credential_store = CredentialStore(Fernet.generate_key(), tmp_path / "creds.enc")
    credential_store.save({"email": "a@example.com", "password": "x"})

    captured = {}

    def fake_sync_all_metrics(conn, provider, backfill_start, end, chunk_days=30, pace_seconds=0.0, **kwargs):
        captured.update(kwargs)
        return {"resting_hr": "complete"}

    monkeypatch.setattr("app.sync.sync_all_metrics", fake_sync_all_metrics)

    perform_sync_pass(
        db_path, credential_store, tmp_path / "tokens",
        garmin_client_factory=_OneMetricClient, force_full_backfill=True,
    )

    assert captured.get("force_full_backfill") is True


def test_perform_sync_pass_calls_on_source_start_for_each_connected_source(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()

    garmin_store = CredentialStore(Fernet.generate_key(), tmp_path / "garmin_creds.enc")
    garmin_store.save({"email": "a@example.com", "password": "x"})
    strava_store = CredentialStore(Fernet.generate_key(), tmp_path / "strava_creds.enc")
    strava_store.save({
        "client_id": "1", "client_secret": "s", "access_token": "a", "refresh_token": "r", "expires_at": "9999999999"
    })

    def fake_sync_all_metrics(conn, provider, backfill_start, end, chunk_days=30, pace_seconds=0.0, **kwargs):
        return {"resting_hr": "complete"}

    monkeypatch.setattr("app.sync.sync_all_metrics", fake_sync_all_metrics)

    def strava_http_client_factory():
        import httpx
        return httpx.Client(
            base_url="https://www.strava.com",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[])),
        )

    seen: list[str] = []

    perform_sync_pass(
        db_path, garmin_store, tmp_path / "garmin_tokens",
        garmin_client_factory=_OneMetricClient,
        strava_credential_store=strava_store, strava_http_client_factory=strava_http_client_factory,
        on_source_start=seen.append,
    )

    assert seen == ["garmin", "strava"]


def test_perform_sync_pass_forwards_on_metric_progress_qualified_by_source(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()

    garmin_store = CredentialStore(Fernet.generate_key(), tmp_path / "garmin_creds.enc")
    garmin_store.save({"email": "a@example.com", "password": "x"})

    def fake_sync_all_metrics(conn, provider, backfill_start, end, chunk_days=30, pace_seconds=0.0, **kwargs):
        on_metric_progress = kwargs.get("on_metric_progress")
        if on_metric_progress:
            on_metric_progress(1, 3)
            on_metric_progress(3, 3)
        return {"resting_hr": "complete"}

    monkeypatch.setattr("app.sync.sync_all_metrics", fake_sync_all_metrics)

    seen: list[tuple[str, int, int]] = []

    perform_sync_pass(
        db_path, garmin_store, tmp_path / "garmin_tokens",
        garmin_client_factory=_OneMetricClient,
        on_metric_progress=lambda source, completed, total: seen.append((source, completed, total)),
    )

    assert seen == [("garmin", 1, 3), ("garmin", 3, 3)]


def test_perform_sync_pass_does_not_call_on_source_start_for_unconnected_sources(tmp_path):
    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()

    garmin_store = CredentialStore(Fernet.generate_key(), tmp_path / "garmin_creds.enc")  # not connected

    seen: list[str] = []
    perform_sync_pass(db_path, garmin_store, tmp_path / "garmin_tokens", on_source_start=seen.append)

    assert seen == []


def test_perform_sync_pass_on_source_start_is_optional(tmp_path):
    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()

    garmin_store = CredentialStore(Fernet.generate_key(), tmp_path / "garmin_creds.enc")  # not connected

    perform_sync_pass(db_path, garmin_store, tmp_path / "garmin_tokens")  # must not raise with no callback given


def test_background_sync_scheduler_trigger_runs_sync_fn_promptly():
    ran = threading.Event()

    def sync_fn(force_full_backfill=False):
        ran.set()

    scheduler = BackgroundSyncScheduler(sync_fn, interval_seconds=1000)
    scheduler.start()
    try:
        assert ran.wait(timeout=2), "trigger should cause sync_fn to run without waiting the full interval"
        ran.clear()
        scheduler.trigger()
        assert ran.wait(timeout=2)
    finally:
        scheduler.stop(timeout=2)


def test_background_sync_scheduler_stop_joins_thread():
    scheduler = BackgroundSyncScheduler(lambda force_full_backfill=False: None, interval_seconds=1000)
    scheduler.start()

    scheduler.stop(timeout=2)

    assert not scheduler._thread.is_alive()


def test_background_sync_scheduler_swallows_exceptions_from_sync_fn():
    calls = []

    def flaky_sync_fn(force_full_backfill=False):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")

    scheduler = BackgroundSyncScheduler(flaky_sync_fn, interval_seconds=1000)
    scheduler.start()
    try:
        deadline = time.time() + 2
        while len(calls) < 1 and time.time() < deadline:
            time.sleep(0.05)
        assert len(calls) == 1  # thread must still be alive after the exception, not crashed
    finally:
        scheduler.stop(timeout=2)


def test_background_sync_scheduler_trigger_force_full_backfill_is_forwarded_to_sync_fn():
    received = []
    ran = threading.Event()

    def sync_fn(force_full_backfill=False):
        received.append(force_full_backfill)
        ran.set()

    scheduler = BackgroundSyncScheduler(sync_fn, interval_seconds=1000)
    scheduler.start()
    try:
        assert ran.wait(timeout=2)  # the initial run-on-start pass -- ignore it
        ran.clear()
        received.clear()

        scheduler.trigger(force_full_backfill=True)
        assert ran.wait(timeout=2)
        assert received == [True]
    finally:
        scheduler.stop(timeout=2)


def test_background_sync_scheduler_trigger_without_force_defaults_to_false():
    received = []
    ran = threading.Event()

    def sync_fn(force_full_backfill=False):
        received.append(force_full_backfill)
        ran.set()

    scheduler = BackgroundSyncScheduler(sync_fn, interval_seconds=1000)
    scheduler.start()
    try:
        assert ran.wait(timeout=2)
        ran.clear()
        received.clear()

        scheduler.trigger()
        assert ran.wait(timeout=2)
        assert received == [False]
    finally:
        scheduler.stop(timeout=2)


def test_background_sync_scheduler_is_syncing_reflects_sync_fn_execution():
    entered = threading.Event()
    release = threading.Event()

    def slow_sync_fn(force_full_backfill=False):
        entered.set()
        release.wait(timeout=2)

    scheduler = BackgroundSyncScheduler(slow_sync_fn, interval_seconds=1000)
    assert scheduler.is_syncing() is False

    scheduler.start()
    try:
        assert entered.wait(timeout=2)
        assert scheduler.is_syncing() is True

        release.set()
        # give _run_loop a moment to fall through the sync_fn call and clear the flag
        deadline = time.time() + 2
        while scheduler.is_syncing() and time.time() < deadline:
            time.sleep(0.02)
        assert scheduler.is_syncing() is False
    finally:
        release.set()
        scheduler.stop(timeout=2)


def test_perform_sync_pass_runs_strava_when_connected(tmp_path):
    from app.db import ensure_app_schema
    from core.security.credentials import CredentialStore
    from cryptography.fernet import Fernet

    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()

    garmin_store = CredentialStore(Fernet.generate_key(), tmp_path / "garmin_credentials.enc")  # not connected
    strava_store = CredentialStore(Fernet.generate_key(), tmp_path / "strava_credentials.enc")
    strava_store.save({
        "client_id": "1", "client_secret": "s", "access_token": "a", "refresh_token": "r", "expires_at": "9999999999"
    })

    def strava_http_client_factory():
        import httpx
        return httpx.Client(
            base_url="https://www.strava.com",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[])),
        )

    perform_sync_pass(
        db_path, garmin_store, tmp_path / "garmin_tokens",
        strava_credential_store=strava_store, strava_http_client_factory=strava_http_client_factory,
    )

    conn = connect(db_path)
    status = get_sync_status(conn, "strava")
    assert status["auth_error"] is None
    assert status["metrics"]  # activity_duration/distance/calories all recorded


def test_perform_sync_pass_runs_mi_fitness_when_connected(tmp_path, monkeypatch):
    from app.db import ensure_app_schema
    from core.security.credentials import CredentialStore
    from cryptography.fernet import Fernet

    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()

    garmin_store = CredentialStore(Fernet.generate_key(), tmp_path / "garmin_credentials.enc")  # not connected
    mi_fitness_store = CredentialStore(Fernet.generate_key(), tmp_path / "mi_fitness_credentials.enc")
    mi_fitness_store.save({"token_file_content": "fake-token-content", "uid": "123"})

    class _FakeMiFitnessProvider:
        name = "mi_fitness"

        def __init__(self, credential_store):
            self.credential_store = credential_store

        def supported_metric_types(self):
            return ["steps"]

        def fetch(self, metric_type, start, end):
            return []

    monkeypatch.setattr("app.sync.MiFitnessProvider", _FakeMiFitnessProvider)

    perform_sync_pass(
        db_path, garmin_store, tmp_path / "garmin_tokens",
        mi_fitness_credential_store=mi_fitness_store,
    )

    conn = connect(db_path)
    status = get_sync_status(conn, "mi_fitness")
    assert status["auth_error"] is None
    assert status["last_run_at"] is not None
    assert {m["metric_type"]: m["status"] for m in status["metrics"]} == {"steps": "complete"}


def test_perform_sync_pass_runs_tonal_when_connected(tmp_path, monkeypatch):
    """Regression: perform_sync_pass previously had no Tonal branch at all,
    so a connected Tonal account was silently skipped in every background
    sync pass -- no activity/reading rows were ever written for it."""
    from app.db import ensure_app_schema
    from core.security.credentials import CredentialStore
    from cryptography.fernet import Fernet

    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()

    garmin_store = CredentialStore(Fernet.generate_key(), tmp_path / "garmin_credentials.enc")  # not connected
    tonal_store = CredentialStore(Fernet.generate_key(), tmp_path / "tonal_credentials.enc")
    tonal_store.save({"email": "a@example.com", "password": "x"})

    class _FakeTonalProvider:
        name = "tonal"

        def __init__(self, credential_store):
            self.credential_store = credential_store

        def supported_metric_types(self):
            return ["tonal_strength_score"]

        def fetch(self, metric_type, start, end):
            return []

        def sync_hydration(self, conn, start_date, end_date, force_full_history):
            return "0 sets across 0 workouts"

    monkeypatch.setattr("app.sync.TonalProvider", _FakeTonalProvider)

    perform_sync_pass(
        db_path, garmin_store, tmp_path / "garmin_tokens",
        tonal_credential_store=tonal_store,
    )

    conn = connect(db_path)
    status = get_sync_status(conn, "tonal")
    assert status["auth_error"] is None
    assert status["last_run_at"] is not None
    assert {m["metric_type"]: m["status"] for m in status["metrics"]} == {
        "tonal_strength_score": "complete",
        "tonal_strength_sets": "0 sets across 0 workouts",
    }


def test_perform_sync_pass_hydrates_garmin_sleep_detail_when_connected(tmp_path, monkeypatch):
    """Regression: perform_sync_pass's Garmin branch previously only called
    _run_provider_sync (sync_all_metrics) with no hydration step at all, so
    a connected Garmin account never got sleep_session/segment/restless-
    moment rows populated except via a direct sync_garmin_data MCP tool
    call -- never from the app's normal scheduled/background sync."""
    from app.db import ensure_app_schema
    from core.security.credentials import CredentialStore
    from cryptography.fernet import Fernet

    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()

    garmin_store = CredentialStore(Fernet.generate_key(), tmp_path / "garmin_credentials.enc")
    garmin_store.save({"email": "a@example.com", "password": "x"})

    class _FakeGarminProvider:
        name = "garmin"

        def __init__(self, credential_store, token_cache_dir, garmin_client_factory=None):
            self.credential_store = credential_store

        def supported_metric_types(self):
            return ["resting_hr"]

        def fetch(self, metric_type, start, end):
            return []

        def sync_hydration(self, conn, start_date, end_date, force_full_history):
            return "2 nights (8 stage segments, 5 restless moments)"

        def sync_activity_hydration(self, conn, start_date, end_date, force_full_history):
            return "0 activities (0 laps)"

    monkeypatch.setattr("app.sync.GarminProvider", _FakeGarminProvider)
    monkeypatch.setattr("app.sync.SYNC_PACE_SECONDS", 0)

    perform_sync_pass(db_path, garmin_store, tmp_path / "garmin_tokens")

    conn = connect(db_path)
    status = get_sync_status(conn, "garmin")
    assert status["auth_error"] is None
    assert status["last_run_at"] is not None
    assert {m["metric_type"]: m["status"] for m in status["metrics"]} == {
        "resting_hr": "complete",
        "garmin_sleep_detail": "2 nights (8 stage segments, 5 restless moments)",
        "garmin_activity_laps": "0 activities (0 laps)",
    }


def test_perform_sync_pass_records_auth_error_when_tonal_provider_construction_fails(tmp_path, monkeypatch):
    from app.db import ensure_app_schema
    from core.security.credentials import CredentialStore
    from core.providers.tonal_client import TonalAuthError
    from cryptography.fernet import Fernet

    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()

    garmin_store = CredentialStore(Fernet.generate_key(), tmp_path / "garmin_credentials.enc")  # not connected
    tonal_store = CredentialStore(Fernet.generate_key(), tmp_path / "tonal_credentials.enc")
    tonal_store.save({"email": "a@example.com", "password": "x"})

    def _raise(credential_store):
        raise TonalAuthError("Tonal login failed: 401 unauthorized")

    monkeypatch.setattr("app.sync.TonalProvider", _raise)

    perform_sync_pass(
        db_path, garmin_store, tmp_path / "garmin_tokens",
        tonal_credential_store=tonal_store,
    )

    conn = connect(db_path)
    status = get_sync_status(conn, "tonal")
    assert status["auth_error"] is not None
    assert "unauthorized" in status["auth_error"].lower()


def test_run_provider_sync_records_run_and_metric_statuses(conn):
    class _FixedProvider:
        name = "garmin"

        def supported_metric_types(self):
            return ["steps"]

        def fetch(self, metric_type, start, end):
            return []

    _run_provider_sync(
        conn, "garmin", _FixedProvider(),
        backfill_start=date(2026, 1, 1), end=date(2026, 1, 2),
        chunk_days=30, pace_seconds=0.0, force_full_backfill=False,
    )

    status = get_sync_status(conn, "garmin")
    assert status["auth_error"] is None
    assert status["last_run_at"] is not None
    assert {m["metric_type"]: m["status"] for m in status["metrics"]} == {"steps": "complete"}


def test_perform_sync_pass_records_garmin_activity_lap_hydration_status(tmp_path, monkeypatch):
    """The background sync pass must hydrate activity laps after every Garmin
    sync, same as the MCP sync_garmin_data tool (one shared hydration gap
    already bit this codebase once: a background pass silently skipping a step
    that only the MCP entry point ran)."""
    from app.db import ensure_app_schema
    from core.security.credentials import CredentialStore
    from cryptography.fernet import Fernet

    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()

    garmin_store = CredentialStore(Fernet.generate_key(), tmp_path / "garmin_credentials.enc")
    garmin_store.save({"email": "a@example.com", "password": "x"})

    class _FakeGarminProvider:
        name = "garmin"

        def __init__(self, credential_store, token_cache_dir, garmin_client_factory=None):
            pass

        def supported_metric_types(self):
            return ["resting_hr"]

        def fetch(self, metric_type, start, end):
            return []

        def sync_hydration(self, conn, start_date, end_date, force_full_history):
            return "2 nights (8 stage segments, 5 restless moments)"

        def sync_activity_hydration(self, conn, start_date, end_date, force_full_history):
            return "3 activities (24 laps)"

    monkeypatch.setattr("app.sync.GarminProvider", _FakeGarminProvider)
    monkeypatch.setattr("app.sync.SYNC_PACE_SECONDS", 0)

    perform_sync_pass(db_path, garmin_store, tmp_path / "garmin_tokens")

    conn = connect(db_path)
    status = get_sync_status(conn, "garmin")
    assert {m["metric_type"]: m["status"] for m in status["metrics"]} == {
        "resting_hr": "complete",
        "garmin_sleep_detail": "2 nights (8 stage segments, 5 restless moments)",
        "garmin_activity_laps": "3 activities (24 laps)",
    }


class _StubTonalProvider:
    name = "tonal"

    def __init__(self, credential_store):
        pass

    def supported_metric_types(self):
        return ["tonal_strength_score"]

    def fetch(self, metric_type, start, end):
        return []

    def sync_hydration(self, conn, start_date, end_date, force_full_history):
        return "0 sets across 0 workouts"


@pytest.fixture
def garmin_and_tonal(tmp_path, monkeypatch):
    """Both sources connected, with Tonal (synced last) stubbed to succeed."""
    db_path = tmp_path / "test.db"
    conn = connect(db_path)
    ensure_app_schema(conn)
    conn.close()

    garmin_store = CredentialStore(Fernet.generate_key(), tmp_path / "garmin_credentials.enc")
    garmin_store.save({"email": "a@example.com", "password": "x"})
    tonal_store = CredentialStore(Fernet.generate_key(), tmp_path / "tonal_credentials.enc")
    tonal_store.save({"email": "a@example.com", "password": "x"})
    monkeypatch.setattr("app.sync.TonalProvider", _StubTonalProvider)
    return db_path, garmin_store, tonal_store


def _assert_garmin_failed_and_tonal_synced(db_path, error_name):
    conn = connect(db_path)
    try:
        garmin, tonal = get_sync_status(conn, "garmin"), get_sync_status(conn, "tonal")
    finally:
        conn.close()
    assert garmin["auth_error"] == f"Sync failed ({error_name}). See the server log."
    assert tonal["last_run_at"] is not None
    assert tonal["auth_error"] is None


def test_garmin_rate_limit_at_login_is_recorded_and_tonal_still_runs(garmin_and_tonal, tmp_path):
    from garminconnect import GarminConnectTooManyRequestsError

    db_path, garmin_store, tonal_store = garmin_and_tonal

    class _RateLimitedGarmin:
        def __init__(self, *args, **kwargs):
            pass

        def login(self, tokenstore=None):
            raise GarminConnectTooManyRequestsError("429 for a@example.com")

    perform_sync_pass(
        db_path, garmin_store, tmp_path / "garmin_tokens",
        garmin_client_factory=_RateLimitedGarmin, tonal_credential_store=tonal_store,
    )

    _assert_garmin_failed_and_tonal_synced(db_path, "GarminConnectTooManyRequestsError")


def test_failure_after_login_is_recorded_and_next_provider_still_runs(garmin_and_tonal, tmp_path, monkeypatch):
    db_path, garmin_store, tonal_store = garmin_and_tonal

    class _HydrationFailsGarmin:
        name = "garmin"

        def __init__(self, *args, **kwargs):
            pass

        def supported_metric_types(self):
            return ["steps"]

        def fetch(self, metric_type, start, end):
            return []

        def sync_hydration(self, conn, start_date, end_date, force_full_history):
            # An unfinished write must not be saved along with the error.
            conn.execute("INSERT INTO sync_run_status (source, last_run_at) VALUES ('half-written', 'x')")
            raise RuntimeError("boom")

    monkeypatch.setattr("app.sync.GarminProvider", _HydrationFailsGarmin)

    perform_sync_pass(
        db_path, garmin_store, tmp_path / "garmin_tokens", tonal_credential_store=tonal_store,
    )

    _assert_garmin_failed_and_tonal_synced(db_path, "RuntimeError")
    conn = connect(db_path)
    assert get_sync_status(conn, "half-written")["last_run_at"] is None
    conn.close()


def test_next_provider_still_runs_when_the_failure_cannot_be_recorded(garmin_and_tonal, tmp_path, monkeypatch):
    import sqlite3

    import app.sync

    db_path, garmin_store, tonal_store = garmin_and_tonal

    def _locked_for_garmin(conn, source, auth_error, _real=app.sync.record_sync_run):
        if source == "garmin":
            raise sqlite3.OperationalError("database is locked")
        _real(conn, source, auth_error)

    monkeypatch.setattr("app.sync.record_sync_run", _locked_for_garmin)

    def _failing_client(*args, **kwargs):
        raise RuntimeError("boom")

    perform_sync_pass(
        db_path, garmin_store, tmp_path / "garmin_tokens",
        garmin_client_factory=_failing_client, tonal_credential_store=tonal_store,
    )

    conn = connect(db_path)
    assert get_sync_status(conn, "tonal")["last_run_at"] is not None
    conn.close()


def test_sync_pass_holds_each_provider_lock_only_while_that_provider_runs(garmin_and_tonal, tmp_path, monkeypatch):
    from core.scheduler.locks import ProviderBusyError, provider_lock

    db_path, garmin_store, tonal_store = garmin_and_tonal
    seen = {}

    def _is_free(source):
        try:
            with provider_lock(source, timeout=0.01):
                return True
        except ProviderBusyError:
            return False

    class _Garmin(_StubTonalProvider):
        name = "garmin"

        def __init__(self, *args, **kwargs):  # a login can renew the saved session
            seen["during garmin"] = (_is_free("garmin"), _is_free("tonal"))

        def sync_activity_hydration(self, *args):
            return "0"

    class _Tonal(_StubTonalProvider):
        def __init__(self, *args, **kwargs):
            seen["during tonal"] = (_is_free("garmin"), _is_free("tonal"))

    monkeypatch.setattr("app.sync.GarminProvider", _Garmin)
    monkeypatch.setattr("app.sync.TonalProvider", _Tonal)

    perform_sync_pass(db_path, garmin_store, tmp_path / "garmin_tokens", tonal_credential_store=tonal_store)

    assert seen == {"during garmin": (False, True), "during tonal": (True, False)}
    assert _is_free("garmin") and _is_free("tonal")

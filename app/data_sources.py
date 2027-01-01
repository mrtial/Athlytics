import logging
import re
from collections import defaultdict
from datetime import date, datetime, time
from pathlib import Path
from typing import Callable

from garminconnect import Garmin, GarminConnectConnectionError, GarminConnectTooManyRequestsError

from app.connect_errors import ConnectError
from core.providers.apple_health import SOURCE as APPLE_HEALTH_SOURCE
from core.providers.apple_health import METRIC_TYPE_UNITS, AppleHealthProvider
from core.providers.base import RateLimitError
from core.providers.garmin import GarminAuthError, GarminMfaRequired, GarminProvider, complete_garmin_mfa
from core.providers.registry import PROVIDER_REGISTRY
from core.providers.strava_export import StravaExportProvider
from core.providers.tonal_client import TonalAuthError, TonalClient
from core.security.credentials import CredentialStore
from core.storage import repository
from core.storage.models import MetricReading

logger = logging.getLogger(__name__)

SUPPORTED_PROVIDERS = {p.id for p in PROVIDER_REGISTRY if p.flow_type == "credentials_form"}


class _UnsavedCredentials:
    """Stands in for a CredentialStore while a login is being tried, so a
    login that fails never reaches disk or replaces one that works."""

    def __init__(self, credentials: dict[str, str]):
        self._credentials = credentials

    def load(self) -> dict[str, str]:
        return dict(self._credentials)

    def save(self, credentials: dict[str, str]) -> None:
        self._credentials = dict(credentials)


# Text in garminconnect's authentication errors that means Garmin never judged
# the login or code.
_GARMIN_OUTAGE_SIGNS = (
    "connection error",
    "non-JSON",
    "'status-code': '5",
    "JWT_WEB",
    "missing",  # a page or ticket the library expected
    "Failed to retrieve",  # a saved session loaded, but Garmin wouldn't use it
    "Invalid profile data",
    "Invalid user settings",
)


def _garmin_error(exc: Exception, auth_code: str) -> ConnectError:
    logger.warning("Garmin login failed: %s", type(exc).__name__)
    # garminconnect often hides the real cause in its text: a rate limit can
    # arrive as a connection error, and an outage as an authentication error.
    text = str(exc)
    if "responseStatus" in text:  # Garmin itself answered that the code is wrong
        return ConnectError(auth_code)
    if isinstance(exc, GarminConnectTooManyRequestsError) or re.search(r"\b429\b", text):
        return ConnectError("garmin_blocked")
    if isinstance(exc, GarminAuthError) and not any(sign in text for sign in _GARMIN_OUTAGE_SIGNS):
        return ConnectError(auth_code)
    return ConnectError("garmin_unavailable")


def connect_garmin(
    credential_store: CredentialStore,
    token_cache_dir: Path,
    email: str,
    password: str,
    garmin_client_factory: Callable[..., Garmin] = Garmin,
) -> None:
    """Log in to Garmin, and save the credentials only if that works. Raises
    GarminMfaRequired if Garmin wants a code (finish with finish_garmin_mfa),
    or ConnectError if the login fails. Nothing is saved in either case.
    """
    credentials = {"email": email, "password": password}
    try:
        GarminProvider(
            _UnsavedCredentials(credentials), token_cache_dir, garmin_client_factory=garmin_client_factory
        )
    except GarminMfaRequired:
        raise
    except (GarminAuthError, GarminConnectTooManyRequestsError, GarminConnectConnectionError) as exc:
        raise _garmin_error(exc, "garmin_login") from exc
    credential_store.save(credentials)


def finish_garmin_mfa(
    credential_store: CredentialStore,
    token_cache_dir: Path,
    email: str,
    password: str,
    client: Garmin,
    client_state: object,
    mfa_code: str,
) -> None:
    """Finish a login that stopped for a code, then save its credentials.
    Raises ConnectError if the code or the login fails."""
    try:
        complete_garmin_mfa(client, client_state, mfa_code, token_cache_dir)
    # Unlike login(), resume_login() lets network and parsing errors through.
    except Exception as exc:
        raise _garmin_error(exc, "garmin_code") from exc
    credential_store.save({"email": email, "password": password})


def connect_tonal(
    credential_store: CredentialStore,
    email: str,
    password: str,
    tonal_client_factory: Callable[..., TonalClient] = TonalClient,
) -> None:
    """Log in to Tonal, and save the credentials (with the session the client
    stored beside them) only if that works. Reading user_id makes a real API
    call, which confirms the account is usable. Raises ConnectError if any of
    it fails."""
    unsaved = _UnsavedCredentials({"email": email, "password": password})
    try:
        tonal_client_factory(unsaved).user_id
    # Anything else is an outage or an answer the client can't read, such as a
    # maintenance page.
    except Exception as exc:
        logger.warning("Tonal login failed: %s", type(exc).__name__)
        if isinstance(exc, TonalAuthError):
            code = "tonal_login"
        elif isinstance(exc, RateLimitError):
            code = "tonal_blocked"
        else:
            code = "tonal_unavailable"
        raise ConnectError(code) from exc
    credential_store.save(unsaved.load())


def import_apple_health(conn, payload: bytes, batch_size: int = 500) -> dict[str, str]:
    """Streams payload (a zip's raw bytes) through AppleHealthProvider,
    batching upserts every batch_size readings, and updates sync_checkpoint
    per metric_type to the latest date seen -- giving Apple Health the same
    "last synced" status signal Garmin's scheduler already provides."""
    provider = AppleHealthProvider()
    counts: dict[str, int] = defaultdict(int)
    latest_date_by_type: dict[str, object] = {}
    batch: list = []

    for reading in provider.ingest(payload):
        batch.append(reading)
        counts[reading.metric_type] += 1
        day = reading.timestamp.date()
        if reading.metric_type not in latest_date_by_type or day > latest_date_by_type[reading.metric_type]:
            latest_date_by_type[reading.metric_type] = day

        if len(batch) >= batch_size:
            repository.upsert_readings(conn, batch)
            batch = []

    if batch:
        repository.upsert_readings(conn, batch)

    for metric_type, latest_date in latest_date_by_type.items():
        existing = repository.get_checkpoint(conn, provider.name, metric_type)
        if existing is None or latest_date > existing:
            repository.set_checkpoint(conn, provider.name, metric_type, latest_date)

    return {metric_type: f"imported: {count}" for metric_type, count in counts.items()}


def ingest_apple_health_metrics(conn, day: date, readings: dict[str, float]) -> dict[str, object]:
    """Lightweight counterpart to import_apple_health for the scheduled
    multi-metric Shortcut path: takes values a Shortcut already computed
    itself (Find Health Samples + Calculate Statistics), keyed by
    Athlytics's own metric_type vocabulary, and stores one reading per key
    for the given calendar day. Units are looked up server-side from
    METRIC_TYPE_UNITS rather than trusted from the caller, since a wrong
    unit string would silently corrupt that metric_type's stored unit for
    every other source (see HK_QUANTITY_MAP's comment in apple_health.py).
    Unrecognized keys are skipped and reported back rather than rejected
    outright, so one Shortcut typo doesn't drop the whole sync.
    """
    timestamp = datetime.combine(day, time.min)
    batch: list[MetricReading] = []
    skipped: list[str] = []

    for metric_type, value in readings.items():
        unit = METRIC_TYPE_UNITS.get(metric_type)
        if unit is None:
            skipped.append(metric_type)
            continue
        batch.append(
            MetricReading(
                source=APPLE_HEALTH_SOURCE, metric_type=metric_type, timestamp=timestamp, value=float(value), unit=unit
            )
        )

    if batch:
        repository.upsert_readings(conn, batch)
        for reading in batch:
            existing = repository.get_checkpoint(conn, APPLE_HEALTH_SOURCE, reading.metric_type)
            if existing is None or day > existing:
                repository.set_checkpoint(conn, APPLE_HEALTH_SOURCE, reading.metric_type, day)

    return {
        "imported": {reading.metric_type: "imported: 1" for reading in batch},
        "skipped": skipped,
    }


def import_strava_export(conn, payload: bytes) -> dict[str, int]:
    """Streams payload (a Strava "Request your Archive" zip) through
    StravaExportProvider and upserts the resulting activities, applying the
    same cross-source dedup the OAuth path uses (repository.upsert_activities
    -- Garmin wins ties, see ACTIVITY_SOURCE_PRIORITY). Also records a
    sync_run_status row for "strava" so the Connections page's "Last synced"
    reflects the upload time -- gated the same way perform_sync_pass gates
    the OAuth path, so an unrelated background sync pass (which only touches
    Strava when OAuth credentials exist) never overwrites this timestamp for
    a file-import-only user."""
    from app.sync import record_sync_run

    activities = list(StravaExportProvider().ingest(payload))
    inserted = repository.upsert_activities(conn, activities)
    if activities:
        record_sync_run(conn, "strava", auth_error=None)
    return {"imported": inserted, "total_in_file": len(activities)}

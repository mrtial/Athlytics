"""What Claude sees when a tool fails.

Since mcp 2.3 the library replaces the text of any exception other than
ToolError with "Error executing tool <name>". Messages written for the user
have to get through. Anything unexpected has to stay hidden, because its text
may contain account details.
"""
import functools
from datetime import date, datetime, timedelta

import pytest
from mcp import Client

from core.providers.garmin import GarminAuthError, GarminProvider
from core.providers.tonal import TonalProvider
from core.providers.tonal_client import expand_blocks
from core.storage import repository
from core.storage.db import connect
from core.storage.models import Activity
from mcp_server.server import mcp
from tests.mcp_server.test_provider_locks import ALL_TOOLS, ARGUMENTS
from tests.mcp_server.test_server import _save_stub_garmin_credentials, _save_stub_tonal_credentials

LABELS = {"garmin": "Garmin", "strava": "Strava", "mi_fitness": "Mi Fitness", "tonal": "Tonal"}
PRIVATE = "athlete@example.com"


def _activity(source: str, day: int) -> Activity:
    now = datetime(2026, 1, day, 12, 0)
    return Activity(
        f"{source}:1", source, "1", "Morning 5K", "running", "running",
        now, 1800.0, 5000.0, 350.0, 150.0, 165.0, 2.78, 3.2, 30.0, 30.0, now,
    )


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("ATHLYTICS_DB_PATH", str(tmp_path / "athlytics.db"))
    conn = connect(tmp_path / "athlytics.db")
    repository.upsert_activities(conn, [_activity("garmin", day=1), _activity("strava", day=2)])
    conn.close()


@pytest.fixture
def connected(db, tmp_path):
    _save_stub_garmin_credentials(tmp_path)
    _save_stub_tonal_credentials(tmp_path)


class _StubGarminClient:
    def __init__(self, *args, **kwargs):
        pass

    def login(self, token_cache_dir):
        return None, None


class _MfaGarminClient(_StubGarminClient):
    def login(self, token_cache_dir):
        return "needs_mfa", {}


class _StubTonalClient:
    def __init__(self, credential_store):
        pass

    def estimate_workout(self, blocks):
        return expand_blocks(blocks, {})

    def create_workout(self, title, blocks):
        return expand_blocks(blocks, {})


def _use_garmin_client(monkeypatch, client):
    monkeypatch.setattr(
        "core.providers.garmin.GarminProvider", functools.partial(GarminProvider, garmin_client_factory=client)
    )


async def _error_text(tool: str, arguments: dict) -> str:
    async with Client(mcp) as client:
        result = await client.call_tool(tool, arguments)
    assert result.is_error is True
    return result.content[0].text


@pytest.mark.anyio
@pytest.mark.parametrize("source, tool", ALL_TOOLS)
async def test_missing_credentials_say_which_account_to_connect(source, tool, db):
    text = await _error_text(tool, ARGUMENTS.get(tool, {}))

    assert f"{LABELS[source]} credentials not found. Please connect your {LABELS[source]} account" in text


@pytest.mark.anyio
@pytest.mark.parametrize(
    "tool, arguments, message",
    [
        ("get_report", {"id": 99}, "no report found with id=99"),
        ("get_activity_laps", {"activity_id": "garmin:404"}, "Activity not found: garmin:404"),
        ("get_activity_series", {"activity_id": "garmin:404"}, "Activity not found: garmin:404"),
        (
            "update_plan_status", {"plan_id": "plan-404", "status": "paused"},
            "Training plan with id 'plan-404' not found",
        ),
    ],
)
async def test_not_found_says_what_was_missing(tool, arguments, message, db):
    assert message in await _error_text(tool, arguments)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("get_training_execution", {"start_date": "2026-02-01", "end_date": "2026-01-01"}),
        ("refetch_garmin_metric_range", {"metric_type": "resting_hr", "start": "2026-02-01", "end": "2026-01-01"}),
        ("refetch_garmin_sleep_detail_range", {"start": "2026-02-01", "end": "2026-01-01"}),
        ("refetch_garmin_activity_range", {"start": "2026-02-01", "end": "2026-01-01"}),
    ],
)
async def test_backwards_date_range_is_explained(tool, arguments, connected):
    text = await _error_text(tool, arguments)

    assert "(2026-02-01) must be on or before" in text
    assert "(2026-01-01)" in text


TARGET = {
    "metric_type": "steps", "target_value": 1, "operator": "gte", "target_window": "daily", "start_date": "2026-01-01",
}


@pytest.mark.anyio
@pytest.mark.parametrize(
    "tool, arguments, message",
    [
        ("set_target", {**TARGET, "operator": "above"}, "Invalid operator 'above', must be 'gte', 'lte', or 'eq'"),
        ("set_target", {**TARGET, "target_window": "hourly"}, "Invalid target_window 'hourly'"),
        ("update_plan_status", {"plan_id": "p", "status": "done"}, "Invalid plan status 'done'"),
        (
            "log_coach_note", {"date": "2026-01-01", "category": "mood", "note": "n"},
            "Invalid coach note category 'mood'",
        ),
        (
            "get_activity_series", {"activity_id": "garmin:1", "resolution_seconds": 5},
            "resolution_seconds must be between 10 and 600",
        ),
        (
            "get_activity_series", {"activity_id": "strava:1"},
            "only available for Garmin activities (this one is from strava)",
        ),
        ("get_trend", {"metric_type": "steps", "window": 0}, "window must be at least 1, got 0"),
    ],
)
async def test_invalid_input_is_explained(tool, arguments, message, db):
    assert message in await _error_text(tool, arguments)


@pytest.mark.anyio
async def test_anomalies_since_a_future_date_is_explained(db):
    tomorrow = (date.today() + timedelta(days=1)).isoformat()

    assert f"since ({tomorrow}) must not be in the future" in await _error_text("get_anomalies", {"since": tomorrow})


@pytest.mark.anyio
async def test_unsupported_garmin_metric_is_named(connected, monkeypatch):
    _use_garmin_client(monkeypatch, _StubGarminClient)

    text = await _error_text(
        "refetch_garmin_metric_range", {"metric_type": "mood", "start": "2026-01-01", "end": "2026-01-02"}
    )

    assert "unsupported metric_type for GarminProvider: 'mood'" in text


@pytest.mark.anyio
@pytest.mark.parametrize("tool, extra", [("estimate_tonal_workout", {}), ("create_tonal_workout", {"title": "t"})])
async def test_unknown_tonal_movements_are_named(tool, extra, connected, monkeypatch):
    monkeypatch.setattr(
        "core.providers.tonal.TonalProvider", functools.partial(TonalProvider, tonal_client_factory=_StubTonalClient)
    )

    text = await _error_text(tool, {**extra, "blocks": [{"exercises": [{"movement_id": "made-up"}]}]})

    assert "unknown Tonal movement id(s): made-up" in text


@pytest.mark.anyio
async def test_garmin_asking_for_a_login_code_is_explained(connected, monkeypatch):
    _use_garmin_client(monkeypatch, _MfaGarminClient)

    assert "Garmin requires an MFA/2FA code" in await _error_text("sync_garmin_data", {})


# RuntimeError and ValueError are what a bug or a library raises.
# GarminAuthError repeats whatever Garmin answered.
@pytest.mark.anyio
@pytest.mark.parametrize("error", [RuntimeError, ValueError, GarminAuthError])
async def test_unexpected_provider_errors_stay_hidden(error, connected, monkeypatch):
    def _fail(*args, **kwargs):
        raise error(f"login failed for {PRIVATE}")

    monkeypatch.setattr("core.providers.garmin.GarminProvider", _fail)

    assert await _error_text("sync_garmin_data", {}) == "Error executing tool sync_garmin_data"


@pytest.mark.anyio
@pytest.mark.parametrize("error", [RuntimeError, ValueError])
async def test_unexpected_errors_in_local_tools_stay_hidden(error, db, monkeypatch):
    def _fail(*args, **kwargs):
        raise error(f"bad row for {PRIVATE}")

    monkeypatch.setattr(repository, "list_metric_summaries", _fail)

    assert await _error_text("list_metrics", {}) == "Error executing tool list_metrics"

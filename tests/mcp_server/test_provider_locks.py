import threading
import time

import pytest
from mcp import Client
from mcp.server.mcpserver.tools.base import Tool

import mcp_server.server as server
from core.scheduler.locks import provider_lock
from core.storage.db import connect
from mcp_server.server import mcp
from tests.mcp_server.test_server import (
    _save_stub_garmin_credentials,
    _save_stub_tonal_credentials,
    _StubTonalProvider,
)

PROVIDER_TOOLS = {
    "garmin": [
        "sync_garmin_data", "refetch_garmin_metric_range", "refetch_garmin_sleep_detail_range",
        "refetch_garmin_activity_range", "get_activity_series",
    ],
    "strava": ["sync_strava_data"],
    "mi_fitness": ["sync_mi_fitness_data"],
    "tonal": [
        "sync_tonal_data", "search_tonal_movements", "get_tonal_workout_history", "get_tonal_workout_detail",
        "estimate_tonal_workout", "create_tonal_workout", "delete_tonal_workout",
    ],
}
ARGUMENTS = {
    "refetch_garmin_metric_range": {"metric_type": "steps", "start": "2026-01-01", "end": "2026-01-02"},
    "refetch_garmin_sleep_detail_range": {"start": "2026-01-01", "end": "2026-01-02"},
    "refetch_garmin_activity_range": {"start": "2026-01-01", "end": "2026-01-02"},
    "get_activity_series": {"activity_id": "garmin:1"},
    "get_tonal_workout_detail": {"activity_id": "1"},
    "estimate_tonal_workout": {"blocks": []},
    "create_tonal_workout": {"title": "t", "blocks": []},
    "delete_tonal_workout": {"workout_id": "1"},
}
ALL_TOOLS = [(source, tool) for source, tools in PROVIDER_TOOLS.items() for tool in tools]


@pytest.fixture
def connected(tmp_path, monkeypatch):
    monkeypatch.setenv("ATHLYTICS_DB_PATH", str(tmp_path / "athlytics.db"))
    connect(tmp_path / "athlytics.db").close()
    _save_stub_garmin_credentials(tmp_path)
    _save_stub_tonal_credentials(tmp_path)
    monkeypatch.setattr("core.providers.tonal.TonalProvider", _StubTonalProvider)


@pytest.mark.anyio
@pytest.mark.parametrize("source, tool", ALL_TOOLS)
async def test_provider_tools_report_a_running_sync(source, tool, connected, monkeypatch):
    monkeypatch.setattr(server, "PROVIDER_WAIT_SECONDS", 0.02)

    with provider_lock(source):
        async with Client(mcp) as client:
            result = await client.call_tool(tool, ARGUMENTS.get(tool, {}))

    assert result.is_error is True
    assert "sync is already running" in result.content[0].text


@pytest.mark.anyio
async def test_a_running_garmin_sync_does_not_block_tonal_tools(connected, monkeypatch):
    monkeypatch.setattr(server, "PROVIDER_WAIT_SECONDS", 0.02)

    with provider_lock("garmin"):
        async with Client(mcp) as client:
            result = await client.call_tool("search_tonal_movements", {"query": "bench"})

    assert result.is_error is not True


def test_two_calls_at_once_take_turns_instead_of_failing(connected, monkeypatch):
    running = []
    most_at_once = []

    def _slow_search(self, query=None, muscle_group=None):
        running.append(1)
        most_at_once.append(len(running))
        time.sleep(0.05)
        running.pop()
        return [{"id": query}]

    monkeypatch.setattr(_StubTonalProvider, "search_movements", _slow_search)
    results = []
    threads = [
        threading.Thread(target=lambda q=q: results.append(server.search_tonal_movements(query=q))) for q in ("a", "b")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert sorted(r[0]["id"] for r in results) == ["a", "b"]
    assert max(most_at_once) == 1


@pytest.mark.parametrize("source, tool", ALL_TOOLS)
def test_locking_does_not_change_what_claude_sees_of_a_tool(source, tool):
    wrapped = getattr(server, tool)
    before, after = Tool.from_function(wrapped.__wrapped__), Tool.from_function(wrapped)

    assert (after.name, after.description, after.parameters) == (before.name, before.description, before.parameters)

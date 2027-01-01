import pytest
from mcp import Client

from core.security.credentials import CredentialStore
from core.storage.db import connect
from mcp_server.server import mcp

SOURCES = {
    "sync_garmin_data": ("garmin_credentials.enc", "core.providers.garmin.GarminProvider"),
    "sync_strava_data": ("strava_credentials.enc", "core.providers.strava.StravaProvider"),
    "sync_mi_fitness_data": ("mi_fitness_credentials.enc", "core.providers.mi_fitness.MiFitnessProvider"),
    "sync_tonal_data": ("tonal_credentials.enc", "core.providers.tonal.TonalProvider"),
}


@pytest.mark.anyio
@pytest.mark.parametrize("tool", SOURCES)
async def test_remote_mode_sends_full_history_syncs_to_the_dashboard(tool, tmp_path, monkeypatch):
    # It can run for an hour, far longer than Claude waits for a reply.
    from core.config import get_or_create_secret_key

    credentials, provider = SOURCES[tool]
    monkeypatch.setenv("ATHLYTICS_DB_PATH", str(tmp_path / "athlytics.db"))
    monkeypatch.setenv("ATHLYTICS_PUBLIC_URL", "https://x.fly.dev")
    connect(tmp_path / "athlytics.db").close()
    CredentialStore(get_or_create_secret_key(tmp_path / ".env"), tmp_path / credentials).save({"email": "a"})
    built = []
    monkeypatch.setattr(provider, lambda *args, **kwargs: built.append(1))

    async with Client(mcp) as client:
        result = await client.call_tool(tool, {"force_full_history": True})

    assert result.is_error is True
    assert "Full History Sync" in result.content[0].text
    assert "https://x.fly.dev/connections" in result.content[0].text
    assert built == []

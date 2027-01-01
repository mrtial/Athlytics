"""Runs the real app.js in Node with a stubbed page, since the header's sync
pill is built entirely in the browser."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

APP_JS = Path(__file__).resolve().parent.parent.parent / "app" / "static" / "app.js"

HARNESS = """
const fs = require("fs"), vm = require("vm");
const pill = { innerHTML: "" };
const noop = () => {};
const context = vm.createContext({
  console, setTimeout: noop, setInterval: noop,
  localStorage: { getItem: () => null, setItem: noop },
  document: {
    getElementById: (id) => (id === "sync-status" ? pill : null),
    querySelectorAll: () => [], querySelector: () => null, addEventListener: noop,
    createElement: () => ({ style: {}, setAttribute: noop }), body: { appendChild: noop },
    documentElement: { setAttribute: noop, getAttribute: () => null },
  },
  fetch: async () => ({ ok: true, json: async () => JSON.parse(process.argv[2]) }),
});
context.window = context;
context.addEventListener = noop;
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), context);
context.refreshSyncStatus().then(() => process.stdout.write(pill.innerHTML));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_failed_source_keeps_the_sync_button_and_does_not_say_reconnect():
    # A rate limit or network error is shown here too. Telling the athlete to
    # reconnect would start another login, the worst response to a rate limit.
    status = {"providers": {"garmin": {
        "connected": True, "last_run_at": "2027-01-01T00:00:00+00:00", "metrics": [],
        "auth_error": "Sync failed (GarminConnectTooManyRequestsError). See the server log.",
    }}}
    result = subprocess.run(
        ["node", "-e", HARNESS, str(APP_JS), json.dumps(status)], capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr
    # Longer wording pushes the pill past the edge of a 375px phone screen.
    assert "<strong>1 needs attention</strong>" in result.stdout
    assert "Reconnect" not in result.stdout
    assert "href='/connections'" in result.stdout
    assert "id='btn-sync-trigger'" in result.stdout

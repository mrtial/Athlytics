import struct
from pathlib import Path

import app as app_package

APP_DIR = Path(app_package.__file__).parent


def test_manifest_and_its_icons_load_without_logging_in(client):
    response = client.get("/static/manifest.json")
    manifest = response.json()

    assert response.headers["content-type"].startswith("application/json")
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/training-plans"
    for icon in manifest["icons"]:
        image = client.get(icon["src"])
        assert image.status_code == 200
        width, height = struct.unpack(">II", image.content[16:24])
        assert f"{width}x{height}" == icon["sizes"]


def test_login_page_can_be_added_to_a_home_screen(client):
    client.post("/onboarding/admin", data={"username": "athlete", "password": "hunter2hunter2"})
    client.cookies.clear()

    html = client.get("/login").text

    assert 'rel="manifest"' in html
    assert 'rel="apple-touch-icon" href="/static/app-icons/icon-180.png"' in html
    assert client.get("/static/app-icons/icon-180.png").status_code == 200


def test_status_bar_colours_match_the_page_background():
    css = (APP_DIR / "static/style.css").read_text()
    html = (APP_DIR / "templates/base.html").read_text()

    for colour in ("#f4f6fa", "#0b0f17"):
        assert f"--bg: {colour};" in css
        assert colour in html

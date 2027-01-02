import struct
from pathlib import Path

import pytest

import app as app_package
from app.settings import SKINS
from core.storage.db import connect
from scripts.build_app_icons import skin_colors

APP_DIR = Path(app_package.__file__).parent


@pytest.mark.parametrize("skin", SKINS)
def test_every_accent_has_a_manifest_and_icons_that_load_without_logging_in(client, skin):
    response = client.get(f"/static/app-icons/{skin}/manifest.json")
    manifest = response.json()

    assert response.headers["content-type"].startswith("application/json")
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/training-plans"
    assert manifest["id"] == "/"
    for icon in manifest["icons"]:
        assert f"/{skin}/" in icon["src"]
        image = client.get(icon["src"])
        assert image.status_code == 200
        width, height = struct.unpack(">II", image.content[16:24])
        assert f"{width}x{height}" == icon["sizes"]
    assert client.get(f"/static/app-icons/{skin}/icon-180.png").status_code == 200


@pytest.mark.parametrize("skin", SKINS)
def test_icon_colours_match_the_stylesheet(skin):
    background, mark = skin_colors((APP_DIR / "static/style.css").read_text(), skin)
    svg = (APP_DIR / f"static/app-icons/{skin}/icon.svg").read_text()

    assert f'fill="{background}"' in svg and f'stroke="{mark}"' in svg


def test_login_page_offers_the_icon_for_the_saved_accent(app, client):
    from app.settings import set_skin

    client.post("/onboarding/admin", data={"username": "athlete", "password": "hunter2hunter2"})
    client.cookies.clear()
    assert 'rel="apple-touch-icon" href="/static/app-icons/lime/icon-180.png"' in client.get("/login").text

    conn = connect(app.state.db_path)
    set_skin(conn, "violet")
    conn.close()
    html = client.get("/login").text

    assert 'rel="manifest" href="/static/app-icons/violet/manifest.json' in html
    assert 'rel="apple-touch-icon" href="/static/app-icons/violet/icon-180.png"' in html


def test_status_bar_colours_match_the_page_background():
    css = (APP_DIR / "static/style.css").read_text()
    html = (APP_DIR / "templates/base.html").read_text()

    for colour in ("#f4f6fa", "#0b0f17"):
        assert f"--bg: {colour};" in css
        assert colour in html

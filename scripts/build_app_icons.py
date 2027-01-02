"""Rebuild the home-screen icons and install manifest for every accent colour.

Writes app/static/app-icons/<skin>/. Colours come from style.css, so run this
after adding or changing a skin. Needs macOS, for its `sips` image converter:

    python scripts/build_app_icons.py
"""

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.settings import DEFAULT_SKIN, SKINS  # noqa: E402

STATIC_DIR = ROOT / "app" / "static"
SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">'
    '<rect width="512" height="512" fill="{background}"/>'
    '<g stroke="{mark}" stroke-width="50" stroke-linecap="round">'
    '<path d="M256 136V376"/><path d="M152.1 196L359.9 316"/><path d="M152.1 316L359.9 196"/></g></svg>\n'
)


def skin_colors(css: str, skin: str) -> tuple[str, str]:
    """The skin's accent and the colour that sits on it, from its light-mode CSS block."""
    selector = ":root" if skin == DEFAULT_SKIN else f'html[data-skin="{skin}"]'
    block = re.search(r"^" + re.escape(selector) + r" \{(.*?)^\}", css, re.MULTILINE | re.DOTALL).group(1)
    return tuple(
        re.search(rf"--{name}: (#[0-9a-f]{{6}});", block).group(1) for name in ("accent-primary", "accent-primary-fg")
    )


def manifest(skin: str) -> dict:
    base = f"/static/app-icons/{skin}"
    icon = {"type": "image/png"}
    return {
        "name": "Athlytics",
        "short_name": "Athlytics",
        "description": "Your training plan and health data.",
        # The same id for every colour, so changing colour is never a second app.
        "id": "/",
        "start_url": "/training-plans",
        "scope": "/",
        "display": "standalone",
        "background_color": "#f4f6fa",
        "theme_color": "#f4f6fa",
        "icons": [
            {"src": f"{base}/icon-192.png", "sizes": "192x192", "purpose": "any", **icon},
            {"src": f"{base}/icon-512.png", "sizes": "512x512", "purpose": "any", **icon},
            {"src": f"{base}/icon-512.png", "sizes": "512x512", "purpose": "maskable", **icon},
        ],
    }


def main() -> None:
    css = (STATIC_DIR / "style.css").read_text()
    for skin in SKINS:
        folder = STATIC_DIR / "app-icons" / skin
        folder.mkdir(parents=True, exist_ok=True)
        background, mark = skin_colors(css, skin)
        svg = folder / "icon.svg"
        svg.write_text(SVG.format(background=background, mark=mark))
        for size in (180, 192, 512):
            command = ["sips", "-s", "format", "png", "-z", str(size), str(size), str(svg)]
            subprocess.run([*command, "--out", str(folder / f"icon-{size}.png")], check=True, capture_output=True)
        (folder / "manifest.json").write_text(json.dumps(manifest(skin), indent=2) + "\n")


if __name__ == "__main__":
    main()

"""Checks that links to a heading work on GitHub, where the docs are read."""
import re
import unicodedata
from pathlib import Path
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
DOCS = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", *sorted((ROOT / "docs").glob("*.md"))]


def _without_code(path):
    return re.sub(r"```.*?```", "", path.read_text(), flags=re.DOTALL)


def _github_anchor(heading):
    """GitHub drops an emoji from a heading's address but keeps the space after
    it as a dash, along with the invisible characters that some emoji contain."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).strip().lower()
    kept = (c for c in text if c.isalnum() or c in "_- \u200d" or unicodedata.category(c).startswith("M"))
    return "".join(kept).replace(" ", "-")


def _anchors(path):
    anchors, seen = set(), {}
    for heading in re.findall(r"^#+ (.+)$", _without_code(path), re.MULTILINE):
        anchor = _github_anchor(heading)
        count = seen.get(anchor, 0)
        seen[anchor] = count + 1
        anchors.add(f"{anchor}-{count}" if count else anchor)
    return anchors


@pytest.mark.parametrize("heading,anchor", [
    ("Strava", "strava"),
    ("🧠 How the AI Coach Works", "-how-the-ai-coach-works"),
    ("⚙️ Setting Up Your AI Client", "\ufe0f-setting-up-your-ai-client"),
    ("Athlytics 🏃\u200d♂\ufe0f⚡", "athlytics-\u200d\ufe0f"),
    ("Training Plan Schema & Dashboard", "training-plan-schema--dashboard"),
])
def test_anchor_rule_matches_github(heading, anchor):
    assert _github_anchor(heading) == anchor


@pytest.mark.parametrize("doc", DOCS, ids=lambda path: path.name)
def test_links_to_headings_work(doc):
    broken = []
    for file, anchor in re.findall(r"\]\((?!https?://)([^)#\s]*)#([^)\s]+)\)", _without_code(doc)):
        target = doc.parent / file if file else doc
        if target.suffix == ".md" and unquote(anchor) not in _anchors(target):
            broken.append(f"{file}#{anchor}")
    assert broken == []

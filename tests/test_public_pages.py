"""READMEs and tqdaemon.dev: every picture exists, comes from the recorder, and the old product name is gone."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RAW = "https://raw.githubusercontent.com/wwylon/tqdaemon/main/"
READMES = sorted(ROOT.glob("README*.md"))
PAGES = sorted((ROOT / "site").rglob("*.html"))
SCREENS = {"queue.png", "why.png", "timeline.png", "metrics.png", "usage.png", "steering.png"}


def test_docs_assets_hold_only_recorded_pictures():
    """A screenshot of a live queue shows private projects; scripts/record_screens.py uses invented data."""
    found = {
        p.relative_to(ROOT / "docs" / "assets").as_posix() for p in (ROOT / "docs" / "assets").rglob("*") if p.is_file()
    }
    assert found == {"demo.gif", "icon.png", "social.jpg", "screens/screens.sha", *(f"screens/{s}" for s in SCREENS)}


@pytest.mark.parametrize("name", ["demo.gif", "social.jpg", "icon.png", *(f"screens/{s}" for s in sorted(SCREENS))])
def test_site_copy_is_the_same_picture(name):
    assert (ROOT / "site" / name).read_bytes() == (ROOT / "docs" / "assets" / name).read_bytes()


@pytest.mark.parametrize("path", READMES, ids=lambda p: p.name)
def test_readme_pictures_exist(path):
    pictures = re.findall(r"!\[[^\]]*\]\((\S+)\)", path.read_text(encoding="utf-8"))
    own = [u.removeprefix(RAW) for u in pictures if "docs/assets" in u]
    assert own and all(u.startswith("docs/assets/") for u in own), "PyPI needs the full address"
    assert [u for u in own if not (ROOT / u).is_file()] == []


@pytest.mark.parametrize("path", PAGES, ids=lambda p: p.name)
def test_site_links_and_pictures_exist(path):
    missing = []
    for url in re.findall(r'(?:href|src)="(/[^"#]*)"', path.read_text(encoding="utf-8")):
        target = ROOT / "site" / url.lstrip("/")
        if not (target / "index.html" if url.endswith("/") else target).is_file():
            missing.append(url)
    assert missing == []


def test_old_product_name_is_gone():
    for path in [*READMES, *PAGES]:
        text = path.read_text(encoding="utf-8").replace("rojkov/taskqueue", "").replace("simpletaskqueue", "")
        assert not re.search(r"task ?queue", text, re.IGNORECASE), path.name


def test_sitemap_lists_every_page():
    listed = set(re.findall(r"<loc>https://tqdaemon\.dev/([^<]*)</loc>", (ROOT / "site" / "sitemap.xml").read_text()))
    pages = {
        p.relative_to(ROOT / "site").as_posix().removesuffix("index.html")
        for p in PAGES
        if not p.name.startswith("google")
    }
    assert listed == pages

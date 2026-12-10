"""server.json (official MCP registry entry) stays in step with the package."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_server_json_matches_pyproject_and_readme() -> None:
    data = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert data["version"] == version
    pkg = data["packages"][0]
    assert pkg["identifier"] == "tqdaemon" and pkg["version"] == version and pkg["transport"]["type"] == "stdio"
    # Registry schema 2025-12-11 uses camelCase keys; snake_case is rejected with 422.
    assert pkg["registryType"] == "pypi" and "registry_type" not in pkg
    assert len(data["description"]) <= 100
    # The registry proves package ownership by this marker in the README shipped to PyPI.
    assert f"mcp-name: {data['name']}" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_site_pages_have_search_basics() -> None:
    import re

    for page in (ROOT / "site").glob("**/*.html"):
        if page.name.startswith("google"):
            continue
        html = page.read_text(encoding="utf-8")
        assert re.search(r"<title>[^<]+</title>", html), page
        assert re.search(r'name="description" content="[^"]{20,}', html), page
        assert 'rel="canonical"' in html, page
        loc = page.relative_to(ROOT / "site").as_posix().replace("index.html", "")
        assert f"https://tqdaemon.dev/{loc}" in (ROOT / "site" / "sitemap.xml").read_text(encoding="utf-8"), page


def test_site_llms_files_exist_and_json_ld_parses() -> None:
    import re

    assert (ROOT / "site" / "llms.txt").read_text(encoding="utf-8") == (ROOT / "llms.txt").read_text(encoding="utf-8")
    assert "## Features" in (ROOT / "site" / "llms-full.txt").read_text(encoding="utf-8")
    html = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    graph = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S).group(1))["@graph"]
    assert {n["@type"] for n in graph} == {"SoftwareApplication", "FAQPage"}

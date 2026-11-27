"""util/links.js: metadata URLs become links only for trusted hosts (loopback, this UI's host, link_hosts)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

MOD = (Path(__file__).resolve().parent.parent / "tqdaemon" / "static" / "js" / "util" / "links.js").as_uri()

CASES = {
    "http://127.0.0.1:6006/#/run/x": True,
    "http://localhost:8888/lab": True,
    "https://[::1]:8443/": True,
    "http://127.0.0.2:9000/": True,
    "http://ui.lan:8765/x": True,  # the host serving the UI
    "https://grafana.lab/d/1": True,  # in link_hosts
    "HTTP://127.0.0.1/": True,
    "http://evil.com/": False,
    "http://127.0.0.1.evil.com/": False,
    "http://127.0.0.1@evil.com/": False,
    "javascript:alert(1)": False,
    "file:///C:/x": False,
    "ftp://127.0.0.1/": False,
    "127.0.0.1:6006": False,
    "": False,
}


def _node(body: str) -> dict:
    script = f"import {{ safeLinkHost, metadataEntries }} from {json.dumps(MOD)};\n{body}"
    out = subprocess.run(
        ["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60, check=True
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_only_http_urls_on_trusted_hosts_are_links():
    got = _node(
        f"const cases = {json.dumps(list(CASES))};\n"
        "console.log(JSON.stringify(Object.fromEntries(cases.map(c => [c, safeLinkHost(c, ['grafana.lab'], 'ui.lan')]))));"
    )
    assert got == CASES


def test_metadata_entries_put_links_first_and_stringify_other_values():
    got = _node(
        "console.log(JSON.stringify(metadataEntries("
        "{ note: 'v3', ext: 'https://example.com/a', seed: 42, cfg: { lr: 0.1 }, dashboard: 'http://127.0.0.1:6006/' }, [], 'x')));"
    )
    assert got[0] == {"key": "dashboard", "text": "http://127.0.0.1:6006/", "href": "http://127.0.0.1:6006/"}
    rest = {e["key"]: e for e in got[1:]}
    assert rest["ext"]["href"] is None and rest["ext"]["text"] == "https://example.com/a"
    assert rest["seed"]["text"] == "42" and rest["cfg"]["text"] == '{"lr":0.1}'
    assert _node(
        "console.log(JSON.stringify([metadataEntries(null), metadataEntries([1]), metadataEntries('x')]))"
    ) == [[], [], []]

"""Round-4 open item: retention presets only fill the settings draft."""

from __future__ import annotations

import json

from tests.test_js_modules import (
    JS,
    _run,
    pytestmark,  # noqa: F401
)


def test_presets_cover_only_retention_keys_and_keep_disables() -> None:
    mod = json.dumps((JS / "components" / "cfgmodal.js").as_uri())
    out = _run(
        "globalThis.window = globalThis; globalThis.document = { getElementById: () => null };"
        f"const m = await import({mod}); console.log(JSON.stringify(m.RETENTION_PRESETS));"
    )
    assert set(out) == {"lean", "balanced", "keep"}
    assert out["keep"] == {"retention_enabled": 0}
    assert all(k.startswith("retention_") for p in out.values() for k in p)

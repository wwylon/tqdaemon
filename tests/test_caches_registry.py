"""Every process-level cache is registered in tqdaemon._caches (or explicitly exempted), and clear_all resets them."""

from __future__ import annotations

import re
from pathlib import Path

from tqdaemon import _caches

PKG = Path(__file__).resolve().parent.parent / "tqdaemon"
EMPTY = re.compile(
    r"^(_[A-Za-z0-9_]+)\s*(?::[^=\n]+)?=\s*(?:\{\}|\[\]|set\(\)|dict\(\)|OrderedDict\(\)|collections\.OrderedDict\(\))\s*(?:#.*)?$",
    re.M,
)
# Wave E: every *cache*-named container, and every module-level EMPTY container (a store filled at run time)
DECL = re.compile(
    r"^(_[A-Za-z0-9_]*(?:cache|CACHE)[A-Za-z0-9_]*)\s*(?::[^=\n]+)?=\s*(?:\{|\[|OrderedDict\(|dict\(|set\()", re.M
)


def _declared() -> set[tuple[str, str]]:
    found = set()
    for path in PKG.rglob("*.py"):
        if "static" in path.parts or path.name == "_caches.py":
            continue
        rel = path.relative_to(PKG.parent).with_suffix("")
        module = ".".join(rel.parts).removesuffix(".__init__")
        text = path.read_text(encoding="utf-8")
        for name in DECL.findall(text) + EMPTY.findall(text):
            found.add((module, name))
    return found


def test_every_module_level_cache_is_registered_or_exempt() -> None:
    known = set(_caches.CACHES) | {(m, a) for m, a, _ in _caches._SCALARS} | set(_caches.NOT_RESET)
    missing = sorted(_declared() - known)
    assert not missing, f"add these to tqdaemon/_caches.py (CACHES or NOT_RESET): {missing}"


def test_registry_entries_exist() -> None:
    import importlib

    for module, attr in _caches.CACHES:
        assert hasattr(importlib.import_module(module), attr), (module, attr)


def test_clear_all_empties_registered_caches_and_scalars() -> None:
    from tqdaemon import message_signals, yaml_sync

    yaml_sync._FAILED_YAML["x"] = (1, "e")
    yaml_sync._yaml_mtime_cache["y"] = (1, 1, None, 0, None)
    message_signals._last_run = 123.0
    assert _caches.clear_all() > 5
    assert not yaml_sync._FAILED_YAML and not yaml_sync._yaml_mtime_cache and message_signals._last_run == 0.0
    assert "yaml_sync._FAILED_YAML" in _caches.sizes()


def test_c040_every_registered_cache_has_bounds() -> None:
    missing = sorted(set(_caches.CACHES) - set(_caches.BOUNDS))
    assert not missing, f"document maxsize/TTL in _caches.BOUNDS for: {missing}"
    extra = sorted(set(_caches.BOUNDS) - set(_caches.CACHES))
    assert not extra, f"BOUNDS entries not in CACHES: {extra}"

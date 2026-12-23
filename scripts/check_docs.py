#!/usr/bin/env python3
"""Validate documentation coherence — manifest, locales, generated artifacts."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tqdaemon.docs_loader import (  # noqa: E402
    load_manifest,
    static_dir,
    validate_manifest,
)
from tqdaemon.taskspec import _KNOWN_YAML_KEYS  # noqa: E402

LOCALES = ROOT / "tqdaemon" / "static" / "locales"

SURFACE_MAP = ROOT / "docs" / "surface_map.json"


def load_surface_map() -> dict:
    try:
        return json.loads(SURFACE_MAP.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"_error": f"cannot read docs/surface_map.json: {exc}"}


def check_surface_documented() -> list[str]:
    """Every live MCP tool and CLI command has a capability-map entry."""
    from tqdaemon import cli, mcp_server

    errors: list[str] = []
    mcp_doc = (ROOT / "docs" / "mcp.md").read_text(encoding="utf-8")
    surface = load_surface_map()
    if "_error" in surface:
        return [surface["_error"]]
    mapped_mcp = {name for item in surface.get("capabilities", {}).values() for name in item.get("mcp", [])}
    mapped_cli = {name for item in surface.get("capabilities", {}).values() for name in item.get("cli", [])}
    public = [t["name"] for t in mcp_server.PUBLIC_TOOLS]
    # Every callable name (the 17 listed tools and the deprecated originals) is documented in docs/mcp.md;
    # the surface map lists only the tools tools/list shows.
    for name in dict.fromkeys([*public, *(t["name"] for t in mcp_server.TOOLS)]):
        if f"`{name}`" not in mcp_doc:
            errors.append(f"MCP tool {name!r} is not documented in docs/mcp.md")
        elif name in public and name not in mapped_mcp:
            errors.append(f"MCP tool {name!r} is missing from docs/surface_map.json")
    for cmd in cli.COMMANDS:
        if cmd not in mapped_cli:
            errors.append(f"tq command {cmd!r} is missing from docs/surface_map.json")
    for name in sorted(mapped_mcp - set(public)):
        errors.append(f"surface_map lists unknown MCP tool {name!r}")
    for name in sorted(mapped_cli - set(cli.COMMANDS)):
        errors.append(f"surface_map lists unknown tq command {name!r}")
    return errors


def check_cli_subcommands() -> list[str]:
    """Wave 8: a usage line like ``tq messages list|check|test`` must be documented sub-by-sub in docs/operators/cli.md.

    The top-level check above only looked at command names, so ``tq messages subscribe|broadcast`` and
    ``tq validate --deep`` shipped undocumented.
    """
    import re

    from tqdaemon import cli

    doc = (ROOT / "docs" / "operators" / "cli.md").read_text(encoding="utf-8")
    errors: list[str] = []
    for m in re.finditer(r"^\s+tq ([a-z][a-z-]*) +([a-z][a-z-]*(?:\|[a-z][a-z-]*)+)", cli.__doc__ or "", re.M):
        cmd, subs = m.group(1), m.group(2).split("|")
        rows = [ln for ln in doc.splitlines() if f"`tq {cmd}" in ln]
        text = " ".join(rows)
        for sub in subs:
            if sub not in text:
                errors.append(f"docs/operators/cli.md: `tq {cmd} {sub}` is in the CLI help but not in its table row")
    return errors


def _flat_keys(d: dict, pre: str = "") -> set[str]:
    out: set[str] = set()
    for k, v in d.items():
        out |= _flat_keys(v, f"{pre}{k}.") if isinstance(v, dict) else {pre + k}
    return out


# Wave G: catalogues that may lag behind en.json: the pseudo-locale is a local, git-ignored file generated for layout tests.
LOCALES_ALLOWED_STALE = {"en-XX.json"}


def check_locales() -> list[str]:
    """Every catalogue parses and - except the pseudo-locale - is complete and has no key en.json lacks (a typo or a
    removed string). `llm-localizator ... --only-missing` fills gaps."""
    errors: list[str] = []
    en = _flat_keys(json.loads((LOCALES / "en.json").read_text(encoding="utf-8")))
    for loc in sorted(LOCALES.glob("*.json")):
        try:
            keys = _flat_keys(json.loads(loc.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            errors.append(f"{loc.name}: {exc}")
            continue
        if loc.name in LOCALES_ALLOWED_STALE:
            continue
        extra = sorted(keys - en)
        if extra:
            errors.append(f"{loc.name}: {len(extra)} key(s) not in en.json, e.g. {extra[:3]}")
        missing = en - keys
        if missing:
            errors.append(f"{loc.name}: {len(missing)} key(s) missing, e.g. {sorted(missing)[:3]}")
    return errors


def check_yaml_keys_documented() -> list[str]:
    """Every YAML key ``taskspec`` accepts has a backticked row in docs/task_standards.md (§0 field reference)."""
    doc = (ROOT / "docs" / "task_standards.md").read_text(encoding="utf-8")
    return [
        f"docs/task_standards.md: YAML key `{key}` (tqdaemon/taskspec.py) has no field-reference row"
        for key in sorted(_KNOWN_YAML_KEYS)
        if not any(pat.format(key) in doc for pat in ("| `{}`", "| `{}.", "(or `{}`)", "`{}` /", "/ `{}`"))
    ]


def _flat_values(d: dict, pre: str = "") -> dict[str, object]:
    out: dict[str, object] = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out.update(_flat_values(v, f"{pre}{k}."))
        else:
            out[pre + k] = v
    return out


def untranslated_counts() -> dict[str, int]:
    """Per locale, how many values are identical to en.json and contain a letter (likely left in English)."""
    en = _flat_values(json.loads((LOCALES / "en.json").read_text(encoding="utf-8")))
    counts: dict[str, int] = {}
    for loc in sorted(LOCALES.glob("*.json")):
        if loc.name == "en.json" or loc.name in LOCALES_ALLOWED_STALE:
            continue
        vals = _flat_values(json.loads(loc.read_text(encoding="utf-8")))
        counts[loc.stem] = sum(
            1 for k, v in vals.items() if k in en and v == en[k] and any(c.isalpha() for c in str(v))
        )
    return counts


def check_untranslated() -> list[str]:
    """Ratchet: equal-to-English values per locale may only go down (limits in scripts/ratchets.json).

    Some equal values are legitimate (``OK``, ``YAML``, ``CPU``), so this is a ceiling, not zero. When a translate
    run lowers a count, lower ``locale_untranslated_max`` in the same commit.
    """
    limits = json.loads((ROOT / "scripts" / "ratchets.json").read_text(encoding="utf-8")).get(
        "locale_untranslated_max", {}
    )
    errors: list[str] = []
    for loc, n in untranslated_counts().items():
        cap = limits.get(loc)
        if cap is None:
            errors.append(f"{loc}.json: no locale_untranslated_max entry in scripts/ratchets.json ({n} equal-English)")
        elif n > cap:
            errors.append(
                f"{loc}.json: {n} values equal to English (ratchet {cap}); "
                "run `llm-localizator translate --only-missing` or translate them"
            )
    return errors


def main() -> int:
    errors = validate_manifest()
    errors += check_surface_documented()
    errors += check_cli_subcommands()
    manifest = load_manifest()

    errors += check_locales()
    errors += check_untranslated()
    errors += check_yaml_keys_documented()

    bundle = static_dir() / "help-bundle.en.json"
    labels = static_dir() / "error_labels.json"
    if not SURFACE_MAP.is_file():
        errors.append("missing docs/surface_map.json")
    if not bundle.is_file():
        errors.append("missing tqdaemon/static/help-bundle.en.json — run scripts/build_docs.py")
    if not labels.is_file():
        errors.append("missing tqdaemon/static/error_labels.json — run scripts/build_docs.py")

    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"OK: {len(manifest.get('topics', {}))} topics, {len(manifest.get('guides', {}))} guides")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

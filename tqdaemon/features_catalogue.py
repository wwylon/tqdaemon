"""Feature catalogue: ``docs/features.yaml`` -> ``docs/features.md`` and the README table.

One YAML source keeps the README, the docs page and the site from drifting apart. ``scripts/build_docs.py``
writes the generated files (and ``--check`` fails CI when they are stale); ``tests/test_features_catalogue.py``
checks that every entry points at a real doc and that the current version's changes are listed.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "docs" / "features.yaml"
DOC_OUT = ROOT / "docs" / "features.md"
README = ROOT / "README.md"
SITE = ROOT / "site"
README_START = "<!-- features:start -->"
README_END = "<!-- features:end -->"
_REQUIRED = ("id", "group", "title", "pitch", "doc")


def load(path: Path = SOURCE) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _version_key(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", v))


def _slug(heading: str) -> str:
    s = re.sub(r"[^\w\s-]", "", heading.strip().lower())
    return re.sub(r"\s", "-", s)


def problems(data: dict[str, Any], *, current_version: str, root: Path = ROOT) -> list[str]:
    """Everything wrong with the catalogue (empty list = fine)."""
    out: list[str] = []
    groups = data.get("groups") or []
    seen: set[str] = set()
    for f in data.get("features") or []:
        fid = str(f.get("id", "?"))
        for k in _REQUIRED:
            if not f.get(k):
                out.append(f"{fid}: missing '{k}'")
        if fid in seen:
            out.append(f"{fid}: duplicate id")
        seen.add(fid)
        if f.get("group") not in groups:
            out.append(f"{fid}: group {f.get('group')!r} is not in groups")
        since = str(f.get("since") or "")
        if since and _version_key(since) > _version_key(current_version):
            out.append(f"{fid}: since {since} is newer than the current version {current_version}")
        doc, _, anchor = str(f.get("doc", "")).partition("#")
        target = root / doc
        if not target.is_file():
            out.append(f"{fid}: doc {doc} does not exist")
        elif anchor:
            heads = [_slug(m.group(1)) for m in re.finditer(r"(?m)^#+\s+(.*)$", target.read_text(encoding="utf-8"))]
            if anchor not in heads:
                out.append(f"{fid}: anchor #{anchor} not found in {doc}")
    return out


def render_doc(data: dict[str, Any]) -> str:
    lines = [
        "# Features",
        "",
        "What tqdaemon can do, grouped by what you need it for. Each entry says which version added it and links to",
        "the page that explains it. This page is generated from [`features.yaml`](features.yaml); edit that file.",
        "",
    ]
    feats = data.get("features") or []
    for group in data.get("groups") or []:
        items = [f for f in feats if f["group"] == group]
        if not items:
            continue
        lines += [f"## {group}", ""]
        for f in items:
            badge = f" *(since {f['since']})*" if f.get("since") else ""
            lines.append(f"### {f['title']}{badge}")
            lines += ["", f"{f['pitch']} [Details]({_rel(f['doc'])}).", ""]
            if f.get("example"):
                lines += ["```text", str(f["example"]).rstrip("\n"), "```", ""]
    return "\n".join(lines).rstrip("\n") + "\n"


def _rel(doc: str) -> str:
    """Link from docs/features.md to a docs path ('docs/x.md' -> 'x.md')."""
    return doc[len("docs/") :] if doc.startswith("docs/") else "../" + doc


def render_readme_block(data: dict[str, Any], *, current_version: str) -> str:
    feats = data.get("features") or []
    rows = ["| Feature | What it does |", "|---|---|"]
    for f in feats:
        if f.get("headline"):
            link = f"[{f['title']}](docs/features.md#{_slug(f['title'] + (' (since ' + f['since'] + ')' if f.get('since') else ''))})"
            rows.append(f"| {link} | {f['pitch']} |")
    new = [f for f in feats if str(f.get("since") or "") == current_version]
    out = [README_START, "", *rows, ""]
    if new:
        names = "; ".join(f["title"] for f in new)
        out += [
            f"**New in {current_version}:** {names}. Everything it can do: [docs/features.md](docs/features.md).",
            "",
        ]
    else:
        out += ["Everything it can do: [docs/features.md](docs/features.md).", ""]
    out.append(README_END)
    return "\n".join(out)


def apply_readme(text: str, block: str) -> str:
    """Replace the marked block in README text; raises ValueError when the markers are missing."""
    i, j = text.find(README_START), text.find(README_END)
    if i < 0 or j < 0 or j < i:
        raise ValueError("README.md lacks the features:start / features:end markers")
    return text[:i] + block + text[j + len(README_END) :]


def outputs(current_version: str) -> dict[Path, str]:
    """Generated file -> new full content."""
    data = load()
    readme = README.read_text(encoding="utf-8")
    llms = (ROOT / "llms.txt").read_text(encoding="utf-8")
    return {
        DOC_OUT: render_doc(data),
        README: apply_readme(readme, render_readme_block(data, current_version=current_version)),
        SITE / "llms.txt": llms,
        SITE / "llms-full.txt": render_llms_full(llms, data),
    }


def render_llms_full(llms: str, data: dict[str, Any]) -> str:
    """llms.txt plus the whole feature list, with relative doc links made absolute (for agents that read one file)."""
    base = "https://github.com/wwylon/tqdaemon/blob/main/docs/"
    body = re.sub(r"\]\((?!https?:|#)([^)]+)\)", lambda m: f"]({base}{m.group(1)})", render_doc(data))
    body = body.replace("# Features", "## Features", 1)
    return llms.rstrip("\n") + "\n\n" + body

# Contributing

## Setup

```text
git clone https://github.com/wwylon/tqdaemon.git
cd tqdaemon
uv sync --group dev
uv run tq doctor
```

## Tests

```text
uv run ruff check tqdaemon/ tests/
uv run pytest -q -n 6 -m "not stress and not slow and not nightly and not flaky"   # same lanes as scripts/ci.ps1 -Mode fast
uv run python scripts/build_docs.py --check
```

## Pull requests

- Open PRs against the public repository.
- Link an issue when fixing a bug; include `tq doctor` / OS / version for runtime problems.
- Maintainers may replay accepted changes through an internal mirror; your commits can appear rewritten in the next public export. Attribution is preserved in CHANGELOG / PR comments when practical.

## Security

See [SECURITY.md](SECURITY.md). Do not file vulnerabilities in public issues.

"""Fuzz the task YAML parser: odd values must give a clear ValueError/KeyError, never a crash.

A TypeError/AttributeError from a hand-written YAML reaches the operator as a stack trace in
`tq sync`; the parser should name the bad field instead. Seeded, so failures reproduce.
"""

from __future__ import annotations

import random
from pathlib import Path

from tqdaemon.config import Project
from tqdaemon.taskspec import _KNOWN_YAML_KEYS, _parse_raw_task_dict

VALUES: list[object] = [
    None,
    True,
    0,
    -1,
    3.5,
    "",
    "x",
    "1h",
    "../etc",
    [],
    ["a"],
    [1, None],
    {},
    {"a": 1},
    {"cpu_cores": "many"},
    [{"x": []}],
]
KEYS = sorted(k for k in _KNOWN_YAML_KEYS if k not in ("task_id", "id", "command"))


def _case(rnd: random.Random) -> dict:
    raw: dict = {"task_id": "t", "command": "python -c pass"}
    for key in rnd.sample(KEYS, rnd.randint(1, 4)):
        raw[key] = rnd.choice(VALUES)
    return raw


def test_parser_rejects_odd_values_cleanly(tmp_path: Path) -> None:
    project = Project(name="p", root=tmp_path, queue_dir=tmp_path)
    path = tmp_path / "t.yaml"
    rnd = random.Random(20261208)
    crashes: list[str] = []
    for _ in range(3000):
        raw = _case(rnd)
        try:
            _parse_raw_task_dict(raw, path, project)
        except (ValueError, KeyError):
            pass
        except Exception as exc:  # noqa: BLE001 - the point of the test is to collect them
            crashes.append(f"{type(exc).__name__}: {exc} <- {raw}")
    unique = sorted({c.split(" <- ")[0] + " <- " + c.split(" <- ")[1][:200] for c in crashes})
    assert not crashes, f"{len(crashes)} crashes, e.g.:\n" + "\n".join(unique[:10])

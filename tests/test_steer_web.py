"""Steering over HTTP, the command, and the page's own logic."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.master_worker import http_request, make_handler_env
from tests.helpers.rows import add_task
from tests.test_js_views import _run
from tqdaemon import steer
from tqdaemon._cli_steer import cmd_steer
from tqdaemon.config import Project
from tqdaemon.db import is_project_frozen, open_db, set_set_limit

JS = Path(__file__).resolve().parent.parent / "tqdaemon" / "static" / "js"


@pytest.fixture
def env(tmp_path: Path) -> Any:
    projects = {
        n: Project(name=n, root=tmp_path, queue_dir=tmp_path / n, set_path=s) for n, s in (("a", "med/ct"), ("b", None))
    }
    H, db, _ = make_handler_env(tmp_path, projects=projects)
    for p in ("a", "b"):
        for i in range(2):
            add_task(db, p, f"t{i}", status="queued", predicted_duration_sec=600, resources='{"cpu_cores": 1}')
    db.commit()
    return H, db


def _steer(H: type, *rows: dict[str, Any], path: str = "/api/project-steer") -> tuple[Any, Any]:
    return http_request(H, "POST", path, {"changes": list(rows)})


def test_set_show_preview_and_clear(env: Any) -> None:
    H, db = env
    set_set_limit(db, "med", "max_tasks", 1)
    until = time.time() + 7200
    code, body = _steer(H, {"project": "a", "level": "boost", "max_tasks": 2, "until_ts": until})
    assert (code, body["ok"]) == (200, True), body
    rows = {r["project"]: r for r in http_request(H, "GET", "/api/steering")[1]["projects"]}
    assert (rows["a"]["level"], rows["a"]["max_tasks"], rows["a"]["until_ts"]) == ("boost", 2, until)
    assert rows["a"]["set_limit"] == {"set": "med", "max_tasks": 1} and rows["a"]["waiting"] == 2
    assert rows["b"]["level"] == "normal" and rows["b"]["done"]["at"]
    assert http_request(H, "GET", "/api/status")[1]["steer"] == {"a": "boost"}

    code, body = _steer(H, {"project": "b", "level": "hold"}, path="/api/steering/preview")
    assert code == 200 and body["done"]["a"]["at"] and body["done"]["b"]["at"] is None and body["first_start_at"]
    assert not is_project_frozen(db, "b") and set(steer.load_all(db)) == {"a"}

    assert http_request(H, "POST", "/api/project-steer/clear", {})[1]["projects"] == ["a"]
    assert steer.load(db) == {}
    detail = [r[0] for r in db.execute("SELECT detail FROM operator_audit WHERE action = 'project_steer' ORDER BY id")]
    assert detail[0].startswith("boost, 2 at once, until ") and detail[1] == "normal"


@pytest.mark.parametrize(
    "row, code",
    [
        ({"project": "nope", "level": "boost"}, 404),
        ({"project": "a", "level": "turbo"}, 400),
        ({"project": "a", "level": "boost", "max_tasks": "x"}, 400),
        ({"project": "a", "level": "hold", "until_empty": True}, 400),
    ],
)
def test_bad_requests(env: Any, row: dict[str, Any], code: int) -> None:
    H, db = env
    assert _steer(H, {"project": "b", "level": "first"}, row)[0] == code
    assert steer.load_all(db) == {}


def test_command_without_a_daemon(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "projects.yaml").write_text(
        f"projects:\n  p:\n    root: {tmp_path.as_posix()}\n    queue_dir: q\n", encoding="utf-8"
    )
    db = open_db(tmp_path / "queue.db")
    add_task(db, "p", "t", status="queued")
    db.commit()
    assert cmd_steer(tmp_path, ["p", "boost", "--tasks", "3", "--for=2h"]) == 0
    level = steer.load(db)["p"]
    assert level.max_tasks == 3 and 7100 < (level.until_ts or 0) - time.time() < 7300
    assert cmd_steer(tmp_path, []) == 0
    assert "boost x3" in capsys.readouterr().out
    assert cmd_steer(tmp_path, ["p", "boost", "--for", "soon"]) == 2
    assert cmd_steer(tmp_path, ["p", "throttle", "--tasks", "3"]) == 1
    assert cmd_steer(tmp_path, ["q", "boost"]) == 1
    assert cmd_steer(tmp_path, ["--clear"]) == 0
    assert steer.load(db) == {}
    db.close()


def test_page_effects_and_morning() -> None:
    out = _run(
        f"""
globalThis.matchMedia = () => ({{ matches: false }});
const m = await import({str((JS / "views" / "steering.js").as_uri())!r});
const d = (at, late = 0) => ({{ at, late, stuck: 0 }});
const rows = [
  {{ project: 'mine', waiting: 2, done: d('2026-01-01T12:00:00Z') }},
  {{ project: 'much', waiting: 2, done: d('2026-01-01T12:00:00Z') }},
  {{ project: 'same', waiting: 2, done: d('2026-01-01T12:00:00Z') }},
  {{ project: 'none', waiting: 0, done: null }},
];
const after = {{ done: {{ mine: d('2026-01-01T11:00:00Z'), much: d('2026-01-03T12:00:00Z', 1), same: d('2026-01-01T12:05:00Z') }} }};
const e = m.steerEffects(rows, after, ['mine']);
const day = new Date(m.tomorrowMorning(new Date(2026, 0, 31, 23)) * 1000);
console.log(JSON.stringify([e.map(x => [x.project, x.later]), day.getDate(), day.getHours()]));
"""
    )
    assert out == [[["mine", False], ["much", True]], 1, 8]

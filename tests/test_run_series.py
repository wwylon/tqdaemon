"""GET /api/runs/<id>/series: all metric values of a run, and what the big chart does with them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.master_worker import http_request, make_handler_env
from tests.helpers.rows import add_run, add_task
from tests.test_js_views import _run
from tqdaemon.run_series import run_series, thin

JS = Path(__file__).resolve().parent.parent / "tqdaemon" / "static" / "js"


def _add(db: Any, tmp_path: Path, lines: list[str] | None, stored: dict[str, Any]) -> int:
    log = tmp_path / "run.log"
    if lines is not None:
        log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    add_task(db, "p", "t", status="completed")
    run = add_run(
        db,
        "p",
        "t",
        status="completed",
        started_at="2026-01-01T00:00:00+00:00",
        log_path=str(log),
    )
    db.execute("UPDATE runs SET metrics_json = ? WHERE run_id = ?", (json.dumps({"_series": stored}), run))
    db.commit()
    return int(run)


@pytest.fixture
def env(tmp_path: Path) -> Any:
    return make_handler_env(tmp_path)[:2]


T0 = 1767225600.0  # 2026-01-01T00:00:00Z


def test_all_values_from_the_log_with_step_epoch_and_time(env: Any, tmp_path: Path) -> None:
    H, db = env
    lines = [f'TQ_METRIC {{"step": {i}, "loss": {100 - i}, "name": "x", "ok": true}}' for i in range(100)]
    lines[50:50] = ['TQ_METRIC {"epoch": 1, "val": 0.5}', "noise", "TQ_METRIC {broken", 'TQ_METRIC {"loss": NaN}']
    run = _add(db, tmp_path, lines, {"loss": [[T0 + 1000 + i, 1.0] for i in range(10)]})
    code, d = http_request(H, "GET", f"/api/runs/{run}/series")
    assert code == 200 and (d["source"], d["partial"], d["time_estimated"]) == ("log", False, True)
    loss = d["metrics"]["loss"]
    assert set(d["metrics"]) == {"step", "loss", "epoch", "val"}
    assert loss["v"] == [float(100 - i) for i in range(100)] and loss["step"][-1] == 99
    assert d["metrics"]["val"]["step"] == [49] and loss["epoch"][:51] == [None] * 50 + [1]
    assert loss["time"] == sorted(loss["time"]) and loss["time"][-1] == 1009 and 0 < loss["time"][0] < 20
    assert http_request(H, "GET", "/api/runs/999/series")[0] == 404


def test_stored_values_when_the_log_is_gone(env: Any, tmp_path: Path) -> None:
    _, db = env
    run = _add(db, tmp_path, None, {"loss": [[T0 + 5, 2.0], [T0 + 9, 1.0]], "acc": [[T0 + 9, 0.5]]})
    d = run_series(db, run)
    assert d is not None and (d["source"], d["partial"]) == ("stored", True)
    assert d["metrics"]["loss"]["time"] == [5.0, 9.0] and d["metrics"]["acc"]["v"] == [0.5]


def test_run_without_metrics(env: Any, tmp_path: Path) -> None:
    _, db = env
    d = run_series(db, _add(db, tmp_path, ["hello"], {}))
    assert d is not None and d["metrics"] == {}


def test_thinning_keeps_peaks() -> None:
    values = [0.0] * 20000
    values[7777], values[12345] = 9.0, -9.0
    keep = thin(values)
    assert len(keep) <= 1502 and {0, 7777, 12345, 19999} <= set(keep)


def test_chart_helpers() -> None:
    chart, comp = ((JS / a / b).as_uri() for a, b in (("util", "chart.js"), ("components", "metricchart.js")))
    out = _run(
        f"""
const c = await import({chart!r}), m = await import({comp!r});
const metric = {{ v: [3, 1, 2], step: [null, 20, 10], epoch: [1, 1, 1], n: [0, 1, 2] }};
console.log(JSON.stringify([c.niceTicks(0, 97), c.niceTicks(-0.02, 0.05, 4), c.smooth([0, 3, 0], 1), c.nearest([1, 5, 9], 6),
  c.shortNum(0.00012), c.shortNum(null), m.axisPoints(metric, 'step'), m.axesOf(metric), m.axesOf({{ v: [1, 2], n: [0, 1] }})]));
"""
    )
    assert out[0] == [0, 25, 50, 75]
    assert out[1] == [0, 0.025, 0.05]
    assert out[2:6] == [[1.5, 1, 1.5], 1, "1.2e-4", "–"]
    assert out[6:] == [{"x": [10, 20], "v": [2, 1]}, ["step"], ["n"]]


def test_compressed_log_is_read(env: Any, tmp_path: Path) -> None:
    from tqdaemon.logio import compress_log

    _, db = env
    run = _add(db, tmp_path, [f'TQ_METRIC {{"loss": {i}}}' for i in range(5)], {})
    compress_log(tmp_path / "run.log")
    d = run_series(db, run)
    assert d is not None and d["source"] == "log" and len(d["metrics"]["loss"]["v"]) == 5

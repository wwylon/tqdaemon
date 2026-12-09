"""Web UI: the Approve button, and the failure cause in the task panel."""

import json
import sys

import pytest
import yaml

from tests.helpers.master_worker import http_request, make_handler_env
from tests.test_js_modules import JS, NODE, _run
from tqdaemon.config import Project
from tqdaemon.db import parse_task_yaml, upsert_task


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_approval_state_and_error_card():
    out = _run(
        "globalThis.window = globalThis;"
        "globalThis.i18n = { t: (k) => k };"
        f"const l = await import({json.dumps((JS / 'util' / 'labels.js').as_uri())});"
        f"const {{ S }} = await import({json.dumps((JS / 'core' / 'state.js').as_uri())});"
        f"const d = await import({json.dumps((JS / 'components' / 'drawer.js').as_uri())});"
        "const t = { project: 'p', task_id: 't', status: 'failed' };"
        "S.drawerMeta = { key: 'p/t', errorExcerpt: 'ValueError: <bad>' };"
        "console.log(JSON.stringify(["
        " l.needsApproval({ status: 'queued', last_error_code: 'tq.block.approval' }),"
        " l.needsApproval({ status: 'queued', last_error_code: 'tq.block.deps' }),"
        " d.tqDrawerErrorCardHtml(t),"
        " d.tqDrawerErrorCardHtml({ ...t, status: 'running' }),"
        " d.tqDrawerErrorCardHtml({ ...t, task_id: 'other' })]));"
    )
    assert out[:2] == [True, False]
    assert "ValueError: &lt;bad&gt;" in out[2]
    assert out[3:] == ["", ""]


def test_task_detail_carries_the_error_excerpt_of_a_failed_run(tmp_path):
    handler, db, _home = make_handler_env(tmp_path)
    q = tmp_path / "q"
    q.mkdir()
    yml = q / "t.yaml"
    yml.write_text(yaml.dump({"task_id": "t", "command": sys.executable}), encoding="utf-8")
    upsert_task(db, parse_task_yaml(yml, Project(name="p", root=tmp_path, queue_dir=q)))
    log = tmp_path / "run.log"
    log.write_text("start\nTraceback (most recent call last):\n  File 'x'\nValueError: boom\n", encoding="utf-8")
    db.execute(
        "INSERT INTO runs (project, task_id, status, started_at, log_path) VALUES ('p','t','failed','2026-01-01',?)",
        (str(log),),
    )
    db.commit()
    assert http_request(handler, "GET", "/api/tasks/p/t")[1]["task"]["error_excerpt"] == "ValueError: boom"
    db.execute("UPDATE runs SET status='completed'")
    db.commit()
    assert "error_excerpt" not in http_request(handler, "GET", "/api/tasks/p/t")[1]["task"]

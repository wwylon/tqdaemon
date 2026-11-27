"""Config audit records before/after values and can be rolled back."""

from __future__ import annotations

import json

from tests.helpers.master_worker import http_request, make_handler_env
from tqdaemon.db import get_config
from tqdaemon.operator_features import list_audit


def test_config_change_records_diff_and_rolls_back(tmp_path):
    handler, db, _home = make_handler_env(tmp_path)
    old = get_config(db)["scheduler_interval_sec"]
    new = old + 7
    assert http_request(handler, "POST", "/api/config", {"scheduler_interval_sec": new})[0] == 200
    ev = [e for e in list_audit(db) if e["action"] == "config"][0]
    assert json.loads(ev["detail"])["changes"]["scheduler_interval_sec"] == {"old": old, "new": new}
    status, body = http_request(handler, "POST", f"/api/audit/{ev['id']}/rollback", {})
    assert status == 200 and body["restored"] == ["scheduler_interval_sec"]
    assert get_config(db)["scheduler_interval_sec"] == old
    assert any(e["action"] == "config_rollback" for e in list_audit(db))


def test_rollback_rejections(tmp_path):
    handler, db, _home = make_handler_env(tmp_path)
    assert http_request(handler, "POST", "/api/audit/9999/rollback", {})[0] == 404
    assert http_request(handler, "POST", "/api/audit/abc/rollback", {})[0] == 400
    http_request(handler, "POST", "/api/health/ack", {})
    ev = list_audit(db)[0]
    assert http_request(handler, "POST", f"/api/audit/{ev['id']}/rollback", {})[0] == 409


def test_secret_not_recorded_or_restored(tmp_path):
    handler, db, _home = make_handler_env(tmp_path)
    http_request(handler, "POST", "/api/config", {"auth_token": "supersecretvalue1"})
    ev = [e for e in list_audit(db) if e["action"] == "config"][0]
    assert "supersecretvalue1" not in ev["detail"]
    status, body = http_request(handler, "POST", f"/api/audit/{ev['id']}/rollback", {})
    assert body["restored"] == [] and body["skipped"]["auth_token"] == "secret"


def test_audit_filters_by_task_target(tmp_path):
    """The drawer's Audit tab asks for one task's actions: project + target (= task id)."""
    from tqdaemon.operator_features import write_audit

    handler, db, _home = make_handler_env(tmp_path)
    write_audit(db, "alice", "priority", "p", "t1", "70")
    write_audit(db, "bob", "stop", "p", "t2", None)
    write_audit(db, "web", "retry", "q", "t1", None)
    assert [e["action"] for e in list_audit(db, project="p", target="t1")] == ["priority"]
    status, body = http_request(handler, "GET", "/api/audit?project=p&target=t1")
    assert status == 200 and [(e["actor"], e["target"]) for e in body["events"]] == [("alice", "t1")]


def test_task_detail_returns_metadata_object_and_link_hosts(tmp_path):
    """T-210: the drawer gets metadata as an object plus the extra hosts it may render as links."""
    from tqdaemon.db import set_config

    handler, db, home = make_handler_env(tmp_path)
    import sys

    import yaml

    from tqdaemon.config import Project
    from tqdaemon.db import parse_task_yaml, upsert_task

    q = tmp_path / "q"
    q.mkdir()
    yml = q / "t.yaml"
    meta = {"dashboard": "http://127.0.0.1:6006/", "seed": 1}
    yml.write_text(yaml.dump({"task_id": "t", "command": sys.executable, "metadata": meta}), encoding="utf-8")
    upsert_task(db, parse_task_yaml(yml, Project(name="p", root=tmp_path, queue_dir=q)))
    db.commit()
    set_config(db, "link_hosts", " Grafana.lab , ,ci.lan")
    status, body = http_request(handler, "GET", "/api/tasks/p/t")
    assert status == 200
    assert body["task"]["metadata"] == meta
    assert body["link_hosts"] == ["grafana.lab", "ci.lan"]

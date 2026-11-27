"""Project messaging: masks, layered subscriptions, channels, dedupe, per-task overrides, surfaces."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from tqdaemon import messages
from tqdaemon.db import open_db


def _home(tmp_path: Path, *, project_yaml: dict | None = None, operator: dict | None = None, extra_projects=None):
    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "proj"
    (root / ".tqdaemon").mkdir(parents=True)
    projects = {"demo": {"root": str(root)}}
    projects.update(extra_projects or {})
    (home / "projects.yaml").write_text(yaml.safe_dump({"projects": projects}), encoding="utf-8")
    if project_yaml is not None:
        (root / ".tqdaemon" / "project.yaml").write_text(yaml.safe_dump({"messages": project_yaml}), encoding="utf-8")
    if operator is not None:
        (home / "messaging.yaml").write_text(yaml.safe_dump({"messages": operator}), encoding="utf-8")
    open_db(home / "queue.db").close()
    return home, root


def _msgs(home: Path, **kw):
    conn = open_db(home / "queue.db")
    try:
        return messages.list_messages(conn, **kw)
    finally:
        conn.close()


# ----------------------------------------------------------------------------------------------- masks


def test_mask_groups_globs_negation_and_severity() -> None:
    m = messages.mask_matches
    assert m(["task"], "task.failed", "warn")
    assert m(["task.failed"], "task.failed", "warn") and not m(["task.failed"], "task.completed", "info")
    assert m(["hint.*"], "hint.ram_outlier", "warn")
    assert m(["*"], "project.renamed", "action")
    assert not m(["task", "-task.started"], "task.started", "info")
    assert m(["advice"], "spec.warning", "warn", "warn") and not m(["advice"], "spec.warning", "warn", "action")
    assert not m([], "task.failed", "warn")


def test_every_kind_has_a_known_group_and_severity() -> None:
    for kind, info in messages.KINDS.items():
        assert kind.split(".")[0] in messages.GROUPS or info.group in messages.GROUPS
        assert info.severity in messages.SEVERITIES


# ------------------------------------------------------------------------------------- configuration


def test_default_without_config_only_ui_and_mcp(tmp_path: Path) -> None:
    home, _ = _home(tmp_path)
    eff = messages.resolve(home, "demo")
    assert set(eff.channels) == {"ui", "mcp"}
    assert eff.routes_for("spec.warning", "warn") == ["ui", "mcp"]
    assert eff.routes_for("task.completed", "info") == []  # successes are not pushed by default


def test_project_file_defines_inbox_inside_root_and_subscribes(tmp_path: Path) -> None:
    home, root = _home(
        tmp_path,
        project_yaml={
            "channels": {"inbox": {"type": "dir", "path": "{root}/.tqdaemon/inbox"}},
            "subscribe": [{"channel": "inbox", "mask": ["advice"], "min_severity": "warn"}],
        },
    )
    eff = messages.resolve(home, "demo")
    assert eff.channels["inbox"]["type"] == "dir" and not eff.warnings
    assert "inbox" in eff.routes_for("spec.warning", "warn")
    assert "inbox" not in eff.routes_for("task.failed", "warn")


def test_project_file_cannot_define_command_or_escape_root(tmp_path: Path) -> None:
    home, root = _home(
        tmp_path,
        project_yaml={
            "channels": {
                "evil": {"type": "command", "argv": ["calc"]},
                "out": {"type": "dir", "path": str(tmp_path / "elsewhere")},
                "up": {"type": "dir", "path": "{root}/../elsewhere"},
            },
            "subscribe": [{"channel": "evil", "mask": ["*"]}],
        },
    )
    eff = messages.resolve(home, "demo")
    assert "evil" not in eff.channels and "out" not in eff.channels and "up" not in eff.channels
    text = " ".join(eff.warnings)
    assert "operator" in text and "outside the project root" in text and "unknown channel" in text


def test_project_cannot_redefine_an_operator_channel(tmp_path: Path) -> None:
    box = tmp_path / "inbox" / "demo"
    box.mkdir(parents=True)
    home, root = _home(
        tmp_path,
        operator={"channels": {"inbox": {"type": "dir", "path": str(tmp_path / "inbox" / "{project}")}}},
        project_yaml={"channels": {"inbox": {"type": "dir", "path": "{root}/mine"}}},
    )
    eff = messages.resolve(home, "demo")
    assert "{project}" in eff.channels["inbox"]["path"]
    assert any("defined by the operator" in w for w in eff.warnings)


def test_trust_flag_lets_project_files_use_operator_features(tmp_path: Path) -> None:
    home, root = _home(
        tmp_path,
        operator={"trust_project_files": True},
        project_yaml={"channels": {"x": {"type": "dir", "path": str(tmp_path / "anywhere")}}},
    )
    assert "x" in messages.resolve(home, "demo").channels


def test_operator_subscription_applies_to_every_project_and_project_narrows_it(tmp_path: Path) -> None:
    (tmp_path / "inbox" / "demo").mkdir(parents=True)
    home, root = _home(
        tmp_path,
        operator={
            "channels": {"inbox": {"type": "dir", "path": str(tmp_path / "inbox" / "{project}")}},
            "defaults": {"subscribe": [{"channel": "inbox", "mask": ["advice", "project"], "min_severity": "warn"}]},
        },
    )
    eff = messages.resolve(home, "demo")
    assert "inbox" in eff.routes_for("project.renamed", "action")
    (root / ".tqdaemon" / "project.yaml").write_text(
        yaml.safe_dump({"messages": {"subscribe": [{"channel": "inbox", "mask": ["project.renamed"]}]}}),
        encoding="utf-8",
    )
    eff2 = messages.resolve(home, "demo")
    assert "inbox" not in eff2.routes_for("spec.warning", "warn")
    assert "inbox" in eff2.routes_for("project.renamed", "action")


# ---------------------------------------------------------------------------------- the inbox channel


def _inbox_home(tmp_path: Path, mask=("advice", "project")):
    box = tmp_path / "inbox" / "demo"
    box.mkdir(parents=True)
    home, root = _home(
        tmp_path,
        operator={
            "channels": {
                "inbox": {
                    "type": "dir",
                    "path": str(tmp_path / "inbox" / "{project}"),
                    "format": "markdown-fm",
                }
            },
            "subscribe": [{"channel": "inbox", "mask": list(mask), "min_severity": "warn"}],
        },
    )
    return home, root, box


def test_house_inbox_file_has_the_documented_name_and_front_matter(tmp_path: Path) -> None:
    home, _, box = _inbox_home(tmp_path)
    msg = messages.emit(
        home,
        "spec.warning",
        "demo",
        title="a.yaml: warning",
        summary="unknown resources key(s) ignored: cpu",
        refs=["a.yaml"],
    )
    assert msg and msg["deliveries"]["inbox"].startswith("written:")
    files = list(box.glob("*.md"))
    assert len(files) == 1
    assert files[0].name.endswith("_P2_from-tqdaemon_spec-warning-demo.md")
    assert files[0].name[:4].isdigit()
    text = files[0].read_text(encoding="utf-8")
    head, body = text.split("---\n", 2)[1:]
    meta = yaml.safe_load(head)
    assert meta["from"] == "tqdaemon" and meta["to"] == "demo" and meta["priority"] == "P2"
    assert meta["type"] == "info" and meta["trust"] == "system-generated" and meta["kind"] == "spec.warning"
    assert len(meta["summary"]) <= 100 and "a.yaml" in str(meta["refs"])
    assert body.lstrip().startswith("## a.yaml: warning")
    assert not list(box.glob(".tq-*"))  # temp file removed


def test_action_severity_is_p1_and_needs_reply_is_a_request(tmp_path: Path) -> None:
    home, _, box = _inbox_home(tmp_path)
    messages.emit(home, "project.renamed", "demo", title="renamed", needs_reply=True)
    text = next(box.glob("*.md")).read_text(encoding="utf-8")
    assert "_P1_" in next(box.glob("*.md")).name and "type: request" in text


def test_missing_mailbox_is_skipped_not_created(tmp_path: Path) -> None:
    home, root = _home(
        tmp_path,
        operator={
            "channels": {"inbox": {"type": "dir", "path": str(tmp_path / "nowhere" / "{project}")}},
            "subscribe": [{"channel": "inbox", "mask": ["advice"]}],
        },
    )
    msg = messages.emit(home, "spec.warning", "demo", title="x")
    assert msg and msg["deliveries"]["inbox"].startswith("skipped: mailbox")
    assert not (tmp_path / "nowhere").exists()


def test_same_name_in_one_day_gets_a_suffix_and_never_overwrites(tmp_path: Path) -> None:
    home, _, box = _inbox_home(tmp_path)
    messages.emit(home, "spec.warning", "demo", title="one", dedupe_key="k1")
    messages.emit(home, "spec.warning", "demo", title="two", dedupe_key="k2")
    names = sorted(p.name for p in box.glob("*.md"))
    assert len(names) == 2 and sum(n.endswith("-2.md") for n in names) == 1


def test_dedupe_counts_instead_of_resending(tmp_path: Path) -> None:
    home, _, box = _inbox_home(tmp_path)
    first = messages.emit(home, "spec.warning", "demo", title="x", dedupe_key="same")
    again = messages.emit(home, "spec.warning", "demo", title="x", dedupe_key="same")
    assert first and again and again["deduped"] and again["count"] == 2
    assert len(list(box.glob("*.md"))) == 1
    assert len(_msgs(home)) == 1


def test_rate_limit_stores_but_does_not_push(tmp_path: Path) -> None:
    home, _, box = _inbox_home(tmp_path)
    (home / "messaging.yaml").write_text(
        yaml.safe_dump(
            {
                "messages": {
                    "channels": {"inbox": {"type": "dir", "path": str(tmp_path / "inbox" / "{project}")}},
                    "subscribe": [{"channel": "inbox", "mask": ["advice"]}],
                    "limits": {"per_kind_per_day": 2},
                }
            }
        ),
        encoding="utf-8",
    )
    for i in range(4):
        messages.emit(home, "spec.warning", "demo", title=f"w{i}", dedupe_key=f"k{i}")
    assert len(list(box.glob("*.md"))) == 2
    assert len(_msgs(home)) == 4
    assert _msgs(home)[-1]["deliveries"]["inbox"] == "rate-limited"


def test_json_format_and_jsonl_channel(tmp_path: Path) -> None:
    home, root = _home(
        tmp_path,
        project_yaml={
            "channels": {
                "j": {"type": "dir", "path": "{root}/.tqdaemon/out", "format": "json"},
                "log": {"type": "jsonl"},
            },
            "subscribe": [{"channel": "j", "mask": ["advice"]}, {"channel": "log", "mask": ["advice"]}],
        },
    )
    messages.emit(home, "spec.warning", "demo", title="x")
    doc = json.loads(next((root / ".tqdaemon" / "out").glob("*.json")).read_text(encoding="utf-8"))
    assert doc["schema"] == "tqdaemon.message/1" and doc["kind"] == "spec.warning"
    line = (root / ".tqdaemon" / "messages.jsonl").read_text(encoding="utf-8").splitlines()[0]
    assert json.loads(line)["project"] == "demo"


# --------------------------------------------------------------------------------------- per-task


def _task_row(home: Path, notify) -> None:
    conn = open_db(home / "queue.db")
    conn.execute(
        "INSERT INTO tasks (project, task_id, status, enabled, command, enqueued_at, updated_at, notify)"
        " VALUES ('demo','t1','queued',1,'x','2026-01-01','2026-01-01',?)",
        (json.dumps(notify),),
    )
    conn.commit()
    conn.close()


def test_task_notify_unsubscribes_and_adds_channels(tmp_path: Path) -> None:
    home, _, box = _inbox_home(tmp_path)
    _task_row(home, [{"channel": "inbox", "mask": [], "min_severity": "info"}])
    messages.emit(home, "spec.warning", "demo", task_id="t1", title="noisy task")
    assert not list(box.glob("*.md"))
    assert _msgs(home)[0]["channels"] == ["ui", "mcp"]  # others unchanged


def test_task_notify_false_silences_pushes_but_keeps_ui(tmp_path: Path) -> None:
    home, _, box = _inbox_home(tmp_path)
    _task_row(home, False)
    messages.emit(home, "spec.warning", "demo", task_id="t1", title="quiet")
    assert not list(box.glob("*.md")) and _msgs(home)[0]["channels"] == ["ui", "mcp"]


def test_task_notify_cannot_reference_unknown_channels(tmp_path: Path) -> None:
    home, _ = _home(tmp_path)
    eff = messages.resolve(home, "demo", task_notify=[{"channel": "../../etc", "mask": ["*"]}])
    assert "../../etc" not in eff.channels and any("unknown channel" in w for w in eff.warnings)


def test_taskspec_parses_notify(tmp_path: Path) -> None:
    from tqdaemon.config import Project
    from tqdaemon.taskspec import parse_task_yaml_many

    proj = Project(name="demo", root=tmp_path, queue_dir=tmp_path / "q")
    (tmp_path / "q").mkdir()
    f = tmp_path / "q" / "t.yaml"
    f.write_text(
        "id: t\ncommand: python\nargs: [x.py]\nnotify:\n  - {channel: inbox, mask: [task.failed], min_severity: warn}\n",
        encoding="utf-8",
    )
    (task,) = parse_task_yaml_many(f, proj)
    assert task.notify == ({"channel": "inbox", "mask": ["task.failed"], "min_severity": "warn"},)
    f.write_text("id: t\ncommand: python\nargs: [x.py]\nnotify: false\n", encoding="utf-8")
    assert parse_task_yaml_many(f, proj)[0].notify is None
    f.write_text("id: t\ncommand: python\nargs: [x.py]\nnotify: nope\n", encoding="utf-8")
    with pytest.raises(ValueError, match="notify"):
        parse_task_yaml_many(f, proj)


# --------------------------------------------------------------------------------------- surfaces


def test_drain_messages_cursor_and_ack(tmp_path: Path) -> None:
    home, _ = _home(tmp_path)
    messages.emit(home, "spec.warning", "demo", title="a", dedupe_key="a")
    messages.emit(home, "spec.invalid", "demo", title="b", dedupe_key="b", needs_reply=True)
    out = messages.drain_messages(home, project="demo")
    assert out["count"] == 2 and out["last_id"] == out["messages"][-1]["id"]
    assert messages.drain_messages(home, project="demo", since_id=out["last_id"])["count"] == 0
    conn = open_db(home / "queue.db")
    assert messages.ack_message(conn, out["messages"][0]["id"]) and not messages.ack_message(conn, 9999)
    conn.close()
    assert messages.drain_messages(home, project="demo")["count"] == 1


def test_mcp_tools_registered_and_working(tmp_path: Path) -> None:
    from tqdaemon import mcp_server

    home, _ = _home(tmp_path)
    messages.emit(home, "spec.warning", "demo", title="a")
    names = {t["name"] for t in mcp_server.TOOLS}
    assert {"drain_messages", "ack_message"} <= names
    got = mcp_server._call_tool(home, "drain_messages", {"project": "demo"})
    assert got["count"] == 1
    assert mcp_server._call_tool(home, "ack_message", {"id": got["messages"][0]["id"]})["ok"] is True


def test_rest_list_and_ack(tmp_path: Path) -> None:
    from tests.helpers.master_worker import http_request, make_handler_env

    H, db, _ = make_handler_env(tmp_path / "h", projects={})
    home = Path(db.execute("PRAGMA database_list").fetchone()[2]).parent
    messages.emit(home, "spec.warning", "demo", title="a", conn=db)
    code, out = http_request(H, "GET", "/api/messages?project=demo&channel=ui")
    assert code == 200 and out["count"] == 1
    mid = out["messages"][0]["id"]
    code, res = http_request(H, "POST", f"/api/messages/{mid}/ack", body={})
    assert code == 200 and res["ok"]
    assert http_request(H, "GET", "/api/messages?project=demo")[1]["count"] == 0
    assert http_request(H, "GET", "/api/messages?project=demo&all=1")[1]["count"] == 1
    db.close()


def test_cli_check_and_test_and_list(tmp_path: Path, capsys) -> None:
    from tqdaemon._cli_messages import cmd_messages

    home, _, box = _inbox_home(tmp_path)
    assert cmd_messages(home, ["check", "demo"]) == 0
    out = capsys.readouterr().out
    assert "inbox" in out and "messaging.yaml" in out and "mailbox exists" in out
    assert cmd_messages(home, ["test", "demo", "--channel", "inbox"]) == 0
    assert len(list(box.glob("*.md"))) == 1 and "written:" in capsys.readouterr().out
    assert cmd_messages(home, ["list", "--project", "demo"]) == 0
    assert "platform.test" in capsys.readouterr().out
    assert cmd_messages(home, ["bogus"]) == 2  # F-344: usage errors exit 2


def test_task_terminal_event_becomes_a_message(tmp_path: Path) -> None:
    from tqdaemon.notify import emit_task_notify

    home, _ = _home(tmp_path)
    emit_task_notify(
        home, project="demo", task_id="t1", status="failed", run_id=7, exit_code=2,
        last_error_code="tq.run.nonzero", notify_url=None, started_by=None, post=False,
        cfg={"toast_notifications": False},
    )  # fmt: skip
    (m,) = _msgs(home)
    assert m["kind"] == "task.failed" and "exit code 2" in m["summary"] and "ui" in m["channels"]
    emit_task_notify(
        home, project="demo", task_id="t2", status="completed", run_id=8, exit_code=0,
        last_error_code=None, notify_url=None, started_by=None, post=False, cfg={"toast_notifications": False},
    )  # fmt: skip
    ok = [x for x in _msgs(home) if x["kind"] == "task.completed"]
    assert ok and ok[0]["channels"] == []  # stored, but nobody subscribed by default


def test_spec_warning_from_yaml_sync_reaches_the_project(tmp_path: Path) -> None:
    from tqdaemon.config import Project
    from tqdaemon.yaml_sync import _sync_project

    home, root = _home(
        tmp_path,
        project_yaml={
            "channels": {"inbox": {"type": "dir", "path": "{root}/.tqdaemon/inbox"}},
            "subscribe": [{"channel": "inbox", "mask": ["advice"]}],
        },
    )
    q = root / "experiments" / "operator_queue"
    q.mkdir(parents=True)
    (q / "a.yaml").write_text("id: a\ncommand: python\nargs: [x.py]\nresources: {cpu: 2}\n", encoding="utf-8")
    (q / "bad.yaml").write_text("id: bad\ncommand: python\nargs: [x.py]\nnotify: nope\n", encoding="utf-8")
    proj = Project(name="demo", root=root, queue_dir=q)
    conn = open_db(home / "queue.db")
    _sync_project(conn, proj, home=home, force=True)
    conn.close()
    kinds = sorted(m["kind"] for m in _msgs(home))
    assert kinds == ["spec.invalid", "spec.warning"]
    assert len(list((root / ".tqdaemon" / "inbox").glob("*.md"))) == 2


def test_rename_sends_a_project_message_with_the_checklist(tmp_path: Path) -> None:
    from tqdaemon.project_rename import rename_project

    home, root = _home(tmp_path)
    conn = open_db(home / "queue.db")
    rename_project(home, conn, "demo", "demo2")
    conn.close()
    (m,) = [x for x in _msgs(home) if x["kind"] == "project.renamed"]
    assert m["project"] == "demo2" and "inbox/demo" in m["body"] and "ui" in m["channels"]


def test_webhook_channel_is_validated_and_signed(tmp_path: Path, monkeypatch) -> None:
    from tqdaemon import notify

    sent: list = []
    monkeypatch.setattr(notify, "_ensure_webhook_worker", lambda: None)
    monkeypatch.setattr(notify._WEBHOOK_QUEUE, "put_nowait", lambda item: sent.append(item))
    monkeypatch.setenv("TQ_HOOK_SECRET", "s3cret")
    home, _ = _home(
        tmp_path,
        project_yaml={
            "channels": {
                "ok": {
                    "type": "webhook",
                    "url": "http://127.0.0.1:9/h",
                    "format": "slack",
                    "secret_env": "TQ_HOOK_SECRET",
                },
                "remote": {"type": "webhook", "url": "https://example.com/h"},
            },
            "subscribe": [{"channel": "ok", "mask": ["advice"]}],
        },
    )
    eff = messages.resolve(home, "demo")
    assert "ok" in eff.channels and "remote" not in eff.channels  # remote hosts need notify_allow_remote / operator
    messages.emit(home, "spec.warning", "demo", title="x")
    (url, payload, _home_arg, _allow, headers) = sent[0]
    assert url.startswith("http://127.0.0.1") and "text" in payload and headers["X-TQ-Signature"].startswith("sha256=")


def test_every_kind_is_documented() -> None:
    doc = (Path(__file__).resolve().parent.parent / "docs" / "messaging.md").read_text(encoding="utf-8")
    missing = [k for k in messages.KINDS if f"`{k}`" not in doc]
    assert not missing, f"document these kinds in docs/messaging.md: {missing}"


def test_example_configs_are_valid(tmp_path: Path) -> None:
    ex = Path(__file__).resolve().parent.parent / "examples" / "messaging"
    files = sorted(ex.glob("*.yaml"))
    assert files, "examples/messaging/*.yaml missing"
    for f in files:
        if f.name.startswith("task-"):
            from tqdaemon.config import Project
            from tqdaemon.taskspec import parse_task_yaml_many

            qdir = tmp_path / "q"
            qdir.mkdir(exist_ok=True)
            (qdir / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
            (task,) = parse_task_yaml_many(qdir / f.name, Project(name="demo", root=tmp_path, queue_dir=qdir))
            assert task.notify
            continue
        data = yaml.safe_load(f.read_text(encoding="utf-8"))
        layer = messages._section(data)
        eff = messages.Effective(project="demo", root=tmp_path)
        eff.channels = {"ui": {"type": "ui"}, "mcp": {"type": "mcp"}}
        messages._apply_layer(eff, layer, f.name, trusted=True, home=tmp_path, allow_remote=True, locked=set())
        assert not eff.warnings, (f.name, eff.warnings)

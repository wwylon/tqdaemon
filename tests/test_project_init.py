"""``tq init`` registers a folder as a project without hand-editing projects.yaml."""

from __future__ import annotations

from pathlib import Path

import pytest

from tqdaemon.config import load_projects, registry_path
from tqdaemon.project_init import InitError, default_name, register


def test_register_creates_registry_and_queue_dir(tmp_path: Path) -> None:
    home, root = tmp_path / "home", tmp_path / "my project"
    root.mkdir()
    name, queue = register(home, root)
    assert name == "my-project" and queue.is_dir()
    projects = load_projects(home)
    assert projects["my-project"].root == root.resolve()


def test_existing_file_keeps_comments_and_crlf(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    registry_path(home).write_bytes(b"# my projects\r\nprojects:\r\n  a:\r\n    root: " + str(first).encode() + b"\r\n")
    register(home, second, "b")
    raw = registry_path(home).read_bytes().decode()
    assert raw.startswith("# my projects\r\n") and "\n" not in raw.replace("\r\n", "")
    assert set(load_projects(home)) == {"a", "b"}


def test_duplicate_name_or_root_and_bad_names_are_refused(tmp_path: Path) -> None:
    home, root, other = tmp_path / "home", tmp_path / "r", tmp_path / "o"
    root.mkdir()
    other.mkdir()
    register(home, root, "r")
    with pytest.raises(InitError, match="already registered"):
        register(home, other, "r")
    with pytest.raises(InitError, match="already registered as"):
        register(home, root, "again")
    with pytest.raises(InitError, match="must match"):
        register(home, other, "bad name")
    with pytest.raises(InitError, match="not a folder"):
        register(home, tmp_path / "missing")


def test_default_name_is_safe() -> None:
    assert default_name(Path("/x/My Project (v2)")) == "My-Project-v2"
    assert default_name(Path("/x/...")) == "project"

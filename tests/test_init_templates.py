"""C-049: ``tq init --template`` gallery."""

from __future__ import annotations

from pathlib import Path

from tqdaemon.init_templates import TEMPLATES, apply_template, list_templates
from tqdaemon.project_init import register


def test_list_templates_canonical() -> None:
    ids = list_templates()
    assert ids == ["pytest", "cmake", "ml-train", "llm-batch", "ffmpeg", "whisper"]
    for tid in ids:
        assert tid in TEMPLATES


def test_apply_template_writes_queue_yaml(tmp_path: Path) -> None:
    home, root = tmp_path / "home", tmp_path / "proj"
    root.mkdir()
    register(home, root, "proj")
    written = apply_template(root, "pytest")
    assert len(written) == 1
    yml = root / "experiments" / "operator_queue" / "pytest-suite.yaml"
    assert yml.is_file()
    text = yml.read_text(encoding="utf-8")
    assert "task_id: pytest-suite" in text
    assert "enabled: false" in text
    # Idempotent: second apply skips existing files
    assert apply_template(root, "pytest") == []


def test_ml_train_writes_script_stub(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    written = apply_template(root, "ml-train")
    rels = {str(p.relative_to(root)).replace("\\", "/") for p in written}
    assert "experiments/operator_queue/ml-train.yaml" in rels
    assert "scripts/train.py" in rels


def test_unknown_template_raises(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    try:
        apply_template(root, "nope")
        raise AssertionError("expected KeyError")
    except KeyError as exc:
        assert "pytest" in str(exc)

"""Built-in YAML recipes for ``tq init --template`` (C-049).

Each template writes one queue YAML (and optional stub scripts) into the project's
``experiments/operator_queue/`` after registration. Templates are intentionally
``enabled: false`` so sync does not start work until the operator edits and enables.
"""

from __future__ import annotations

from pathlib import Path

TEMPLATES: dict[str, dict[str, str]] = {
    "pytest": {
        "queue/pytest-suite.yaml": """\
task_id: pytest-suite
description: Run the project's pytest suite (edit args/paths as needed)
command: python
args: [-m, pytest, -q, --tb=short]
enabled: false
priority: 40
resources:
  cpu_cores: 2
  ram_gib: 2
wall_clock_cap_sec: 1800
""",
    },
    "cmake": {
        "queue/cmake-build.yaml": """\
task_id: cmake-build
description: Out-of-tree CMake configure + build
command: cmake
args: [--build, build, --parallel]
enabled: false
priority: 35
resources:
  cpu_cores: 4
  ram_gib: 4
wall_clock_cap_sec: 3600
execution_semantics: checkpointable
""",
    },
    "ml-train": {
        "queue/ml-train.yaml": """\
task_id: ml-train
description: Checkpointable ML training (wire tq_client in the script)
command: python
args: [scripts/train.py, --out, runs/ml-train]
resume_args: [scripts/train.py, --out, runs/ml-train, --resume]
enabled: false
priority: 50
resources:
  cpu_cores: 4
  ram_gib: 16
  gpu_vram_gib: 8
wall_clock_cap_sec: 14400
execution_semantics: checkpointable
auto_retry_on_cap: true
""",
        "scripts/train.py": """\
\"\"\"Stub: replace with real training; use tq_client for progress + checkpoints.\"\"\"
from __future__ import annotations

import argparse
from pathlib import Path


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--resume", action="store_true")
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    print("(0%) stub train — replace scripts/train.py")
    print("(100%) done")


if __name__ == "__main__":
    main()
""",
    },
    "llm-batch": {
        "queue/llm-batch.yaml": """\
task_id: llm-batch
description: Batch LLM / eval jobs (adjust model + prompt paths)
command: python
args: [scripts/llm_batch.py, --out, runs/llm-batch]
enabled: false
priority: 45
resources:
  cpu_cores: 2
  ram_gib: 8
  gpu_vram_gib: 12
wall_clock_cap_sec: 7200
""",
        "scripts/llm_batch.py": """\
\"\"\"Stub batch runner — replace with your eval / inference loop.\"\"\"
from __future__ import annotations

import argparse
from pathlib import Path


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    print("(0%) stub llm-batch")
    print("(100%) done")


if __name__ == "__main__":
    main()
""",
    },
    "ffmpeg": {
        "queue/ffmpeg-batch.yaml": """\
task_id: ffmpeg-batch
description: Transcode / filter media (edit -i paths and codec flags)
command: ffmpeg
args: [-y, -i, input.mp4, -c:v, libx264, -crf, "23", runs/out.mp4]
enabled: false
priority: 30
resources:
  cpu_cores: 4
  ram_gib: 4
wall_clock_cap_sec: 7200
""",
    },
    "whisper": {
        "queue/whisper-transcribe.yaml": """\
task_id: whisper-transcribe
description: Local Whisper transcription (install openai-whisper or whisper.cpp)
command: whisper
args: [audio.wav, --model, medium, --output_dir, runs/whisper]
enabled: false
priority: 40
resources:
  cpu_cores: 2
  ram_gib: 8
  gpu_vram_gib: 6
wall_clock_cap_sec: 7200
""",
    },
}

# Aliases used in intake notes / docs
TEMPLATES["ci-build"] = TEMPLATES["cmake"]
TEMPLATES["llm-eval"] = TEMPLATES["llm-batch"]


def list_templates() -> list[str]:
    """Canonical template ids (aliases omitted)."""
    return ["pytest", "cmake", "ml-train", "llm-batch", "ffmpeg", "whisper"]


def apply_template(root: Path, template: str) -> list[Path]:
    """Write template files under ``root``. Returns written paths.

    Raises ``KeyError`` for unknown template ids.
    """
    files = TEMPLATES.get(template)
    if files is None:
        known = ", ".join(list_templates())
        raise KeyError(f"unknown template {template!r}; choose one of: {known}")
    written: list[Path] = []
    for rel, body in files.items():
        if rel.startswith("queue/"):
            dest = root / "experiments" / "operator_queue" / rel.split("/", 1)[1]
        else:
            dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            dest.write_text(body, encoding="utf-8", newline="\n")
            written.append(dest)
    return written

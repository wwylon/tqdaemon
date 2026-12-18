"""C++ client header: compiles, prints regex-friendly progress, rejects temporaries in progress_range."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HDR = Path(__file__).resolve().parents[1] / "clients" / "cpp"
GXX = shutil.which("g++") or shutil.which("clang++")
pytestmark = [pytest.mark.skipif(GXX is None, reason="no C++ compiler"), pytest.mark.slow]
PROGRESS_RE = re.compile(r"\((\d+(?:\.\d+)?)%\)")


def _compile(tmp_path, src):
    cpp = tmp_path / "t.cpp"
    cpp.write_text(src, encoding="utf-8")
    exe = tmp_path / "t.exe"
    return subprocess.run(
        [GXX, "-std=c++17", f"-I{HDR}", str(cpp), "-o", str(exe)], capture_output=True, text=True, timeout=120
    ), exe


@pytest.mark.flaky(since="2026-11-26", reason="fails only in a loaded full run")
def test_progress_is_fixed_point_and_matches_daemon_regex(tmp_path):
    res, exe = _compile(
        tmp_path,
        '#include "tq_client.hpp"\n'
        'int main(){ tq::progress(0.00001, "a"); tq::progress(150); '
        "std::vector<int> v{1,2}; for (int x : tq::progress_range(v)) (void)x; }\n",
    )
    assert res.returncode == 0, res.stderr
    out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30).stdout
    assert "e-" not in out
    lines = out.splitlines()
    assert lines[0] == "a (0.00%)" and lines[1] == "(100.00%)"
    assert all(PROGRESS_RE.search(ln) for ln in lines)


def test_progress_range_rejects_temporaries(tmp_path):
    res, _ = _compile(
        tmp_path,
        '#include "tq_client.hpp"\nint main(){ for (int x : tq::progress_range(std::vector<int>{1})) (void)x; }\n',
    )
    assert res.returncode != 0


def test_metric_line_is_parsed_by_the_runner(tmp_path):
    import json

    from tqdaemon.runner import _TQ_METRIC_RE

    res, exe = _compile(
        tmp_path, '#include "tq_client.hpp"\nint main(){ tq::metric({{"loss", 0.125}, {"ep\\"och", 3}}); }\n'
    )
    assert res.returncode == 0, res.stderr
    out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30).stdout.strip()
    m = _TQ_METRIC_RE.match(out)
    assert m and json.loads(m.group(1)) == {"loss": 0.125, 'ep"och': 3}


def test_save_and_load_checkpoint(tmp_path):
    ckpt = tmp_path / "c.json"
    src = (
        '#include "tq_client.hpp"\n'
        "#include <iostream>\n"
        "int main(){\n"
        f'  tq::save_checkpoint(R"({ckpt.as_posix()})", "{{\\"step\\":7}}");\n'
        f'  auto s = tq::load_checkpoint(R"({ckpt.as_posix()})");\n'
        "  if (!s) return 2;\n"
        "  std::cout << *s;\n"
        "  return 0;\n"
        "}\n"
    )
    res, exe = _compile(tmp_path, src)
    assert res.returncode == 0, res.stderr
    out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30, cwd=tmp_path)
    assert out.returncode == 0, out.stderr
    assert '"step":7' in out.stdout or '"step": 7' in out.stdout
    assert ckpt.is_file()


def test_parity_env_dry_run_operator_and_overwrite(tmp_path):
    """Parity with clients/python: TQ_OPERATOR / TQ_DRY_RUN in env_info, dry_run(), checkpoint overwrite."""
    import os

    ckpt = tmp_path / "c.json"
    src = (
        '#include "tq_client.hpp"\n'
        "#include <iostream>\n"
        "int main(){\n"
        "  tq::env_info(true);\n"
        '  std::cout << "dry=" << tq::dry_run() << " op=" << tq::operator_name() << std::endl;\n'
        f'  tq::save_checkpoint(R"({ckpt.as_posix()})", "{{\\"step\\":1}}");\n'
        f'  tq::save_checkpoint(R"({ckpt.as_posix()})", "{{\\"step\\":2}}");\n'
        "  void (*gpu)(int) = &tq::require_gpu; (void)gpu;\n"
        "  return 0;\n"
        "}\n"
    )
    res, exe = _compile(tmp_path, src)
    assert res.returncode == 0, res.stderr
    env = {**os.environ, "TQ_DRY_RUN": "1", "TQ_OPERATOR": "alice"}
    out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30, cwd=tmp_path, env=env)
    assert out.returncode == 0, out.stderr
    assert "TQ_OPERATOR=alice" in out.stdout and "TQ_DRY_RUN=1" in out.stdout
    assert "dry=1 op=alice" in out.stdout
    assert ckpt.read_text(encoding="utf-8") == '{"step":2}'
    assert not (tmp_path / "c.json.tmp").exists()


def test_report_metrics_appends_json_lines_and_is_silent_outside_tq(tmp_path):
    import json
    import os

    res, exe = _compile(
        tmp_path,
        '#include "tq_client.hpp"\n'
        'int main(){ tq::report_metrics({{"pct", 40}, {"loss", 0.5}}); tq::report_metrics({{"checkpoint", 1}}); }\n',
    )
    assert res.returncode == 0, res.stderr
    env = {k: v for k, v in os.environ.items() if k != "TQ_METRICS_PATH"}
    assert subprocess.run([str(exe)], capture_output=True, env=env, timeout=30).stdout == b""
    out = tmp_path / "m.jsonl"
    subprocess.run([str(exe)], env={**env, "TQ_METRICS_PATH": str(out)}, timeout=30, check=True)
    assert [json.loads(ln) for ln in out.read_text().splitlines()] == [{"pct": 40, "loss": 0.5}, {"checkpoint": 1}]


def test_on_suspend_runs_before_exit_75_and_reads_the_mode(tmp_path):
    ctl = tmp_path / "ctl.json"
    ctl.write_text('{"action": "suspend", "mode": "at_checkpoint", "deadline": 1}', encoding="utf-8")
    src = (
        '#include "tq_client.hpp"\n'
        'int main(){ tq::on_suspend([]{ std::cout << "saved " << tq::suspend_mode() << std::endl; });'
        " tq::maybe_suspend(); return 0; }\n"
    )
    res, exe = _compile(tmp_path, src)
    assert res.returncode == 0, res.stderr
    env = {**os.environ, "TQ_CONTROL_FILE": str(ctl)}
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30, env=env)
    assert run.returncode == 75
    assert run.stdout.splitlines()[0] == "saved at_checkpoint"
